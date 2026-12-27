"""``--submit-only`` for a deck list that ``--max-units-per-job`` splits into
several batch jobs (issue #9978).

The submit is the detached half of the blocking split run: it writes the
same shard map, launches one job per slice and returns the sharded receipt
without polling or collecting. Every refusal must come before the first
upload, which the transport call log (``submit`` / ``launch`` / ``poll`` /
``collect``) and the fake fleet's specs check. Nothing reaches ``aws`` or
S3. The attach that collects the map is
``test_sim_decks_split_submit_attach.py``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_shard_map as sbm
from klayout_tools import sim_decks_split_submit as split_submit
from klayout_tools.cli import main
from klayout_tools.sim_batch_knobs import CAPACITY_WAIT_ENV
from klayout_tools.sim_decks_shard_map import BLOCKING_RUN_KEY
from test_sim_decks import TestBatchAsync, write_request
from test_sim_decks_batch_split import (
    _MultiFleet,
    _request,
    _run,
    _staged_ids,
)

_MAP = sb.BATCH_SHARDS_FILENAME
_IDS = [f"d{i}" for i in range(5)]


@pytest.fixture(autouse=True)
def _no_host_fleet_config(monkeypatch):
    """Every batch knob comes from the request, none from this host."""
    for name in (
        sb.MAX_JOB_SECONDS_ENV,
        sb.PROVISION_SCRIPT_ENV,
        sb.BUCKET_ENV,
        CAPACITY_WAIT_ENV,
        sim.BACKEND_ENV,
    ):
        monkeypatch.delenv(name, raising=False)


def _install(monkeypatch):
    """The split fake fleet behind both transport modules' names; returns it
    and the log of transport calls (``submit``, ``launch``, ``poll``,
    ``collect``)."""
    fleet = _MultiFleet()
    return fleet, TestBatchAsync.install(monkeypatch, fleet)


def _submit(tmp_path, request, **kwargs):
    return _run(tmp_path, request, max_units_per_job=2, submit_only=True, **kwargs)


def _map(outdir) -> dict:
    return json.loads((Path(outdir) / _MAP).read_text())


def _entries(outdir) -> list[dict]:
    return _map(outdir)["shards"]


def _attach(tmp_path, request, manifest_path, **kwargs):
    """A fresh client: the request is loaded again from disk, and the map is
    the only thing that links the shards to the request."""
    path = write_request(tmp_path, request)
    return sim.run_sim(
        str(path),
        backend="batch",
        artifacts_dir=str(tmp_path / "out"),
        attach_job_id=str(manifest_path),
        **kwargs,
    )


def _shape(path: Path):
    """What a path is -- tells a file, a directory and a symlink (dangling
    or not) apart, with what it points at or holds."""
    if path.is_symlink():
        return ("symlink", os.readlink(path))
    if path.is_dir():
        return ("directory",)
    return ("file", path.read_bytes())


def test_submit_only_returns_the_sharded_receipt_and_never_polls_or_collects(
    tmp_path, monkeypatch
):
    fleet, calls = _install(monkeypatch)

    receipt = _submit(tmp_path, _request(tmp_path))

    assert calls.count("submit") == calls.count("launch") == 3
    assert not {"poll", "collect"} & set(calls)
    assert set(receipt) == {
        "schema_version",
        "status",
        "sharded",
        "shards",
        "manifest_path",
        "bucket",
        "region",
        "jobs_prefix",
        "launched_at",
        "request_sha256",
        "unit_count",
        "job_ceiling",
    }
    assert receipt["schema_version"] == 1 and receipt["status"] == "submitted"
    assert receipt["sharded"] is True
    assert receipt["manifest_path"] == str(tmp_path / "out" / _MAP)
    assert receipt["unit_count"] == 5 and receipt["bucket"] == "fake-bucket"
    assert receipt["request_sha256"] == _map(tmp_path / "out")["request_sha256"]
    shards = receipt["shards"]
    assert set(shards[0]) == {"index", "job_id", "job_uri", "unit_start", "unit_count"}
    assert [(s["index"], s["unit_start"], s["unit_count"]) for s in shards] == [
        (0, 0, 2),
        (1, 2, 2),
        (2, 4, 1),
    ]
    assert len({s["job_id"] for s in shards}) == 3
    assert [s["job_uri"] for s in shards] == [
        f"s3://fake-bucket/{receipt['jobs_prefix']}/{s['job_id']}" for s in shards
    ]
    assert [e["job_id"] for e in _entries(tmp_path / "out")] == [
        s["job_id"] for s in shards
    ]
    assert [e["state"] for e in _entries(tmp_path / "out")] == ["launched"] * 3
    assert {s["job_id"] for s in shards} == set(fleet.specs)


def test_every_shard_is_recorded_in_the_map_before_the_first_upload(
    tmp_path, monkeypatch
):
    _fleet, _calls = _install(monkeypatch)
    seen: dict[str, str] | None = None

    def submit(config, job_id, spec, **kwargs):
        nonlocal seen
        on_disk = {e["job_id"]: e["state"] for e in _entries(tmp_path / "out")}
        if seen is None:
            seen = on_disk
            assert set(on_disk.values()) == {"pending"}
        assert set(on_disk) == set(seen)

    monkeypatch.setattr(sb, "submit_job", submit)
    _submit(tmp_path, _request(tmp_path))
    assert len(seen) == 3


def test_submit_only_and_blocking_maps_share_shard_identity(tmp_path, monkeypatch):
    _install(monkeypatch)
    request = _request(tmp_path)
    _submit(tmp_path, request)
    path = str(write_request(tmp_path, request))
    sim.run_sim(
        str(path),
        backend="batch",
        artifacts_dir=str(tmp_path / "blocking"),
        max_units_per_job=2,
    )

    submitted, blocking = _map(tmp_path / "out"), _map(tmp_path / "blocking")
    assert len(submitted["bucket_sha256"]) == 64
    assert blocking.pop(BLOCKING_RUN_KEY) is True
    submitted_shards, blocking_shards = submitted.pop("shards"), blocking.pop("shards")
    assert submitted == blocking
    assert submitted["deck_slices"] == [["d0", "d1"], ["d2", "d3"], ["d4"]]
    for entry, other in zip(submitted_shards, blocking_shards, strict=True):
        assert entry.keys() == other.keys()
        assert entry["units_sha256"] == other["units_sha256"]
        assert len(entry["inputs_sha256"]) == 64
        assert entry["inputs_sha256"] == other["inputs_sha256"]


def test_without_o_the_map_goes_where_the_blocking_run_writes_it(tmp_path, monkeypatch):
    _install(monkeypatch)
    path = str(write_request(tmp_path, _request(tmp_path)))

    receipt = sim.run_sim(path, backend="batch", max_units_per_job=2, submit_only=True)

    assert receipt["manifest_path"] == str(tmp_path / ".klt" / "sim" / _MAP)
    report = sim.run_sim(
        str(path),
        backend="batch",
        max_units_per_job=2,
        attach_job_id=receipt["manifest_path"],
    )
    assert [u["id"] for u in report["units"]] == _IDS and report["status"] == "pass"


def test_an_unwritable_map_fails_the_submit_with_nothing_uploaded(
    tmp_path, monkeypatch
):
    fleet, calls = _install(monkeypatch)

    def refuse(path, document):
        raise OSError(13, "Permission denied")

    monkeypatch.setattr(sbm, "_publish_batch_json", refuse)
    with pytest.raises(sim.SimError) as err:
        _submit(tmp_path, _request(tmp_path))

    assert err.value.code == split_submit.SHARD_MAP_UNWRITABLE_CODE
    assert str(tmp_path / "out" / _MAP) in str(err.value)
    assert calls == [] and not fleet.specs
    assert not (tmp_path / "out" / _MAP).exists()


def test_a_map_that_stops_being_writable_fails_the_submit(tmp_path, monkeypatch):
    """The complete pending plan is written atomically; the first lifecycle mark
    after them cannot be. The submit fails naming the map instead of
    warning and handing back a receipt that points at a stale one."""
    _fleet, _calls = _install(monkeypatch)
    publish = sbm._publish_batch_json
    writes = []

    def fail_after_the_records(path, document):
        writes.append(document)
        if len(writes) > 1:
            raise OSError(28, "No space left on device")
        publish(path, document)

    monkeypatch.setattr(sbm, "_publish_batch_json", fail_after_the_records)
    with pytest.raises(sim.SimError) as err:
        _submit(tmp_path, _request(tmp_path))

    assert err.value.code == split_submit.SHARD_MAP_UNWRITABLE_CODE
    assert str(tmp_path / "out" / _MAP) in str(err.value)
    assert [e["state"] for e in _entries(tmp_path / "out")] == ["pending"] * 3


def test_the_receipt_write_still_only_warns(tmp_path, monkeypatch, capsys):
    """Existing callers keep the warning-only write: only a submit that
    opened its manifest in the raising mode sees an ``OSError``."""

    def refuse(path, document):
        raise OSError(13, "Permission denied")

    monkeypatch.setattr(sbm, "_publish_batch_json", refuse)
    sb._write_batch_receipt(
        str(tmp_path / "batch-receipt.json"), {"job_id": "klt-sim-1"}
    )
    assert "could not write batch receipt" in capsys.readouterr().err


@pytest.mark.parametrize(("field", "flag"), [(1, None), (None, 1), (3, 1), (1, 2)])
def test_a_concurrency_cap_below_the_shard_count_is_refused_before_any_upload(
    tmp_path, monkeypatch, field, flag
):
    """The request field and the CLI override are each the effective cap,
    and the override wins over the field."""
    fleet, calls = _install(monkeypatch)

    with pytest.raises(sim.SimError) as err:
        _submit(
            tmp_path,
            _request(tmp_path, max_concurrent_jobs=field),
            max_concurrent_jobs=flag,
        )

    assert err.value.code == split_submit.CONCURRENCY_CAP_CODE
    assert "3 batch jobs" in str(err.value)
    assert calls == [] and not fleet.specs
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    ("field", "flag"), [(None, None), (3, None), (None, 5), (1, 3)]
)
def test_an_unset_or_sufficient_cap_submits_every_shard(
    tmp_path, monkeypatch, field, flag
):
    fleet, _calls = _install(monkeypatch)

    receipt = _submit(
        tmp_path,
        _request(tmp_path, max_concurrent_jobs=field),
        max_concurrent_jobs=flag,
    )

    assert len(receipt["shards"]) == len(fleet.specs) == 3


def _submit_args(path: str, cap: str, *rest: str) -> list[str]:
    """``klt sim``'s argv for a batch ``--submit-only`` of ``path`` split with
    ``--max-units-per-job cap``, JSON output, then ``rest``."""
    return [
        "sim",
        path,
        "--backend",
        "batch",
        "--submit-only",
        "--format",
        "json",
        "--max-units-per-job",
        cap,
        *rest,
    ]


@pytest.mark.parametrize("collect", [False, True])
def test_submit_refuses_an_edited_deck(tmp_path, monkeypatch, capsys, collect):
    _, calls = _install(monkeypatch)
    request = _request(tmp_path)
    path = Path(_submit(tmp_path, request)["manifest_path"])
    if collect:
        _attach(tmp_path, request, path, max_units_per_job=2)
    before = path.read_bytes()
    (tmp_path / request["decks"][0]["deck"]).write_text("* revised deck\n.end\n")
    calls.clear()
    capsys.readouterr()
    args = _submit_args(str(tmp_path / "request.json"), "2", "-o", str(path.parent))
    assert main(args) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == sb.BATCH_SHARD_MANIFEST_CODE
    assert str(path) in error["message"] and "distinct -o" in error["message"]
    assert calls == [] and path.read_bytes() == before


def test_a_report_out_that_is_the_map_is_refused_before_any_upload(
    tmp_path, monkeypatch, capsys
):
    """The submitted receipt is written to ``--report-out`` after the
    launch; at the map's path it would replace the only map ``--attach``
    can read. Aliases resolve to the same path."""
    _fleet, calls = _install(monkeypatch)
    out = tmp_path / "out"
    alias = tmp_path / "alias"
    alias.symlink_to(out)
    path = str(write_request(tmp_path, _request(tmp_path)))

    for report_out in (out / _MAP, out / "decks" / ".." / _MAP, alias / _MAP):
        code = main(
            _submit_args(path, "2", "-o", str(out), "--report-out", str(report_out))
        )
        captured = capsys.readouterr()
        assert code == 1 and captured.out == ""
        error = json.loads(captured.err)["error"]
        assert error["code"] == split_submit.REPORT_OUT_COLLISION_CODE
        assert str(report_out) in error["message"]
        assert str(out / _MAP) in error["message"]

    assert calls == []
    assert not out.exists()


def test_the_report_out_check_compares_resolved_paths(tmp_path, monkeypatch, capsys):
    """A relative ``-o`` with an absolute ``--report-out``, a ``..`` alias
    of the absolute map, and no ``-o`` at all: the map is the default deck
    outdir's."""
    _fleet, calls = _install(monkeypatch)
    path = str(write_request(tmp_path, _request(tmp_path)))
    monkeypatch.chdir(tmp_path)
    for argv in (
        ("-o", "out", "--report-out", str(tmp_path / "out" / _MAP)),
        ("-o", str(tmp_path / "out"), "--report-out", "out/../out/batch-shards.json"),
        ("--report-out", str(tmp_path / ".klt" / "sim" / _MAP)),
    ):
        code = main(_submit_args(path, "2", *argv))
        assert code == 1
        error = json.loads(capsys.readouterr().err)["error"]
        assert error["code"] == split_submit.REPORT_OUT_COLLISION_CODE
    assert calls == []
    assert not (tmp_path / "out").exists() and not (tmp_path / ".klt").exists()


