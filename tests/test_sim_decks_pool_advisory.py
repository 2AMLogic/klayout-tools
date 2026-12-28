"""A deck list that omits ``options.max_workers`` under a stated
``batch.job_timeout_s`` is told, before any upload, that its decks' budgets
can outlast the limit on the pool the worker is assumed to run (issue #10710,
``src/klayout_tools/sim_decks_pool_width.py``).

The issue's worked shape: an assumed width of 2 and a 1,000 s job limit, four
600 s decks -- two waves (1,200 s) although each deck fits. Two of those decks
fit in one wave. The warning names the assumed width and its basis, the limit
and a remedy, calls the estimate conditional, and never refuses: the ceiling
assessment stays serial and independent. Same fake fleet as
``tests/test_sim_decks.py``: no test here invokes the real ``aws`` CLI,
touches S3, or makes a network call.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import test_sim_decks as decks_tests
from klayout_tools import sim, sim_batch_plan, sim_set
from klayout_tools import sim_batch as sb
from klayout_tools import sim_decks_pool_width as pw
from klayout_tools.cli import main
from test_sim_decks import (
    _FakeFleet,
    batch_deck_request,
    install_fake_batch,
    run_local,
    write_request,
)

STATED_BOUND_S = 1000.0
_DONE = {"state": "done", "exit_code": "0"}
_ENV = pw.PHYSICAL_CORES_ENV
_BASIS_FALLBACK = (
    "the os.cpu_count() // 8 fallback on a 16-vCPU instance, which a runner "
    f"image without {_ENV} applies"
)
_FOUR = [600.0] * 4


@pytest.fixture(autouse=True)
def _no_harness_variable(monkeypatch):
    """The submitting host does not run under the fleet's harness."""
    monkeypatch.delenv(_ENV, raising=False)


def _units(*timeouts: float) -> list[dict]:
    """Deck units in worker form, ids ``d0 .. dN-1`` in request order."""
    return [{"id": f"d{i}", "timeout_s": timeout} for i, timeout in enumerate(timeouts)]


def _config(**overrides) -> SimpleNamespace:
    """``BatchConfig``-shaped namespace, as ``test_sim_decks_batch_job_timeout.py``."""
    fields = dict(
        max_job_seconds=3600.0,
        max_job_seconds_source="default",
        job_ceiling_check="warn",
        max_units_per_job=None,
        job_timeout_s=STATED_BOUND_S,
        image_profile=None,
    )
    fields.update(overrides)
    return SimpleNamespace(**fields)


def _deck_batch(tmp_path, timeouts: list[float], **batch) -> dict:
    """A batch deck list of one stub deck per timeout, ids ``d0 .. dN-1``."""
    request = batch_deck_request(tmp_path)
    base = request["decks"][0]
    request["decks"] = [
        {"id": f"d{i}", "deck": base["deck"], "outputs": [], "timeout_s": timeout}
        for i, timeout in enumerate(timeouts)
    ]
    request["batch"].update(batch)
    return request


def _warnings(stderr: str) -> list[str]:
    return [line for line in stderr.splitlines() if "klt sim: warning:" in line]


# --------------------------------------------------------------------------- #
# The message itself
# --------------------------------------------------------------------------- #


def test_the_issues_shape_warns_naming_width_basis_limit_and_remedy():
    message = pw.deck_pool_width_warning(_units(*_FOUR), _config(), request={})
    assert message.startswith(
        "options.max_workers is unset for a deck list of 4 unit(s), so the "
        "worker's pool is whatever the job instance resolves: assuming 2 "
        f"deck(s) at a time ({_BASIS_FALLBACK}), the decks' timeout_s budgets "
        "can keep that pool busy for 2 wave(s), about 1200s -- over the "
        "stated batch.job_timeout_s of 1000s, where a job still running is "
        "killed and every unit it holds is reported batch_job_timeout. "
    )
    assert message.endswith(
        "Set options.max_workers to at least 4 (the narrowest pool whose "
        "estimate fits), raise batch.job_timeout_s (never above the fleet's "
        "max_job_seconds), or split the list with batch.max_units_per_job"
    )


def test_the_estimate_is_called_conditional():
    message = pw.deck_pool_width_warning(_units(*_FOUR), _config(), request={})
    assert (
        "The estimate holds only if every deck uses its whole budget: a deck "
        "usually finishes sooner, so it is a bound, not a prediction."
    ) in message


