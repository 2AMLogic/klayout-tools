"""A deck unit's own ``timeout_s`` above a stated ``batch.job_timeout_s`` is
announced, never refused (issue #8987, ``src/klayout_tools/sim_batch_plan.py``).

The issue's worked shape: one deck budgeted at 9000 s under a stated
``batch.job_timeout_s: 3400`` against the 3600 s default ceiling. The serial
assessment only compared the *stated bound* with the ceiling, so the unit's
budget was accepted silently and lost with the whole job
(``batch_job_timeout``). Same fake fleet as ``tests/test_sim_decks.py``: no
test here invokes the real ``aws`` CLI, touches S3, or makes a network call.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import test_sim_decks as decks_tests
import test_sim_decks_batch_split as split_tests
from klayout_tools import sim, sim_batch_plan, sim_set
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from test_sim_decks import (
    _FakeFleet,
    batch_deck_request,
    install_fake_batch,
    run_local,
    write_request,
)

CEILING_S = 3600.0  # the default max_job_seconds on a host with no fleet config
STATED_BOUND_S = 3400.0
_DONE = {"state": "done", "exit_code": "0"}


@pytest.fixture(autouse=True)
def _default_ceiling(monkeypatch):
    """No fleet config from this host: the ceiling is the 3600 s default."""
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)


def _units(*timeouts: float) -> list[dict]:
    """Deck units in worker form, ids ``d0 .. dN-1`` in request order."""
    return [{"id": f"d{i}", "timeout_s": timeout} for i, timeout in enumerate(timeouts)]


def _config(**overrides) -> SimpleNamespace:
    """``BatchConfig``-shaped namespace, as ``test_sim_batch_job_timeout.py``."""
    fields = dict(
        max_job_seconds=CEILING_S,
        max_job_seconds_source="default",
        job_ceiling_check="warn",
        max_units_per_job=None,
        job_timeout_s=STATED_BOUND_S,
        image_profile=None,
    )
    fields.update(overrides)
    return SimpleNamespace(**fields)


def _deck_batch(tmp_path: Path, timeouts: list[float], **batch) -> dict:
    """A batch deck list of one stub deck per timeout, ids ``d0 .. dN-1``."""
    request = batch_deck_request(tmp_path)
    base = request["decks"][0]
    request["decks"] = [
        {"id": f"d{i}", "deck": base["deck"], "outputs": [], "timeout_s": timeout}
        for i, timeout in enumerate(timeouts)
    ]
    request["batch"].update(batch)
    return request


def _issue_request(tmp_path: Path) -> dict:
    """The request in the issue body: one deck at 9000 s, stated bound 3400 s,
    ``max_units_per_job: 1``, ``options.timeout_s: 3000``, one worker (the stub
    engine stands in for ngspice, as in every deck test)."""
    request = batch_deck_request(tmp_path)
    request["decks"] = request["decks"][:1]
    request["decks"][0]["timeout_s"] = 9000
    request["options"].update(max_workers=1, timeout_s=3000)
    request["batch"].update(job_timeout_s=3400, max_units_per_job=1)
    return request


def _warnings(stderr: str) -> list[str]:
    return [line for line in stderr.splitlines() if "klt sim: warning:" in line]


def _run(tmp_path: Path, request: dict, outdir: str = "out") -> dict:
    return run_local(tmp_path, request, outdir=outdir)


# --------------------------------------------------------------------------- #
# The message itself
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("units", "config"),
    [
        (_units(9000, 30), _config(job_timeout_s=None)),
        (_units(30, 3400), _config()),
        (_units(9000), _config(job_timeout_s=9000)),
    ],
    ids=["unset", "largest-equal-to-bound", "bound-equal-to-unit"],
)
def test_nothing_to_say_when_no_unit_is_over_the_bound(units, config):
    assert sim_batch_plan.deck_unit_over_bound_warning(units, config) is None


def test_warning_names_the_largest_unit_the_bound_and_the_count():
    # 3500 and 3600 are over the 3400 s bound; the largest is *equal* to the
    # 3600 s ceiling, which is not above it, so both fixes still apply.
    message = sim_batch_plan.deck_unit_over_bound_warning(
        _units(30, 3400, 3500, 3600), _config()
    )
    assert message.startswith(
        "decks[] unit 'd3' states timeout_s 3600s, over the stated "
        "batch.job_timeout_s of 3400s (2 of 4 unit(s) over the bound): "
    )
    assert message.endswith(
        "lower decks[].timeout_s to at most 3400s, or raise "
        "batch.job_timeout_s (never above the fleet's max_job_seconds)"
    )
    # A unit inside the ceiling is not told the ceiling is the cap.
    assert "effective cap" not in message


def test_ties_keep_request_order():
    message = sim_batch_plan.deck_unit_over_bound_warning(
        _units(30, 9000, 9000), _config()
    )
    assert message.startswith(
        "decks[] unit 'd1' states timeout_s 9000s, over the stated "
        "batch.job_timeout_s of 3400s (2 of 3 unit(s) over the bound): "
    )


def test_unit_above_the_ceiling_is_told_the_ceiling_is_the_effective_cap():
    config = _config(max_job_seconds_source="request.batch.max_job_seconds")
    message = sim_batch_plan.deck_unit_over_bound_warning(_units(9000, 3500), config)
    assert message.startswith(
        "decks[] unit 'd0' states timeout_s 9000s, over the stated "
        "batch.job_timeout_s of 3400s (2 of 2 unit(s) over the bound): "
    )
    assert message.endswith(
        "lower decks[].timeout_s to at most 3600s: the fleet's whole-job "
        "ceiling of 3600s (max_job_seconds from "
        "request.batch.max_job_seconds) is the effective cap, so raising "
        "batch.job_timeout_s cannot fit this unit"
    )
    assert "or raise" not in message


def test_consequence_is_stated_in_the_terms_of_the_existing_ceiling_warnings():
    message = sim_batch_plan.deck_unit_over_bound_warning(_units(9000), _config())
    assert (
        "a job still running at its bound is killed and every unit it holds "
        "is reported batch_job_timeout"
    ) in message


def test_plan_deck_job_is_silent_when_quiet(capsys):
    job_ceiling = sim_batch_plan.plan_deck_job(_config(), _units(9000), quiet=True)
    assert capsys.readouterr().err == ""
    assert job_ceiling["job_bound_s"] == STATED_BOUND_S
    assert "warning" not in job_ceiling


# --------------------------------------------------------------------------- #
# --dry-run: the issue's request
# --------------------------------------------------------------------------- #


def test_cli_dry_run_of_the_issue_request_warns_and_stays_valid(tmp_path, capsys):
    path = write_request(tmp_path, _issue_request(tmp_path))
    assert main(["sim", str(path), "--backend", "batch", "--dry-run"]) == 0
    out, err = capsys.readouterr()
    assert "valid" in out
    (line,) = _warnings(err)
    assert line.startswith(
        "klt sim: warning: decks[] unit 'tt_27c' states timeout_s 9000s, over "
        "the stated batch.job_timeout_s of 3400s (1 of 1 unit(s) over the "
        "bound): "
    )
    assert "the fleet's whole-job ceiling of 3600s" in line


def test_cli_dry_run_json_keeps_stdout_one_report_and_stderr_the_warning(
    tmp_path, capsys
):
    path = write_request(tmp_path, _issue_request(tmp_path))
    argv = ["sim", str(path), "--backend", "batch", "--dry-run", "--format", "json"]
    assert main(argv) == 0
    out, err = capsys.readouterr()
    payload = json.loads(out)
    report = payload.get("data", payload)
    assert report["status"] == "valid"
    assert report["dry_run"] is True
    assert report["unit_count"] == 1
    assert len(_warnings(err)) == 1


def test_library_dry_run_warns_too(tmp_path, capsys):
    path = write_request(tmp_path, _issue_request(tmp_path))
    report = sim.run_sim(str(path), backend="batch", dry_run=True)
    assert report["status"] == "valid"
    assert len(_warnings(capsys.readouterr().err)) == 1


def test_dry_run_names_the_count_over_a_long_list(tmp_path, capsys):
    """The issue's larger list: 154 decks, three at 9000 s, a cap of 4."""
    timeouts = [30.0] * 154
    for index in (10, 70, 150):
        timeouts[index] = 9000.0
    request = _deck_batch(tmp_path, timeouts, job_timeout_s=3400, max_units_per_job=4)
    path = write_request(tmp_path, request)
    report = sim.run_sim(str(path), backend="batch", dry_run=True)
    assert report["status"] == "valid"
    assert report["unit_count"] == 154
    (line,) = _warnings(capsys.readouterr().err)
    assert line.startswith(
        "klt sim: warning: decks[] unit 'd10' states timeout_s 9000s, over the "
        "stated batch.job_timeout_s of 3400s (3 of 154 unit(s) over the bound): "
    )


