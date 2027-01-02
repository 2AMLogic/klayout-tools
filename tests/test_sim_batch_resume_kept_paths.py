"""``--resume`` keeps a collected shard's kept files where the first run put
them (issue #12551).

A partial split ``batch`` run collects shard A into ``OUT/<job_id>/`` and
writes no checkpoint. ``--resume`` then reads A's results again; it used to
install that second collection at ``OUT/`` itself, so A's outputs were
downloaded twice, two copies stayed on disk and the resumed report's
``artifacts.*`` paths lost the job directory while keeping A's ``job_id``.

The CLI runs here go through the fake Batch transport, which serves an object
listing and honours ``aws s3 cp --exclude``: what a collection transferred is
read off the transport, never inferred.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import threading
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, job_id_of, uploaded_request_of
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from klayout_tools.sim_batch_corner_jobs import JOB_ID_FIELD
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)
from test_sim_batch_kept_artifacts import JOB_NETLIST, REMOTE, _deck

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

#: ``corners[].artifacts`` field -> the file a kept corner directory holds.
FILES = {
    "deck": "corner.cir",
    "log": "ngspice.log",
    "raw": "waveform.raw",
    "waveform": "waveform.json",
}
#: The request's three units, in request order.
UNITS = ("default/1.800V/-40C", "default/1.800V/27C", "default/1.800V/125C")
_MEASUREMENT = {
    "name": "vout",
    "spice": ".meas tran vout FIND v(out) AT=1u",
    "limits": {"min": 0.9},
}
_MEASURED = {
    "name": "vout",
    "value": 1.0,
    "status": "pass",
    "unit": None,
    "margin": 0.1,
}
_NOT_FOUND = (
    "download failed: s3://bucket/status.json to - An error occurred (404) "
    "when calling the HeadObject operation: Not Found"
)


def _md5(text: str) -> str:
    return hashlib.md5(text.encode(), usedforsecurity=False).hexdigest()


class _Fleet(_FakeRunner):
    """A fake fleet whose every job completes with a kept tree of its own.

    It answers ``list-objects-v2`` for a job's ``outputs/artifacts/`` (an
    MD5 ETag per object unless :attr:`etag` says otherwise) and leaves out of
    a recursive fetch whatever its ``--exclude`` filters name."""

    def __init__(self, *, kept: bool = True) -> None:
        super().__init__()
        self.default = fake_completed(_status("done"))
        self.kept = kept
        self.units: dict[str, tuple[str, ...]] = {}
        #: ``(job id, object name)`` per object a recursive fetch transferred.
        self.transferred: list[tuple[str, str]] = []
        self.listings: list[str] = []
        self.etag = _md5
        self.listing_fails = False
        self._filters = threading.local()

    def __call__(self, argv, timeout_s):
        captured = uploaded_request_of(argv)
        if captured is not None:
            document, job_id = captured
            # A shard names its points; an unsharded job runs the whole matrix.
            wire = document.get("_explicit_points")
            points = sim._corner_points_from_wire(wire) if wire else ()
            self.units[job_id] = tuple(p.corner_id for p in points) or UNITS
        prefix = argv[argv.index("--prefix") + 1] if "--prefix" in argv else ""
        if "list-objects-v2" in argv and prefix.endswith("/outputs/artifacts/"):
            self.calls.append(list(argv))
            return self._listing(prefix)
        if argv[-1] == "-" and argv[-2].endswith("/status.json"):
            if job_id_of(argv[-2]) not in self.launches():
                self.calls.append(list(argv))
                return fake_completed(returncode=1, stderr=_NOT_FOUND)
        self._filters.excluded = [
            argv[i + 1] for i, arg in enumerate(argv) if arg == "--exclude"
        ]
        return super().__call__(argv, timeout_s)

    def job_outputs(self, job_id: str) -> dict[str, str]:
        """The job's whole ``outputs/`` tree."""
        report = json.loads(_sim_report(corner_ids=self.units[job_id]))
        outputs = {}
        for corner in report["corners"]:
            unit = corner["corner_id"]
            corner["measurements"] = [dict(_MEASURED)]
            if not self.kept:
                continue
            corner["artifacts"] = {
                field: f"{REMOTE}/{unit}/{name}" for field, name in FILES.items()
            }
            for name in FILES.values():
                text = _deck() if name == "corner.cir" else f"{name} of {job_id}\n"
                outputs[f"artifacts/{unit}/{name}"] = text
        outputs["report.json"] = json.dumps(report)
        return outputs

    def _listing(self, prefix: str):
        job_id = prefix.split("/")[-4]
        self.listings.append(job_id)
        if self.listing_fails:
            return fake_completed(returncode=1, stderr="AccessDenied")
        root = prefix[: prefix.index("outputs/")] + "outputs/"
        rows = [
            {"Key": root + name, "Size": len(text.encode()), "ETag": self.etag(text)}
            for name, text in self.job_outputs(job_id).items()
            if (root + name).startswith(prefix)
        ]
        return fake_completed(json.dumps({"Contents": rows}))

    def _outputs_for(self, s3_uri: str) -> dict[str, str]:
        job_id = job_id_of(s3_uri)
        sent = {
            name: text
            for name, text in self.job_outputs(job_id).items()
            if not any(fnmatch.fnmatch(name, p) for p in self._filters.excluded)
        }
        self.transferred += [(job_id, name) for name in sent]
        return sent

    def fetched(self, job_id: str, since: int = 0) -> list[str]:
        """Names of ``job_id``'s objects transferred after mark ``since``."""
        return sorted(n for j, n in self.transferred[since:] if j == job_id)

    def launches(self, since: int = 0) -> list[str]:
        """The job of each launch issued after call-log mark ``since``."""
        return [
            argv[3]
            for argv in self.calls[since:]
            if argv[1:3] == ["launch", "--job"] and "--apply" in argv
        ]