def test_two_decks_fit_one_wave_and_draw_no_warning():
    assert pw.deck_pool_width_warning(_units(600, 600), _config(), request={}) is None
    # A third deck needs the pool for a second wave (1,200 s) again.
    third = pw.deck_pool_width_warning(_units(*_FOUR[:3]), _config(), request={})
    assert "for 2 wave(s), about 1200s" in third


def test_the_remedy_names_the_narrowest_pool_whose_estimate_fits(monkeypatch):
    """Nine 600 s decks need two waves at eight wide (1,200 s) but one wave
    at nine; the remedy names nine, the narrowest pool that fits."""
    monkeypatch.setenv(_ENV, "8")
    decks = _units(*[600.0] * 9)
    message = pw.deck_pool_width_warning(decks, _config(), request={})
    assert "for 2 wave(s), about 1200s" in message
    assert "Set options.max_workers to at least 9" in message
    assert pw.budget_makespan_s([600.0] * 9, 8) == 1200
    assert pw.budget_makespan_s([600.0] * 9, 9) == 600


def test_unequal_budgets_are_scheduled_as_the_pool_would_run_them():
    """List scheduling in request order, as the worker pool picks units up:
    three 600 s decks and a short one on two workers is two waves; one long
    deck with three short ones behind it ends with the long deck."""
    warning = pw.deck_pool_width_warning(_units(600, 600, 600, 100), _config(), {})
    assert "for 2 wave(s), about 1200s" in warning
    assert warning.endswith("or split the list with batch.max_units_per_job")
    assert pw.deck_pool_width_warning(_units(600, 100, 100, 100), _config(), {}) is None
    assert pw.budget_makespan_s([600, 600, 600, 100], 2) == 1200
    assert pw.budget_makespan_s([600, 100, 100, 100], 2) == 600
    assert pw.budget_makespan_s([600, 100], 8) == 600
    assert pw.budget_makespan_s([], 2) == 0


def test_a_harness_variable_in_the_submitting_environment_is_the_basis(
    monkeypatch,
):
    monkeypatch.setenv(_ENV, "8")
    assert pw.deck_pool_width_warning(_units(*_FOUR), _config(), request={}) is None
    message = pw.deck_pool_width_warning(_units(*[600.0] * 9), _config(), request={})
    assert "assuming 8 deck(s) at a time " in message
    assert f"({_ENV}=8 in the submitting environment)" in message
    assert "for 2 wave(s), about 1200s" in message


@pytest.mark.parametrize("value", ["", "  ", "0", "-8", "eight", "8.0"])
def test_a_variable_that_is_no_positive_integer_is_no_basis(monkeypatch, value):
    monkeypatch.setenv(_ENV, value)
    assert pw.assumed_pool_width() == (pw.REFERENCE_FALLBACK_WIDTH, _BASIS_FALLBACK)


def test_an_explicit_width_is_the_callers_and_draws_no_warning():
    request = {"options": {"max_workers": 2}}
    assert pw.deck_pool_width_warning(_units(*_FOUR), _config(), request) is None


@pytest.mark.parametrize(
    ("units", "config", "submitted"),
    [
        (_units(*_FOUR), _config(job_timeout_s=None), {}),
        (_units(*_FOUR), _config(), None),
        (_units(600, 600, 600, 1200), _config(), {}),
        (_units(), _config(), {}),
    ],
    ids=["no-stated-bound", "no-request", "a-deck-over-the-limit", "no-units"],
)
def test_nothing_to_say(units, config, submitted):
    """Without a stated bound the serial bound is the limit and no pool
    outlasts it; without the request an explicit width cannot be told apart;
    a deck over the limit is the per-unit advisory's (issue #8987)."""
    assert pw.deck_pool_width_warning(units, config, submitted) is None


def test_a_ceiling_below_the_stated_bound_is_the_limit_and_cannot_be_raised():
    config = _config(job_timeout_s=6420.0, max_job_seconds=1000.0)
    message = pw.deck_pool_width_warning(_units(*_FOUR), config, request={})
    assert (
        "over the fleet's max_job_seconds of 1000s, which caps the stated "
        "batch.job_timeout_s of 6420s"
    ) in message
    assert "raise batch.job_timeout_s" not in message
    assert message.endswith(
        "Set options.max_workers to at least 4 (the narrowest pool whose "
        "estimate fits), or split the list with batch.max_units_per_job"
    )


