"""``unity_crossing_count`` and the all-crossing margin tokens on
``measurements[].tian`` (issue #11163).

The synthetic tests build the two passes' vectors from a chosen ``T`` (as
``tests/test_sim_tian.py`` does) and compare the margin tokens with
``measurements[].transfer`` reading that same ``T`` from a rawfile.
"""

from __future__ import annotations

import cmath
import json
import math
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_NGSPICE as real_ngspice
from klayout_tools import (
    sim,
    sim_coverage_block,
    sim_measurement_results,
    sim_passes,
    sim_raw,
    sim_tian,
    sim_transfer,
    sim_transfer_meas,
)

_NEW_TOKENS = ("unity_crossing_count", *sim_transfer_meas.MARGIN_METRICS)
_FORMS = ("ratio", "series")
_BODIES = {
    "ratio": {"tv": "v(tv)", "ti": "i(vi)"},
    "series": {"series_injection": {"load_node": "b", "source": "vinj"}},
}


def _spec(metric, form="ratio", *, name="m", limits=None):
    body = {"voltage_pass": "pv", "current_pass": "pi", **_BODIES[form]}
    spec = {"name": name, "tian": {**body, "metric": metric}}
    if limits is not None:
        spec["limits"] = limits
    return spec


def _pass(name, freqs, vector_name, column) -> sim_passes.PassResult:
    points = [[complex(f), v] for f, v in zip(freqs, column, strict=True)]
    data = sim_raw.ComplexRawfile("AC Analysis", ["frequency", vector_name], points)
    return sim_passes.PassResult(name=name, index=0, raw_path="", data=data)


def _passes(freqs, ts, form="ratio"):
    """The two passes whose Tian ratio is ``ts``."""
    if form == "ratio":  # Tv == Ti == x gives T = (x - 1) / 2
        xs = [2 * t + 1 for t in ts]
        return [_pass("pv", freqs, "v(tv)", xs), _pass("pi", freqs, "i(vi)", xs)]
    sums = [1 / (1 + t) for t in ts]  # T = 1/(x + y) - 1
    return [
        _pass("pv", freqs, "v(b)", [-0.4 * s for s in sums]),
        _pass("pi", freqs, "i(vinj)", [0.6 * s - 1 for s in sums]),
    ]


def _grade(specs, **outcomes):
    results, diagnostics, _ = sim_measurement_results._corner_measurement_results(
        {},
        specs,
        analysis={"kind": "ac"},
        log_text="",
        is_xyce=False,
        save_mode="all",
        **outcomes,
    )
    return results, diagnostics


def _run(specs, freqs, ts, form="ratio"):
    tians = sim_tian.extract_corner_tians(specs, _passes(freqs, ts, form))
    return _grade(specs, tians=tians)


def _sweep(per_decade, decades=(1, 6)):
    low, high = decades
    return [
        10 ** (k / per_decade) for k in range(low * per_decade, high * per_decade + 1)
    ]


def _poles(freqs, gain, order):
    return [gain / (1 + 1j * f / 1e3) ** order for f in freqs]


def _conditionally_stable(freqs):
    """Three 0 dB crossings; the last one has the smallest phase margin."""
    ts = []
    for f in freqs:
        x = math.log10(f)
        mag_db = -20.0 * (x - 1.0) + 25.0 * math.exp(-(((x - 2.0) / 0.25) ** 2))
        phase = -100.0 - 35.0 * (1.0 + math.tanh((x - 1.5) / 0.1))
        ts.append(10 ** (mag_db / 20.0) * cmath.exp(1j * math.radians(phase)))
    return ts


# --------------------------------------------------------------------------- #
# Request validation
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("form", _FORMS)
@pytest.mark.parametrize("metric", _NEW_TOKENS)
def test_new_tokens_are_accepted_for_both_injection_forms(metric, form):
    assert sim_tian.validate_form_exclusive(_spec(metric, form)) is True


