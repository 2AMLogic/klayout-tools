"""Issue #11264: *when* the minimum-pin warning is printed. Its stderr line
is held until every refusal check has passed, so a refused request announces
no launch risk, and it precedes the first upload -- except under ``--format
json``, where stderr advice waits for the envelope (issue #6935). The fakes
and grid/deck builders are ``tests/test_sim_batch_prelaunch_submit.py``'s.
"""

from __future__ import annotations

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_async as sba
from klayout_tools.sim_batch_contract import BATCH_RUNNER_LACKS_DECKS_CODE
from test_sim_batch import _FakeRunner, _install_fake_batch_transport
from test_sim_batch_prelaunch import LACKS, _entries
from test_sim_batch_prelaunch_submit import _deck, _grid, _older_manifest
from test_sim_decks import TestBatchAsync, write_request
from test_sim_decks_batch_split import _MultiFleet, _request, _run
from test_sim_decks_engine_pin_async import _cli


@pytest.fixture(autouse=True)
def _no_host_fleet_config(monkeypatch):
    for name in (
        sb.MAX_JOB_SECONDS_ENV,
        sb.PROVISION_SCRIPT_ENV,
        sb.BUCKET_ENV,
        sim.BACKEND_ENV,
    ):
        monkeypatch.delenv(name, raising=False)


# --- a refused request announces no launch risk ----------------------------- #


@pytest.mark.parametrize("path", ["dry_run", "submit_only", "blocking"])
def test_a_job_ceiling_refusal_announces_no_launch_risk(
    tmp_path, monkeypatch, capsys, path
):
    """The ceiling is assessed after config resolution finds the minimum-pin
    risk, so the line is held until that check has passed."""
    _older_manifest(tmp_path, monkeypatch)
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    request = _grid(tmp_path, ">=47", job_ceiling_check="enforce", max_job_seconds=1)
    kwargs = {} if path == "blocking" else {path: True}

    with pytest.raises(sim.SimError, match="whole-job ceiling"):
        sim.run_sim(request, **kwargs)

    assert "is a minimum" not in capsys.readouterr().err
    assert runner.argvs_matching("launch") == []


@pytest.mark.parametrize("path", ["dry_run", "submit_only", "blocking"])
def test_a_deck_support_refusal_announces_no_launch_risk(
    tmp_path, monkeypatch, capsys, path
):
    """A 0.7.0 runner predates both ``decks[]`` and the minimum form; the deck
    check runs after config resolution and is the only thing to report."""
    _older_manifest(tmp_path, monkeypatch, klt="0.7.0")
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    request = str(write_request(tmp_path, _deck(tmp_path, ">=46")))
    kwargs = {} if path == "blocking" else {path: True}

    with pytest.raises(sim.SimError) as error:
        sim.run_sim(request, backend="batch", **kwargs)

    assert error.value.code == BATCH_RUNNER_LACKS_DECKS_CODE
    assert "is a minimum" not in capsys.readouterr().err
    assert runner.argvs_matching("s3", "cp", "/inputs") == []
    assert runner.argvs_matching("launch") == []


# --- when the line reaches stderr, at the transport boundary ---------------- #


class _ListeningRunner(_FakeRunner):
    """Keeps what stderr held when each upload and launch was made."""

    def __init__(self, capsys) -> None:
        super().__init__()
        self._capsys = capsys
        self.heard = ""
        self.at_transport: list[str] = []

    def __call__(self, argv: list[str], timeout_s: float) -> object:
        joined = " ".join(argv)
        if " cp " in joined or "launch" in argv:
            self.heard += self._capsys.readouterr().err
            self.at_transport.append(self.heard)
        return super().__call__(argv, timeout_s)


@pytest.mark.parametrize("shape", ["grid", "deck"])
@pytest.mark.parametrize("fmt", ["text", "json"])
def test_the_line_precedes_the_first_upload_except_under_format_json(
    tmp_path, monkeypatch, capsys, fmt, shape
):
    """``--format json`` holds stderr advice until the envelope is written
    (stderr is otherwise the error document); ``--dry-run`` shows the finding
    before any paid job in either format."""
    _older_manifest(tmp_path, monkeypatch)
    runner = _install_fake_batch_transport(monkeypatch, runner=_ListeningRunner(capsys))
    if shape == "grid":
        path = _grid(tmp_path, ">=46")
    else:
        path = str(write_request(tmp_path, _deck(tmp_path, ">=46")))
    argv = (path, "--backend", "batch", "-o", str(tmp_path / "out"))

    code, _report, stderr = _cli(capsys, *argv, "--dry-run", fmt=fmt)
    assert code == 0 and "running klt 0.10.13" in stderr
    assert runner.at_transport == []  # nothing uploaded or launched

    code, _receipt, stderr = _cli(capsys, *argv, "--submit-only", fmt=fmt)

    assert code == 0
    assert runner.argvs_matching("launch")
    before_upload = runner.at_transport[0]
    if fmt == "text":
        assert before_upload.count("is a minimum") == 1
    else:
        assert all("is a minimum" not in heard for heard in runner.at_transport)
        assert stderr.count("is a minimum") == 1  # after the envelope


def test_shards_of_one_run_print_the_line_once(tmp_path, monkeypatch, capsys):
    _older_manifest(tmp_path, monkeypatch)
    runner = _install_fake_batch_transport(monkeypatch, runner=_ListeningRunner(capsys))

    receipt = sim.run_sim(
        _grid(tmp_path, ">=46"),
        submit_only=True,
        hosts=3,
        artifacts_dir=str(tmp_path / "out"),
    )

    assert len(runner.argvs_matching("launch")) == 3
    assert _entries(receipt, LACKS)
    assert runner.at_transport[0].count("is a minimum") == 1
    assert (runner.heard + capsys.readouterr().err).count("is a minimum") == 1


@pytest.mark.parametrize("submit_only", [True, False], ids=["submit_only", "blocking"])
def test_a_split_deck_list_prints_the_line_once(
    tmp_path, monkeypatch, capsys, submit_only
):
    """Every split job resolves its own config, unlike ``--hosts`` shards,
    which share one; the run still announces the risk a single time."""
    _older_manifest(tmp_path, monkeypatch)
    real_submit = sb.submit_job
    TestBatchAsync.install(monkeypatch, _MultiFleet())
    fleet_submit = sb.submit_job

    def submit(config, job_id, spec, **kwargs):
        real_submit(config, job_id, spec, runner=_FakeRunner(), progress=False)
        return fleet_submit(config, job_id, spec, **kwargs)

    monkeypatch.setattr(sb, "submit_job", submit)
    monkeypatch.setattr(sba, "submit_job", submit)

    request = _request(tmp_path) | {"engine_version": ">=46"}
    report = _run(
        tmp_path,
        request,
        max_units_per_job=2,
        submit_only=submit_only,
        resume=not submit_only,
    )

    assert _entries(report, LACKS)
    assert capsys.readouterr().err.count("is a minimum") == 1

    if not submit_only:
        resumed = _run(tmp_path, request, max_units_per_job=2, resume=True)
        assert all(unit["resumed"] for unit in resumed["units"])
        assert "is a minimum" not in capsys.readouterr().err
