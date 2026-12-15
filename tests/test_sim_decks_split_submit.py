"""Submission and attach for deck lists split by the per-job unit cap."""

from __future__ import annotations

import json
import shlex
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest

import test_sim_decks
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from klayout_tools.cli.sim_cmd import _print_submitted_text
from klayout_tools.output_lock import OutputDirLockedError, hold_output_dir
from test_sim_decks import write_request
from test_sim_decks_batch_split import _MultiFleet, _request, _run

_MAP = sb.BATCH_SHARDS_FILENAME


def _install(monkeypatch):
    """The split fake fleet (one spec per job id) behind both transport
    module's names, so the one-job path's submit is faked too; returns the
    fleet and the log of transport calls (``submit``, ``launch``, ...)."""
    fleet = _MultiFleet({"state": "done", "exit_code": "0"})
    calls = test_sim_decks.TestBatchAsync.install(monkeypatch, fleet)
    monkeypatch.setattr(sb, "job_exists", lambda _config, job_id: job_id in fleet.specs)
    run = sb._run_subprocess

    def read(argv, timeout):
        if argv[-2].endswith("/status.json") and argv[-1] == "-":
            job_id = argv[-2].split("/")[-2]
            status = fleet.statuses.get(job_id)
            if status is None and job_id in fleet.launched:
                status = fleet.status
            if status is not None:
                return fake_completed(json.dumps(status))
        return run(argv, timeout)

    monkeypatch.setattr(sb, "_run_subprocess", read)
    return fleet, calls


def _spy(monkeypatch, name, wrapped):
    spy = Mock(wraps=wrapped)
    monkeypatch.setattr(sb, name, spy)
    return spy


def _entries(outdir):
    document = json.loads((outdir / _MAP).read_text())
    return document, document["shards"]


def test_submit_refuses_a_symlinked_shard_map(tmp_path, monkeypatch):
    fleet, calls = _install(monkeypatch)
    fleet.status = {"state": "running"}
    request = _request(tmp_path, count=2, max_units_per_job=1, max_concurrent_jobs=1)
    with pytest.raises(sim.SimError, match="no free launch slots"):
        _run(tmp_path, request, submit_only=True)
    original = tmp_path / "out" / _MAP
    saved = original.read_bytes()
    ids = [entry["job_id"] for entry in _entries(original.parent)[1]]
    alias = tmp_path / "alias"
    alias.mkdir()
    (alias / _MAP).symlink_to(original)
    fleet.statuses[ids[0]] = {"state": "done", "exit_code": "0"}
    calls.clear()

    with pytest.raises(sim.SimError, match="symbolic link") as denied:
        sim.run_sim(
            str(write_request(tmp_path, request)),
            backend="batch",
            artifacts_dir=str(alias),
            submit_only=True,
        )
    assert denied.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert (alias / _MAP).is_symlink()
    assert original.read_bytes() == saved
    assert calls == []

    receipt = _run(tmp_path, request, submit_only=True)
    assert [shard["job_id"] for shard in receipt["shards"]] == ids
    assert calls == ["submit", "launch"]