@pytest.mark.parametrize("metric", _NEW_TOKENS)
def test_new_tokens_refuse_the_peak_only_start_option(metric):
    spec = _spec(metric)
    spec["tian"]["from_hz"] = 10
    with pytest.raises(sim.SimError, match="only accepted with"):
        sim_tian.validate_form_exclusive(spec)


# --------------------------------------------------------------------------- #
# unity_crossing_count
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("form", _FORMS)
def test_no_crossing_is_a_count_of_zero_graded_against_limits(form):
    specs = [
        _spec("unity_crossing_count", form, name="ok", limits={"max": 1}),
        _spec("unity_crossing_count", form, name="bad", limits={"min": 1}),
    ]
    results, diagnostics = _run(specs, [1.0, 2.0, 4.0], [0.5, 0.25, 0.1], form)
    assert [r["value"] for r in results] == [0, 0]
    assert [r["status"] for r in results] == ["pass", "fail"]
    assert [r["margin"] for r in results] == [1, -1]
    assert diagnostics == []
    assert results[0]["tian"]["metric"] == "unity_crossing_count"
    assert "margins" not in results[0]["tian"]


@pytest.mark.parametrize("form", _FORMS)
@pytest.mark.parametrize(
    ("magnitudes", "count"),
    [
        ([4.0, 2.0, 0.5], 1),
        ([0.5, 2.0, 4.0], 1),  # a rising crossing counts too
        ([4.0, 0.5, 2.0, 0.25, 0.1], 3),  # fall, rise, fall
    ],
)
def test_count_is_the_total_of_rising_and_falling_crossings(magnitudes, count, form):
    freqs = [2.0**k for k in range(len(magnitudes))]
    (result,), diagnostics = _run(
        [_spec("unity_crossing_count", form)], freqs, magnitudes, form
    )
    assert (result["value"], result["status"]) == (count, "pass")
    assert diagnostics == []


@pytest.mark.parametrize(
    ("ts", "reason"),
    [
        ([4.0, 1.0, 1.0, 0.5], "zero_db_plateau"),
        ([0.5, 0.0, 0.25], "invalid_samples"),  # T == 0 has no dB magnitude
    ],
)
def test_count_that_cannot_be_established_is_an_error_not_zero(ts, reason):
    freqs = [2.0**k for k in range(len(ts))]
    spec = _spec("unity_crossing_count", limits={"max": 1})
    (result,), (diagnostic,) = _run([spec], freqs, ts)
    assert (result["value"], result["status"]) == (None, "error")
    assert diagnostic["message"].startswith("[tian_metric_unavailable]")
    assert reason in diagnostic["message"]


# --------------------------------------------------------------------------- #
# All-crossing margins: the same values and grading as ``transfer``
# --------------------------------------------------------------------------- #

_FINE = _sweep(100)
_COARSE = _sweep(5)
_SCENARIOS = {
    "stable": (_FINE, _poles(_FINE, 4.0, 3)),
    "unstable": (_FINE, _poles(_FINE, 10.0, 3)),
    "conditionally_stable": (
        _sweep(50, (0, 4)),
        _conditionally_stable(_sweep(50, (0, 4))),
    ),
    "no_phase_crossing": (_FINE, _poles(_FINE, 10.0, 1)),
    "no_unity_crossing": (_FINE, _poles(_FINE, 0.5, 1)),
    "coarse_band": (_COARSE, _poles(_COARSE, 100.0, 1)),
}
_LIMITS = {
    "phase_margin_min_deg": [None, {"min": 5}, {"min": 150}],
    "gain_margin_min_db": [None, {"min": 1}, {"min": 100}],
    "encirclement_count": [None, {"max": 0}],
}


