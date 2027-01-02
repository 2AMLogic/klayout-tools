"""Tests for ``measurements[].search`` -- bounded bisection graded through
``klt sim`` (issue #4121).

The ``real_ngspice`` tests run the engine on a resistor driven by the searched
current source, so the boundary of ``v(x) > 0.3`` is known analytically
(``0.3 / rload``).
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools import sim, sim_batch, sim_search
from klayout_tools.sim_errors import SimError

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


_SEARCH = {
    "source": "Ib",
    "lo": 0.0,
    "hi": 1e-3,
    "tol": 1e-6,
    "max_iter": 20,
    "analysis": {"kind": "op", "args": ""},
    "predicate": {"expr": "v(x) > 0.3", "at": "end"},
}
_DECL = {"name": "trip", "search": _SEARCH, "unit": "A"}
_RESISTOR_DECK = ".param rload=1000\nV1 in 0 1\nR0 in 0 1k\nIb 0 x 0\nR1 x 0 {rload}\n"


def _request(
    tmp_path: Path, measurements: list[dict], *, body: str = _RESISTOR_DECK, **extra
) -> Path:
    (tmp_path / "body.spice").write_text(body)
    path = tmp_path / "request.json"
    path.write_text(
        json.dumps(
            {
                "netlist": "body.spice",
                "backend": "local",
                "analysis": {"kind": "op", "args": ""},
                "measurements": measurements,
                "options": {"keep_artifacts": False},
                **extra,
            }
        )
    )
    return path


def _spec(**overrides) -> dict:
    body = copy.deepcopy(_SEARCH)
    body.update(overrides)
    return {"name": "trip", "search": body}


def _only(report):
    (corner,) = report["corners"]
    return corner, {m["name"]: m for m in corner["measurements"]}


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "overrides, match",
    [
        ({"source": "Rload"}, "independent V or I source"),
        ({"lo": 1e-3}, "must be greater than"),
        ({"hi": 0.0}, "must be greater than"),
        ({"tol": 0}, "must be > 0"),
        ({"tol": 1.0}, "smaller than"),
        ({"tol": 1e-12}, "6-significant-digit"),
        ({"max_iter": 0}, "max_iter must be in"),
        ({"max_iter": sim_search.MAX_ITER_CAP + 1}, "max_iter must be in"),
        ({"max_iter": 3}, "can never reach tol"),
        ({"max_iter": 2.5}, "must be an integer"),
        ({"lo": float("nan")}, "finite number"),
        ({"direction": "up"}, "direction"),
        ({"report": "mean"}, "report"),
        ({"bogus": 1}, "unknown search key"),
        ({"analysis": {"kind": "ac", "args": "dec 1 1 10"}}, "analysis.kind"),
        ({"analysis": {"kind": "tran", "args": ""}}, "args is required"),
        ({"analysis": {"kind": "tran", "args": "1n {t}"}}, "brace"),
        ({"predicate": {"expr": "x = 1"}}, "truth value"),
        ({"predicate": {"expr": "v(x) > 0", "at": "start"}}, "at must be"),
    ],
)
def test_bad_specs_fail_validation_with_a_named_error(overrides, match):
    with pytest.raises(SimError, match=match):
        sim_search.validate_form_exclusive(_spec(**overrides))


def test_missing_required_keys_are_named():
    spec = _spec()
    del spec["search"]["max_iter"]
    with pytest.raises(SimError, match="missing \\['max_iter'\\]"):
        sim_search.validate_form_exclusive(spec)


def test_search_is_exclusive_with_the_other_forms():
    spec = {**_spec(), "expr": "v(x)"}
    with pytest.raises(SimError, match="alternative forms"):
        sim_search.validate_form_exclusive(spec)
    assert sim_search.validate_form_exclusive({"name": "a", "expr": "v(x)"}) is False


def test_predicate_operators_become_ngspice_words():
    assert sim_search.predicate_expr("v(q) > 0.9*vdd") == "v(q)  gt  0.9*vdd"
    assert " ge " in sim_search.predicate_expr("a >= b")
    assert " ne " in sim_search.predicate_expr("a != b")


def test_deck_has_no_search_lines_without_a_search_entry():
    assert sim_search.control_lines([{"name": "a", "expr": "v(x)"}]) == []


def test_deck_lines_carry_a_while_loop():
    lines = sim_search.control_lines([_DECL])
    assert "while klt_s0_run eq 1" in lines
    assert [line.strip() for line in lines].count("op") == 3
    assert not any(">" in line for line in lines)


def test_duplicate_names_and_structured_analyses_are_refused():
    with pytest.raises(SimError, match="duplicate measurement name"):
        sim_search.validate_search_context([_DECL, _DECL], {"kind": "op"})
    with pytest.raises(SimError, match="passes"):
        sim_search.validate_search_context([_DECL], {"kind": "ac", "passes": []})


def test_alter_targets_with_no_effect_are_refused():
    with pytest.raises(SimError, match="corners.supply_v"):
        sim_search.validate_search_targets([_DECL], {}, {"ib"})
    with pytest.raises(SimError, match="PULSE waveform"):
        sim_search.validate_search_targets([_DECL], {"ib": "pulse"}, set())
    sim_search.validate_search_targets([_DECL], {}, set())


def test_refused_under_analysis_steps(tmp_path):
    request = _request(tmp_path, [])
    document = json.loads(request.read_text())
    del document["analysis"]
    document["analysis_steps"] = [
        {"name": "s", "analysis": {"kind": "op", "args": ""}, "measurements": []}
    ]
    document["measurements"] = [_DECL]
    request.write_text(json.dumps(document))
    with pytest.raises(SimError, match="'search' is not supported with analysis_steps"):
        sim.run_sim(str(request))


def test_refused_for_engine_xyce(tmp_path):
    request = _request(tmp_path, [_DECL], engine="xyce")
    with pytest.raises(SimError, match="measurements\\[\\].search is not supported"):
        sim.run_sim(str(request))


# --------------------------------------------------------------------------- #
# Real ngspice
# --------------------------------------------------------------------------- #


@_SKIP_NO_NGSPICE
@pytest.mark.parametrize(
    "analysis, solver_options",
    [
        ({"kind": "op"}, {"noopiter": True, "gminsteps": 0}),  # source stepping
        ({"kind": "dc", "args": "V1 0 1 0.1"}, {}),
        ({"kind": "tran", "args": "10p 1n"}, {"noopiter": True}),  # gmin stepping
    ],
)
def test_real_ngspice_converges_to_the_analytic_threshold(
    tmp_path, analysis, solver_options
):
    spec = {
        **_DECL,
        "search": {**_SEARCH, "analysis": analysis},
        "limits": {"min": 1e-4, "max": 5e-4},
    }
    request = _request(
        tmp_path,
        [spec],
        options={"keep_artifacts": False, "ngspice_options": solver_options},
    )

    corner, by_name = _only(sim.run_sim(str(request)))

    trip = by_name["trip"]
    # Ten halvings put the threshold between steps 307 and 308 of 1024.
    assert trip["value"] == pytest.approx(307.5 * 1e-3 / 1024)
    assert trip["status"] == "pass"
    info = trip["search"]
    assert info["converged"] is True
    assert info["iterations"] == 10
    assert info["hi"] - info["lo"] <= _SEARCH["tol"]
    assert corner["status"] == "pass"


@_SKIP_NO_NGSPICE
def test_real_ngspice_transient_probe_and_failing_limit(tmp_path):
    spec = {
        "name": "trip",
        "search": {
            **_SEARCH,
            "analysis": {"kind": "tran", "args": "10p 1n"},
        },
        "limits": {"min": 0.5e-3},
    }
    request = _request(tmp_path, [spec])

    _, by_name = _only(sim.run_sim(str(request)))

    assert by_name["trip"]["value"] == pytest.approx(0.3e-3, abs=_SEARCH["tol"])
    assert by_name["trip"]["status"] == "fail"


@_SKIP_NO_NGSPICE
def test_real_ngspice_descending_direction(tmp_path):
    spec = _spec(
        direction="falling",
        predicate={"expr": "v(x) < 0.3"},
    )
    request = _request(tmp_path, [spec])

    _, by_name = _only(sim.run_sim(str(request)))

    assert by_name["trip"]["value"] == pytest.approx(0.3e-3, abs=_SEARCH["tol"])


@_SKIP_NO_NGSPICE
def test_real_ngspice_invalid_bracket_is_an_error_without_a_value(tmp_path):
    request = _request(tmp_path, [_spec(hi=2e-4)])

    corner, by_name = _only(sim.run_sim(str(request)))

    assert by_name["trip"]["status"] == "error"
    assert by_name["trip"]["value"] is None
    assert [d["message"][:24] for d in corner["diagnostics"]] == [
        "[search_bracket_invalid]"
    ]


@_SKIP_NO_NGSPICE
def test_real_ngspice_failed_probe_is_an_error_without_a_value(tmp_path):
    spec = _spec(predicate={"expr": "v(nope) > 0.3"})
    request = _request(tmp_path, [spec])

    corner, by_name = _only(sim.run_sim(str(request)))

    assert by_name["trip"]["status"] == "error"
    assert by_name["trip"]["value"] is None
    assert [d["message"][:22] for d in corner["diagnostics"]] == [
        "[search_probe_failed] "
    ]


# Once the condition holds, neither value of the B source admits a solution.
_ABORT_DECK = """V1 in 0 {drive}
V2 s 0 0
R1 in q 1k
R2 q 0 1meg
C1 q 0 100f
Bx x 0 i = ({condition}) ? (v(x) > 0.5 ? 1k : -1k) : 0
Rx x 0 1k
"""


def _voltage_probe(kind, args):
    return _spec(
        source="V1",
        hi=1.2,
        tol=0.01,
        max_iter=10,
        analysis={"kind": kind, "args": args},
        predicate={"expr": "v(q) > 0.6"},
    )


@_SKIP_NO_NGSPICE
@pytest.mark.parametrize(
    "kind, args, condition, iterations",
    [
        ("tran", "10p 5n", "time > 2n && v(q) > 0.6", 0),
        ("dc", "V2 0 1 0.1", "v(s) > 0.5 && v(q) > 0.6", 0),
        ("op", "", "v(q) > 0.6", 0),
        # The endpoints and first midpoint complete. The probe at 0.9 V aborts.
        ("dc", "V2 0 1 0.1", "v(s) > 0.5 && v(q) > 0.7 && v(q) < 1.0", 1),
    ],
)
def test_real_ngspice_aborted_probe_fails_search(
    tmp_path, kind, args, condition, iterations
):
    request = _request(
        tmp_path,
        [_voltage_probe(kind, args)],
        body=_ABORT_DECK.format(drive=0, condition=condition),
    )

    corner, by_name = _only(sim.run_sim(str(request)))

    trip = by_name["trip"]
    assert corner["status"] == trip["status"] == "error"
    assert trip["value"] is None
    assert trip["search"]["converged"] is False
    assert trip["search"]["iterations"] == iterations
    assert trip["search"]["probes"][-1]["round"] == (2 if iterations else 0)
    assert trip["search"]["probes"][-1]["predicate"] is None
    assert any(d["code"] == "analysis_aborted" for d in corner["diagnostics"])
    assert any(
        d["message"].startswith("[search_probe_failed]") for d in corner["diagnostics"]
    )


@_SKIP_NO_NGSPICE
def test_real_ngspice_search_after_aborted_analyses(tmp_path):
    # Both the corner's initial transient and the long search reach the fault.
    long_probe = _voltage_probe("tran", "10p 5n")
    short_probe = {**_voltage_probe("tran", "10p 1n"), "name": "short"}
    request = _request(
        tmp_path,
        [long_probe, short_probe],
        analysis=long_probe["search"]["analysis"],
        body=_ABORT_DECK.format(drive=1.2, condition="time > 2n && v(q) > 0.6"),
    )

    corner, by_name = _only(sim.run_sim(str(request)))

    assert corner["status"] == by_name["trip"]["status"] == "error"
    assert by_name["short"]["status"] == "pass"
    assert by_name["short"]["value"] == pytest.approx(0.6046875)
    assert by_name["short"]["search"]["iterations"] == 7


def test_not_converged_state_is_a_strict_error_with_the_bracket():
    log = (
        "klt_s0_lo = 1.0e-04\nklt_s0_hi = 2.0e-04\n"
        "klt_s0_n = 4\nklt_s0_st = 3\nklt_s0_x = 1.5e-04\n"
    )
    outcomes = sim_search.extract_corner_searches([_DECL], log)
    outcome = outcomes[0]
    assert outcome.value is None
    assert outcome.code == "search_not_converged"
    assert (outcome.iterations, outcome.lo, outcome.hi) == (4, 1e-4, 2e-4)


def test_missing_log_state_is_search_no_result():
    outcome = sim_search.extract_corner_searches([_DECL], "nothing here")[0]
    assert outcome.value is None and outcome.code == "search_no_result"


@_SKIP_NO_NGSPICE
def test_real_ngspice_composes_with_param_axis_and_monte_carlo(tmp_path):
    request = _request(
        tmp_path,
        [_DECL],
        corners={"params": {"rload": [1000, 2000]}},
        monte_carlo={"n": 2, "seed": 5, "vary": "both"},
    )

    report = sim.run_sim(str(request))

    assert report["status"] == "pass", [c["diagnostics"] for c in report["corners"]]
    values = [c["measurements"][0]["value"] for c in report["corners"]]
    assert values[0] == pytest.approx(0.3e-3, abs=2e-6)
    assert values[2] == pytest.approx(0.15e-3, abs=2e-6)
    assert all(c["measurements"][0]["search"]["converged"] for c in report["corners"])


# --------------------------------------------------------------------------- #
# Mandatory batch runner feature
# --------------------------------------------------------------------------- #

_SEARCH_REQUEST = {
    "models": {"pdk": "sky130A"},
    "options": {},
    "measurements": [_DECL],
}


def test_search_is_a_registered_mandatory_runner_feature():
    assert sim_batch._request_features(_SEARCH_REQUEST) == ["search"]
    assert (
        sim_batch._request_features({"measurements": [{"name": "x", "spice": "."}]})
        == []
    )
    assert "search" in sim_batch._MANDATORY_RUNNER_FEATURES
    assert sim_batch._missing_runner_features(["search"], "0.7.0") == ["search"]
    assert sim_batch._missing_runner_features(["search"], "0.7.1") == []
    assert sim_batch._missing_runner_features(["search"], None) is None
    assert sim_batch.REQUEST_FEATURE_MIN_RUNNER_VERSION["measurements[].search"] is None


# --------------------------------------------------------------------------- #
# search.param -- a deck .param as the searched quantity (issue #5391)
# --------------------------------------------------------------------------- #

_PULSE_DECK = ".param td=1n\nVd d 0 PULSE(0 1 {td} 1p 1p 1 2)\nR1 d 0 1k\n"
# The data edge crosses 0.5 V at td + 0.5p; the probe reads v(d) at 2n.
_PARAM_SEARCH = {
    "param": "td",
    "lo": 0.0,
    "hi": 4e-9,
    "tol": 1e-11,
    "max_iter": 20,
    "analysis": {"kind": "tran", "args": "10p 2n"},
    "predicate": {"expr": "v(d) > 0.5", "at": "end"},
    "direction": "falling",
}


def _param_request(tmp_path: Path, search: dict, **extra) -> Path:
    path = _request(tmp_path, [{"name": "aperture", "search": search}], **extra)
    (tmp_path / "body.spice").write_text(_PULSE_DECK)
    data = json.loads(path.read_text())
    data["analysis"] = {"kind": "tran", "args": "10p 2n"}
    path.write_text(json.dumps(data))
    return path


def test_param_and_source_are_exclusive_and_one_is_required():
    both = {**_SEARCH, "param": "td"}
    with pytest.raises(SimError, match="exactly one of"):
        sim_search.validate_search_spec("trip", both)
    neither = {k: v for k, v in _SEARCH.items() if k != "source"}
    with pytest.raises(SimError, match="exactly one of"):
        sim_search.validate_search_spec("trip", neither)
    with pytest.raises(SimError, match="search.param must name"):
        sim_search.validate_search_spec("trip", {**neither, "param": "1bad"})
    sim_search.validate_search_spec("trip", {**neither, "param": "td"})


def test_param_probe_uses_alterparam_reset_and_reports_param():
    spec = {"name": "a", "search": {k: v for k, v in _SEARCH.items() if k != "source"}}
    spec["search"]["param"] = "td"
    lines = sim_search.control_lines([spec], ["alterparam c=1", "reset", "save all"])
    assert any(line.strip().startswith("alterparam td = $&") for line in lines)
    assert not any(line.strip().startswith("alter ") for line in lines)
    assert "  save all" in lines or "save all" in lines
    report = sim_search.SearchOutcome(value=1.0).report(spec)
    assert report["param"] == "td" and "source" not in report


def test_param_on_a_corners_params_axis_is_refused():
    spec = {"name": "a", "search": {**_SEARCH, "param": "td"}}
    spec["search"].pop("source")
    with pytest.raises(SimError, match="corners.params axis"):
        sim_search.validate_search_targets([spec], {}, set(), {"td"})
    sim_search.validate_search_targets([spec], {}, set(), {"other"})


@_SKIP_NO_NGSPICE
def test_real_ngspice_param_search_finds_a_pulse_edge_delay(tmp_path):
    request = _param_request(tmp_path, _PARAM_SEARCH)

    corner, by_name = _only(sim.run_sim(str(request)))

    ap = by_name["aperture"]
    assert ap["status"] in ("pass", "inconclusive"), corner["diagnostics"]
    assert ap["value"] == pytest.approx(2e-9, abs=3e-11)
    assert ap["search"]["param"] == "td"
    assert ap["search"]["converged"] is True


@_SKIP_NO_NGSPICE
def test_real_ngspice_unknown_param_is_an_error_without_a_value(tmp_path):
    request = _param_request(tmp_path, {**_PARAM_SEARCH, "param": "nope"})

    corner, by_name = _only(sim.run_sim(str(request)))

    assert by_name["aperture"]["status"] == "error"
    assert by_name["aperture"]["value"] is None
    assert any("[search_probe_failed]" in d["message"] for d in corner["diagnostics"])


@_SKIP_NO_NGSPICE
def test_real_ngspice_param_search_on_axis_param_is_refused(tmp_path):
    request = _param_request(
        tmp_path, _PARAM_SEARCH, corners={"params": {"td": [1e-9, 2e-9]}}
    )
    with pytest.raises(SimError, match="corners.params axis"):
        sim.run_sim(str(request))


def test_search_param_is_a_mandatory_runner_feature():
    request = {"measurements": [{"name": "a", "search": {"param": "td"}}]}
    assert "search_param" in sim_batch._request_features(request)
    assert "search_param" in sim_batch._MANDATORY_RUNNER_FEATURES
    assert sim_batch._missing_runner_features(["search_param"], "0.9.1") == [
        "search_param"
    ]
    assert sim_batch._missing_runner_features(["search_param"], "0.9.2") == []