def test_submit_only_returns_the_sharded_payload_and_never_polls(tmp_path, monkeypatch):
    fleet = _install(monkeypatch)[0]
    poll = _spy(monkeypatch, "poll_status", fleet.poll)
    collect = _spy(monkeypatch, "collect_outputs", fleet.collect)
    request = _request(tmp_path)

    payload = _run(tmp_path, request, max_units_per_job=2, submit_only=True)

    assert payload["status"] == "submitted" and payload["sharded"] is True
    assert "job_id" not in payload  # the sharded form has no single job
    assert [s["index"] for s in payload["shards"]] == [0, 1, 2]
    assert [s["unit_start"] for s in payload["shards"]] == [0, 2, 4]
    assert [s["unit_count"] for s in payload["shards"]] == [2, 2, 1]
    assert [s["state"] for s in payload["shards"]] == ["launched"] * 3
    assert len({s["job_id"] for s in payload["shards"]}) == 3
    assert all(s["job_id"].startswith("klt-sim-") for s in payload["shards"])
    assert all("/jobs/" in s["job_uri"] for s in payload["shards"])
    assert payload["manifest_path"] == str(tmp_path / "out" / _MAP)
    assert payload["unit_count"] == 5 and payload["bucket"] == "fake-bucket"
    assert payload["job_ceiling"]["job_bound_s"] == 2 * 30 + 120
    document, entries = _entries(tmp_path / "out")
    assert document["request_sha256"] == payload["request_sha256"]
    assert document["deck_slices"] == [["d0", "d1"], ["d2", "d3"], ["d4"]]
    assert [e["job_id"] for e in entries] == [s["job_id"] for s in payload["shards"]]
    assert [e["state"] for e in entries] == ["launched"] * 3
    assert all(e["launched_at"] for e in entries)
    assert len(fleet.specs) == 3
    poll.assert_not_called()
    collect.assert_not_called()


def test_submit_only_without_outdir_writes_the_map_beside_the_request(
    tmp_path, monkeypatch
):
    """No ``-o``: the map goes where the blocking run writes it, under the
    default deck outdir, and ``--attach`` finds it there."""
    _install(monkeypatch)[0]
    request = _request(tmp_path)
    path = write_request(tmp_path, request)
    payload = sim.run_sim(
        str(path), backend="batch", max_units_per_job=2, submit_only=True
    )
    default_out = tmp_path / ".klt" / "sim"
    assert payload["manifest_path"] == str(default_out / _MAP)
    report = sim.run_sim(
        str(path),
        backend="batch",
        max_units_per_job=2,
        attach_job_id=payload["manifest_path"],
    )
    assert [u["id"] for u in report["units"]] == [f"d{i}" for i in range(5)]
    assert report["status"] == "pass"


def test_split_submit_owns_the_shard_map_directory(tmp_path, monkeypatch):
    _, calls = _install(monkeypatch)
    request = _request(tmp_path)
    outdir = tmp_path / "out"
    with hold_output_dir(outdir), ThreadPoolExecutor(max_workers=1) as pool:
        submit = pool.submit(
            _run, tmp_path, request, max_units_per_job=2, submit_only=True
        )
        with pytest.raises(OutputDirLockedError):
            submit.result()
    assert not calls
    assert not (outdir / _MAP).exists()


def test_a_fresh_client_attaches_the_map_in_request_order(tmp_path, monkeypatch):
    fleet = _install(monkeypatch)[0]
    launch = _spy(monkeypatch, "launch_job", fleet.launch)
    request = _request(tmp_path)
    submitted = _run(tmp_path, request, max_units_per_job=2, submit_only=True)
    launch.reset_mock()

    report = _run(
        tmp_path, request, max_units_per_job=2, attach_job_id=submitted["manifest_path"]
    )

    assert [u["id"] for u in report["units"]] == [f"d{i}" for i in range(5)]
    assert report["status"] == "pass" and report["backend"] == "batch"
    remote = report["environment"]["remote"]
    assert remote["split"] is True and remote["shard_count"] == 3
    assert [s["job_id"] for s in remote["shards"]] == [
        s["job_id"] for s in submitted["shards"]
    ]
    assert [s["state"] for s in remote["shards"]] == ["collected"] * 3
    launch.assert_not_called()
    assert len(fleet.specs) == 3
    assert (tmp_path / "out" / report["units"][0]["stdout"]).is_file()


def test_attach_keeps_the_request_identity_check(tmp_path, monkeypatch):
    _install(monkeypatch)[0]
    request = _request(tmp_path)
    submitted = _run(tmp_path, request, max_units_per_job=2, submit_only=True)
    other = _request(tmp_path)
    other["decks"][0]["timeout_s"] = 31
    with pytest.raises(sim.SimError) as err:
        _run(
            tmp_path,
            other,
            max_units_per_job=2,
            attach_job_id=submitted["manifest_path"],
        )
    assert err.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert "differing request field(s): decks" in str(err.value)