def test_an_unsplit_deck_list_refuses_the_shard_map_path_too(
    tmp_path, monkeypatch, capsys
):
    """A list that fits one job writes no map, but ``--resume`` reads that
    name as one (issue #10669): a receipt there would refuse every resume."""
    fleet, _calls = _install(monkeypatch)
    out = tmp_path / "out"
    path = str(write_request(tmp_path, _request(tmp_path)))

    code = main(
        _submit_args(path, "5", "-o", str(out), "--report-out", str(out / _MAP))
    )

    assert code == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == split_submit.REPORT_OUT_COLLISION_CODE
    assert fleet.specs == {}
    assert not (out / _MAP).exists()


def test_the_report_out_check_leaves_other_requests_to_the_run(tmp_path, capsys):
    """A malformed corner request receives its own error from the run."""
    corner = tmp_path / "grid.json"
    corner.write_text(json.dumps({"netlist": "tb.spice", "corners": {}}))
    out = tmp_path / "out"

    code = main(
        _submit_args(str(corner), "1", "-o", str(out), "--report-out", str(out / _MAP))
    )

    assert code == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error.get("code") != split_submit.REPORT_OUT_COLLISION_CODE


def _occupy(map_path: Path, kind: str) -> None:
    if kind == "file":
        map_path.write_text('{"fingerprint": "an earlier request"}')
    elif kind == "directory":
        map_path.mkdir()
    else:
        target = map_path.parent / "elsewhere.json"
        if kind == "symlink":
            target.write_text("{}")
        map_path.symlink_to(target)


