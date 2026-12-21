"""`klt sim` ``mismatch_sensitivity`` (issue #10179): deterministic
per-instance mismatch slopes and model-scaled contributions, end to end
against a linear stand-in engine -- no simulator needed. The same bench runs
on real ngspice in ``test_sim_mismatch_sensitivity_ngspice.py``.
"""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from helpers import mismatch_sensitivity_fixture as fx
from klayout_tools import sim

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

_PROBES = [
    {"instance": "xa", "parameter": "delvto"},
    {"instance": "xa", "parameter": "mulu0"},
    {"instance": "XB", "parameter": "mulu0"},
]
_OFFSETS = ["klt_msens_xa_delvto", "klt_msens_xa_mulu0", "klt_msens_xb_mulu0"]


def _run(tmp_path, monkeypatch, measurement="ia", probes=None, **build):
    decks: list[dict] = []
    fx.linear_engine(monkeypatch, decks, drop=build.pop("drop", None))
    block = {"measurement": measurement, "probes": probes or _PROBES}
    report = sim.run_sim(fx.build(tmp_path, block=block, **build), backend="local")
    return report, decks


def _term(point, instance, parameter):
    return next(
        t
        for t in point["terms"]
        if (t["instance"], t["parameter"]) == (instance, parameter)
    )


def test_each_point_runs_its_nominal_and_one_input_at_a_time(tmp_path, monkeypatch):
    """Two PVT points x (nominal + a +/- pair per probe), each unit moving at
    most one primitive input, all from the caller's own files."""
    report, decks = _run(tmp_path, monkeypatch)
    result = report["mismatch_sensitivity"]

    assert report["status"] == "pass"
    assert report["corner_count"] == len(decks) == 2 * (1 + 2 * len(_PROBES))
    for deck in decks:
        assert sorted(deck["offsets"]) == sorted(_OFFSETS)
        assert sum(1 for value in deck["offsets"].values() if value) <= 1
        assert Path(deck["netlist"]).name == "netlist.mismatch-sensitivity.cir"
    moved = sorted(
        (deck["temperature"], name, value)
        for deck in decks
        for name, value in deck["offsets"].items()
        if value
    )
    assert moved == sorted(
        (temperature, name, sign * step)
        for temperature in (27, 85)
        for name, step in zip(_OFFSETS, (1e-3, 1e-2, 1e-2), strict=True)
        for sign in (1, -1)
    )
    # The caller's files are read, never written.
    assert (tmp_path / "tb.spice").read_text() == fx.TB.format(extra="")
    assert (tmp_path / "dut.spice").read_text() == fx.DUT
    assert result["method"] == "central_difference"
    assert result["pdk_family"] == "gf180mcu"
    assert result["random_variation"] == {"sw_stat_global": 0, "sw_stat_mismatch": 0}
    assert [point["temperature_c"] for point in result["points"]] == [27, 85]
    assert result["complete"] is True


def test_probe_rows_identify_the_instance_input_step_and_units(tmp_path, monkeypatch):
    report, _decks = _run(tmp_path, monkeypatch)
    delvto, mulu0, other = report["mismatch_sensitivity"]["probes"]

    assert (delvto["instance"], delvto["parameter"]) == ("XA", "delvto")
    assert (delvto["units"], delvto["nominal"], delvto["step"]) == ("V", 0.0, 1e-3)
    assert (mulu0["units"], mulu0["nominal"], mulu0["step"]) == ("1", 1.0, 1e-2)
    assert delvto["model"] == "pfet_06v0" and other["model"] == "nfet_06v0"
    assert delvto["param"] == "klt_msens_xa_delvto"
    # A file outside any repository is never reported by absolute path.
    assert delvto["source"] == {"path": None, "scope": "external"}
    assert (delvto["source_line"], other["source_line"]) == (2, 3)
    assert delvto["instance_line"] == (
        "XA da ga vdd vdd klt_msens_pfet_06v0 w=10u l=1u "
        "klt_delvto={klt_msens_xa_delvto} klt_mulu0={klt_msens_xa_mulu0}"
    )
    assert other["instance"] == "XB"