# --------------------------------------------------------------------------- #
# The real submit path: warned before any S3 write, submitted anyway
# --------------------------------------------------------------------------- #


def test_submit_warns_once_and_submits(tmp_path, monkeypatch, capsys):
    fleet = install_fake_batch(monkeypatch, _FakeFleet(dict(_DONE)))
    report = _run(tmp_path, _deck_batch(tmp_path, [30, 9000], job_timeout_s=3400))
    assert report["status"] == "pass"
    assert fleet.spec is not None
    (line,) = _warnings(capsys.readouterr().err)
    assert line.startswith(
        "klt sim: warning: decks[] unit 'd1' states timeout_s 9000s, over the "
        "stated batch.job_timeout_s of 3400s (1 of 2 unit(s) over the bound): "
    )
    # Advisory only: the assessment is exactly what it was, no new key.
    assert report["environment"]["remote"]["job_ceiling"] == {
        "basis": "caller_job_timeout",
        "unit_count": 1,
        "per_unit_timeout_s": 9030,
        "overhead_s": 0.0,
        "job_bound_s": 3400,
        "max_job_seconds": 3600,
        "max_job_seconds_source": "default",
        "exceeds_ceiling": False,
        "check": "warn",
        "max_units_per_job": 1,
        "recommended_hosts": 1,
        "image_profile": "sim",
    }


