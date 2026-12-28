"""The ``mc_no_spread`` report-level warning (issue #9441).

A deck whose per-instance mismatch is gated by a model-level switch at an off
default -- gf180mcu's ``design.ngspice`` sets ``sw_stat_mismatch=0`` -- runs
every ``vary: "mismatch"`` sample as the nominal run when the request declares
no ``mismatch_scale``: ``stddev`` exactly ``0`` on every row, ``status:
"pass"``, ``family_mismatch[].mosfet.active: true``, and nothing saying the
sampler was dead. These tests feed the statistics structure directly (no
ngspice); the two ``run_sim`` tests at the end stub the engine to prove the
wiring, in the issue's own shape.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from helpers.subprocess_fakes import (
    _STUB_VERSION_BANNER,
    _stub_subprocess_run,
    fake_completed,
)
from klayout_tools import sim, sim_mismatch_scale

FLAT = [1.0e-3] * 64
SPREAD = [1.0e-3 + 1e-6 * (index % 7) for index in range(64)]


def _mc_block(values):
    """One statistics block exactly as `_monte_carlo_rollup` emits it."""
    return sim._sample_statistics(
        list(values), errored=0, quantiles=(5, 50, 95), k_sigma=None, limits=None
    )


def _entry(name, pooled_values, populations=None):
    """A `measurements[]` rollup entry: the pooled block plus one
    `by_corner[]` row per population (the pooled draw by default)."""
    stats = _mc_block(pooled_values)
    stats["by_corner"] = [
        {"corner_id": f"tt/mc-pop{index}", **_mc_block(values)}
        for index, values in enumerate(populations or [pooled_values])
    ]
    return {"name": name, "status": "pass", "monte_carlo": stats}


def _vary(vary, **extra):
    return {"n": 64, "seed": 7, "vary": vary, **extra}


GF180MCU = {"pdk": "gf180mcuD"}
REMEDY = "monte_carlo.mismatch_scale: 1"


# --------------------------------------------------------------------------- #
# The diagnostic
# --------------------------------------------------------------------------- #


def test_names_every_flat_measurement_and_the_switch():
    measurements = [_entry("idd", FLAT), _entry("gain", [12.5] * 64)]
    diag = sim_mismatch_scale.no_spread(_vary("mismatch"), measurements, "gf180mcuD")
    assert diag["code"] == "mc_no_spread"
    assert diag["severity"] == "warning"
    assert diag["measurements"] == ["idd", "gain"]
    assert diag["mismatch_switch"] == "sw_stat_mismatch"
    assert "idd" in diag["message"] and "gain" in diag["message"]
    assert "sw_stat_mismatch" in diag["message"]
    assert REMEDY in diag["message"]
    assert diag["code"] in sim.DIAGNOSTIC_CODES


def test_none_when_the_samples_spread():
    measurements = [_entry("idd", SPREAD)]
    info = _vary("mismatch", mismatch_scale=1.0, mismatch_param="sw_stat_mismatch")
    assert sim_mismatch_scale.no_spread(info, measurements, "gf180mcuD") is None


@pytest.mark.parametrize(
    "info", [None, {"n": 64, "seed": 7, "vary": "process"}], ids=["no-mc", "process"]
)
def test_none_without_a_mismatch_axis(info):
    measurements = [_entry("idd", FLAT)]
    assert sim_mismatch_scale.no_spread(info, measurements, "gf180mcuD") is None


def test_fires_for_vary_both():
    measurements = [_entry("idd", FLAT)]
    diag = sim_mismatch_scale.no_spread(_vary("both"), measurements, "gf180mcuD")
    assert diag["measurements"] == ["idd"]
    assert "'both'" in diag["message"]


def test_a_measurement_with_one_spreading_population_is_not_named():
    spread = [3.0 + 1e-3 * (index % 5) for index in range(32)]
    measurements = [
        _entry("idd", FLAT),
        _entry("vdd", [3.0] * 32 + spread, populations=[[3.0] * 32, spread]),
    ]
    diag = sim_mismatch_scale.no_spread(_vary("mismatch"), measurements, "gf180mcuD")
    assert diag["measurements"] == ["idd"]


def test_flat_within_every_corner_is_named_though_the_pooled_block_spreads():
    """A PVT x mismatch sweep: the pooled block is the union across corners,
    so corner-to-corner spread makes it nonzero even when every corner's own
    population is exactly flat (a dead mismatch sampler). The `by_corner[]`
    rows are the populations; the pooled block must not overrule them."""
    corners = [[1.0e-3] * 32, [1.1e-3] * 32, [0.9e-3] * 32]
    entry = _entry("idd", [v for corner in corners for v in corner], corners)
    assert entry["monte_carlo"]["stddev"] > 0
    assert [row["stddev"] for row in entry["monte_carlo"]["by_corner"]] == [0, 0, 0]

    info = _vary("mismatch")
    diag = sim_mismatch_scale.no_spread(info, [entry], "gf180mcuD")
    assert diag is not None and diag["measurements"] == ["idd"]


def test_one_spreading_corner_among_flat_ones_is_not_named():
    spread = [3.0 + 1e-3 * (index % 5) for index in range(32)]
    corners = [[3.0] * 32, [3.3] * 32, spread]
    entry = _entry("vdd", [v for corner in corners for v in corner], corners)
    assert sim_mismatch_scale.no_spread(_vary("mismatch"), [entry], "gf180mcuD") is None


@pytest.mark.parametrize("by_corner", [None, []], ids=["absent", "empty"])
def test_the_pooled_block_is_judged_only_without_by_corner_rows(by_corner):
    flat, spread = _entry("idd", FLAT), _entry("gain", SPREAD)
    for entry in (flat, spread):
        entry["monte_carlo"].pop("by_corner")
        if by_corner is not None:
            entry["monte_carlo"]["by_corner"] = by_corner
    diag = sim_mismatch_scale.no_spread(_vary("mismatch"), [flat, spread], "gf180mcuD")
    assert diag["measurements"] == ["idd"]


def test_none_when_no_population_has_a_defined_sigma():
    """`stddev` is `null` below two trusted samples: undefined, never `0`."""
    measurements = [_entry("idd", [1.0e-3], populations=[[1.0e-3]])]
    info = _vary("mismatch")
    assert sim_mismatch_scale.no_spread(info, measurements, "gf180mcuD") is None


def test_fires_when_a_declared_scale_still_produced_no_spread():
    """`mismatch_scale: 0` is a deliberate control: the warning still states
    the fact, but quotes the declared scale instead of offering the remedy."""
    measurements = [_entry("idd", FLAT)]
    info = _vary("mismatch", mismatch_scale=0.0, mismatch_param="sw_stat_mismatch")
    diag = sim_mismatch_scale.no_spread(info, measurements, "gf180mcuD")
    assert diag["code"] == "mc_no_spread"
    assert "mismatch_scale=0" in diag["message"]
    assert REMEDY not in diag["message"]


def test_without_a_known_switch_the_field_is_null():
    measurements = [_entry("idd", FLAT)]
    info = _vary("mismatch")
    diag = sim_mismatch_scale.no_spread(info, measurements, "ihp-sg13g2")
    assert diag["mismatch_switch"] is None
    assert diag["measurements"] == ["idd"]
    assert REMEDY not in diag["message"]


def test_an_entry_without_monte_carlo_statistics_is_ignored():
    measurements = [{"name": "idd", "status": "pass"}]
    info = _vary("mismatch")
    assert sim_mismatch_scale.no_spread(info, measurements, "gf180mcuD") is None


# --------------------------------------------------------------------------- #
# Attaching to the report
# --------------------------------------------------------------------------- #


def test_attach_appends_the_diagnostic_to_the_report():
    report = {"measurements": [_entry("idd", FLAT)]}
    sim_mismatch_scale.attach_no_spread(report, _vary("mismatch"), GF180MCU)
    assert [d["code"] for d in report["diagnostics"]] == ["mc_no_spread"]
    assert report["diagnostics"][0]["mismatch_switch"] == "sw_stat_mismatch"


def test_attach_is_a_no_op_without_a_diagnostic():
    report = {"measurements": [_entry("idd", SPREAD)]}
    sim_mismatch_scale.attach_no_spread(report, _vary("mismatch"), GF180MCU)
    assert report == {"measurements": [_entry("idd", SPREAD)]}


# --------------------------------------------------------------------------- #
# Through the real pipeline (stubbed engine)
# --------------------------------------------------------------------------- #


def _gf180mcu_mismatch_request(tmp_path, **monte_carlo):
    (tmp_path / "body.spice").write_text(
        "Vdd vdd 0 DC 3.3\nXM1 mid g out b nfet_03v3 L=1u W=1u\n"
    )
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "netlist": "body.spice",
                "models": {"pdk": "gf180mcuC"},
                "monte_carlo": {"n": 4, "seed": 1, "vary": "mismatch", **monte_carlo},
                "analysis": {"kind": "tran", "args": "1n 1u"},
                "measurements": [
                    {"name": "vout", "spice": ".meas tran vout FIND v(out) AT=1u"}
                ],
            }
        )
    )
    return str(request)


def _codes(report):
    top = [d["code"] for d in report.get("diagnostics") or []]
    per_corner = [d["code"] for c in report["corners"] for d in c["diagnostics"]]
    return top + per_corner


@pytest.mark.usefixtures("real_build_identity_git", "bare_name_ngspice_resolution")
def test_run_sim_warns_when_a_mismatch_sweep_never_spread(tmp_path, monkeypatch):
    """The issue's shape: gf180mcu, `vary: "mismatch"`, no `mismatch_scale`,
    and a deck whose every sample reads the same."""
    request = _gf180mcu_mismatch_request(tmp_path)
    _stub_subprocess_run(
        monkeypatch,
        log_text=(
            "  Measurements for Transient Analysis\n\n"
            "vout                =  1.00000e+00\n"
        ),
    )

    report = sim.run_sim(request)

    assert report["measurements"][0]["monte_carlo"]["stddev"] == 0
    assert report["environment"]["monte_carlo"]["family_mismatch"][0]["active"] is True
    assert _codes(report).count("mc_no_spread") == 1
    diag = next(d for d in report["diagnostics"] if d["code"] == "mc_no_spread")
    assert diag["severity"] == "warning"
    assert diag["measurements"] == ["vout"]
    assert diag["mismatch_switch"] == "sw_stat_mismatch"


@pytest.mark.usefixtures("real_build_identity_git", "bare_name_ngspice_resolution")
def test_run_sim_emits_no_warning_once_the_switch_is_set_and_samples_spread(
    tmp_path, monkeypatch
):
    request = _gf180mcu_mismatch_request(tmp_path, mismatch_scale=1)
    _stub_engine_printing_vout_per_sample(monkeypatch, lambda index: 1.0 + 0.01 * index)

    report = sim.run_sim(request)

    assert report["measurements"][0]["monte_carlo"]["stddev"] > 0
    assert "mc_no_spread" not in _codes(report)


def _stub_engine_printing_vout_per_sample(monkeypatch, value_of_sample):
    """A stubbed ngspice that prints `vout` from the sample's own deck, the
    way a real engine would report a value that varies per sample."""
    real_run = subprocess.run

    def fake_run(cmd, capture_output, text, timeout, cwd=None, env=None, **kw):
        if "--version" in cmd:
            return fake_completed(_STUB_VERSION_BANNER)
        if "-o" not in cmd:
            kw.update(capture_output=capture_output, text=text, timeout=timeout)
            return real_run(cmd, cwd=cwd, env=env, **kw)
        deck_text = Path(cmd[2]).read_text()
        sample_index = int(re.search(r"mc_sample_index=(\d+)", deck_text).group(1))
        log_path = cmd[cmd.index("-o") + 1]
        Path(log_path).write_text(
            "  Measurements for Transient Analysis\n\n"
            f"vout                =  {value_of_sample(sample_index):.5e}\n"
        )
        return fake_completed("** ngspice-99\n")

    monkeypatch.setattr(sim.subprocess, "run", fake_run)
