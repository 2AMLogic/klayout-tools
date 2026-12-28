"""`klt sim` ``mismatch_sensitivity`` (issue #10179): reading a device
wrapper out of the selected model, the probe copy generated from it, the
one-device sigma it resolves, and the per-point budget reduction.
"""

from __future__ import annotations

import math
from types import SimpleNamespace

import pytest

from helpers import mismatch_sensitivity_fixture as fx
from klayout_tools import sim_mismatch_sensitivity_budget as budget
from klayout_tools import sim_mismatch_sensitivity_model as model


def _library(tmp_path, text=fx.LIB):
    path = tmp_path / "sm141064.ngspice"
    path.write_text(text, encoding="utf-8")
    return str(path)


def _wrapper(tmp_path, name="pfet_06v0", text=fx.LIB):
    found = model.read_wrappers(
        None, None, [[(_library(tmp_path, text), "typical")]], {name}
    )
    return model.parse_wrapper(name, found[name])


def _custom(body: str, formals: str = "w=1e-5 l=1e-6") -> model.Wrapper:
    lines = [f".subckt dev d g s b {formals}", *body.strip().split("\n"), ".ends dev"]
    return model.parse_wrapper("dev", lines)


def test_wrapper_is_read_from_the_section_the_corner_selects(tmp_path):
    library = _library(tmp_path)

    found = model.read_wrappers(
        None, None, [[(library, "typical")]], {"pfet_06v0", "absent"}
    )
    assert sorted(found) == ["pfet_06v0"]
    assert found["pfet_06v0"][0].startswith(".subckt pfet_06v0 d g s b")
    assert found["pfet_06v0"][-1] == ".ends pfet_06v0"
    # Continuation lines arrive folded: one logical primitive line.
    assert sum(line.startswith("m0 ") for line in found["pfet_06v0"]) == 1
    # A section that does not pull the wrappers in does not define them.
    assert (
        model.read_wrappers(None, None, [[(library, "nowhere")]], {"pfet_06v0"}) == {}
    )


def test_nested_subckt_is_not_mistaken_for_the_wanted_wrapper(tmp_path):
    text = (
        ".lib typical\n.subckt outer a b\n.subckt pfet_06v0 d g s b\n"
        "m0 d g s b p\n.ends pfet_06v0\nx1 a b a a pfet_06v0\n.ends outer\n"
        "* a comment line\n\n.endl typical\n"
    )
    assert (
        model.read_wrappers(
            None, None, [[(_library(tmp_path, text), "typical")]], {"pfet_06v0"}
        )
        == {}
    )


def test_wrapper_parse_separates_formals_body_params_and_the_primitive(tmp_path):
    wrapper = _wrapper(tmp_path)

    assert wrapper.formals["w"] == "1e-5" and wrapper.formals["par"] == "1"
    assert wrapper.body_params["par_k"] == str(fx.COEFFICIENTS["pfet_06v0"][1])
    assert wrapper.body_params["mis_k"] == "'agauss(0,var_k,1)'"
    assert wrapper.primitive[:6] == ["m0", "d", "g", "s", "b", "pfet_06v0"]
    assert model.generated_name(wrapper) == "klt_msens_pfet_06v0"


def test_generated_copy_drives_the_primitive_from_its_offset_formals(tmp_path):
    wrapper = _wrapper(tmp_path)
    lines = model.generated_lines(wrapper)

    assert lines[0] == (
        ".subckt klt_msens_pfet_06v0 d g s b w=1e-5 l=7e-7 nf=1 m=1 par=1 "
        "klt_delvto=0 klt_mulu0=0"
    )
    assert lines[-1] == ".ends klt_msens_pfet_06v0"
    assert lines[1:-2] == wrapper.lines[1:-2]
    assert lines[-2] == (
        "m0 d g s b pfet_06v0 l=l m=m nf=nf w=w delvto='klt_delvto' mulu0='1+klt_mulu0'"
    )


