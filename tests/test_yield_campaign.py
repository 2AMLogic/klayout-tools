"""Tests for `klt yield-campaign` and the `run_campaign` library function
(issue #906, Phase 2a of the statistical/yield epic #710).

Three tiers, mirroring `tests/test_yield.py`'s own split:

- **Spec parsing / seed derivation** (no Rust, no ngspice) always run --
  loading a campaign spec, requiring its `monte_carlo` block, and deriving
  a deterministic default seed are pure Python.
- **Dispatch wiring** (no Rust, no ngspice) monkeypatches `sim.run_sim` and
  `yield_analysis.run_yield` directly, so `--backend`/`--hosts`/`--seed`
  plumbing and the `campaign` response block are exercised without either
  external dependency.
- **End-to-end** (`requires_native`, mirrors `test_yield.py`) stubs
  `subprocess.run` exactly like `test_sim.py` does (no real `ngspice`
  needed) but runs the *real* `sim.run_sim` -> `yield_analysis.run_yield`
  pipeline, proving Phase 1's fit/CI/Cpk pipeline actually runs, unmodified,
  against a campaign-orchestrated sample set.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
from pathlib import Path

import pytest

from helpers.subprocess_fakes import _stub_subprocess_run as _shared_stub_subprocess_run
from helpers.subprocess_fakes import fake_completed
from klayout_tools import _paths as paths_module
from klayout_tools import sim, yield_campaign
from klayout_tools.yield_analysis import _read_samples
from klayout_tools.yield_campaign import CampaignError, run_campaign

pytestmark = pytest.mark.usefixtures("real_build_identity_git", "skip_yield_preflight")

requires_native = pytest.mark.skipif(
    importlib.util.find_spec("klt_yield_native") is None,
    reason=(
        "klt_yield_native is not built -- run `maturin develop --release` in "
        "native/yield/ (or `uv sync --group yield`); see "
        "docs/cli/yield.md#building-the-native-extension"
    ),
)


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #


def _write_body(tmp_path: Path, name: str = "body.spice") -> Path:
    path = tmp_path / name
    path.write_text(".param vdd=1.0\nVdd vdd 0 DC {vdd}\nR1 vdd out 1k\nC1 out 0 1n\n")
    return path


def _write_spec(tmp_path: Path, spec: dict, name: str = "campaign.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(spec))
    return path


def _base_spec(**overrides) -> dict:
    spec: dict = {
        "netlist": "body.spice",
        "analysis": {"kind": "tran", "args": "1n 1u"},
        "measurements": [
            {
                "name": "vout",
                "spice": ".meas tran vout FIND v(out) AT=1u",
                "limits": {"min": 0.3, "max": 0.7, "target_yield": 0.9},
            }
        ],
        "monte_carlo": {"n": 6, "vary": "mismatch"},
    }
    spec.update(overrides)
    return spec


def _stub_ngspice_discovery(monkeypatch) -> None:
    """Issue #2675: `sim.py` resolves the `ngspice` binary (issue #2423)
    *before* dispatching any corner, i.e. before the `subprocess.run` stubs
    below take effect. Stub resolution to the bare name (mirrors
    the conftest `bare_name_ngspice_resolution` fixture) and drop any host
    `$KLT_NGSPICE_BINARY`, so these tests do not need a real install.
    Production discovery is untouched; only called by tests that also stub
    `subprocess.run`."""
    real_which = shutil.which

    def fake_which(cmd, *args, **kwargs):
        if cmd == "ngspice":
            return cmd
        return real_which(cmd, *args, **kwargs)

    monkeypatch.delenv("KLT_NGSPICE_BINARY", raising=False)
    monkeypatch.setattr(paths_module.shutil, "which", fake_which)


def _stub_subprocess_run(monkeypatch, *, log_text: str) -> None:
    # The shared stub hands every non-ngspice command (e.g. `run_sim`'s
    # `git check-ignore` checkout probe, #9454) to the real `subprocess.run`.
    _stub_ngspice_discovery(monkeypatch)
    _shared_stub_subprocess_run(monkeypatch, log_text=log_text)


# --------------------------------------------------------------------------- #
# Spec loading / validation
# --------------------------------------------------------------------------- #


def test_run_campaign_missing_spec_file_raises(tmp_path):
    with pytest.raises(CampaignError, match="not found"):
        run_campaign(str(tmp_path / "nope.json"))


def test_run_campaign_spec_not_json_raises(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text("not json {{{")
    with pytest.raises(CampaignError, match="not valid JSON"):
        run_campaign(str(path))


def test_run_campaign_spec_missing_required_fields_raises(tmp_path):
    path = _write_spec(tmp_path, {"monte_carlo": {"n": 4, "seed": 1}})
    with pytest.raises(CampaignError, match="missing required field"):
        run_campaign(str(path))


def test_run_campaign_spec_without_monte_carlo_block_raises(tmp_path):
    _write_body(tmp_path)
    spec = _base_spec()
    del spec["monte_carlo"]
    path = _write_spec(tmp_path, spec)
    with pytest.raises(CampaignError, match="requires a 'monte_carlo' object"):
        run_campaign(str(path))


def test_run_campaign_spec_with_non_object_monte_carlo_raises(tmp_path):
    _write_body(tmp_path)
    spec = _base_spec(monte_carlo="not-an-object")
    path = _write_spec(tmp_path, spec)
    with pytest.raises(CampaignError, match="requires a 'monte_carlo' object"):
        run_campaign(str(path))


# --------------------------------------------------------------------------- #
# Seed derivation
# --------------------------------------------------------------------------- #


def test_default_campaign_seed_is_deterministic():
    spec = _base_spec()
    assert yield_campaign._default_campaign_seed(
        spec
    ) == yield_campaign._default_campaign_seed(spec)


def test_default_campaign_seed_changes_with_sampling_content():
    base = yield_campaign._default_campaign_seed(_base_spec())
    varied = yield_campaign._default_campaign_seed(
        _base_spec(monte_carlo={"n": 7, "vary": "mismatch"})
    )
    assert base != varied


def test_default_campaign_seed_ignores_execution_only_fields():
    """Two specs that agree on everything sampling-relevant derive the same
    default seed even if their backend/hosts/remote/yield-only fields
    differ -- dispatch mechanics never change *what* is sampled."""
    plain = yield_campaign._default_campaign_seed(_base_spec())
    with_backend = yield_campaign._default_campaign_seed(
        _base_spec(
            backend="local-parallel",
            confidence=0.9,
            target_ci_halfwidth=0.02,
            min_samples=10,
        )
    )
    assert plain == with_backend


def test_default_campaign_seed_ignores_an_explicit_seed_value():
    """The seed that would be *derived* must not depend on whether the spec
    also happens to declare its own explicit seed -- `_campaign_identity_json`
    strips `monte_carlo.seed` before hashing."""
    without_seed = yield_campaign._default_campaign_seed(_base_spec())
    with_seed = yield_campaign._default_campaign_seed(
        _base_spec(monte_carlo={"n": 6, "vary": "mismatch", "seed": 999})
    )
    assert without_seed == with_seed


# --------------------------------------------------------------------------- #
# Dispatch wiring (sim.run_sim / yield_analysis.run_yield mocked)
# --------------------------------------------------------------------------- #


def _fake_sim_report(**overrides) -> dict:
    report = {
        "schema_version": 1,
        "status": "pass",
        "corner_count": 6,
        "passed": 6,
        "failed": 0,
        "errored": 0,
        "environment": {"engine": "ngspice", "engine_version": "46"},
        "measurements": [
            {
                "name": "vout",
                "unit": None,
                "limits": {"min": 0.3, "max": 0.7, "target_yield": 0.9},
            }
        ],
        "corners": [
            {
                "corner_id": f"default/novdd/27C/mc{i}",
                "status": "pass",
                "measurements": [{"name": "vout", "value": 0.5, "unit": None}],
                "monte_carlo": {
                    "sample_index": i,
                    "seed": 1000 + i,
                    "process_seed": 1,
                    "mismatch_seed": 2,
                },
            }
            for i in range(6)
        ],
    }
    report.update(overrides)
    return report


def _fake_yield_report(**overrides) -> dict:
    report = {
        "schema_version": 1,
        "confidence": 0.95,
        "target_ci_halfwidth": 0.01,
        "min_samples": 2,
        "status": "pass",
        "measurement_count": 1,
        "measurements": [],
        "warnings": [],
    }
    report.update(overrides)
    return report


def test_run_campaign_passes_backend_and_hosts_to_sim_run_sim(tmp_path, monkeypatch):
    _write_body(tmp_path)
    spec_path = _write_spec(tmp_path, _base_spec())

    captured: dict = {}

    def fake_run_sim(request_path, *, artifacts_dir, backend, hosts):
        captured["request_path"] = request_path
        captured["backend"] = backend
        captured["hosts"] = hosts
        with open(request_path, encoding="utf-8") as handle:
            captured["request"] = json.load(handle)
        return _fake_sim_report()

    def fake_run_yield(samples_path, **kwargs):
        captured["samples_path"] = samples_path
        captured["yield_kwargs"] = kwargs
        return _fake_yield_report()

    monkeypatch.setattr(yield_campaign.sim, "run_sim", fake_run_sim)
    monkeypatch.setattr(yield_campaign, "run_yield", fake_run_yield)

    report = run_campaign(str(spec_path), backend="local-parallel", hosts=3)

    assert captured["backend"] == "local-parallel"
    assert captured["hosts"] == 3
    # netlist absolutized against the spec's own directory, not `out_dir`.
    assert captured["request"]["netlist"] == str(tmp_path / "body.spice")
    assert report["campaign"]["backend"] == "local-parallel"
    assert report["campaign"]["hosts"] == 3
    assert report["campaign"]["sim_status"] == "pass"
    assert report["campaign"]["corner_count"] == 6
    assert os.path.isfile(captured["samples_path"])


def test_run_campaign_backend_and_hosts_default_from_spec_when_omitted(
    tmp_path, monkeypatch
):
    _write_body(tmp_path)
    spec_path = _write_spec(
        tmp_path,
        _base_spec(backend="local-parallel", remote={"hosts": 4}),
    )

    captured: dict = {}

    def fake_run_sim(request_path, *, artifacts_dir, backend, hosts):
        captured["backend"] = backend
        captured["hosts"] = hosts
        return _fake_sim_report()

    monkeypatch.setattr(yield_campaign.sim, "run_sim", fake_run_sim)
    monkeypatch.setattr(
        yield_campaign, "run_yield", lambda *a, **k: _fake_yield_report()
    )

    report = run_campaign(str(spec_path))

    # backend/hosts kwargs to sim.run_sim are None when omitted -- sim.py
    # itself resolves the request's own fields, same precedence as `klt sim`.
    assert captured["backend"] is None
    assert captured["hosts"] is None
    assert report["campaign"]["backend"] == "local-parallel"
    assert report["campaign"]["hosts"] == 4


def test_run_campaign_seed_precedence_cli_beats_spec_beats_derived(
    tmp_path, monkeypatch
):
    _write_body(tmp_path)

    captured: dict = {}

    def fake_run_sim(request_path, *, artifacts_dir, backend, hosts):
        with open(request_path, encoding="utf-8") as handle:
            captured["seed"] = json.load(handle)["monte_carlo"]["seed"]
        return _fake_sim_report()

    monkeypatch.setattr(yield_campaign.sim, "run_sim", fake_run_sim)
    monkeypatch.setattr(
        yield_campaign, "run_yield", lambda *a, **k: _fake_yield_report()
    )

    # No seed anywhere -> derived.
    spec_path = _write_spec(tmp_path, _base_spec(), name="a.json")
    report = run_campaign(str(spec_path))
    derived_seed = report["campaign"]["seed"]
    assert report["campaign"]["seed_source"] == "derived"
    assert captured["seed"] == derived_seed

    # Spec's own seed wins over the derived default.
    spec_path = _write_spec(
        tmp_path,
        _base_spec(monte_carlo={"n": 6, "vary": "mismatch", "seed": 777}),
        name="b.json",
    )
    report = run_campaign(str(spec_path))
    assert report["campaign"]["seed"] == 777
    assert report["campaign"]["seed_source"] == "spec"
    assert captured["seed"] == 777

    # --seed (the `seed` kwarg) beats the spec's own value.
    report = run_campaign(str(spec_path), seed=555)
    assert report["campaign"]["seed"] == 555
    assert report["campaign"]["seed_source"] == "cli"
    assert captured["seed"] == 555


def test_run_campaign_same_spec_rerun_reproduces_same_seed(tmp_path, monkeypatch):
    _write_body(tmp_path)
    spec_path = _write_spec(tmp_path, _base_spec())

    monkeypatch.setattr(
        yield_campaign.sim, "run_sim", lambda *a, **k: _fake_sim_report()
    )
    monkeypatch.setattr(
        yield_campaign, "run_yield", lambda *a, **k: _fake_yield_report()
    )

    first = run_campaign(str(spec_path), out_dir=str(tmp_path / "run1"))
    second = run_campaign(str(spec_path), out_dir=str(tmp_path / "run2"))

    assert first["campaign"]["seed"] == second["campaign"]["seed"]
    assert (
        first["campaign"]["seed_source"]
        == second["campaign"]["seed_source"]
        == ("derived")
    )


def test_run_campaign_yield_only_fields_never_reach_sim_run(tmp_path, monkeypatch):
    """`confidence`/`target_ci_halfwidth`/`min_samples` are `klt yield`'s own
    knobs, not `klt sim` request fields -- they must be stripped before the
    request is dispatched, and threaded into `run_yield` instead."""
    _write_body(tmp_path)
    spec_path = _write_spec(
        tmp_path,
        _base_spec(confidence=0.9, target_ci_halfwidth=0.05, min_samples=10),
    )

    captured: dict = {}

    def fake_run_sim(request_path, *, artifacts_dir, backend, hosts):
        with open(request_path, encoding="utf-8") as handle:
            captured["request"] = json.load(handle)
        return _fake_sim_report()

    def fake_run_yield(samples_path, **kwargs):
        captured["yield_kwargs"] = kwargs
        return _fake_yield_report()

    monkeypatch.setattr(yield_campaign.sim, "run_sim", fake_run_sim)
    monkeypatch.setattr(yield_campaign, "run_yield", fake_run_yield)

    run_campaign(str(spec_path))

    for key in ("confidence", "target_ci_halfwidth", "min_samples"):
        assert key not in captured["request"]
    assert captured["yield_kwargs"]["confidence"] == 0.9
    assert captured["yield_kwargs"]["target_ci_halfwidth"] == 0.05
    assert captured["yield_kwargs"]["min_samples"] == 10


def test_resolve_request_strips_only_known_yield_only_limit_keys(tmp_path):
    """Issue #2517: `target_yield` is `klt yield`'s bound, not one `klt sim`
    was ever meant to apply -- it must not reach the dispatched request (where
    it lands in `klt sim`'s coverage *skip* list as `unrecognized_limit_key`
    and downgrades the run to `pass_partial`). The strip is scoped to the
    known yield-only keys: a genuinely unrecognised key is a real spec bug and
    still passes straight through, so `klt sim` can report it."""
    spec = _base_spec()
    spec["measurements"][0]["limits"] = {
        "min": 0.3,
        "max": 0.7,
        "exclusive_min": True,
        "target_yield": 0.9,
        "not_a_real_limit_key": 1.5,
    }

    request, _, yield_limits, _, _ = yield_campaign._resolve_request(
        spec, spec_dir=str(tmp_path), seed_override=None
    )

    limits = request["measurements"][0]["limits"]
    assert "target_yield" not in limits
    assert limits == {
        "min": 0.3,
        "max": 0.7,
        "exclusive_min": True,
        "not_a_real_limit_key": 1.5,
    }
    # ...and what was taken out is handed back for the report side to restore.
    assert yield_limits == {"vout": {"target_yield": 0.9}}
    # The caller's own spec object is never mutated.
    assert spec["measurements"][0]["limits"]["target_yield"] == 0.9


def test_resolve_request_strips_the_issue_2873_qualification_keys(tmp_path):
    """Issue #2873: `target_sigma` / `min_converged_samples` are yield-only
    limit keys too -- carried to `klt yield`, never dispatched to `klt sim`."""
    spec = _base_spec()
    spec["measurements"][0]["limits"] = {
        "min": 0.3,
        "max": 0.7,
        "target_sigma": 4.0,
        "min_converged_samples": 100,
    }

    request, _, yield_limits, _, _ = yield_campaign._resolve_request(
        spec, spec_dir=str(tmp_path), seed_override=None
    )

    assert request["measurements"][0]["limits"] == {"min": 0.3, "max": 0.7}
    assert yield_limits == {"vout": {"target_sigma": 4.0, "min_converged_samples": 100}}


def test_resolve_request_leaves_a_spec_without_target_yield_untouched(tmp_path):
    """Regression guard for the no-`target_yield` case: nothing is stripped,
    nothing is carried, and the dispatched limits are byte-identical."""
    spec = _base_spec()
    spec["measurements"][0]["limits"] = {"min": 0.3, "max": 0.7}

    request, _, yield_limits, _, _ = yield_campaign._resolve_request(
        spec, spec_dir=str(tmp_path), seed_override=None
    )

    assert request["measurements"][0]["limits"] == {"min": 0.3, "max": 0.7}
    assert yield_limits == {}


def test_run_campaign_target_yield_never_reaches_sim_but_survives_to_yield(
    tmp_path, monkeypatch
):
    """The dispatched `klt sim` request carries no `target_yield` under any
    `measurements[].limits`, but the sample set `klt yield` reads still does
    -- stripping it pre-dispatch must not delete the campaign's own yield
    claim (issue #2517)."""
    _write_body(tmp_path)
    spec_path = _write_spec(tmp_path, _base_spec())

    captured: dict = {}

    def fake_run_sim(request_path, *, artifacts_dir, backend, hosts):
        with open(request_path, encoding="utf-8") as handle:
            captured["request"] = json.load(handle)
        # Echo the request's own limits back, exactly as `sim.run_sim` does
        # (the rollup entry carries `spec.get("limits")` verbatim).
        report = _fake_sim_report()
        report["measurements"][0]["limits"] = dict(
            captured["request"]["measurements"][0]["limits"]
        )
        return report

    def fake_run_yield(samples_path, **kwargs):
        with open(samples_path, encoding="utf-8") as handle:
            captured["sample_set"] = json.load(handle)
        return _fake_yield_report()

    monkeypatch.setattr(yield_campaign.sim, "run_sim", fake_run_sim)
    monkeypatch.setattr(yield_campaign, "run_yield", fake_run_yield)

    run_campaign(str(spec_path))

    dispatched = captured["request"]["measurements"]
    assert all("target_yield" not in (m.get("limits") or {}) for m in dispatched)
    assert dispatched[0]["limits"] == {"min": 0.3, "max": 0.7}

    restored = captured["sample_set"]["measurements"][0]["limits"]
    assert restored == {"min": 0.3, "max": 0.7, "target_yield": 0.9}


def test_run_campaign_sim_dispatch_failure_raises_campaign_error(tmp_path, monkeypatch):
    _write_body(tmp_path)
    spec_path = _write_spec(tmp_path, _base_spec())

    def fake_run_sim(*a, **k):
        raise sim.SimError("boom")

    monkeypatch.setattr(yield_campaign.sim, "run_sim", fake_run_sim)

    with pytest.raises(CampaignError, match="campaign dispatch failed: boom"):
        run_campaign(str(spec_path))


def test_run_campaign_yield_analysis_failure_raises_campaign_error(
    tmp_path, monkeypatch
):
    _write_body(tmp_path)
    spec_path = _write_spec(tmp_path, _base_spec())

    monkeypatch.setattr(
        yield_campaign.sim, "run_sim", lambda *a, **k: _fake_sim_report()
    )

    def fake_run_yield(*a, **k):
        raise yield_campaign.YieldError("not enough samples")

    monkeypatch.setattr(yield_campaign, "run_yield", fake_run_yield)

    with pytest.raises(CampaignError, match="not enough samples"):
        run_campaign(str(spec_path))


# --------------------------------------------------------------------------- #
# Negative control (issue #4047)
# --------------------------------------------------------------------------- #


def _control_spec(**control) -> dict:
    block = {"monte_carlo": {"mismatch_scale": 2.5}}
    block.update(control)
    return _base_spec(negative_control=block)


def _install_control_stubs(monkeypatch, *, control_values=None):
    """Stub `sim.run_sim` (nominal vs control told apart by the request's
    `mismatch_scale`) and capture what `run_yield` is handed."""
    captured: dict = {"requests": [], "analysed": None}

    def fake_run_sim(request_path, *, artifacts_dir, backend, hosts):
        with open(request_path, encoding="utf-8") as handle:
            request = json.load(handle)
        captured["requests"].append((request_path, request, backend, hosts))
        report = _fake_sim_report()
        if "mismatch_scale" in request["monte_carlo"] and control_values is not None:
            for corner, value in zip(report["corners"], control_values, strict=True):
                if value is None:
                    corner["status"] = "error"
                    corner["measurements"] = [
                        {"name": "vout", "value": None, "unit": None}
                    ]
                else:
                    corner["measurements"][0]["value"] = value
        return report

    def fake_run_yield(path, **kwargs):
        captured["analysed"] = path
        with open(path, encoding="utf-8") as handle:
            captured["sample_set"] = json.load(handle)
        return _fake_yield_report()

    monkeypatch.setattr(yield_campaign.sim, "run_sim", fake_run_sim)
    monkeypatch.setattr(yield_campaign, "run_yield", fake_run_yield)
    return captured


def test_run_campaign_without_negative_control_dispatches_once(tmp_path, monkeypatch):
    _write_body(tmp_path)
    spec_path = _write_spec(tmp_path, _base_spec())
    captured = _install_control_stubs(monkeypatch)

    report = run_campaign(str(spec_path))

    assert len(captured["requests"]) == 1
    assert "negative_control" not in report["campaign"]
    assert captured["analysed"].endswith("sample-set.json")


def test_run_campaign_negative_control_does_not_move_nominal_seed(
    tmp_path, monkeypatch
):
    _write_body(tmp_path)
    _install_control_stubs(monkeypatch)
    plain = run_campaign(str(_write_spec(tmp_path, _base_spec(), name="a.json")))
    paired = run_campaign(str(_write_spec(tmp_path, _control_spec(), name="b.json")))

    assert paired["campaign"]["seed"] == plain["campaign"]["seed"]


def test_run_campaign_negative_control_second_dispatch_and_pairing(
    tmp_path, monkeypatch
):
    _write_body(tmp_path)
    spec_path = _write_spec(tmp_path, _control_spec(description="2.5x mismatch"))
    captured = _install_control_stubs(
        monkeypatch, control_values=[0.1, 0.2, 0.9, 0.95, 0.15, 0.8]
    )

    report = run_campaign(str(spec_path), backend="local-parallel", hosts=2)

    assert len(captured["requests"]) == 2
    (_, nominal, nbackend, nhosts), (cpath, control, cbackend, chosts) = captured[
        "requests"
    ]
    assert "negative_control" not in nominal
    assert "negative_control" not in control
    assert "mismatch_scale" not in nominal["monte_carlo"]
    assert control["monte_carlo"]["mismatch_scale"] == 2.5
    assert control["monte_carlo"]["n"] == nominal["monte_carlo"]["n"]
    assert control["monte_carlo"]["seed"] != nominal["monte_carlo"]["seed"]
    assert (cbackend, chosts) == (nbackend, nhosts) == ("local-parallel", 2)
    assert cpath.endswith(os.path.join("control", "sim-request.json"))

    echo = report["campaign"]["negative_control"]
    assert echo["seed"] == control["monte_carlo"]["seed"]
    assert echo["seed_source"] == "derived"
    assert echo["overrides"] == {"mismatch_scale": 2.5}
    assert echo["request_path"] == cpath
    assert os.path.isfile(echo["sim_report_path"])
    # The analysed document is the derived sample set, nominal untouched.
    assert captured["analysed"] == echo["sample_set_path"]
    measurement = captured["sample_set"]["measurements"][0]
    assert len(measurement["samples"]) == 6
    assert measurement["negative_control"]["samples"] == [
        0.1,
        0.2,
        0.9,
        0.95,
        0.15,
        0.8,
    ]
    assert measurement["negative_control"]["description"] == "2.5x mismatch"
    assert measurement["limits"]["target_yield"] == pytest.approx(0.9)
    assert report["campaign"]["sim_report_path"].endswith("sample-set.json")


def test_run_campaign_negative_control_nonconverged_draws_are_disclosed(
    tmp_path, monkeypatch
):
    _write_body(tmp_path)
    spec_path = _write_spec(tmp_path, _control_spec())
    captured = _install_control_stubs(
        monkeypatch, control_values=[0.1, None, 0.9, None, 0.15, 0.8]
    )

    report = run_campaign(str(spec_path))

    control = captured["sample_set"]["measurements"][0]["negative_control"]
    assert len(control["samples"]) == 4
    assert control["errored"] == 2
    disclosed = report["campaign"]["negative_control"]["derivation"][0]
    assert disclosed["name"] == "vout"
    assert disclosed["negative_control"]["errored"] == 2


def test_run_campaign_negative_control_explicit_seed_used(tmp_path, monkeypatch):
    _write_body(tmp_path)
    spec_path = _write_spec(
        tmp_path, _control_spec(monte_carlo={"mismatch_scale": 2.5, "seed": 4242})
    )
    captured = _install_control_stubs(monkeypatch)

    report = run_campaign(str(spec_path))

    assert captured["requests"][1][1]["monte_carlo"]["seed"] == 4242
    assert report["campaign"]["negative_control"]["seed_source"] == "spec"


def test_run_campaign_negative_control_same_seed_as_nominal_refused(
    tmp_path, monkeypatch
):
    _write_body(tmp_path)
    spec = _control_spec(monte_carlo={"mismatch_scale": 2.5, "seed": 777})
    spec["monte_carlo"]["seed"] = 777
    spec_path = _write_spec(tmp_path, spec)
    captured = _install_control_stubs(monkeypatch)

    with pytest.raises(CampaignError, match="independently seeded"):
        run_campaign(str(spec_path))
    assert captured["requests"] == []


@pytest.mark.parametrize(
    "block, match",
    [
        ("nope", "must be an object"),
        ({"monte_carlo": {}}, "non-empty"),
        ({}, "non-empty"),
        ({"monte_carlo": {"mismatch_scale": 2}, "extra": 1}, "unknown field"),
        ({"monte_carlo": {"seed": "x"}}, "must be an integer"),
        ({"monte_carlo": {"seed": 1}, "description": 3}, "must be a string"),
    ],
)
def test_run_campaign_negative_control_bad_block_raises(
    tmp_path, monkeypatch, block, match
):
    _write_body(tmp_path)
    spec_path = _write_spec(tmp_path, _base_spec(negative_control=block))
    captured = _install_control_stubs(monkeypatch)

    with pytest.raises(CampaignError, match=match):
        run_campaign(str(spec_path))
    assert captured["requests"] == []


def test_run_campaign_negative_control_dispatch_failure_raises(tmp_path, monkeypatch):
    _write_body(tmp_path)
    spec_path = _write_spec(tmp_path, _control_spec())

    def fake_run_sim(request_path, *, artifacts_dir, backend, hosts):
        with open(request_path, encoding="utf-8") as handle:
            if "mismatch_scale" in json.load(handle)["monte_carlo"]:
                raise sim.SimError("mismatch_scale unsupported for this PDK")
        return _fake_sim_report()

    monkeypatch.setattr(yield_campaign.sim, "run_sim", fake_run_sim)
    with pytest.raises(CampaignError, match="negative-control dispatch failed"):
        run_campaign(str(spec_path))


# --------------------------------------------------------------------------- #
# End-to-end (real sim.run_sim -> yield_analysis.run_yield, ngspice stubbed,
# klt_yield_native required)
# --------------------------------------------------------------------------- #


@requires_native
def test_run_campaign_end_to_end_runs_phase1_pipeline_unmodified(tmp_path, monkeypatch):
    _write_body(tmp_path)
    spec_path = _write_spec(tmp_path, _base_spec())
    _stub_subprocess_run(
        monkeypatch,
        log_text=(
            "  Measurements for Transient Analysis\n\n"
            "vout                =  5.00000e-01\n"
        ),
    )

    report = run_campaign(str(spec_path))

    assert report["schema_version"] == 1
    assert report["measurement_count"] == 1
    measurement = report["measurements"][0]
    assert measurement["n"] == 6
    assert measurement["distribution"]["mean"] == pytest.approx(0.5)
    assert measurement["yield"]["empirical"]["n"] == 6

    campaign = report["campaign"]
    assert campaign["requested_samples"] == 6
    assert campaign["vary"] == "mismatch"
    assert campaign["sim_status"] == "pass"
    assert campaign["corner_count"] == 6
    assert os.path.isfile(campaign["sim_report_path"])
    assert os.path.isfile(campaign["request_path"])

    # Issue #2517: the spec's `target_yield` is held out of the dispatched
    # request (so `klt sim` does not file it as uncovered work and downgrade
    # the run to `pass_partial`) but is restored on the sample set, so the
    # yield half still has a claim to grade -- a report with no `target_yield`
    # anywhere grades `"reported"` instead of pass/fail.
    assert report["status"] in {"pass", "fail"}
    assert report["measurements"][0]["limits"]["target_yield"] == pytest.approx(0.9)

    with open(campaign["sim_report_path"], encoding="utf-8") as handle:
        sim_report = json.load(handle)
    assert sim_report["corner_count"] == 6
    assert len(sim_report["corners"]) == 6
    assert sim_report["measurements"][0]["limits"]["target_yield"] == pytest.approx(0.9)

    with open(campaign["request_path"], encoding="utf-8") as handle:
        dispatched = json.load(handle)
    assert "target_yield" not in dispatched["measurements"][0]["limits"]


@requires_native
def test_run_campaign_end_to_end_without_target_yield_still_passes(
    tmp_path, monkeypatch
):
    """Regression guard (issue #2517): a spec that never declares a
    `target_yield` was already clean before the strip landed, and must stay
    clean -- `sim_status` is still `"pass"`, not `"pass_partial"`."""
    _write_body(tmp_path)
    spec = _base_spec()
    spec["measurements"][0]["limits"] = {"min": 0.3, "max": 0.7}
    spec_path = _write_spec(tmp_path, spec)
    _stub_subprocess_run(
        monkeypatch,
        log_text=(
            "  Measurements for Transient Analysis\n\n"
            "vout                =  5.00000e-01\n"
        ),
    )

    report = run_campaign(str(spec_path))

    assert report["campaign"]["sim_status"] == "pass"

    with open(report["campaign"]["sim_report_path"], encoding="utf-8") as handle:
        sim_report = json.load(handle)
    assert sim_report["measurements"][0]["limits"] == {"min": 0.3, "max": 0.7}


@requires_native
def test_run_campaign_end_to_end_same_spec_rerun_reproduces_sample_set(
    tmp_path, monkeypatch
):
    _write_body(tmp_path)
    spec_path = _write_spec(tmp_path, _base_spec())
    _stub_subprocess_run(
        monkeypatch,
        log_text=(
            "  Measurements for Transient Analysis\n\n"
            "vout                =  5.00000e-01\n"
        ),
    )

    first = run_campaign(str(spec_path), out_dir=str(tmp_path / "run1"))
    second = run_campaign(str(spec_path), out_dir=str(tmp_path / "run2"))

    assert first["campaign"]["seed"] == second["campaign"]["seed"]

    with open(first["campaign"]["sim_report_path"], encoding="utf-8") as handle:
        first_corners = json.load(handle)["corners"]
    with open(second["campaign"]["sim_report_path"], encoding="utf-8") as handle:
        second_corners = json.load(handle)["corners"]

    first_seeds = [(c["corner_id"], c["monte_carlo"]) for c in first_corners]
    second_seeds = [(c["corner_id"], c["monte_carlo"]) for c in second_corners]
    assert first_seeds == second_seeds


# --------------------------------------------------------------------------- #
# Plausibility-aware yield (issue #2507). `run_campaign` hands `run_sim`'s own
# live report straight to `run_yield`, so it is the path that proves the two
# verbs agree about which samples are in the population -- not just that
# `klt sim`'s verdict is plausibility-aware.
# --------------------------------------------------------------------------- #


def _stub_subprocess_run_per_sample(monkeypatch, *, values: list[str]) -> None:
    """Like `_stub_subprocess_run`, but emits a different measured value per
    ngspice invocation, so a single campaign can mix trustworthy and
    implausible draws."""
    _stub_ngspice_discovery(monkeypatch)
    calls = {"n": 0}
    real_run = sim.subprocess.run

    def fake_run(cmd, capture_output, text, timeout, cwd=None, env=None, **kw):
        if "-o" not in cmd:  # not ngspice: the `git` probe (#9454), as #5512
            kw.update(capture_output=capture_output, text=text, timeout=timeout)
            return real_run(cmd, cwd=cwd, env=env, **kw)
        log_path = cmd[cmd.index("-o") + 1]
        value = values[calls["n"] % len(values)]
        calls["n"] += 1
        with open(log_path, "w", encoding="utf-8") as handle:
            handle.write(
                "  Measurements for Transient Analysis\n\n"
                f"vout                =  {value}\n"
            )
        return fake_completed("** ngspice-99\n")

    monkeypatch.setattr(sim.subprocess, "run", fake_run)


@requires_native
def test_run_campaign_yield_population_excludes_implausible_draws(
    tmp_path, monkeypatch
):
    """A campaign declaring `options.node_voltage_bounds` must produce a
    plausibility-aware *yield number*, not merely a plausibility-aware sim
    verdict: the two draws `klt sim` graded `"inconclusive"` are excluded
    from `klt yield`'s population and reported as `inconclusive`."""
    _write_body(tmp_path)
    spec = _base_spec(options={"node_voltage_bounds": {"min": -0.5, "max": 2.0}})
    spec["measurements"][0]["unit"] = "V"
    spec_path = _write_spec(tmp_path, spec)
    # Two of the six draws converge to 500 V -- a real, non-null number, far
    # outside the declared node-voltage bound.
    _stub_subprocess_run_per_sample(
        monkeypatch,
        values=["5.00000e+02", "5.00000e+02"] + ["5.00000e-01"] * 4,
    )

    report = run_campaign(str(spec_path))

    measurement = report["measurements"][0]
    assert measurement["n"] == 4
    assert measurement["inconclusive"] == 2
    assert measurement["errored"] == 0
    # `n + errored + inconclusive` accounts for the full draw.
    assert (
        measurement["n"] + measurement["errored"] + measurement["inconclusive"]
        == report["campaign"]["requested_samples"]
        == 6
    )
    # `inconclusive` gets `errored`'s denominator treatment, not
    # `failed_unmeasurable`'s: the empirical yield's own `n` is the 4
    # trustworthy draws, and the 500 V outliers never moved the mean.
    assert measurement["yield"]["empirical"]["n"] == 4
    assert measurement["distribution"]["mean"] == pytest.approx(0.5)
    assert any("inconclusive" in w for w in report["warnings"])

    # …and it is the *same* exclusion `klt sim`'s own Monte Carlo rollup
    # made over the identical report -- the agreement this issue exists for.
    with open(report["campaign"]["sim_report_path"], encoding="utf-8") as handle:
        sim_report = json.load(handle)
    sim_rollup = sim_report["measurements"][0]["monte_carlo"]
    assert sim_rollup["n"] == measurement["n"]
    assert sim_rollup["inconclusive"] == measurement["inconclusive"]


# --------------------------------------------------------------------------- #
# `klt sim`'s `{path, scope}` netlist field must not leak into `klt yield`'s
# own contract (issue #1261). `run_campaign` is the path that makes this
# reachable by default: it hands `run_sim`'s live report straight to
# `run_yield`, so a shape change in the former silently becomes a shape
# change in the latter unless `_read_samples` unwraps it.
# --------------------------------------------------------------------------- #


def _make_fake_repo(tmp_path: Path) -> Path:
    """A `.git`-marked directory `env_provenance.find_repo_root` recognises
    as a repo root -- mirrors `tests/test_sim.py`'s helper of the same name
    (kept local here, matching this file's own fixture convention)."""
    root = tmp_path / "fake-repo"
    (root / ".git").mkdir(parents=True)
    return root


def test_run_campaign_hands_yield_a_netlist_that_unwraps_to_a_string(
    tmp_path, monkeypatch
):
    """The regression, over the **real** `run_sim` -> `_read_samples` seam
    rather than a hand-built fixture -- only the native statistics core is
    stubbed, so this runs everywhere (the `requires_native`
    end-to-end below also runs in CI's `klt_yield_native` matrix leg).

    `run_campaign` dumps `run_sim`'s live report verbatim to
    `sample-set.json` and hands the path straight to `run_yield`, so
    whatever shape `run_sim` emits is exactly what `klt yield` reads."""
    root = _make_fake_repo(tmp_path)
    _write_body(root)
    spec_path = _write_spec(root, _base_spec())
    _stub_subprocess_run(
        monkeypatch,
        log_text=(
            "  Measurements for Transient Analysis\n\n"
            "vout                =  5.00000e-01\n"
        ),
    )

    seen: dict = {}

    def capturing_run_yield(sample_set_path, **_kwargs):
        with open(sample_set_path, encoding="utf-8") as handle:
            seen["sim_report"] = json.load(handle)
        seen["source"] = _read_samples(sample_set_path)[2]
        return _fake_yield_report()

    monkeypatch.setattr(yield_campaign, "run_yield", capturing_run_yield)

    run_campaign(str(spec_path))

    # Precondition: `run_sim` really did emit its schema-v4 object shape --
    # otherwise the assertion below would pass vacuously.
    assert seen["sim_report"]["schema_version"] == 4
    assert seen["sim_report"]["netlist"] == {"path": "body.spice", "scope": "repo"}

    assert seen["source"]["kind"] == "sim-report"
    assert seen["source"]["netlist"] == "body.spice"


@requires_native
def test_run_campaign_source_netlist_is_a_string_not_a_path_scope_object(
    tmp_path, monkeypatch
):
    """End-to-end over the real `run_sim` -> `run_yield` pipeline, inside a
    fake repo so the netlist resolves as `scope: "repo"` with a non-null
    path. The on-disk sim report carries the `{path, scope}` object (its own
    schema v4), while the campaign's yield report exposes the unwrapped path
    string that `docs/cli/yield.md` documents."""
    root = _make_fake_repo(tmp_path)
    _write_body(root)
    spec_path = _write_spec(root, _base_spec())
    _stub_subprocess_run(
        monkeypatch,
        log_text=(
            "  Measurements for Transient Analysis\n\n"
            "vout                =  5.00000e-01\n"
        ),
    )

    report = run_campaign(str(spec_path))

    with open(report["campaign"]["sim_report_path"], encoding="utf-8") as handle:
        sim_report = json.load(handle)
    # Precondition: the campaign really did hand a schema-v4 report to
    # `run_yield` -- otherwise this test would pass vacuously.
    assert sim_report["schema_version"] == 4
    assert sim_report["netlist"] == {"path": "body.spice", "scope": "repo"}

    assert report["source"]["kind"] == "sim-report"
    assert report["source"]["netlist"] == "body.spice"
