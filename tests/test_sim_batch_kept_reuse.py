"""Verifying a kept shard's files against its job's stored objects (issue
#12551): which files a re-collection may leave where they are, and the
``aws s3 cp`` filters that leave them there. The CLI-level behaviour is in
test_sim_batch_resume_kept_paths.py."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
from pathlib import Path, PurePosixPath

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_kept_reuse as reuse
from test_sim_batch import _config, _FakeRunner
from test_sim_batch_kept_artifacts import CODE, REMOTE, _collected, _corner

JOB = "job-1"
PREFIX = f"jobs/{JOB}/outputs/artifacts/"


def _md5(data: bytes) -> str:
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


def _multipart(data: bytes, part_size: int) -> str:
    parts = [data[i : i + part_size] for i in range(0, len(data), part_size)]
    joined = b"".join(hashlib.md5(p, usedforsecurity=False).digest() for p in parts)
    return f"{_md5(joined)}-{len(parts)}"


def _rows(files: dict[str, bytes]) -> list[dict]:
    return [
        {"Key": PREFIX + name, "Size": len(data), "ETag": f'"{_md5(data)}"'}
        for name, data in files.items()
    ]


def _listing(rows) -> _FakeRunner:
    runner = _FakeRunner()
    runner.default = fake_completed(json.dumps({"Contents": rows}))
    return runner


def _kept(tmp_path: Path, files: dict[str, bytes]) -> Path:
    root = tmp_path / "out" / JOB
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return root


def _verified(tmp_path, root, rows) -> dict[Path, Path]:
    files = reuse.verified_files(_config(tmp_path), JOB, str(root), _listing(rows))
    return {name: file.path for name, file in files.items()}


# --- where a shard keeps its files --------------------------------------------


def test_a_shard_keeps_its_files_in_its_own_directory(tmp_path):
    out = str(tmp_path)
    assert reuse.shard_dir(out, JOB) == os.path.join(out, JOB)
    assert reuse.shard_dir(out, JOB, keep_artifacts=False) == out


# --- what is verified ---------------------------------------------------------


def test_files_with_the_stored_size_and_hash_are_verified(tmp_path):
    files = {"tt/corner.cir": b"* deck\n", "tt/waveform.raw": b"raw", "empty": b""}
    root = _kept(tmp_path, files)
    runner = _listing(_rows(files))

    verified = reuse.verified_files(_config(tmp_path), JOB, str(root), runner)

    assert {name: file.path for name, file in verified.items()} == {
        Path(name): root / name for name in files
    }
    (argv,) = runner.calls  # one metadata read, and no transfer
    assert argv[argv.index("s3api") :] == [
        *("s3api", "list-objects-v2", "--bucket", _config(tmp_path).bucket),
        *("--prefix", PREFIX),
    ]


def test_a_missing_changed_or_resized_file_is_not_verified(tmp_path):
    stored = {"gone.raw": b"raw", "edited.log": b"log one", "short.json": b"{}"}
    root = _kept(tmp_path, {"edited.log": b"log two", "short.json": b"{"})

    assert _verified(tmp_path, root, _rows(stored)) == {}


def test_no_directory_means_no_listing(tmp_path):
    runner = _listing([])
    config = _config(tmp_path)

    assert reuse.verified_files(config, JOB, None, runner) == {}
    assert reuse.verified_files(config, JOB, str(tmp_path / "absent"), runner) == {}
    assert runner.calls == []


@pytest.mark.parametrize(
    "name",
    ["report.json", "", "tt/", "/abs/log", "../escape.log", "tt//double.log", "./x"],
)
def test_a_key_the_installer_would_not_place_is_never_reused(tmp_path, name):
    assert reuse._installable(name) is None


def test_the_workers_report_is_only_skipped_at_the_root(tmp_path):
    assert reuse._installable("tt/report.json") == PurePosixPath("tt/report.json")


def test_a_file_the_installer_would_refuse_is_not_verified(tmp_path):
    files = {"linked.log": b"log", "twice.raw": b"raw", "dir/in.log": b"log"}
    root = _kept(tmp_path, {"twice.raw": b"raw"})
    (tmp_path / "target.log").write_bytes(b"log")
    (root / "linked.log").symlink_to(tmp_path / "target.log")
    os.link(root / "twice.raw", tmp_path / "other-name.raw")
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere" / "in.log").write_bytes(b"log")
    (root / "dir").symlink_to(tmp_path / "elsewhere")
    (root / "folder").mkdir()
    rows = _rows(files) + _rows({"folder": b""})

    assert _verified(tmp_path, root, rows) == {}


def test_the_output_directory_may_be_a_symlink(tmp_path):
    files = {"tt/ngspice.log": b"log"}
    root = _kept(tmp_path, files)
    link = tmp_path / "link"
    link.symlink_to(root.parent)

    assert _verified(tmp_path, link / JOB, _rows(files)) == {
        Path("tt/ngspice.log"): root.resolve() / "tt" / "ngspice.log"
    }


@pytest.mark.parametrize("kind", ["link", "dangling", "file"])
def test_a_job_directory_that_leads_elsewhere_is_refused(tmp_path, kind):
    files = {"tt/ngspice.log": b"log"}
    other = _kept(tmp_path, files)
    chosen = tmp_path / "chosen"
    chosen.mkdir()
    job_dir = reuse.shard_dir(str(chosen), JOB)
    if kind == "file":
        Path(job_dir).write_text("not a directory")
    else:
        Path(job_dir).symlink_to(other if kind == "link" else tmp_path / "absent")
    collected = _collected(tmp_path, {"tt/ngspice.log": "new log"})
    runner = _listing(_rows(files))

    with pytest.raises(sb.BatchError, match="symlink or not a directory"):
        reuse.shard_dir(str(chosen), JOB)
    with pytest.raises(sb.BatchError, match="symlink or not a directory"):
        reuse.verified_files(_config(tmp_path), JOB, job_dir, runner)
    with pytest.raises(sb.BatchError, match="symlink or not a directory"):
        sb._install_batch_artifacts(
            [_corner()], collected_dir=str(collected), artifacts_dir=job_dir
        )

    assert runner.calls == []
    assert (other / "tt/ngspice.log").read_bytes() == b"log"
    assert not (tmp_path / "absent").exists()


def test_an_output_directory_retargeted_during_the_transfer_is_refused(
    tmp_path, monkeypatch
):
    root = _kept(tmp_path, {"tt/ngspice.log": b"log"})
    chosen = tmp_path / "chosen"
    chosen.symlink_to(root.parent)
    attempts = []

    def transfer(*args, **kwargs):
        attempts.append(kwargs["reused"])
        chosen.unlink()
        chosen.symlink_to(tmp_path)

    monkeypatch.setattr(sb, "collect_outputs", transfer)
    with pytest.raises(sb.BatchError, match="moved to another directory"):
        reuse.collect_with_reuse(
            _config(tmp_path),
            JOB,
            str(tmp_path / "collected"),
            _listing([]),
            str(chosen / JOB),
        )
    assert attempts == [{}]  # no file was reused, and there is no second transfer


def test_reuse_is_bounded(tmp_path, monkeypatch):
    files = {f"{n}.log": b"log" for n in range(3)}
    root = _kept(tmp_path, files)
    monkeypatch.setattr(reuse, "MAX_REUSED", 2)

    assert len(_verified(tmp_path, root, _rows(files))) == 2


# --- the stored hash ----------------------------------------------------------


@pytest.mark.parametrize("size", [1, 31, 32, 33, 100])
def test_a_multipart_etag_is_recomputed_from_the_parts(tmp_path, monkeypatch, size):
    monkeypatch.setattr(reuse, "_PART_SIZES", (8, 16))
    monkeypatch.setattr(reuse, "_BLOCK", 5)  # parts span several reads
    data = bytes(range(256))[:size]
    path = tmp_path / "waveform.raw"
    path.write_bytes(data)

    assert reuse._matches(path, size, _multipart(data, 16))
    assert reuse._matches(path, size, _multipart(data, 8))
    assert reuse._matches(path, size, _md5(data))
    other = bytes(byte ^ 0xFF for byte in data)
    assert not reuse._matches(path, size, _multipart(other, 16))
    assert not reuse._matches(path, size, _md5(other))
    # A part size outside the ones tried verifies nothing.
    assert reuse._matches(path, size, _multipart(data, 12)) == (size <= 12)


@pytest.mark.parametrize(
    "etag",
    ["", "kms-key-etag", "0" * 31, "0" * 32 + "-0", "0" * 32 + "-x", "A" * 32],
)
def test_an_etag_that_is_no_md5_verifies_nothing(tmp_path, etag):
    path = tmp_path / "ngspice.log"
    path.write_bytes(b"log")

    assert not reuse._matches(path, 3, etag)


def test_an_empty_object_has_no_multipart_form(tmp_path):
    path = tmp_path / "empty"
    path.write_bytes(b"")

    assert reuse._matches(path, 0, _md5(b""))
    assert not reuse._matches(path, 0, f"{_md5(b'')}-1")


def test_a_file_that_cannot_be_read_verifies_nothing(tmp_path):
    assert not reuse._matches(tmp_path / "absent", 3, _md5(b"log"))
    assert not reuse._matches(tmp_path, tmp_path.stat().st_size, _md5(b"log"))


# --- the listing --------------------------------------------------------------


@pytest.mark.parametrize(
    "answer",
    [
        fake_completed(returncode=1, stderr="AccessDenied"),
        fake_completed("not json"),
        fake_completed(""),
        fake_completed("[]"),
        fake_completed(json.dumps({"Contents": "no rows"})),
        fake_completed(json.dumps({"Contents": None})),
        OSError("no aws binary"),
    ],
)
def test_an_unreadable_listing_verifies_nothing(tmp_path, answer):
    root = _kept(tmp_path, {"ngspice.log": b"log"})
    runner = _FakeRunner()
    runner.queue("list-objects-v2", answer)

    assert reuse.verified_files(_config(tmp_path), JOB, str(root), runner) == {}


def test_a_malformed_row_is_skipped(tmp_path):
    files = {"ngspice.log": b"log"}
    root = _kept(tmp_path, {**files, "other.log": b"log"})
    good = _rows(files)
    rows = [
        "row",
        {"Key": PREFIX + "other.log", "Size": "3", "ETag": _md5(b"log")},
        {"Key": PREFIX + "other.log", "Size": True, "ETag": _md5(b"log")},
        {"Key": PREFIX + "other.log", "Size": 3},
        {"Key": "jobs/job-2/outputs/artifacts/other.log", **good[0]} | {"Size": 3},
        {"Size": 3, "ETag": _md5(b"log")},
        *good,
    ]
    rows[4]["Key"] = "jobs/job-2/outputs/artifacts/other.log"

    assert list(_verified(tmp_path, root, rows)) == [Path("ngspice.log")]


def test_an_interrupt_during_the_listing_is_not_swallowed(tmp_path):
    root = _kept(tmp_path, {"ngspice.log": b"log"})
    runner = _FakeRunner()
    stop = sb.BatchClientInterrupted("stop", job_id=JOB, signum=2)
    runner.queue("list-objects-v2", stop)

    with pytest.raises(sb.BatchClientInterrupted):
        reuse.verified_files(_config(tmp_path), JOB, str(root), runner)


def test_the_listing_uses_the_live_transport_by_default(tmp_path, monkeypatch):
    files = {"ngspice.log": b"log"}
    root = _kept(tmp_path, files)
    runner = _listing(_rows(files))
    monkeypatch.setattr(sb, "_run_subprocess", runner)

    assert list(reuse.verified_files(_config(tmp_path), JOB, str(root))) == [
        Path("ngspice.log")
    ]
    assert len(runner.calls) == 1


# --- the transfer filters -----------------------------------------------------


def test_each_reused_file_is_excluded_by_its_literal_name():
    names = ["tt/waveform.raw", "mc[3]/run*.raw", "a?b/ngspice.log"]
    filters = reuse.exclude_filters(Path(name) for name in names)

    assert filters[0::2] == ["--exclude"] * 3
    patterns = filters[1::2]
    assert patterns[0] == "artifacts/tt/waveform.raw"
    stored = [f"artifacts/{name}" for name in names]
    stored += [
        f"artifacts/{n}" for n in ("mc3/run1.raw", "mc[3]/runX.raw", "axb/x.log")
    ]
    for pattern, name in zip(patterns, names, strict=True):
        matched = [key for key in stored if fnmatch.fnmatchcase(key, pattern)]
        assert matched == [f"artifacts/{name}"]
    assert reuse.exclude_filters([]) == []


def test_collect_outputs_leaves_reused_files_untransferred(tmp_path):
    runner = _FakeRunner()
    destination = str(tmp_path / "collected")

    sb.collect_outputs(
        _config(tmp_path),
        JOB,
        destination,
        runner=runner,
        reused=[Path("tt/waveform.raw"), Path("tt/ngspice.log")],
    )

    (argv,) = runner.calls
    assert argv[argv.index("cp") + 1 :] == [
        f"s3://{_config(tmp_path).bucket}/jobs/{JOB}/outputs/",
        destination,
        *("--recursive", "--only-show-errors"),
        *("--exclude", "artifacts/tt/waveform.raw"),
        *("--exclude", "artifacts/tt/ngspice.log"),
    ]


# --- the installer ------------------------------------------------------------


def _noted(corner: dict) -> list[dict]:
    return [d for d in corner["diagnostics"] if d["code"] == CODE]


def test_a_reused_file_counts_as_installed(tmp_path):
    """Nothing was collected under ``artifacts/``: the log and the deck are
    where the first collection left them, and the report still names them."""
    local = _kept(tmp_path, {"tt_27C/ngspice.log": b"log", "tt_27C/corner.cir": b"*"})
    reused = {
        Path("tt_27C/ngspice.log"): local / "tt_27C" / "ngspice.log",
        Path("tt_27C/corner.cir"): local / "tt_27C" / "corner.cir",
    }
    corners = [_corner()]

    sb._install_batch_artifacts(
        corners,
        collected_dir=str(tmp_path / "collected"),
        artifacts_dir=str(local),
        reused=reused,
    )

    assert Path(corners[0]["artifacts"]["log"]) == local / "tt_27C" / "ngspice.log"
    assert Path(corners[0]["artifacts"]["deck"]) == local / "tt_27C" / "corner.cir"
    assert _noted(corners[0]) == []


def test_reused_and_collected_files_install_together(tmp_path):
    local = _kept(tmp_path, {"tt_27C/ngspice.log": b"kept log"})
    reused = {Path("tt_27C/ngspice.log"): local / "tt_27C" / "ngspice.log"}
    collected = _collected(tmp_path, {"tt_27C/corner.cir": "* fetched deck\n"})
    corners = [_corner()]

    sb._install_batch_artifacts(
        corners, collected_dir=str(collected), artifacts_dir=str(local), reused=reused
    )

    assert (local / "tt_27C" / "ngspice.log").read_bytes() == b"kept log"
    assert (local / "tt_27C" / "corner.cir").read_text() == "* fetched deck\n"
    assert corners[0]["artifacts"]["deck"] == str(local / "tt_27C" / "corner.cir")
    assert _noted(corners[0]) == []


def test_reuse_installs_nothing_without_retention(tmp_path):
    corners = [_corner()]
    reused = {Path("tt_27C/ngspice.log"): tmp_path / "tt_27C" / "ngspice.log"}

    sb._install_batch_artifacts(
        corners, collected_dir=str(tmp_path), artifacts_dir=None, reused=reused
    )

    assert corners[0]["artifacts"]["log"] == f"{REMOTE}/tt_27C/ngspice.log"
    assert corners[0]["diagnostics"] == []


@pytest.mark.parametrize(
    "missing", [True, False], ids=["missing-replacement", "second-edit"]
)
def test_failed_recollection_does_not_accept_stale_files(
    tmp_path, monkeypatch, missing
):
    files = {"tt/waveform.raw": b"raw", "tt/ngspice.log": b"log"}
    root = _kept(tmp_path, files)
    collected = tmp_path / "collected"
    attempts = []

    def transfer(config, job_id, destination, *, runner, reused):
        attempts.append(set(reused))
        if len(attempts) == 1:
            (root / "tt/waveform.raw").unlink()
        elif not missing:
            replacement = collected / "artifacts/tt/waveform.raw"
            replacement.parent.mkdir(parents=True)
            replacement.write_bytes(b"raw")
            (root / "tt/ngspice.log").write_bytes(b"xxx")

    monkeypatch.setattr(sb, "collect_outputs", transfer)
    with pytest.raises(sb.BatchError, match="changed during collection"):
        reuse.collect_with_reuse(
            _config(tmp_path), JOB, str(collected), _listing(_rows(files)), str(root)
        )
    assert attempts == [set(map(Path, files)), {Path("tt/ngspice.log")}]