def test_generated_copy_wires_offsets_and_pins_random_variation_off(
    tmp_path, monkeypatch
):
    """The copy that runs: instances re-pointed, wrapper copies and offset
    parameters appended, the variation switches redefined last so a body
    that switches them on still simulates with none."""
    report, decks = _run(tmp_path, monkeypatch, extra=fx.HOSTILE)
    top = Path(decks[0]["netlist"])
    text = top.read_text()
    cards = report["mismatch_sensitivity"]["generated_cards"]

    assert text.rstrip().split("\n")[-len(cards) :] == cards
    assert cards[-2:] == [".param sw_stat_global=0", ".param sw_stat_mismatch=0"]
    assert text.index(fx.HOSTILE) < text.index(".param sw_stat_mismatch=0")
    assert [c for c in cards if c.startswith(".param klt_msens_")] == [
        f".param {name}=0" for name in _OFFSETS
    ]
    primitive = next(
        c for c in cards if c.startswith("m0 d g s b pfet_06v0 ") and "klt_" in c
    )
    # A positive mobility step raises the primitive multiplier.
    assert "delvto='klt_delvto'" in primitive and "mulu0='1+klt_mulu0'" in primitive
    assert "sw_stat_mismatch" not in primitive
    include = next(line for line in text.split("\n") if line.startswith(".include"))
    fragment = (top.parent / include.split()[1].strip('"')).read_text()
    assert "XA da ga vdd vdd klt_msens_pfet_06v0 w=10u l=1u" in fragment
    # The continuation run and its comment survive the rewrite.
    assert "$ the second device" in fragment
    assert "XC dc gc 0 0 nfet_06v0_nvt w=10u l=2u" in fragment


def test_zero_offset_unit_reads_what_the_untouched_circuit_reads(tmp_path, monkeypatch):
    decks: list[dict] = []
    fx.linear_engine(monkeypatch, decks)
    plain = sim.run_sim(fx.build(tmp_path / "plain"), backend="local")
    untouched = [values["ia"] for values in fx.readings(plain).values()]

    report, _ = _run(tmp_path / "probed", monkeypatch)
    points = report["mismatch_sensitivity"]["points"]

    assert [point["nominal"]["value"] for point in points] == untouched
    by_id = fx.readings(report)
    for point in points:
        assert by_id[point["nominal"]["corner_id"]]["ia"] == point["nominal"]["value"]
        assert point["nominal"]["corner_id"].startswith(point["corner_id"])


def test_slopes_are_signed_central_differences_of_the_raw_readings(
    tmp_path, monkeypatch
):
    report, _ = _run(tmp_path, monkeypatch)
    by_id = fx.readings(report)

    for point in report["mismatch_sensitivity"]["points"]:
        _, slopes = fx.LINEAR[point["temperature_c"]]["ia"]
        for term, step in zip(point["terms"], (1e-3, 1e-2, 1e-2), strict=True):
            plus = by_id[term["plus"]["corner_id"]]["ia"]
            minus = by_id[term["minus"]["corner_id"]]["ia"]
            assert term["slope"] == pytest.approx((plus - minus) / (2 * step))
            assert term["status"] == "ok"
        assert _term(point, "XA", "delvto")["slope"] == pytest.approx(
            slopes["klt_msens_xa_delvto"], rel=1e-9
        )
        assert _term(point, "XA", "mulu0")["slope"] == pytest.approx(
            slopes["klt_msens_xa_mulu0"], rel=1e-9
        )
        assert _term(point, "XB", "mulu0")["slope"] == 0.0


def test_perturbing_one_device_leaves_the_other_at_its_nominal_input(
    tmp_path, monkeypatch
):
    report, decks = _run(tmp_path, monkeypatch)
    by_id = fx.readings(report)

    for point in report["mismatch_sensitivity"]["points"]:
        nominal_ib = by_id[point["nominal"]["corner_id"]]["ib"]
        for parameter in ("delvto", "mulu0"):
            term = _term(point, "XA", parameter)
            for side in ("plus", "minus"):
                unit = term[side]["corner_id"]
                assert "klt_msens_xb_mulu0=0" in unit
                assert by_id[unit]["ib"] == nominal_ib
                assert by_id[unit]["ia"] != point["nominal"]["value"]
    for deck in decks:
        if (
            deck["offsets"]["klt_msens_xa_delvto"]
            or deck["offsets"]["klt_msens_xa_mulu0"]
        ):
            assert deck["offsets"]["klt_msens_xb_mulu0"] == 0.0


