"""`klt sim` ``mismatch_sensitivity`` (issue #10179) on real ngspice: two
separately observable devices in one flat include, at two temperatures,
checked against the untouched circuit and against hand-written reference
netlists that never pass through the code under test.

The bench is the PDK-free, gf180mcu-shaped one in
``helpers/mismatch_sensitivity_fixture.py``; its BSIM4 cards are invented.
"""

from __future__ import annotations

import math

import pytest

from helpers import mismatch_sensitivity_fixture as fx
from helpers.tool_probes import SKIP_NO_NGSPICE
from klayout_tools import sim

pytestmark = SKIP_NO_NGSPICE

_PROBES = [
    {"instance": "xa", "parameter": "delvto"},
    {"instance": "xa", "parameter": "mulu0"},
    {"instance": "xb", "parameter": "mulu0"},
    {"instance": "xc", "parameter": "delvto"},
]

#: A hand-written copy of the PMOS wrapper with one primitive input moved by
#: a literal -- what a +step unit must simulate, written without klt.
_HAND = """\
.subckt pfet_hand d g s b w=1e-5 l=7e-7
m0 d g s b pfet_06v0 l=l w=w nf=1 m=1 delvto={delvto} mulu0={mulu0}
.ends pfet_hand
"""


def _run(root, **build):
    report = sim.run_sim(fx.build(root, **build), backend="local")
    assert report["status"] == "pass", report["corners"][0]["diagnostics"]
    return report


def _hand(root, **inputs):
    report = _run(
        root,
        dut=fx.DUT.replace("pfet_06v0 w=10u", "pfet_hand w=10u"),
        extra=_HAND.format(**inputs),
    )
    return [values["ia"] for values in fx.readings(report).values()]


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    root = tmp_path_factory.mktemp("msens")
    return {
        "untouched": _run(root / "untouched"),
        "varied": _run(root / "varied", extra=fx.HOSTILE),
        # The probed body switches the PDK's random variation on.
        "probed": _run(
            root / "probed",
            block={"measurement": "ia", "probes": _PROBES},
            extra=fx.HOSTILE,
        ),
        "plus_delvto": _hand(root / "hand-vth", delvto="1e-3", mulu0="1"),
        "plus_mulu0": _hand(root / "hand-k", delvto="0", mulu0="1.01"),
    }


def _points(runs):
    return runs["probed"]["mismatch_sensitivity"]["points"]


def test_zero_offset_units_read_what_the_untouched_circuit_reads(runs):
    untouched = list(fx.readings(runs["untouched"]).values())
    probed = fx.readings(runs["probed"])

    assert runs["probed"]["corner_count"] == 2 * (1 + 2 * len(_PROBES))
    assert [point["temperature_c"] for point in _points(runs)] == [27, 85]
    for point, expected in zip(_points(runs), untouched, strict=True):
        assert probed[point["nominal"]["corner_id"]] == expected
        assert point["nominal"]["value"] == expected["ia"]
    # ... although its body asked for random variation, which does move the
    # reading when nothing holds the switches at zero.
    varied = list(fx.readings(runs["varied"]).values())
    assert [values["ib"] for values in varied] != [values["ib"] for values in untouched]


def test_second_device_keeps_its_nominal_input_while_the_first_moves(runs):
    probed = fx.readings(runs["probed"])

    for point in _points(runs):
        nominal = probed[point["nominal"]["corner_id"]]
        for term in point["terms"][:2]:  # the two XA probes
            for side in ("plus", "minus"):
                unit = probed[term[side]["corner_id"]]
                assert unit["ia"] != nominal["ia"]
                assert (unit["ib"], unit["ic"]) == (nominal["ib"], nominal["ic"])
        # And the other way round: moving XB or XC leaves XA's current alone.
        for term in point["terms"][2:]:
            assert term["slope"] == 0.0
            assert probed[term["plus"]["corner_id"]]["ia"] == nominal["ia"]