class _Run:
    """A three-corner ``tran`` request the ceiling check splits into three
    one-unit jobs, run through the CLI into one output directory. Until
    :meth:`release`, the fleet has capacity for the first launch only."""

    def __init__(
        self,
        tmp_path,
        monkeypatch,
        capsys,
        *,
        kept=True,
        split=True,
        fleet=None,
        batch=None,
        temperatures=(-40, 27, 125),
    ):
        self.fleet = _install_fake_batch_transport(
            monkeypatch, runner=fleet or _Fleet(kept=kept)
        )
        self.capsys = capsys
        self.netlist = _write_body(tmp_path)
        request = _batch_request(
            tmp_path,
            options={"timeout_s": 1800, "keep_artifacts": kept, "waveforms": kept},
            measurements=[_MEASUREMENT],
            corners={"supply_v": {"vdd": [1.8]}, "temperature_c": list(temperatures)},
        )
        request["batch"].update(batch or {}, capacity_retries=0)
        if split:
            request["batch"].update(max_job_seconds=3600, job_ceiling_check="split")
        self.request = _write_request(tmp_path, request)
        self.out = tmp_path / "out"
        self.report = self.out / "R.json"
        self.capacity = 1
        launch = sb.launch_job
        admitted: list[str] = []
        lock = threading.Lock()

        def limited(config, job_id, **kwargs):
            with lock:
                if len(admitted) >= self.capacity:
                    raise sb.BatchError("refused", code=sb.BATCH_NO_CAPACITY_CODE)
                admitted.append(job_id)
            return launch(config, job_id, **kwargs)

        monkeypatch.setattr(sb, "launch_job", limited)

    def release(self) -> None:
        self.capacity = 1000

    def __call__(self, *flags: str) -> tuple[int, dict]:
        argv = ["sim", str(self.request), "--backend", "batch", "-o", str(self.out)]
        argv += ["--report-out", str(self.report), "--format", "json", *flags]
        code = main(argv)
        self.capsys.readouterr()
        return code, json.loads(self.report.read_text())

    def marks(self) -> tuple[int, int]:
        return len(self.fleet.calls), len(self.fleet.transferred)

    def artifact(self, corner: dict, field: str) -> Path:
        """A reported artifact path, resolved as a consumer would: absolute,
        or under ``--portable-paths`` relative to the report's directory."""
        return self.report.parent / corner["artifacts"][field]

    def trees(self) -> list[str]:
        """Every directory under the output directory that holds a deck."""
        decks = self.out.rglob(FILES["deck"])
        return sorted(str(deck.parent.relative_to(self.out)) for deck in decks)


def _corner(report: dict, unit: str) -> dict:
    return next(c for c in report["corners"] if c["corner_id"] == unit)