def test_sigma_comes_from_the_selected_model_and_instance_geometry(
    tmp_path, monkeypatch
):
    report, _ = _run(tmp_path, monkeypatch)
    delvto, mulu0, zero = report["mismatch_sensitivity"]["probes"]

    assert delvto["sigma"] == pytest.approx(
        fx.expected_sigma("pfet_06v0", "delvto", 10e-6, 1e-6), rel=1e-12
    )
    # The nonzero 6 V PMOS mobility term.
    assert mulu0["sigma"] == pytest.approx(
        fx.expected_sigma("pfet_06v0", "mulu0", 10e-6, 1e-6), rel=1e-12
    )
    assert mulu0["sigma"] > 0 and mulu0["sigma_status"] == "modelled"
    assert mulu0["sigma_model"]["draw"] == "mis_k"
    assert mulu0["sigma_model"]["inputs"]["par_k"] == fx.COEFFICIENTS["pfet_06v0"][1]
    assert mulu0["sigma_model"]["inputs"]["w"] == pytest.approx(10e-6)
    # The 6 V NMOS mobility coefficient is an explicit zero in the model.
    assert zero["sigma"] == 0.0 and zero["sigma_status"] == "modelled"


def test_sigma_scales_with_instance_geometry(tmp_path, monkeypatch):
    wide = fx.DUT.replace("pfet_06v0 w=10u l=1u", "pfet_06v0 w=40u l=2u par=2")
    small, _ = _run(tmp_path / "small", monkeypatch)
    large, _ = _run(tmp_path / "large", monkeypatch, dut=wide)
    small_sigma = small["mismatch_sensitivity"]["probes"][1]["sigma"]
    large_sigma = large["mismatch_sensitivity"]["probes"][1]["sigma"]

    assert large_sigma == pytest.approx(
        fx.expected_sigma("pfet_06v0", "mulu0", 40e-6, 2e-6, par=2), rel=1e-12
    )
    assert large_sigma < small_sigma / 4


def test_contributions_combine_in_quadrature_within_a_point(tmp_path, monkeypatch):
    report, _ = _run(tmp_path, monkeypatch)
    by_id = fx.readings(report)
    sigma_vth = fx.expected_sigma("pfet_06v0", "delvto", 10e-6, 1e-6)
    sigma_k = fx.expected_sigma("pfet_06v0", "mulu0", 10e-6, 1e-6)
    totals = []

    for point in report["mismatch_sensitivity"]["points"]:
        vth, mob, zero = point["terms"]
        slope_vth = (
            by_id[vth["plus"]["corner_id"]]["ia"]
            - by_id[vth["minus"]["corner_id"]]["ia"]
        ) / 2e-3
        slope_k = (
            by_id[mob["plus"]["corner_id"]]["ia"]
            - by_id[mob["minus"]["corner_id"]]["ia"]
        ) / 2e-2
        assert vth["contribution"] == pytest.approx(abs(slope_vth) * sigma_vth)
        assert mob["contribution"] == pytest.approx(abs(slope_k) * sigma_k)
        assert zero["contribution"] == 0.0
        expected = math.hypot(slope_vth * sigma_vth, slope_k * sigma_k)
        assert point["sigma_total"] == pytest.approx(expected, rel=1e-9)
        assert point["sigma_of_available_terms"] == point["sigma_total"]
        assert point["complete"] is True and point["missing"] == []
        totals.append(point["sigma_total"])
    # Each PVT point is its own budget.
    assert totals[0] != totals[1]


def test_modelled_zero_gives_a_numeric_zero_even_with_a_nonzero_slope(
    tmp_path, monkeypatch
):
    report, _ = _run(tmp_path, monkeypatch, measurement="ib")

    for point in report["mismatch_sensitivity"]["points"]:
        term = _term(point, "XB", "mulu0")
        assert term["slope"] == pytest.approx(
            fx.LINEAR[point["temperature_c"]]["ib"][1]["klt_msens_xb_mulu0"], rel=1e-9
        )
        assert term["slope"] < 0
        assert term["sigma"] == 0.0
        assert term["contribution"] == 0.0 and term["status"] == "ok"
        assert point["sigma_total"] == 0.0 and point["complete"] is True


def test_unavailable_coefficient_is_identified_and_leaves_the_budget_incomplete(
    tmp_path, monkeypatch
):
    probes = [
        {"instance": "xa", "parameter": "delvto"},
        {"instance": "xc", "parameter": "delvto", "step": 2e-3},
    ]
    report, decks = _run(tmp_path, monkeypatch, measurement="ic", probes=probes)
    result = report["mismatch_sensitivity"]
    probe = result["probes"][1]

    assert probe["sigma"] is None and probe["sigma_status"] == "unavailable"
    assert "passes no delvto to its primitive" in probe["sigma_reason"]
    assert {abs(d["offsets"]["klt_msens_xc_delvto"]) for d in decks} == {0.0, 2e-3}
    assert result["complete"] is False
    for point in result["points"]:
        term = _term(point, "XC", "delvto")
        # The slope is still measured; only the model-scaled part is missing.
        assert term["slope"] == pytest.approx(
            fx.LINEAR[point["temperature_c"]]["ic"][1]["klt_msens_xc_delvto"], rel=1e-9
        )
        assert term["status"] == "sigma_unavailable"
        assert term["contribution"] is None
        assert point["complete"] is False and point["sigma_total"] is None
        assert point["sigma_of_available_terms"] == 0.0
        assert point["missing"] == [
            {"instance": "XC", "parameter": "delvto", "reason": probe["sigma_reason"]}
        ]


