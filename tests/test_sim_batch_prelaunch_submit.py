"""Issue #11264: `klt sim` warns before a batch submit whose `engine_version`
pin is a *minimum* (`">=N"` / `">=N.M"`, issue #11215) when a published runner
`klt` predates the form, or its support cannot be read -- on stderr before
any S3 write or launch, under either `runner_version_check`, and as a
top-level `diagnostics[]` entry on every document a dry run or a submit path
returns -- and never refuses: a request an existing check refuses gets no
warning, and the post-run check stays the backstop.

The warning reads the pointer snapshot `resolve_batch_config` already took
(no second read, no new manifest field). The same no-AWS/no-S3 fakes as
`tests/test_sim_batch_image.py` (the real `eda-batch-image/1` parser through
`serve_pointer`), `tests/test_sim_batch.py` (the fake transport) and
`tests/test_sim_decks.py` (the deck-list fleet) are reused. The version
classifier is covered in ``tests/test_sim_batch_prelaunch.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers import pdk_option_sim_fixtures
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_remote
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_async as sba
from klayout_tools import sim_batch_prelaunch as prelaunch
from klayout_tools.sim_corner_point import CornerPoint
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _image,
    _install_fake_batch_transport,
    _launches,
    _pin_client_version,
    _publish_manifest,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)
from test_sim_batch_attach_recovery_gate import _interrupted_submit, _never_launched
from test_sim_batch_attach_runner_gate import RUNNER, _publish
from test_sim_batch_image import other_calls, pointer_record, serve_pointer
from test_sim_batch_prelaunch import (
    FEATURE,
    LACKS,
    UNVERIFIED,
    _entries,
    _old,
    _pinned,
)
from test_sim_decks import TestBatchAsync, _FakeFleet, write_request
from test_sim_decks_batch_ceiling import _deck_batch
from test_sim_decks_engine_pin_async import _cli
from test_sim_pin_settle import _fake_engine, _request

CORNER_IDS = ("tt_1.800_-40", "tt_1.800_27", "tt_1.800_125")


@pytest.fixture(autouse=True)
def _pending_release(monkeypatch):
    """The fallback these cases cover: no release recorded as having the form."""
    monkeypatch.setattr(prelaunch, "ENGINE_MINIMUM_RUNNER_RELEASE", None)


@pytest.fixture(autouse=True)
def _no_host_fleet_config(monkeypatch):
    for name in (
        sb.MAX_JOB_SECONDS_ENV,
        sb.PROVISION_SCRIPT_ENV,
        sb.BUCKET_ENV,
        sim.BACKEND_ENV,
    ):
        monkeypatch.delenv(name, raising=False)


# --- corner grid, through the real pointer parser --------------------------- #


def _grid(tmp_path: Path, pin: str | None = None, *, pdk="sky130A", **batch) -> str:
    request = _batch_request(
        tmp_path,
        models={"pdk": pdk},
        corners={"temperature_c": [-40, 27, 125]},
        **({"engine_version": pin} if pin else {}),
    )
    request["batch"].update(batch)
    _write_body(tmp_path)
    return str(_write_request(tmp_path, request))


def _older_pointer(
    monkeypatch, *, klt="0.10.13", ngspice="ngspice-47.2", client="0.10.13"
):
    record = pointer_record()
    record["tools"].update(klt_build=klt, ngspice=ngspice)
    return serve_pointer(monkeypatch, record, client=client)


@pytest.mark.parametrize("pin", [">=47", ">=47.1"])
@pytest.mark.parametrize("check", ["enforce", "warn"])
def test_grid_dry_run_warns_before_any_upload_and_reports_the_entry(
    tmp_path, monkeypatch, capsys, pin, check
):
    calls = _older_pointer(monkeypatch)
    report = sim.run_sim(_grid(tmp_path, pin, runner_version_check=check), dry_run=True)

    assert report["status"] == "valid"
    # The major.minor gate is satisfied and says nothing about the form.
    assert report["published_runner"]["status"] == "match"
    [entry] = _entries(report, LACKS, UNVERIFIED)
    assert entry["code"] == LACKS and entry["engine_version"] == pin
    assert entry["images"][0]["klt_version"] == "0.10.13"
    err = capsys.readouterr().err
    assert f"engine_version {pin} is a minimum" in err
    assert "running klt 0.10.13) predates the minimum form" in err
    assert "update the runner image" in err
    assert len(calls) == 1 and other_calls(calls) == []  # one read; no upload


def test_a_same_minor_older_patch_warns_once_the_release_is_pinned(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(prelaunch, "ENGINE_MINIMUM_RUNNER_RELEASE", "0.10.14")
    _older_pointer(monkeypatch, ngspice="ngspice-47")
    report = sim.run_sim(_grid(tmp_path, ">=47"), dry_run=True)

    [entry] = _entries(report, LACKS)
    assert entry["first_supporting_release"] == "0.10.14"
    err = capsys.readouterr().err
    assert (
        "running klt 0.10.13) predates the minimum form (a runner klt "
        "understands it from 0.10.14)" in err
    )


@pytest.mark.parametrize("pin", ["47", "47.2", None])
def test_an_exact_pin_or_no_pin_dry_runs_without_the_warning(
    tmp_path, monkeypatch, capsys, pin
):
    _older_pointer(monkeypatch)
    report = sim.run_sim(_grid(tmp_path, pin), dry_run=True)

    assert report["status"] == "valid"
    assert _entries(report, LACKS, UNVERIFIED) == []
    assert "is a minimum" not in capsys.readouterr().err


def test_the_warning_sits_beside_the_feature_diagnostic(tmp_path, monkeypatch, capsys):
    """A klt 0.7.0 runner also predates ``options.ngspice_options`` (0.8.0),
    which under ``warn`` is the pre-existing feature diagnostic."""
    _pin_client_version(monkeypatch, "0.7.0")
    _publish_manifest(
        tmp_path, monkeypatch, [_image(klt_version="0.7.0", ngspice_version="47")]
    )
    path = _grid(tmp_path, ">=47", runner_version_check="warn")
    request = json.loads(Path(path).read_text())
    request["options"] = {"ngspice_options": {"reltol": 1e-4}}
    Path(path).write_text(json.dumps(request))
    report = sim.run_sim(path, dry_run=True)

    codes = [d["code"] for d in report["diagnostics"]]
    assert codes[:2] == [FEATURE, LACKS]
    feature, entry = report["diagnostics"][:2]
    assert feature["features"] == ["options.ngspice_options"]
    assert feature["runner_klt_version"] == "0.7.0" and feature["source"] == "manifest"
    assert entry["engine_version"] == ">=47"
    # The dry run's other fields keep their shape and meaning.
    assert report["published_runner"]["status"] == "match"
    assert report["job_ceiling"]["unit_count"] == 3
    assert report["warnings"] == []
    err = capsys.readouterr().err
    assert err.count("klt sim: warning:") == 2
    assert "which the fleet runner image (klt 0.7.0) predates" in err


def test_grid_dry_run_reports_minimum_and_model_option_warnings(tmp_path, monkeypatch):
    pdk_option_sim_fixtures.store(tmp_path, monkeypatch)
    calls = _older_pointer(monkeypatch)
    path = pdk_option_sim_fixtures.batch_request(
        tmp_path,
        engine_version=">=47",
        batch=_batch_request(tmp_path)["batch"],
    )

    report = sim.run_sim(path, dry_run=True)

    minimum, excluded = _entries(report, LACKS, "model_option_excluded")
    assert minimum["code"] == LACKS and minimum["engine_version"] == ">=47"
    assert excluded["code"] == "model_option_excluded"
    assert excluded["instances"] == ["Xr"]
    assert len(calls) == 1 and other_calls(calls) == []


@pytest.mark.parametrize("check", ["enforce", "warn"])
def test_the_separate_cmos5l_profile_warns_without_a_read(
    tmp_path, monkeypatch, capsys, check
):
    calls = _older_pointer(monkeypatch, ngspice="ngspice-47")
    report = sim.run_sim(
        _grid(tmp_path, ">=47", pdk="ihp-sg13cmos5l", runner_version_check=check),
        dry_run=True,
    )

    [entry] = _entries(report, LACKS, UNVERIFIED)
    assert entry["code"] == UNVERIFIED and entry["images"] == []
    assert calls == []  # the default pointer does not describe that profile
    assert "separate image profile" in capsys.readouterr().err


def test_the_engine_pin_refusal_still_comes_first(tmp_path, monkeypatch, capsys):
    calls = _older_pointer(monkeypatch, ngspice="ngspice-46")
    with pytest.raises(sim.SimError) as error:
        sim.run_sim(_grid(tmp_path, ">=47"), dry_run=True)

    assert error.value.code == sim.ENGINE_VERSION_UNMET_CODE
    assert "is a minimum," not in capsys.readouterr().err
    assert other_calls(calls) == []


def test_the_runner_mismatch_refusal_still_comes_first(tmp_path, monkeypatch, capsys):
    _older_pointer(monkeypatch, klt="0.9.2")
    with pytest.raises(sim.SimError) as error:
        sim.run_sim(_grid(tmp_path, ">=47"), dry_run=True)

    assert error.value.code == sb.BATCH_RUNNER_MISMATCH_CODE
    assert "is a minimum," not in capsys.readouterr().err


# --- submissions continue: corner submit-only and blocking run -------------- #


def _older_manifest(tmp_path, monkeypatch, klt="0.10.13") -> None:
    _pin_client_version(monkeypatch, klt)
    _publish_manifest(tmp_path, monkeypatch, [_old(klt)])


def test_corner_submit_only_warns_and_carries_the_entry(tmp_path, monkeypatch, capsys):
    _older_manifest(tmp_path, monkeypatch)
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())

    receipt = sim.run_sim(_grid(tmp_path, ">=47.1"), submit_only=True)

    assert receipt["status"] == "submitted"
    [entry] = _entries(receipt, LACKS, UNVERIFIED)
    assert entry["code"] == LACKS and entry["source"] == "manifest"
    assert "running klt 0.10.13" in capsys.readouterr().err
    assert len(runner.argvs_matching("launch")) == 1  # the submission went ahead


def test_a_blocking_corner_run_lifts_the_entry_into_diagnostics(
    tmp_path, monkeypatch, capsys
):
    _older_manifest(tmp_path, monkeypatch)
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": _sim_report(CORNER_IDS, engine_version="47.2")}
    _install_fake_batch_transport(monkeypatch, runner=runner)

    report = sim.run_sim(_grid(tmp_path, ">=47.1"))

    [entry] = _entries(report, LACKS, UNVERIFIED)
    assert entry["code"] == LACKS
    assert len(report["corners"]) == 3
    assert "engine_minimum_diagnostic" not in report["environment"]["remote"]
    assert len(runner.argvs_matching("launch", "--apply")) == 1
    assert "running klt 0.10.13" in capsys.readouterr().err


def test_status_and_attach_add_no_warning(tmp_path, monkeypatch, capsys):
    """Read-only callers skip the runner checks, so the submission's warning
    is not repeated by ``--job-status`` or ``--attach``."""
    _older_manifest(tmp_path, monkeypatch)
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    path = _grid(tmp_path, ">=47.1")
    job_id = sim.run_sim(path, submit_only=True)["job_id"]
    capsys.readouterr()

    runner.default = fake_completed(_status("done", job_id=job_id))
    points = [CornerPoint(None, {}, temperature) for temperature in (-40, 27, 125)]
    runner.outputs = {"report.json": _sim_report(points=points, engine_version="47.2")}
    request = json.loads(Path(path).read_text())
    assert sba.read_job_status(request, job_id)["state"] == "done"
    report = sim.run_sim(path, attach_job_id=job_id)

    assert _entries(report, LACKS, UNVERIFIED) == []
    assert "is a minimum" not in capsys.readouterr().err


def test_read_only_config_resolution_makes_no_entry(tmp_path, monkeypatch, capsys):
    """``check_runner=False`` is what status, cancel and attach resolve with."""
    _older_manifest(tmp_path, monkeypatch)
    config = sb.resolve_batch_config(
        _batch_request(tmp_path, engine_version=">=47"),
        corner_count=1,
        timeout_s=30.0,
        check_runner=False,
    )
    assert config.engine_minimum_diagnostic is None
    assert config.prelaunch_diagnostics() == ()
    assert capsys.readouterr().err == ""


@pytest.mark.usefixtures("bare_name_ngspice_resolution")
def test_an_attach_that_recovers_an_unlaunched_shard_adds_no_warning(
    tmp_path, monkeypatch, capsys
):
    """The recovery launch is held to the runner gates (issue #11251), but an
    attach gets no minimum-pin warning."""
    world, job_id = _interrupted_submit(tmp_path, monkeypatch, engine_version=">=46")
    _never_launched(world, job_id)
    reads = _publish(tmp_path, monkeypatch, _image(klt_version=RUNNER))
    launches = len(_launches(world.runner))
    capsys.readouterr()

    report = world.run(attach_job_id=str(world.map_path))

    assert len(reads) == 1
    assert len(_launches(world.runner)) == launches + 1
    assert _entries(report, LACKS, UNVERIFIED) == []
    assert "is a minimum" not in capsys.readouterr().err


# --- deck list -------------------------------------------------------------- #


def _deck(tmp_path: Path, pin: str | None = None) -> dict:
    request = _deck_batch(tmp_path)
    if pin:
        request["engine_version"] = pin
    return request


def _older_deck_fleet(tmp_path, monkeypatch) -> list[str]:
    """The deck fleet fake, with the real ``submit_job`` (which prints the held
    line) still run, against a command runner that accepts every upload."""
    _older_manifest(tmp_path, monkeypatch)
    real_submit = sb.submit_job
    calls = TestBatchAsync.install(monkeypatch, _FakeFleet({"state": "done"}))
    fleet_submit = sb.submit_job

    def submit(config, job_id, spec, **kwargs):
        real_submit(config, job_id, spec, runner=_FakeRunner(), progress=False)
        return fleet_submit(config, job_id, spec, **kwargs)

    monkeypatch.setattr(sb, "submit_job", submit)
    monkeypatch.setattr(sba, "submit_job", submit)
    return calls


@pytest.mark.parametrize("pin", [">=46", ">=46.1"])
def test_deck_dry_run_warns_and_carries_the_entry(tmp_path, monkeypatch, capsys, pin):
    _older_deck_fleet(tmp_path, monkeypatch)

    report = sim.run_sim(
        str(write_request(tmp_path, _deck(tmp_path, pin))),
        backend="batch",
        dry_run=True,
    )

    assert report["status"] == "valid"
    [entry] = _entries(report, LACKS, UNVERIFIED)
    assert entry["code"] == LACKS and entry["engine_version"] == pin
    assert "running klt 0.10.13" in capsys.readouterr().err


def test_deck_submit_only_warns_and_carries_the_entry(tmp_path, monkeypatch, capsys):
    calls = _older_deck_fleet(tmp_path, monkeypatch)

    receipt = TestBatchAsync.run(
        tmp_path,
        _deck(tmp_path, ">=46"),
        submit_only=True,
        artifacts_dir=str(tmp_path / "out"),
    )

    assert receipt["status"] == "submitted"
    [entry] = _entries(receipt, LACKS, UNVERIFIED)
    assert entry["code"] == LACKS
    assert "running klt 0.10.13" in capsys.readouterr().err
    assert calls == ["submit", "launch"]  # the submission went ahead


def test_a_blocking_deck_run_lifts_the_entry_into_diagnostics(
    tmp_path, monkeypatch, capsys
):
    _older_deck_fleet(tmp_path, monkeypatch)

    report = TestBatchAsync.run(tmp_path, _deck(tmp_path, ">=46"))

    [entry] = _entries(report, LACKS, UNVERIFIED)
    assert entry["code"] == LACKS
    assert report["status"] == "pass"
    assert "engine_minimum_diagnostic" not in report["environment"]["remote"]
    assert "running klt 0.10.13" in capsys.readouterr().err


def test_deck_attach_adds_no_warning(tmp_path, monkeypatch, capsys):
    calls = _older_deck_fleet(tmp_path, monkeypatch)
    request = _deck(tmp_path, ">=46")
    path = str(write_request(tmp_path, request))
    code, receipt, stderr = _cli(capsys, path, "--backend", "batch", "--submit-only")
    assert code == 0 and _entries(receipt, LACKS)
    assert "running klt 0.10.13" in stderr  # the advice follows the envelope
    calls.clear()

    code, report, stderr = _cli(
        capsys, path, "--backend", "batch", "--attach", receipt["job_id"]
    )

    assert code == 0 and report["status"] == "pass"
    assert _entries(report, LACKS, UNVERIFIED) == []
    assert stderr is None
    assert calls == ["poll", "collect"]  # nothing submitted or launched


@pytest.mark.parametrize("pin", [None, "47.2"])
def test_a_deck_list_without_a_minimum_gets_no_warning(
    tmp_path, monkeypatch, capsys, pin
):
    _older_deck_fleet(tmp_path, monkeypatch)

    report = sim.run_sim(
        str(write_request(tmp_path, _deck(tmp_path, pin))),
        backend="batch",
        dry_run=True,
    )

    assert report["status"] == "valid"
    assert _entries(report, LACKS, UNVERIFIED) == []
    assert "is a minimum" not in capsys.readouterr().err


# --- a local run has no runner to warn about -------------------------------- #


@pytest.mark.usefixtures("real_build_identity_git", "bare_name_ngspice_resolution")
def test_a_local_run_gets_no_warning(tmp_path, monkeypatch, capsys):
    engine = _fake_engine(monkeypatch, "** ngspice-47 : Circuit level\n")
    report = sim.run_sim(
        str(_request(tmp_path, engine_version=">=47")), backend="local"
    )
    assert report["status"] == "pass" and engine.sims
    assert "is a minimum" not in capsys.readouterr().err


def test_the_remote_backend_adds_nothing():
    """``remote`` publishes no runner identity and resolves no batch config,
    so its preflight for a minimum pin is what it was: nothing."""
    assert sim_remote._remote_feature_preflight(_pinned(">=47")) == ""
