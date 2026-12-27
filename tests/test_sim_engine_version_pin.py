"""The `engine_version` pin's runner-side enforcement chain (issue #5853).

Split out of `tests/test_sim.py` / `tests/test_sim_batch.py` (both above
their `file-size-baseline.json` ceilings): the forwarding contract, the
runner-path pre-corner refusal, the submit-side fail-closed backstop, and
the per-unit `batch_job_failed`/`runner_code` surfacing. Helpers are
imported from the modules they were extracted from.

Also the minimum form of the pin, ``">=N"`` (issue #11215): how a reported
version compares with a floor, and that the local, pre-submit and post-run
checks all honour it.
"""

from __future__ import annotations

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_pin_settle, sim_remote
from klayout_tools import sim_batch as sb
from test_sim import _fake_engine_probe, _pin_request
from test_sim_batch import (
    _batch_request,
    _envelope,
    _FakeRunner,
    _image,
    _publish_manifest,
    _run_failed_job,
    _status,
)

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)


def test_build_remote_request_forwards_engine_version_and_ngspice_binary():
    """Issue #5853: the ``engine_version`` pin and the
    ``options.ngspice_binary`` override travel with the job, and the runner
    is forced onto the ``local-parallel`` backend whose own pre-corner pin
    check enforces the pin there; only the submit-side ``remote`` block (and
    the submitter's pool size) is stripped. The caller's document is copied,
    not mutated."""
    request = {
        "engine_version": "44",
        "remote": {"batch": {"profile": "p"}},
        "options": {"ngspice_binary": "./ngspice-44", "max_workers": 99},
    }
    kwargs = dict(timeout_s=10.0, keep_artifacts=False, want_waveforms=False)
    forwarded = sim_remote._build_remote_request(request, **kwargs)
    assert forwarded["engine_version"] == "44"
    assert forwarded["options"]["ngspice_binary"] == "./ngspice-44"
    assert forwarded["backend"] == "local-parallel"
    assert "remote" not in forwarded
    assert "max_workers" not in forwarded["options"]
    assert request["options"]["max_workers"] == 99
    assert "backend" not in request


def test_engine_version_unmet_fails_before_simulating_on_local_parallel(
    tmp_path, monkeypatch
):
    """Issue #5853: ``local-parallel`` -- the exact backend a remote/batch
    runner executes on the forwarded request -- enforces the pin before any
    corner runs there; the submit-side report check only backstops it."""
    sims = _fake_engine_probe(monkeypatch, "** ngspice-42 : Circuit level\n")
    request = _pin_request(tmp_path, engine_version="44")
    with pytest.raises(
        sim.SimError, match="requires ngspice 44; .*found ngspice 42"
    ) as exc:
        sim.run_sim(str(request), backend="local-parallel")
    assert exc.value.code == "engine_version_unmet"
    assert sims == []


def test_engine_version_pin_fails_closed_when_the_batch_runner_reports_none(
    tmp_path, monkeypatch
):
    """Issue #5853: a runner-side pin refusal fails the job before any
    corner, so no report -- and no ``environment.engine_version`` -- comes
    back; the submit-side off-host check fails closed on exactly that. With
    no unit naming a failed job that is ``engine_version_unreported``
    (#11029, ``tests/test_sim_engine_version_unreported.py``)."""
    monkeypatch.setitem(sim._BACKENDS, "batch", lambda **kwargs: ([], None, None))
    request = _pin_request(tmp_path, engine_version="44")
    with pytest.raises(sim.SimError, match="reported no ngspice version") as exc:
        sim.run_sim(str(request), backend="batch")
    assert exc.value.code == sim.ENGINE_VERSION_UNREPORTED_CODE