def _assert_job_files(run: _Run, report: dict, job_id: str) -> None:
    """Each of the job's units names that job, and reports the deck, log, raw
    file and waveform JSON in the job's own directory; the files there are
    that job's, so a consumer matching job to path finds what the job wrote."""
    for unit in run.fleet.units[job_id]:
        corner = _corner(report, unit)
        assert corner[JOB_ID_FIELD] == job_id
        for field, name in FILES.items():
            path = run.artifact(corner, field)
            assert path == run.out / job_id / unit / name
            if field == "deck":
                # Localized: the job's staged netlist became the local one.
                assert f".include {run.netlist}\n" in path.read_text()
                assert JOB_NETLIST not in path.read_text()
            else:
                assert path.read_text() == f"{name} of {job_id}\n"


@pytest.mark.parametrize("portable", [False, True], ids=["absolute", "portable"])
def test_resume_keeps_a_collected_shards_paths_and_reuses_its_verified_files(
    tmp_path, monkeypatch, capsys, portable
):
    run = _Run(tmp_path, monkeypatch, capsys)
    fleet = run.fleet
    flags = ["--portable-paths"] if portable else []

    # 1. A partial run: shard A is collected, the other two never launch.
    code, first = run(*flags)
    assert code == 4
    (job_a,) = fleet.launches()
    (unit_a,) = fleet.units[job_a]
    assert first["environment"]["remote"]["job_ids"] == [job_a]
    assert not (run.out / "checkpoint.json").exists()
    _assert_job_files(run, first, job_a)
    paths = _corner(first, unit_a)["artifacts"]
    assert portable == (not Path(paths["raw"]).is_absolute())
    assert fleet.fetched(job_a) == sorted(fleet.job_outputs(job_a))
    assert fleet.listings == []  # nothing to verify on a first collection
    calls, transfers = run.marks()

    # 2. --resume: A is harvested in place and only the other two launch.
    run.release()
    code, second = run("--resume", *flags)
    assert code == 0 and second["status"] == "pass"
    remote = second["environment"]["remote"]
    assert remote["job_ids"][0] == job_a and len(set(remote["job_ids"])) == 3
    assert [block["job_id"] for block in remote["fleet"]] == remote["job_ids"]
    others = sorted(set(remote["job_ids"]) - {job_a})
    assert sorted(fleet.launches(calls)) == others  # A launched once, ever
    assert _corner(second, unit_a)["artifacts"] == paths
    for job_id in remote["job_ids"]:
        _assert_job_files(run, second, job_id)
    # One tree per job, each in its job's directory: none at OUT/<corner-dir>.
    assert run.trees() == sorted(
        f"{job_id}/{unit}"
        for job_id in remote["job_ids"]
        for unit in fleet.units[job_id]
    )
    # A's files were verified against its stored objects, so the harvest
    # transferred its report and the one file that differs locally -- the
    # deck the installer had localized -- and no log, raw or waveform payload.
    assert fleet.listings == [job_a]
    assert fleet.fetched(job_a, transfers) == [
        f"artifacts/{unit_a}/{FILES['deck']}",
        "report.json",
    ]
    assert fleet.transferred.count((job_a, f"artifacts/{unit_a}/waveform.raw")) == 1
    calls, transfers = run.marks()

    # 3. --resume of the completed run replays the same paths, offline.
    code, third = run("--resume", *flags)
    assert code == 0 and third["status"] == "pass"
    assert third["environment"]["remote"]["job_ids"] == remote["job_ids"]
    assert [c["artifacts"] for c in third["corners"]] == [
        c["artifacts"] for c in second["corners"]
    ]
    for job_id in remote["job_ids"]:
        _assert_job_files(run, third, job_id)
    assert fleet.launches(calls) == [] and fleet.transferred[transfers:] == []
    assert fleet.listings == [job_a]


def _multipart_etag(text: str, part_size: int = 16) -> str:
    """The ETag a store gives an object uploaded in ``part_size`` parts."""
    data = text.encode()
    parts = [data[i : i + part_size] for i in range(0, len(data), part_size)]
    digests = b"".join(
        hashlib.md5(part, usedforsecurity=False).digest() for part in parts
    )
    return f"{hashlib.md5(digests, usedforsecurity=False).hexdigest()}-{len(parts)}"


def _lose_the_raw_file(run: _Run, directory: Path) -> set[str]:
    (directory / FILES["raw"]).unlink()
    return {FILES["raw"]}