def test_warning_is_on_stderr_before_the_first_s3_write(tmp_path, monkeypatch, capsys):
    """``submit_job`` is the first S3 write: what stderr holds when it is
    called is what a caller saw ahead of any upload."""
    fleet = install_fake_batch(monkeypatch, _FakeFleet(dict(_DONE)))
    seen: list[str] = []

    def submit(config, job_id, spec, **kwargs):
        seen.extend(_warnings(capsys.readouterr().err))
        fleet.submit(config, job_id, spec, **kwargs)

    monkeypatch.setattr(sb, "submit_job", submit)
    report = _run(tmp_path, _deck_batch(tmp_path, [9000], job_timeout_s=3400))
    assert report["status"] == "pass"
    assert fleet.spec is not None
    assert len(seen) == 1
    assert "decks[] unit 'd0' states timeout_s 9000s" in seen[0]


@pytest.mark.parametrize(
    ("check", "cap"),
    [("warn", None), ("enforce", None), ("split", None), ("warn", 1), ("split", 1)],
    ids=["warn", "enforce", "split", "warn-capped", "split-capped"],
)
def test_advisory_under_every_check_mode(tmp_path, monkeypatch, capsys, check, cap):
    """No refusal, no ``error.code``: a stated bound that fits the ceiling
    takes every mode as it does without the over-bound unit."""
    batch = {"job_timeout_s": 3400, "job_ceiling_check": check}
    if cap is not None:
        batch["max_units_per_job"] = cap
    install_fake_batch(monkeypatch, _FakeFleet(dict(_DONE)))
    report = _run(tmp_path, _deck_batch(tmp_path, [9000], **batch))
    assert report["status"] == "pass"
    assert report["environment"]["remote"]["job_ceiling"]["check"] == check
    (line,) = _warnings(capsys.readouterr().err)
    assert "decks[] unit 'd0' states timeout_s 9000s" in line


def test_a_unit_above_the_ceiling_is_submitted_and_told_the_cap(
    tmp_path, monkeypatch, capsys
):
    install_fake_batch(monkeypatch, _FakeFleet(dict(_DONE)))
    report = _run(tmp_path, _deck_batch(tmp_path, [9000], job_timeout_s=3400))
    assert report["status"] == "pass"
    (line,) = _warnings(capsys.readouterr().err)
    assert "is the effective cap, so raising batch.job_timeout_s" in line
    # The unit's budget is not the assessment's business: the bound fits.
    assert report["environment"]["remote"]["job_ceiling"]["exceeds_ceiling"] is False


def test_submit_only_warns_before_the_launch(tmp_path, monkeypatch, capsys):
    calls = decks_tests.TestBatchAsync.install(monkeypatch, _FakeFleet(dict(_DONE)))
    request = _deck_batch(tmp_path, [9000], job_timeout_s=3400)
    result = decks_tests.TestBatchAsync.run(
        tmp_path, request, submit_only=True, artifacts_dir=str(tmp_path / "out")
    )
    assert result["status"] == "submitted"
    assert calls == ["submit", "launch"]
    (line,) = _warnings(capsys.readouterr().err)
    assert "decks[] unit 'd0' states timeout_s 9000s" in line


# --------------------------------------------------------------------------- #
# Silence: nothing over the bound, or no stated bound
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "timeouts",
    [(3400,), (30, 3400), (30, 3000)],
    ids=["equal", "largest-equal", "under"],
)
def test_no_warning_when_every_unit_fits_the_stated_bound(
    tmp_path, monkeypatch, capsys, timeouts
):
    install_fake_batch(monkeypatch, _FakeFleet(dict(_DONE)))
    report = _run(tmp_path, _deck_batch(tmp_path, list(timeouts), job_timeout_s=3400))
    assert report["status"] == "pass"
    assert _warnings(capsys.readouterr().err) == []