def test_text_output_gives_the_attach_command(tmp_path, monkeypatch, capsys):
    _install(monkeypatch)[0]
    request = _request(tmp_path)
    request["backend"] = "local"
    path = str(write_request(tmp_path, request, name="my deck's request.json"))
    out = tmp_path / "deck results"

    code = main(
        [
            "sim",
            path,
            "--backend",
            "batch",
            "--submit-only",
            "--max-units-per-job",
            "2",
            "--max-workers",
            "1",
            "--wait-for-capacity",
            "60",
            "-o",
            str(out),
            "--format",
            "text",
        ]
    )

    assert code == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert lines[0] == "submitted: 3 shards  units: 5"
    entries = json.loads((out / _MAP).read_text())["shards"]
    assert [
        line.startswith(
            f"  shard {e['index']}: {e['job_id']}  units: {n}  job: s3://fake-bucket/"
        )
        for line, e, n in zip(lines[1:4], entries, [2, 2, 1], strict=True)
    ] == [True] * 3
    assert lines[4] == f"shard map: {out / _MAP}"
    assert lines[5].startswith("collect with: klt sim ")
    executable, *command = shlex.split(lines[5].removeprefix("collect with: "))
    assert executable == "klt"
    assert main(command) == 0
    report = json.loads((out / "report.json").read_text())
    assert [unit["id"] for unit in report["units"]] == [f"d{i}" for i in range(5)]


def test_text_output_of_a_sharded_corner_submit_still_prints(capsys):
    """The corner path's sharded payload has no ``state`` per shard; the
    text form prints it the same way (it used to raise on ``job_id``)."""
    _print_submitted_text(
        {
            "status": "submitted",
            "sharded": True,
            "unit_count": 10,
            "shards": [
                {
                    "index": 0,
                    "job_id": "klt-sim-a",
                    "job_uri": "s3://b/jobs/klt-sim-a",
                    "unit_start": 0,
                    "unit_count": 5,
                }
            ],
            "manifest_path": "out/batch-shards.json",
        }
    )
    lines = capsys.readouterr().out.strip().splitlines()
    assert lines[0] == "submitted: 1 shards  units: 10"
    assert lines[1] == "  shard 0: klt-sim-a  units: 5  job: s3://b/jobs/klt-sim-a"
    assert lines[3] == "collect with: klt sim <request> --attach out/batch-shards.json"


@pytest.mark.parametrize("retry_cap", [None, 3])
def test_unsplit_retry_preserves_running_split_jobs(tmp_path, monkeypatch, retry_cap):
    fleet, calls = _install(monkeypatch)
    fleet.status = {"state": "running"}
    request = _request(tmp_path, count=3, max_concurrent_jobs=1)
    with pytest.raises(sim.SimError) as first:
        _run(tmp_path, request, max_units_per_job=1, submit_only=True)
    assert first.value.code == sb.BATCH_CONCURRENCY_CAP_CODE
    out = tmp_path / "out"
    _, shards = _entries(out)
    assert [shard["state"] for shard in shards] == ["launched", "pending", "pending"]
    saved_map = (out / _MAP).read_bytes()
    calls.clear()

    with pytest.raises(sim.SimError) as retry:
        _run(tmp_path, request, max_units_per_job=retry_cap, submit_only=True)

    assert retry.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert (out / _MAP).read_bytes() == saved_map
    assert calls == []


def test_an_unsplit_deck_list_still_submits_one_job(tmp_path, monkeypatch):
    fleet = _install(monkeypatch)[0]
    payload = _run(tmp_path, _request(tmp_path), max_units_per_job=5, submit_only=True)
    assert "sharded" not in payload and "shards" not in payload
    assert payload["job_id"].startswith("klt-sim-") and payload["unit_count"] == 5
    assert len(fleet.specs) == 1
    assert not (tmp_path / "out" / _MAP).exists()