def test_generated_copy_adds_the_inputs_a_wrapper_never_passed(tmp_path):
    lines = model.generated_lines(_wrapper(tmp_path, "nfet_06v0_nvt"))

    assert lines[1] == (
        "m0 d g s b nfet_06v0_nvt l=l m=m nf=nf w=w delvto='klt_delvto' "
        "mulu0='1+klt_mulu0'"
    )


@pytest.mark.parametrize(
    "body",
    ["r1 d s 1k", "m0 d g s b p\nm1 d g s b p", ".param a=1"],
)
def test_only_a_single_mos_wrapper_is_accepted(body):
    with pytest.raises(model.ModelError, match="not a single-MOS device wrapper"):
        _custom(body)


@pytest.mark.parametrize(
    ("settings", "device", "parameter", "geometry"),
    [
        ("w=10u l=1u", "pfet_06v0", "mulu0", (10e-6, 1e-6, 1)),
        ("w=10u l=1u", "pfet_06v0", "delvto", (10e-6, 1e-6, 1)),
        ("W=20e-6 L=2e-6 par=2", "pfet_06v0", "mulu0", (20e-6, 2e-6, 2)),
        # Defaults of the wrapper's own formals when the instance sets none.
        ("", "nfet_06v0", "delvto", (1e-5, 7e-7, 1)),
    ],
)
def test_sigma_matches_an_independent_evaluation_of_the_wrapper(
    tmp_path, settings, device, parameter, geometry
):
    w, length, par = geometry
    instance = ["XA", "d", "g", "s", "b", device, *settings.split()]
    result = model.resolve_sigma(_wrapper(tmp_path, device), parameter, instance)

    assert result["sigma_status"] == "modelled"
    assert result["sigma"] == pytest.approx(
        fx.expected_sigma(device, parameter, w, length, par), rel=1e-12
    )
    assert result["sigma_model"]["sigma_level"] == 1.0
    assert result["sigma_model"]["variation"] == (
        "var_k" if parameter == "mulu0" else "var_vth"
    )


def test_sigma_scales_as_one_over_root_area(tmp_path):
    wrapper = _wrapper(tmp_path)
    _, _, par_l, par_w = fx.COEFFICIENTS["pfet_06v0"]

    def sigma(w, length):
        tokens = ["XA", "d", "g", "s", "b", "pfet_06v0", f"w={w!r}", f"l={length!r}"]
        return model.resolve_sigma(wrapper, "mulu0", tokens)["sigma"]

    base = sigma(10e-6, 1e-6)
    # Four times the effective area: half the sigma.
    quadrupled = sigma(4 * (10e-6 - par_w) + par_w, 1e-6)
    assert quadrupled == pytest.approx(base / 2, rel=1e-12)


def test_explicit_zero_coefficient_is_a_modelled_zero(tmp_path):
    result = model.resolve_sigma(
        _wrapper(tmp_path, "nfet_06v0"),
        "mulu0",
        ["XB", "d", "g", "s", "b", "nfet_06v0"],
    )

    assert result["sigma"] == 0.0 and result["sigma_status"] == "modelled"
    assert result["sigma_model"]["inputs"]["par_k"] == 0.0


_TERMS = """\
.param var='2e-3'
.param draw='agauss(0, var, 2)'
"""


@pytest.mark.parametrize(
    ("primitive", "parameter", "expected"),
    [
        ("delvto='draw*sw_stat_mismatch'", "delvto", 1e-3),
        ("delvto='sw_stat_mismatch * draw'", "delvto", 1e-3),
        ("mulu0='1+draw*sw_stat_mismatch'", "mulu0", 1e-3),
        ("mulu0={1 - sw_stat_mismatch*draw}", "mulu0", 1e-3),
    ],
)
def test_sigma_is_the_variation_over_the_sigma_level(primitive, parameter, expected):
    wrapper = _custom(f"{_TERMS}m0 d g s b p {primitive}")
    result = model.resolve_sigma(wrapper, parameter, ["X1", "d", "g", "s", "b", "dev"])

    assert result["sigma"] == pytest.approx(expected)
    assert result["sigma_model"] == {
        "draw": "draw",
        "variation": "var",
        "sigma_level": 2.0,
        "inputs": {"var": 2e-3},
    }