def test_step_units_match_hand_written_references(runs):
    """Sign and size: the +step unit of each input simulates exactly what a
    hand-edited wrapper with that literal on its primitive simulates. A
    positive mobility step is a primitive multiplier above one."""
    probed = fx.readings(runs["probed"])

    for index, point in enumerate(_points(runs)):
        delvto, mulu0 = point["terms"][:2]
        assert probed[delvto["plus"]["corner_id"]]["ia"] == pytest.approx(
            runs["plus_delvto"][index], rel=1e-6
        )
        assert probed[mulu0["plus"]["corner_id"]]["ia"] == pytest.approx(
            runs["plus_mulu0"][index], rel=1e-6
        )
        # More mobility, more PMOS drain current into the clamp.
        assert mulu0["slope"] > 0
        assert (
            mulu0["plus"]["value"] > point["nominal"]["value"] > mulu0["minus"]["value"]
        )
        assert delvto["slope"] == pytest.approx(
            (delvto["plus"]["value"] - delvto["minus"]["value"]) / 2e-3
        )


def test_sigmas_follow_the_model_and_the_instance_geometry(runs):
    delvto, mulu0, zero, unavailable = runs["probed"]["mismatch_sensitivity"]["probes"]

    assert delvto["sigma"] == pytest.approx(
        fx.expected_sigma("pfet_06v0", "delvto", 10e-6, 1e-6), rel=1e-12
    )
    assert mulu0["sigma"] == pytest.approx(
        fx.expected_sigma("pfet_06v0", "mulu0", 10e-6, 1e-6), rel=1e-12
    )
    assert mulu0["sigma"] > 0
    assert (zero["sigma"], zero["sigma_status"]) == (0.0, "modelled")
    assert (unavailable["sigma"], unavailable["sigma_status"]) == (None, "unavailable")


def test_budget_is_the_quadrature_sum_and_incomplete_without_every_term(runs):
    probed = fx.readings(runs["probed"])
    sigma_vth = fx.expected_sigma("pfet_06v0", "delvto", 10e-6, 1e-6)
    sigma_k = fx.expected_sigma("pfet_06v0", "mulu0", 10e-6, 1e-6)
    subtotals = []

    for point in _points(runs):
        delvto, mulu0, zero, unavailable = point["terms"]
        slopes = [
            (
                probed[term["plus"]["corner_id"]]["ia"]
                - probed[term["minus"]["corner_id"]]["ia"]
            )
            / (2 * term["step"])
            for term in (delvto, mulu0)
        ]
        expected = math.hypot(slopes[0] * sigma_vth, slopes[1] * sigma_k)
        assert expected > 0
        assert point["sigma_of_available_terms"] == pytest.approx(expected, rel=1e-9)
        assert zero["contribution"] == 0.0 and zero["status"] == "ok"
        assert unavailable["status"] == "sigma_unavailable"
        # A requested term has no coefficient: no total is claimed.
        assert point["sigma_total"] is None and point["complete"] is False
        assert [m["instance"] for m in point["missing"]] == ["XC"]
        subtotals.append(point["sigma_of_available_terms"])
    assert subtotals[0] != subtotals[1]
    assert runs["probed"]["mismatch_sensitivity"]["complete"] is False


def test_modelled_zero_is_a_numeric_zero_despite_a_real_slope(tmp_path):
    block = {"measurement": "ib", "probes": [{"instance": "XB", "parameter": "mulu0"}]}
    report = _run(tmp_path, block=block, corners={"process": ["typical"]})
    (point,) = report["mismatch_sensitivity"]["points"]
    (term,) = point["terms"]

    # i(vdb) is the NMOS drain current leaving the clamp: negative, and more
    # negative with more mobility.
    assert term["slope"] < 0
    assert term["contribution"] == 0.0
    assert point["sigma_total"] == 0.0 and point["complete"] is True