def test_no_warning_without_a_stated_bound(tmp_path, monkeypatch, capsys):
    """Unset, the serial-bound warning stays the only signal: a unit over the
    ceiling is caught by the serial bound, never by this advisory."""
    install_fake_batch(monkeypatch, _FakeFleet(dict(_DONE)))
    report = _run(tmp_path, _deck_batch(tmp_path, [9000]))
    assert report["status"] == "pass"
    stderr = capsys.readouterr().err
    (line,) = _warnings(stderr)
    assert line.startswith("klt sim: warning: batch job bound 9120s")
    assert "decks[] unit" not in stderr


def test_dry_run_is_silent_when_every_unit_fits(tmp_path, capsys):
    path = write_request(tmp_path, _deck_batch(tmp_path, [3400], job_timeout_s=3400))
    report = sim.run_sim(str(path), backend="batch", dry_run=True)
    assert report["status"] == "valid"
    assert _warnings(capsys.readouterr().err) == []


# --------------------------------------------------------------------------- #
# --batch-set: silent preflight, the member's submit announces it
# --------------------------------------------------------------------------- #


def test_batch_set_preflight_is_silent_and_the_submit_announces(
    tmp_path, monkeypatch, capsys
):
    request = _deck_batch(tmp_path, [9000], job_timeout_s=3400)
    path = str(write_request(tmp_path, request))
    install_fake_batch(monkeypatch, _FakeFleet(dict(_DONE)))

    assessment = sim_batch_plan.preflight_batch_request(path)

    assert capsys.readouterr().err == ""
    assert assessment["job_bound_s"] == 3400
    assert "warning" not in assessment
    report = sim_set.run_sim_set([path], outdir=str(tmp_path / "set"))
    assert report["status"] == "pass"
    (line,) = _warnings(capsys.readouterr().err)
    assert "decks[] unit 'd0' states timeout_s 9000s" in line


def test_cli_batch_set_dry_run_announces_nothing(tmp_path, capsys):
    path = str(
        write_request(tmp_path, _deck_batch(tmp_path, [9000], job_timeout_s=3400))
    )
    out = tmp_path / "out"
    code = main(
        ["sim", "--batch-set", path, "--dry-run", "-o", str(out), "--format", "json"]
    )
    assert code == 0
    out_text, err = capsys.readouterr()
    payload = json.loads(out_text)
    assert payload.get("data", payload)["dry_run"] is True
    assert _warnings(err) == []
    assert not (out / "set-manifest.json").exists()


def test_cli_json_keeps_stdout_a_clean_report_and_stderr_the_warning(
    tmp_path, monkeypatch, capsys
):
    install_fake_batch(monkeypatch, _FakeFleet(dict(_DONE)))
    path = write_request(tmp_path, _deck_batch(tmp_path, [9000], job_timeout_s=3400))
    argv = ["sim", str(path), "--backend", "batch", "--format", "json"]
    assert main(argv) == 0
    out, err = capsys.readouterr()
    payload = json.loads(out)
    report = payload.get("data", payload)
    assert report["status"] == "pass"
    assert report["environment"]["remote"]["job_ceiling"]["job_bound_s"] == 3400
    (line,) = _warnings(err)
    assert line.startswith("klt sim: warning: decks[] unit 'd0'")


# --------------------------------------------------------------------------- #
# A split announces each affected slice
# --------------------------------------------------------------------------- #


def test_split_announces_each_slice_with_an_over_bound_unit(
    tmp_path, monkeypatch, capsys
):
    fleet = split_tests._MultiFleet()
    split_tests._install(monkeypatch, fleet)
    request = _deck_batch(
        tmp_path, [9000, 30, 30, 4000, 30], job_timeout_s=3400, max_units_per_job=2
    )
    report = split_tests._run(tmp_path, request)
    assert report["status"] == "pass"
    assert len(fleet.specs) == 3
    # Slices (d0, d1), (d2, d3), (d4): two carry an over-bound unit.
    lines = _warnings(capsys.readouterr().err)
    assert len(lines) == 2
    assert lines[0].startswith(
        "klt sim: warning: decks[] unit 'd0' states timeout_s 9000s, over the "
        "stated batch.job_timeout_s of 3400s (1 of 2 unit(s) over the bound): "
    )
    assert lines[1].startswith(
        "klt sim: warning: decks[] unit 'd3' states timeout_s 4000s, over the "
        "stated batch.job_timeout_s of 3400s (1 of 2 unit(s) over the bound): "
    )
