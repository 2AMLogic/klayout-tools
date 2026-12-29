"""Issue #11264: the minimum-pin warning on the submission paths that do not
upload, resolve their config once or report through the automatic split -- a
retry that only launches, a split deck list whose jobs each read the batch
image pointer, and a sharded corner run. The fakes are those of
``tests/test_sim_batch_prelaunch_submit.py`` and the split deck-list tests.
"""

from __future__ import annotations

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from test_sim_batch import (
    _FakeRunner,
    _install_fake_batch_transport,
    _sim_report,
    _status,
    uploaded_request_of,
)
from test_sim_batch_prelaunch import LACKS, UNVERIFIED, _entries
from test_sim_batch_prelaunch_submit import CORNER_IDS, _grid, _older_manifest
from test_sim_decks_batch_split import _request, _run
from test_sim_decks_split_capacity import _fleet, _refuse_shard


@pytest.fixture(autouse=True)
def _no_host_fleet_config(monkeypatch):
    for name in (
        sb.MAX_JOB_SECONDS_ENV,
        sb.PROVISION_SCRIPT_ENV,
        sb.BUCKET_ENV,
        sim.BACKEND_ENV,
    ):
        monkeypatch.delenv(name, raising=False)


def _split(tmp_path, request, **kwargs):
    return _run(tmp_path, request, max_units_per_job=2, **kwargs)


@pytest.mark.parametrize("path", ["submit_only", "resume"])
def test_a_retry_that_only_launches_warns_before_the_launch(
    tmp_path, monkeypatch, capsys, path
):
    """A capacity refusal leaves one job uploaded and unlaunched. The retry
    uploads nothing, so the line has to precede its launch."""
    _older_manifest(tmp_path, monkeypatch)
    fleet, _clock = _fleet(monkeypatch)
    fleet.launcher.refuse = _refuse_shard(fleet, ["d2", "d3"])
    request = _request(tmp_path) | {"engine_version": ">=46"}
    first = {"submit_only": True} if path == "submit_only" else {}
    retry = first or {"resume": True}
    if path == "submit_only":
        with pytest.raises(sim.SimError):
            _split(tmp_path, request, **first)
    else:
        _split(tmp_path, request, **first)
    capsys.readouterr()

    monkeypatch.setattr(
        sb, "submit_job", lambda *a, **k: pytest.fail("the retry uploaded again")
    )
    heard: list[str] = []

    def listen(job, attempt):
        heard.append(capsys.readouterr().err)

    fleet.launcher.refuse = listen
    result = _split(tmp_path, request, **retry)

    [before_launch] = heard
    assert before_launch.count("is a minimum") == 1
    assert _entries(result, LACKS)

    # Every job is launched now: the same command again only collects.
    _split(tmp_path, request, **retry)

    assert len(heard) == 1
    assert "is a minimum" not in capsys.readouterr().err


def _reads(monkeypatch, failed: set[int]) -> list[int]:
    """Make the pointer reads numbered in ``failed`` time out."""
    published = sb.sim_batch_image.read_batch_runner_pointer
    calls: list[int] = []

    def read(*args, **kwargs):
        calls.append(len(calls))
        if calls[-1] in failed:
            return sb.sim_batch_image.PointerRead([], "timeout")
        return published(*args, **kwargs)

    monkeypatch.setattr(sb.sim_batch_image, "read_batch_runner_pointer", read)
    return calls


@pytest.mark.parametrize("failed", [{0}, {1, 2}], ids=["first", "later"])
@pytest.mark.parametrize("submit_only", [True, False], ids=["submit_only", "blocking"])
def test_a_failed_pointer_read_does_not_hide_an_old_runner(
    tmp_path, monkeypatch, capsys, submit_only, failed
):
    _older_manifest(tmp_path, monkeypatch)
    _fleet(monkeypatch)
    calls = _reads(monkeypatch, failed)
    request = _request(tmp_path) | {"engine_version": ">=46"}

    result = _split(tmp_path, request, submit_only=submit_only)

    assert len(calls) == 3  # one read per job
    [entry] = _entries(result, LACKS, UNVERIFIED)
    assert entry["code"] == LACKS
    assert entry["runner_klt_version"] == "0.10.13"
    err = capsys.readouterr().err
    assert err.count("is a minimum") == 1
    assert entry["message"] in err


@pytest.mark.parametrize("split", ["explicit_hosts", "automatic"])
def test_a_sharded_corner_run_keeps_the_entry(tmp_path, monkeypatch, capsys, split):
    _older_manifest(tmp_path, monkeypatch)
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    _install_fake_batch_transport(monkeypatch, runner=runner)

    def report_per_shard(argv, timeout_s):
        if captured := uploaded_request_of(argv):
            document, job_id = captured
            ids = tuple(
                f"tt_1.800_{int(point['temperature_c'])}"
                for point in document["_explicit_points"]
            )
            report = _sim_report(ids, engine_version="47.2")
            runner.outputs_by_job[job_id] = {"report.json": report}
        return runner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", report_per_shard)
    if split == "explicit_hosts":
        request, kwargs = _grid(tmp_path, ">=47"), {"hosts": 2}
    else:
        request, kwargs = _grid(tmp_path, ">=47", max_units_per_job=2), {}

    report = sim.run_sim(request, artifacts_dir=str(tmp_path / "out"), **kwargs)

    assert len(runner.argvs_matching("launch", "--apply")) == 2
    assert [corner["corner_id"] for corner in report["corners"]] == list(CORNER_IDS)
    [entry] = _entries(report, LACKS, UNVERIFIED)
    assert entry["code"] == LACKS
    assert "engine_minimum_diagnostic" not in report["environment"]["remote"]
    assert capsys.readouterr().err.count("is a minimum") == 1