def _write_transfer_rawfile(path: str, freqs, ts) -> None:
    lines = [
        "Title: stub",
        "Plotname: AC Analysis",
        "Flags: complex",
        "No. Variables: 3",
        f"No. Points: {len(freqs)}",
        "Variables:",
        "\t0\tfrequency\tfrequency",
        "\t1\tv(__klt_xfer_0_num)\tvoltage",
        "\t2\tv(__klt_xfer_0_den)\tvoltage",
        "Values:",
    ]
    for i, (f, t) in enumerate(zip(freqs, ts, strict=True)):
        lines += [f" {i}\t{f!r},0.0", f"\t{t.real!r},{t.imag!r}", "\t1.0,0.0"]
    Path(path).write_text("\n".join(lines) + "\n")


@pytest.mark.parametrize("scenario", sorted(_SCENARIOS))
def test_margin_tokens_match_transfer_on_the_same_vector(tmp_path, scenario):
    freqs, ts = _SCENARIOS[scenario]
    cases = [
        (f"{metric}_{i}", metric, limits)
        for metric, choices in _LIMITS.items()
        for i, limits in enumerate(choices)
    ]
    tian_specs = [_spec(m, name=n, limits=lim) for n, m, lim in cases]
    transfer_specs = [
        {
            "name": n,
            "transfer": {"num": "v(out)", "den": "v(in)", "metric": m},
            **({} if lim is None else {"limits": lim}),
        }
        for n, m, lim in cases
    ]
    passes = _passes(freqs, ts)
    # Hand ``transfer`` exactly the T that ``tian`` forms, not the ideal one.
    vector = sim_tian.tian_vector(
        {p.name: p for p in passes}, sim_tian._tuple_key(tian_specs[0])
    )
    assert not isinstance(vector, sim_tian._Failure)
    _write_transfer_rawfile(sim_transfer_meas.rawfile_path(str(tmp_path), 0), *vector)

    expected, expected_diagnostics = _grade(
        transfer_specs,
        transfers=sim_transfer_meas.extract_corner_transfers(
            transfer_specs, str(tmp_path)
        ),
    )
    actual, diagnostics = _grade(
        tian_specs, tians=sim_tian.extract_corner_tians(tian_specs, passes)
    )

    for want, got in zip(expected, actual, strict=True):
        want_detail, got_detail = want.pop("transfer"), got.pop("tian")
        assert got == want
        assert got_detail["margins"] == want_detail["margins"], got["name"]
        assert got_detail["verdict"] == want_detail["verdict"], got["name"]
    assert diagnostics == json.loads(
        json.dumps(expected_diagnostics).replace("[transfer_", "[tian_")
    )


def _by_name(scenario):
    specs = [
        _spec(metric, name=f"{metric}_{i}", limits=limits)
        for metric, choices in _LIMITS.items()
        for i, limits in enumerate(choices)
    ]
    results, diagnostics = _run(specs, *_SCENARIOS[scenario])
    return {r["name"]: r for r in results}, diagnostics


def test_minimum_margin_is_taken_over_every_crossing():
    results, _ = _by_name("conditionally_stable")
    entry = results["phase_margin_min_deg_0"]
    assert entry["value"] == pytest.approx(10.0, abs=1.0)
    assert len(entry["tian"]["margins"]["phase_margins"]) == 3


def test_vacuous_pass_and_report_only_unavailable():
    results, diagnostics = _by_name("no_phase_crossing")
    for name in ("gain_margin_min_db_1", "gain_margin_min_db_2"):
        assert (results[name]["value"], results[name]["status"]) == (None, "pass")
        assert results[name]["tian"]["verdict"] == "pass"
    report_only = results["gain_margin_min_db_0"]
    assert report_only["status"] == "error"
    assert "margins" in report_only["tian"]
    (diagnostic,) = diagnostics
    assert diagnostic["message"].startswith("[tian_metric_unavailable]")
    assert results["encirclement_count_1"]["value"] == 0