_X1 = ["X1", "d", "g", "s", "b", "dev"]


@pytest.mark.parametrize(
    ("primitive", "parameter", "reason"),
    [
        ("", "delvto", "passes no delvto to its primitive"),
        ("delvto='2*draw*sw_stat_mismatch'", "delvto", "is not the '<draw>"),
        ("delvto='1-draw*sw_stat_mismatch'", "delvto", "is not the '<draw>"),
        ("mulu0='draw*sw_stat_mismatch'", "mulu0", "is not the '<draw>"),
        ("delvto='gone*sw_stat_mismatch'", "delvto", "never defines the draw"),
    ],
)
def test_unread_primitive_term_is_unavailable_with_its_reason(
    primitive, parameter, reason
):
    wrapper = _custom(f"{_TERMS}m0 d g s b p {primitive}")
    result = model.resolve_sigma(wrapper, parameter, _X1)

    assert result["sigma"] is None and result["sigma_status"] == "unavailable"
    assert reason in result["sigma_reason"]
    assert "sigma_model" not in result


@pytest.mark.parametrize(
    ("draw", "reason"),
    [
        ("gauss(0,1,1)", "is not an 'agauss"),
        ("agauss(0.1,1,1)", "is not an 'agauss"),
        ("agauss(0,1,0)", "zero sigma level"),
        ("agauss(0,1e-6/sqrt(w-1e-5),1)", "could not be evaluated"),
        ("agauss(0,sqrt(1,2),1)", "could not be evaluated"),
        ("agauss(0,nowhere,1)", "defines no parameter 'nowhere'"),
        ("agauss(0,loop_a,1)", "defined in terms of itself"),
        ("agauss(0,w>1?1:2,1)", "is not plain arithmetic"),
        ("agauss(0,limit(w),1)", "construct klt does not evaluate"),
        ("agauss(0,sqrt(w)(1),1)", "construct klt does not evaluate"),
        ("agauss(0,1e308*1e308,1)", "is not finite"),
    ],
)
def test_unreadable_draw_is_unavailable_with_its_reason(draw, reason):
    wrapper = _custom(
        ".param loop_a='loop_b+1'\n.param loop_b='loop_a+1'\n"
        f".param draw='{draw}'\nm0 d g s b p delvto='draw*sw_stat_mismatch'"
    )
    result = model.resolve_sigma(wrapper, "delvto", _X1)

    assert result["sigma"] is None and result["sigma_status"] == "unavailable"
    assert reason in result["sigma_reason"]


def test_geometry_klt_cannot_read_from_the_instance_is_unavailable(tmp_path):
    tokens = ["XA", "d", "g", "s", "b", "pfet_06v0", "w={wp}", "l=1u"]
    result = model.resolve_sigma(_wrapper(tmp_path), "mulu0", tokens)

    assert result["sigma_status"] == "unavailable"
    assert (
        "the instance sets w={wp}, which is not a numeric literal"
        in (result["sigma_reason"])
    )


@pytest.mark.parametrize(
    ("expression", "value"),
    [
        ("2^3", 8.0),
        ("-w + +l", -9e-6),
        ("pow(2, 3) + abs(-1)", 9.0),
        ("'0.5 * (w - l) / l'", 4.5),
        ("{sqrt(4)}", 2.0),
    ],
)
def test_wrapper_arithmetic_is_evaluated_with_spice_operators(expression, value):
    scope = model._Scope(_custom("m0 d g s b p"), {})

    assert scope.evaluate(expression) == pytest.approx(value)