def _edit_the_log(run: _Run, directory: Path) -> set[str]:
    log = directory / FILES["log"]
    log.write_text(log.read_text().swapcase())  # same size, other bytes
    return {FILES["log"]}


def _truncate_the_waveform(run: _Run, directory: Path) -> set[str]:
    (directory / FILES["waveform"]).write_text("{}")
    return {FILES["waveform"]}


def _opaque_etags(run: _Run, directory: Path) -> set[str]:
    run.fleet.etag = lambda text: "kms:" + _md5(text)  # not a hash of the bytes
    return set(FILES.values())


def _unreadable_listing(run: _Run, directory: Path) -> set[str]:
    run.fleet.listing_fails = True
    return set(FILES.values())


def _multipart_etags(run: _Run, directory: Path) -> set[str]:
    run.fleet.etag = _multipart_etag
    return set()


@pytest.mark.parametrize(
    "disturb",
    [
        _lose_the_raw_file,
        _edit_the_log,
        _truncate_the_waveform,
        _opaque_etags,
        _unreadable_listing,
        _multipart_etags,
    ],
)
def test_a_file_that_is_not_verified_is_collected_again_in_place(
    tmp_path, monkeypatch, capsys, disturb
):
    """A missing or changed file, and any file whose stored hash cannot be
    read or is not one, goes through the collection; everything verified
    stays. Either way the shard's tree and its reported paths do not move."""
    from klayout_tools import sim_batch_kept_reuse

    monkeypatch.setattr(sim_batch_kept_reuse, "_PART_SIZES", (7, 16))
    run = _Run(tmp_path, monkeypatch, capsys)
    fleet = run.fleet
    code, first = run()
    assert code == 4
    (job_a,) = fleet.launches()
    (unit_a,) = fleet.units[job_a]
    refetched = disturb(run, run.out / job_a / unit_a)
    _calls, transfers = run.marks()
    run.release()

    code, second = run("--resume")

    assert code == 0 and second["status"] == "pass"
    # The localized deck never equals the job's copy, so it always comes back.
    expected = {f"artifacts/{unit_a}/{name}" for name in refetched | {FILES["deck"]}}
    assert fleet.fetched(job_a, transfers) == sorted(expected | {"report.json"})
    assert fleet.listings == [job_a]
    assert _corner(second, unit_a)["artifacts"] == _corner(first, unit_a)["artifacts"]
    for job_id in second["environment"]["remote"]["job_ids"]:
        _assert_job_files(run, second, job_id)
    assert len(run.trees()) == 3 and not (run.out / unit_a).exists()


def test_an_unsharded_job_installs_kept_files_without_a_job_directory(
    tmp_path, monkeypatch, capsys
):
    run = _Run(tmp_path, monkeypatch, capsys, split=False)

    code, report = run()

    assert code == 0 and report["status"] == "pass"
    (job_id,) = run.fleet.launches()
    assert report["environment"]["remote"]["job_id"] == job_id
    units = run.fleet.units[job_id]
    assert len(units) == 3 and run.trees() == sorted(units)
    for unit in units:
        for field, name in FILES.items():
            path = run.artifact(_corner(report, unit), field)
            assert path == run.out / unit / name and path.is_file()
    assert not (run.out / job_id).exists()
    assert run.fleet.listings == []


def test_without_retention_neither_the_run_nor_the_harvest_installs_a_tree(
    tmp_path, monkeypatch, capsys
):
    run = _Run(tmp_path, monkeypatch, capsys, kept=False)
    fleet = run.fleet

    code, first = run()
    assert code == 4
    (job_a,) = fleet.launches()
    (unit_a,) = fleet.units[job_a]
    assert _corner(first, unit_a)["status"] == "pass"
    run.release()
    code, second = run("--resume")

    assert code == 0 and second["status"] == "pass"
    assert second["environment"]["remote"]["job_ids"][0] == job_a
    for report in (first, second):
        assert set(_corner(report, unit_a)["artifacts"].values()) == {None}
    kept_names = set(FILES.values())
    assert [p for p in run.out.rglob("*") if p.name in kept_names] == []
    assert not (run.out / job_a).exists() and not (run.out / unit_a).exists()
    assert fleet.listings == []  # nothing kept, so nothing to verify
    assert fleet.fetched(job_a) == ["report.json", "report.json"]