def test_ambiguous_band_never_passes_and_coverage_names_the_reason():
    spec = _spec("phase_margin_min_deg", limits={"min": 45})
    enc = _spec("encirclement_count", name="enc", limits={"max": 0})
    results, diagnostics = _run([spec, enc], *_SCENARIOS["coarse_band"])

    assert [r["status"] for r in results] == ["inconclusive", "inconclusive"]
    assert results[0]["value"] > 45  # would otherwise pass
    assert results[0]["tian"]["verdict"] == "ambiguous"
    assert results[1]["value"] is None
    assert results[1]["tian"]["margins"]["encirclement"] == "indeterminate"
    assert [d["code"] for d in diagnostics] == ["margin_ambiguous"] * 2

    corner = {"corner_id": "tt", "measurements": results}
    _, skipped, _ = sim_coverage_block._measurement_coverage(spec, corner, 0)
    assert [s["reason"] for s in skipped] == ["margin_ambiguous"]


def test_margin_entry_on_a_missing_pass_is_an_ordinary_tian_error():
    spec = _spec("phase_margin_min_deg", limits={"min": 45})
    tians = sim_tian.extract_corner_tians([spec], [])
    (result,), (diagnostic,) = _grade([spec], tians=tians)
    assert (result["value"], result["status"]) == (None, "error")
    assert "tian" not in result
    assert diagnostic["message"].startswith("[tian_pass_missing]")


def test_margin_reduction_runs_only_on_demand_and_once_per_vector(monkeypatch):
    calls = []
    real = sim_transfer.analyze_margins
    monkeypatch.setattr(
        sim_transfer,
        "analyze_margins",
        lambda *a, **k: calls.append(1) or real(*a, **k),
    )
    freqs, ts = _SCENARIOS["stable"]
    _run([_spec("unity_crossing_count")], freqs, ts)
    assert calls == []
    _run([_spec(m, name=m) for m in sim_transfer_meas.MARGIN_METRICS], freqs, ts)
    assert calls == [1]


# --------------------------------------------------------------------------- #
# Integration through klt sim
# --------------------------------------------------------------------------- #


@real_ngspice
@pytest.mark.usefixtures("real_build_identity_git")
def test_real_ngspice_count_and_margins(tmp_path):
    """A single-pole loop: one 0 dB crossing, -180 degrees never reached."""
    (tmp_path / "body.spice").write_text(
        "VA a 0 DC 0 AC 0\n"
        "VB b 0 DC 0 AC 0\n"
        "R1 a o 1000\n"
        "R2 b o 2000\n"
        "R3 o 0 1000\n"
        "C1 o 0 1e-7\n"
        "E1 tvn 0 o 0 1000\n"
        "E2 tin 0 o 0 1000\n"
    )
    tian = {
        "voltage_pass": "inj_v",
        "current_pass": "inj_i",
        "tv": "v(tvn)",
        "ti": "v(tin)",
    }
    limits = {
        "unity_crossing_count": {"min": 1, "max": 1},
        "phase_margin_min_deg": {"min": 45},
        "gain_margin_min_db": {"min": 6},
        "encirclement_count": {"max": 0},
    }
    request = {
        "netlist": "body.spice",
        "analysis": {
            "kind": "ac",
            "args": "dec 50 10 1e7",
            "passes": [
                {
                    "name": f"inj_{key}",
                    "alter": [
                        {"target": "VA", "value": int(key == "v")},
                        {"target": "VB", "value": int(key == "i")},
                    ],
                }
                for key in ("v", "i")
            ],
        },
        "measurements": [
            {"name": m, "tian": {**tian, "metric": m}, "limits": limits[m]}
            for m in _NEW_TOKENS
        ],
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))

    report = sim.run_sim(str(path))

    (corner,) = report["corners"]
    by_name = {m["name"]: m for m in corner["measurements"]}
    assert [by_name[m]["status"] for m in _NEW_TOKENS] == ["pass"] * 4
    assert by_name["unity_crossing_count"]["value"] == 1
    assert by_name["phase_margin_min_deg"]["value"] > 45
    assert by_name["gain_margin_min_db"]["value"] is None
    assert by_name["encirclement_count"]["value"] == 0
    assert by_name["encirclement_count"]["tian"]["verdict"] == "pass"
    assert corner["status"] == "pass"