@pytest.mark.parametrize("kind", ["file", "directory", "symlink", "dangling symlink"])
def test_an_output_directory_that_already_holds_a_map_is_refused(
    tmp_path, monkeypatch, kind
):
    """A directory, link or unrecognized file at the map path stays untouched."""
    fleet, calls = _install(monkeypatch)
    map_path = tmp_path / "out" / _MAP
    map_path.parent.mkdir()
    _occupy(map_path, kind)
    before = _shape(map_path)
    listing = sorted(p.name for p in map_path.parent.iterdir())

    with pytest.raises(sim.SimError) as err:
        _submit(tmp_path, _request(tmp_path))

    assert err.value.code == (
        sb.BATCH_SHARD_MANIFEST_CODE
        if kind == "file"
        else split_submit.SHARD_MAP_EXISTS_CODE
    )
    assert str(map_path) in str(err.value)
    assert calls == [] and not fleet.specs
    assert _shape(map_path) == before
    assert sorted(p.name for p in map_path.parent.iterdir()) == listing


@pytest.mark.parametrize("slow", [1, 3])
def test_the_receipt_reports_the_largest_shards_ceiling(tmp_path, monkeypatch, slow):
    """One slice holds the 300 s deck: its serial bound (330 s of decks plus
    the overhead) is the greatest -- the other slice's is 60 s plus the
    overhead -- so the receipt carries that slice's assessment, whichever
    of the two it is, described at the slice's larger timeout (#11342)."""
    _fleet, _calls = _install(monkeypatch)
    request = _request(tmp_path)
    request["decks"][slow]["timeout_s"] = 300

    receipt = _submit(tmp_path, request)

    ceiling = receipt["job_ceiling"]
    assert ceiling["per_unit_timeout_s"] == 300
    assert ceiling["job_bound_s"] == 30 + 300 + 120
    assert ceiling["basis"] == sb.JOB_CEILING_BASIS