def test_failed_job_runner_side_pin_refusal_names_engine_version_unmet(
    tmp_path, monkeypatch
):
    """Issue #5853: when the runner's own ``klt sim`` refuses the forwarded
    ``engine_version`` pin before any corner simulates, the recovered klt
    envelope turns into per-unit ``batch_job_failed`` diagnostics whose
    ``runner_code`` names ``engine_version_unmet`` and whose message quotes
    the runner's reason -- and no engine version comes back, so the
    submitter's post-run pin check fails closed on its own."""
    runner = _FakeRunner()
    runner.default = fake_completed(
        _status("failed", exit_code="1", detail="job command exited 1")
    )
    runner.outputs = {
        "report.json": _envelope(
            "pinned simulator unavailable: request requires ngspice 44; "
            "the local engine probe found ngspice 42",
            code="engine_version_unmet",
        )
    }

    corners, engine_version, _ = _run_failed_job(
        tmp_path, monkeypatch, runner, points=2
    )

    assert engine_version is None
    for corner in corners:
        assert corner["status"] == "error"
        diagnostic = corner["diagnostics"][0]
        assert diagnostic["code"] == "batch_job_failed"
        assert diagnostic["runner_code"] == "engine_version_unmet"
        assert "the job's klt reported" in diagnostic["message"]
        assert "requires ngspice 44" in diagnostic["message"]
        assert "found ngspice 42" in diagnostic["message"]


# --------------------------------------------------------------------------- #
# The minimum form, ">=N" / ">=N.M" (issue #11215)
# --------------------------------------------------------------------------- #


def _check(pin: str, found: str | None) -> None:
    parsed = sim._validate_engine_version_pin({"engine_version": pin})
    sim._check_engine_version_pin(parsed, found, "ngspice", where="t")


@pytest.mark.parametrize(
    ("pin", "found"),
    [
        (">=47", "47"),
        (">=47", "48"),
        (">=47", "47.2"),
        (">=47.0", "47"),
        (">=44.2", "44.2"),
        (">=44.2", "44.2.1-release"),
        (">=44.2", "44.10"),
        (">=44.2", "45"),
        (" >=47 ", "47"),
    ],
)
def test_floor_is_met_by_an_equal_or_newer_version(pin, found):
    _check(pin, found)


@pytest.mark.parametrize(
    ("pin", "found", "detail"),
    [
        (">=47", "46", "found ngspice 46"),
        (">=47", "46.9", "found ngspice 46.9"),
        (">=47.1", "47", "found ngspice 47"),
        (">=44.2", "44.1", "found ngspice 44.1"),
        (">=47", None, "reported no ngspice version"),
        (">=47", "", "reported an unparseable ngspice version ''"),
        (">=47", "unknown", "reported an unparseable ngspice version 'unknown'"),
    ],
)
def test_floor_fails_closed_below_it_or_without_a_version(pin, found, detail):
    with pytest.raises(sim.SimError) as exc:
        _check(pin, found)
    assert exc.value.code == "engine_version_unmet"
    assert f"request requires ngspice {pin};" in str(exc.value)
    assert detail in str(exc.value)


@pytest.mark.parametrize(
    "pin",
    [">47", ">=", ">=47.x", ">=47.1.2", ">= 47", "<=47", "==47", ">=47,<50", 47],
)
def test_a_malformed_floor_is_an_invalid_request(tmp_path, pin):
    request = _pin_request(tmp_path, engine_version=pin)
    with pytest.raises(sim.SimError, match="'>=MAJOR'") as exc:
        sim.run_sim(str(request), backend="local")
    assert exc.value.code is None


@pytest.mark.parametrize("backend", ["local", "local-parallel"])
@pytest.mark.parametrize(
    ("banner", "detail"),
    [
        ("** ngspice-46 : Circuit level\n", "found ngspice 46"),
        ("no banner here\n", "reported no ngspice version"),
    ],
    ids=["older", "missing"],
)
def test_unmet_floor_fails_before_simulating_locally(
    tmp_path, monkeypatch, backend, banner, detail
):
    sims = _fake_engine_probe(monkeypatch, banner)
    request = _pin_request(tmp_path, engine_version=">=47")
    with pytest.raises(sim.SimError, match=f"requires ngspice >=47; .*{detail}") as exc:
        sim.run_sim(str(request), backend=backend)
    assert exc.value.code == "engine_version_unmet"
    assert sims == []