def test_plan_deck_job_is_silent_when_quiet(capsys):
    job_ceiling = sim_batch_plan.plan_deck_job(_config(), _units(*_FOUR), quiet=True)
    assert capsys.readouterr().err == ""
    assert job_ceiling["job_bound_s"] == STATED_BOUND_S
    assert "warning" not in job_ceiling


# --------------------------------------------------------------------------- #
# --dry-run: the issue's request
# --------------------------------------------------------------------------- #


def test_library_dry_run_warns_and_stays_valid(tmp_path, capsys):
    path = write_request(tmp_path, _deck_batch(tmp_path, _FOUR, job_timeout_s=1000))
    report = sim.run_sim(str(path), backend="batch", dry_run=True)
    assert report["status"] == "valid"
    (line,) = _warnings(capsys.readouterr().err)
    assert line.startswith("klt sim: warning: options.max_workers is unset")


def test_cli_json_keeps_stdout_one_report_and_stderr_the_warning(tmp_path, capsys):
    path = write_request(tmp_path, _deck_batch(tmp_path, _FOUR, job_timeout_s=1000))
    argv = ["sim", str(path), "--backend", "batch", "--dry-run", "--format", "json"]
    assert main(argv) == 0
    out, err = capsys.readouterr()
    payload = json.loads(out)
    assert payload.get("data", payload)["status"] == "valid"
    (line,) = _warnings(err)
    assert line.startswith("klt sim: warning: options.max_workers is unset")


_SHORT_THEN_LONG = [100.0] * 4 + _FOUR


@pytest.mark.parametrize(
    "timeouts",
    [_SHORT_THEN_LONG, _SHORT_THEN_LONG[::-1]],
    ids=["risk-in-the-second-job", "risk-in-the-first-job"],
)
def test_a_split_dry_run_assesses_every_planned_job(tmp_path, capsys, timeouts):
    request = _deck_batch(tmp_path, timeouts, job_timeout_s=1000, max_units_per_job=4)
    path = write_request(tmp_path, request)
    report = sim.run_sim(str(path), backend="batch", dry_run=True)
    assert report["status"] == "valid"
    (line,) = _warnings(capsys.readouterr().err)
    assert "a deck list of 4 unit(s)" in line
    assert "about 1200s" in line


@pytest.mark.parametrize(
    ("second", "count"),
    [(_FOUR, 1), ([900.0] * 4, 2)],
    ids=["alike-jobs-say-it-once", "unlike-jobs-each-say-it"],
)
def test_a_split_dry_run_with_two_jobs_at_risk(tmp_path, capsys, second, count):
    request = _deck_batch(
        tmp_path, _FOUR + second, job_timeout_s=1000, max_units_per_job=4
    )
    path = write_request(tmp_path, request)
    sim.run_sim(str(path), backend="batch", dry_run=True)
    assert len(_warnings(capsys.readouterr().err)) == count


def test_the_remedy_search_skips_widths_the_total_budget_rules_out(monkeypatch):
    calls: list[int] = []
    real = pw.budget_makespan_s

    def spy(budgets, width):
        calls.append(width)
        return real(budgets, width)

    monkeypatch.setattr(pw, "budget_makespan_s", spy)
    message = pw.deck_pool_width_warning(
        _units(*[STATED_BOUND_S] * 300), _config(), request={}
    )
    assert "at least 300 (the narrowest pool" in message
    assert calls == [pw.REFERENCE_FALLBACK_WIDTH, 300]


# --------------------------------------------------------------------------- #
# The real submit path: warned before any S3 write, submitted anyway
# --------------------------------------------------------------------------- #