def test_a_shard_whose_upload_fails_ends_the_submit_naming_it(tmp_path, monkeypatch):
    """The map is kept: the failed shard stays ``pending`` and the other two
    were launched."""
    fleet, _calls = _install(monkeypatch)
    real_submit = fleet.submit

    def submit(config, job_id, spec, **kwargs):
        if _staged_ids(spec) == ["d2", "d3"]:
            raise sb.BatchError("aws s3 cp failed", code="batch_submit_failed")
        real_submit(config, job_id, spec, **kwargs)

    monkeypatch.setattr(sb, "submit_job", submit)
    map_path = tmp_path / "out" / _MAP
    with pytest.raises(sim.SimError) as err:
        _submit(tmp_path, _request(tmp_path))

    shards = _entries(tmp_path / "out")
    assert err.value.code == "batch_submit_failed"
    message = str(err.value)
    assert f"shard 1 (job {shards[1]['job_id']})" in message
    assert str(map_path) in message and "--collect-partial" in message
    assert [e["state"] for e in shards] == ["launched", "pending", "launched"]


def test_an_unsplit_deck_list_still_submits_one_job(tmp_path, monkeypatch):
    fleet, calls = _install(monkeypatch)

    receipt = _run(tmp_path, _request(tmp_path), max_units_per_job=5, submit_only=True)

    assert "sharded" not in receipt and "shards" not in receipt
    assert receipt["job_id"].startswith("klt-sim-") and receipt["unit_count"] == 5
    assert len(fleet.specs) == 1 and calls == ["submit", "launch"]
    assert not (tmp_path / "out" / _MAP).exists()