@pytest.mark.parametrize(
    "found", ["46", "47", "48", None], ids=["older", "equal", "newer", "missing"]
)
def test_floor_before_submission_against_the_published_image(found):
    """Older is refused before submission; equal and newer pass. An image with
    no published version defers to the post-run check, as for an exact pin."""
    request = {"engine_version": ">=47"}
    assessment = {"images": [_image(ngspice_version=found)]}
    if found != "46":
        sb._enforce_published_engine_version_pin(request, assessment)
        return
    with pytest.raises(sim.SimError, match="requires ngspice >=47;") as exc:
        sb._enforce_published_engine_version_pin(request, assessment)
    assert exc.value.code == "engine_version_unmet"
    assert "not submitted" in str(exc.value)


def test_floor_before_submission_refuses_only_when_every_image_is_below_it(
    tmp_path, monkeypatch
):
    request = _batch_request(tmp_path)
    request["engine_version"] = ">=47"
    older = _image(ngspice_version="46")
    newer = _image(region="us-west-2", ngspice_version="48")

    _publish_manifest(tmp_path, monkeypatch, [older, newer])
    sb._enforce_published_engine_version_pin(request, {"images": [older, newer]})

    _publish_manifest(tmp_path, monkeypatch, [older])
    with pytest.raises(sim.SimError, match="requires ngspice >=47;") as exc:
        sb.resolve_batch_config(request, corner_count=1, timeout_s=30.0)
    assert exc.value.code == "engine_version_unmet"


@pytest.mark.parametrize("found", ["47", "48"], ids=["equal", "newer"])
def test_floor_after_the_run_records_the_runners_version(tmp_path, monkeypatch, found):
    monkeypatch.setitem(sim._BACKENDS, "batch", lambda **kwargs: ([], found, None))
    request = _pin_request(tmp_path, engine_version=">=47")
    report = sim.run_sim(str(request), backend="batch")
    assert report["environment"]["engine_version"] == found


@pytest.mark.parametrize(
    ("found", "detail"),
    [("46", "found ngspice 46"), (None, "reported no ngspice version")],
    ids=["older", "missing"],
)
def test_floor_after_the_run_fails_closed(tmp_path, monkeypatch, found, detail):
    monkeypatch.setitem(sim._BACKENDS, "batch", lambda **kwargs: ([], found, None))
    request = _pin_request(tmp_path, engine_version=">=47")
    with pytest.raises(sim.SimError, match=f"requires ngspice >=47; .*{detail}") as exc:
        sim.run_sim(str(request), backend="batch")
    assert exc.value.code == (
        "engine_version_unreported" if found is None else "engine_version_unmet"
    )


def test_floor_on_a_deck_list_dry_run_is_deferred_and_shown_as_a_floor():
    pin = sim._validate_engine_version_pin({"engine_version": ">=47"})
    report: dict = {"warnings": []}
    sim_pin_settle.settle_deck_engine_version_pin(
        pin, "batch", report, dry_run=True, submit_only=False
    )
    (warning,) = report["warnings"]
    assert warning.startswith("engine_version pin >=47 is checked when")


@pytest.mark.parametrize(
    "found", ["46", "47", "48", None], ids=["older", "equal", "newer", "missing"]
)
def test_floor_on_a_collected_deck_report(found):
    pin = sim._validate_engine_version_pin({"engine_version": ">=47"})
    report = {"environment": {"engine_version": found}}
    if found in ("47", "48"):
        sim_pin_settle.settle_deck_engine_version_pin(
            pin, "batch", report, dry_run=False, submit_only=False
        )
        return
    with pytest.raises(sim.SimError, match="requires ngspice >=47;") as exc:
        sim_pin_settle.settle_deck_engine_version_pin(
            pin, "batch", report, dry_run=False, submit_only=False
        )
    assert exc.value.code == (
        "engine_version_unreported" if found is None else "engine_version_unmet"
    )