def test_instance_value_beats_body_param_beats_formal_default():
    wrapper = _custom(".param l=3e-6\nm0 d g s b p", formals="w=1e-5 l=1e-6 k=2")
    scope = model._Scope(wrapper, {"w": "4u"})

    assert scope.value("w") == pytest.approx(4e-6)
    assert scope.value("l") == 3e-6
    assert scope.value("k") == 2.0
    assert scope.inputs == {"w": pytest.approx(4e-6), "l": 3e-6, "k": 2.0}


def _plan(sigmas):
    probes = [
        {"instance": f"X{k}", "parameter": "delvto", "step": 1e-3, "sigma": sigma,
         "sigma_reason": "no coefficient"}
        for k, sigma in enumerate(sigmas)
    ]  # fmt: skip
    units = {(None, 0): "p/nom"}
    for k in range(len(sigmas)):
        units[(k, 1)] = f"p/{k}+"
        units[(k, -1)] = f"p/{k}-"
    base = {"corner_id": "p", "process": "typical", "temperature_c": 27, "units": units}
    return SimpleNamespace(measurement="i", probes=probes, bases=[base])


def _corner(corner_id, value, status="pass"):
    return {
        "corner_id": corner_id,
        "status": status,
        "measurements": [
            {"name": "other", "value": 1.0},
            {"name": "i", "value": value},
        ],
    }


def test_budget_combines_available_terms_in_quadrature():
    corners = [
        _corner("p/nom", 1.0),
        _corner("p/0+", 1.003),
        _corner("p/0-", 0.997),
        _corner("p/1+", 0.996),
        _corner("p/1-", 1.004),
    ]
    (point,) = budget.reduce(_plan([2e-3, 1e-3]), corners)["points"]

    assert [term["slope"] for term in point["terms"]] == pytest.approx([3.0, -4.0])
    assert [term["contribution"] for term in point["terms"]] == pytest.approx(
        [6e-3, 4e-3]
    )
    assert point["sigma_total"] == pytest.approx(math.hypot(6e-3, 4e-3))
    assert point["nominal"] == {"corner_id": "p/nom", "value": 1.0}
    assert "units" not in point and point["temperature_c"] == 27


@pytest.mark.parametrize(
    ("plus", "reason"),
    [
        (None, "the unit did not run"),
        (_corner("p/0+", 1.003, status="error"), "corner status is 'error'"),
        (_corner("p/0+", None), "no finite value"),
        (_corner("p/0+", float("nan")), "no finite value"),
        (
            {"corner_id": "p/0+", "status": "pass", "measurements": []},
            "no finite value",
        ),
    ],
)
def test_unusable_reading_fails_its_term_and_names_the_unit(plus, reason):
    corners = [_corner("p/nom", 1.0), _corner("p/0-", 0.997)]
    result = budget.reduce(_plan([2e-3]), corners + ([plus] if plus else []))
    (point,) = result["points"]
    (term,) = point["terms"]

    assert term["status"] == "failed_reading"
    assert reason in term["reason"] and "(p/0+)" in term["reason"]
    assert term["minus"] == {"corner_id": "p/0-", "value": 0.997}
    assert point["sigma_total"] is None and point["sigma_of_available_terms"] == 0.0
    assert result["complete"] is False


def test_missing_sigma_keeps_the_slope_and_the_other_terms_subtotal():
    corners = [
        _corner("p/nom", 1.0),
        _corner("p/0+", 1.003),
        _corner("p/0-", 0.997),
        _corner("p/1+", 1.001),
        _corner("p/1-", 0.999),
    ]
    (point,) = budget.reduce(_plan([None, 5e-3]), corners)["points"]
    unavailable, available = point["terms"]

    assert unavailable["slope"] == pytest.approx(3.0)
    assert unavailable["status"] == "sigma_unavailable"
    assert unavailable["reason"] == "no coefficient"
    assert available["contribution"] == pytest.approx(5e-3)
    assert point["sigma_of_available_terms"] == pytest.approx(5e-3)
    assert point["sigma_total"] is None and point["complete"] is False