def test_submit_warns_once_before_the_first_s3_write_and_submits(
    tmp_path, monkeypatch, capsys
):
    fleet = install_fake_batch(monkeypatch, _FakeFleet(dict(_DONE)))
    seen: list[str] = []

    def submit(config, job_id, spec, **kwargs):
        seen.extend(_warnings(capsys.readouterr().err))
        fleet.submit(config, job_id, spec, **kwargs)

    monkeypatch.setattr(sb, "submit_job", submit)
    report = run_local(
        tmp_path, _deck_batch(tmp_path, _FOUR, job_timeout_s=1000), outdir="out"
    )
    assert report["status"] == "pass"
    assert fleet.spec is not None
    (line,) = seen
    assert line.startswith("klt sim: warning: options.max_workers is unset")
    assert (
        _warnings(capsys.readouterr().err) == []
    )  # announced once, ahead of the upload
    # Advisory only: the assessment is what any deck job reports, no new key.
    assert report["environment"]["remote"]["job_ceiling"] == {
        "basis": "caller_job_timeout",
        "unit_count": 4,
        "per_unit_timeout_s": 600,
        "overhead_s": 0.0,
        "job_bound_s": 1000,
        "max_job_seconds": 3600,
        "max_job_seconds_source": "default",
        "exceeds_ceiling": False,
        "check": "warn",
        "max_units_per_job": 4,
        "recommended_hosts": 1,
        "image_profile": "sim",
    }


@pytest.mark.parametrize("check", ["warn", "enforce", "split"])
def test_advisory_under_every_check_mode(tmp_path, monkeypatch, capsys, check):
    """No refusal, no ``error.code``: the ceiling enforcement never reads
    the estimate."""
    install_fake_batch(monkeypatch, _FakeFleet(dict(_DONE)))
    request = _deck_batch(tmp_path, _FOUR, job_timeout_s=1000, job_ceiling_check=check)
    report = run_local(tmp_path, request, outdir="out")
    assert report["status"] == "pass"
    (line,) = _warnings(capsys.readouterr().err)
    assert line.startswith("klt sim: warning: options.max_workers is unset")


def test_an_explicit_width_on_the_submit_path_is_silent(tmp_path, monkeypatch, capsys):
    """The control: the same list, pinned by the request or by the CLI, is
    submitted without the advisory."""
    for pinned in ("request", "cli"):
        fleet = install_fake_batch(monkeypatch, _FakeFleet(dict(_DONE)))
        request = _deck_batch(tmp_path, _FOUR, job_timeout_s=1000)
        kwargs = {}
        if pinned == "request":
            request["options"]["max_workers"] = 2
        else:
            kwargs["max_workers"] = 2
        path = write_request(tmp_path, request, name=f"{pinned}.json")
        report = sim.run_sim(
            str(path), backend="batch", artifacts_dir=str(tmp_path / pinned), **kwargs
        )
        assert report["status"] == "pass"
        assert fleet.spec is not None
        assert _warnings(capsys.readouterr().err) == []


def test_submit_only_warns_before_the_launch(tmp_path, monkeypatch, capsys):
    calls = decks_tests.TestBatchAsync.install(monkeypatch, _FakeFleet(dict(_DONE)))
    request = _deck_batch(tmp_path, _FOUR, job_timeout_s=1000)
    result = decks_tests.TestBatchAsync.run(
        tmp_path, request, submit_only=True, artifacts_dir=str(tmp_path / "out")
    )
    assert result["status"] == "submitted"
    assert calls == ["submit", "launch"]
    (line,) = _warnings(capsys.readouterr().err)
    assert line.startswith("klt sim: warning: options.max_workers is unset")


def test_no_warning_when_the_list_fits_the_assumed_pool(tmp_path, monkeypatch, capsys):
    install_fake_batch(monkeypatch, _FakeFleet(dict(_DONE)))
    report = run_local(
        tmp_path, _deck_batch(tmp_path, [600, 600], job_timeout_s=1000), outdir="out"
    )
    assert report["status"] == "pass"
    assert _warnings(capsys.readouterr().err) == []


# --------------------------------------------------------------------------- #
# --batch-set: silent preflight, the member's submit announces it
# --------------------------------------------------------------------------- #


def test_batch_set_preflight_is_silent_and_the_submit_announces(
    tmp_path, monkeypatch, capsys
):
    path = str(
        write_request(tmp_path, _deck_batch(tmp_path, _FOUR, job_timeout_s=1000))
    )
    install_fake_batch(monkeypatch, _FakeFleet(dict(_DONE)))

    assessment = sim_batch_plan.preflight_batch_request(path)

    assert capsys.readouterr().err == ""
    assert assessment["job_bound_s"] == 1000
    assert "warning" not in assessment
    report = sim_set.run_sim_set([path], outdir=str(tmp_path / "set"))
    assert report["status"] == "pass"
    (line,) = _warnings(capsys.readouterr().err)
    assert line.startswith("klt sim: warning: options.max_workers is unset")