def test_failed_reading_marks_only_its_own_point_incomplete(tmp_path, monkeypatch):
    def drop(temperature, offsets):
        failing = temperature == 85 and offsets["klt_msens_xa_delvto"] > 0
        return "ia" if failing else None

    report, _ = _run(tmp_path, monkeypatch, drop=drop)
    cool, hot = report["mismatch_sensitivity"]["points"]

    assert cool["complete"] is True and cool["sigma_total"] is not None
    term = _term(hot, "XA", "delvto")
    assert term["status"] == "failed_reading"
    assert term["plus"]["value"] is None and term["minus"]["value"] is not None
    assert term["slope"] is None and term["contribution"] is None
    assert term["plus"]["corner_id"] in term["reason"]
    assert hot["complete"] is False and hot["sigma_total"] is None
    assert hot["sigma_of_available_terms"] == _term(hot, "XA", "mulu0")["contribution"]
    assert [m["parameter"] for m in hot["missing"]] == ["delvto"]
    assert report["mismatch_sensitivity"]["complete"] is False


def test_failed_nominal_reading_is_reported_as_missing(tmp_path, monkeypatch):
    def drop(temperature, offsets):
        return "ia" if temperature == 27 and not any(offsets.values()) else None

    report, _ = _run(tmp_path, monkeypatch, drop=drop)
    cool, hot = report["mismatch_sensitivity"]["points"]

    assert cool["nominal"]["value"] is None
    assert cool["missing"][0]["term"] == "nominal"
    assert cool["complete"] is False and hot["complete"] is True
    # The slopes around a failed nominal are still what the +/- units gave.
    assert all(term["status"] == "ok" for term in cool["terms"])


def test_request_without_the_block_is_unchanged(tmp_path, monkeypatch):
    decks: list[dict] = []
    fx.linear_engine(monkeypatch, decks)
    report = sim.run_sim(fx.build(tmp_path), backend="local")

    assert "mismatch_sensitivity" not in report
    assert report["corner_count"] == 2
    assert all(Path(deck["netlist"]).name == "tb.spice" for deck in decks)


def test_user_params_axis_is_kept_under_each_probe_unit(tmp_path, monkeypatch):
    """A caller's own ``corners.params`` axis multiplies the PVT points; the
    probe offsets ride alongside it in every unit."""
    corners = {
        "process": ["typical"],
        "temperature_c": [27],
        "params": {"vref": [1.0, 1.2]},
    }
    report, decks = _run(
        tmp_path, monkeypatch, corners=corners, extra=".param vref=1.0"
    )
    points = report["mismatch_sensitivity"]["points"]

    assert [point["params"] for point in points] == [{"vref": 1.0}, {"vref": 1.2}]
    assert len(decks) == 2 * (1 + 2 * len(_PROBES))
    assert all("vref" in deck["offsets"] for deck in decks)


def test_local_parallel_backend_gives_the_same_budget(tmp_path, monkeypatch):
    serial, _ = _run(tmp_path / "serial", monkeypatch)
    decks: list[dict] = []
    fx.linear_engine(monkeypatch, decks)
    block = {"measurement": "ia", "probes": _PROBES}
    parallel = sim.run_sim(
        fx.build(tmp_path / "parallel", block=block),
        backend="local-parallel",
        max_workers=2,
    )

    assert len(decks) == 2 * (1 + 2 * len(_PROBES))
    assert (
        parallel["mismatch_sensitivity"]["points"]
        == serial["mismatch_sensitivity"]["points"]
    )


def test_dry_run_plans_every_unit_without_running_one(tmp_path, monkeypatch):
    decks: list[dict] = []
    fx.linear_engine(monkeypatch, decks)
    block = {"measurement": "ia", "probes": _PROBES}
    plan = sim.run_sim(fx.build(tmp_path, block=block), backend="local", dry_run=True)

    assert plan["unit_count"] == 2 * (1 + 2 * len(_PROBES))
    assert decks == []
