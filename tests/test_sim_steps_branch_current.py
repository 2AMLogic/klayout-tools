"""Branch-current vectors in step-scoped `expr`s (`analysis_steps[]`, issue #10022).

ngspice names the current through a source or inductor `<name>#branch`, and
inside a subcircuit instance `<type>.<scope>.<name>#branch` -- two dots, so
the reference tokenizer in `sim_steps.py` read it as a three-part step
reference and refused it. Split from `tests/test_sim_steps.py` to keep that
module under the repository's per-file size ratchet; the request helpers are
shared with it rather than duplicated.
"""

from __future__ import annotations

import pytest

from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from helpers.tool_probes import requires_ngspice
from klayout_tools import sim
from test_sim_steps import (
    _noise_request,
    _resolve,
    _two_point_request,
    _write_body,
    _write_request,
)

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)


def test_branch_current_vectors_are_not_step_references():
    """The suffix alone marks a simulator vector, so indexing, negation and
    scaling reach the deck."""
    request = _two_point_request()
    request["analysis_steps"][1]["measurements"] += [
        {"name": "i_ua", "expr": "-v.x1.vsense#branch[0]*1e6"},
        {"name": "total", "expr": "v.x1.vsense#branch[0] * 1e6 + lo.vout"},
        {"name": "others", "expr": "vin#branch[0] - l.x1.l1#branch + v(x1.tap)"},
    ]
    _, specs = _resolve(request)
    by = {s["name"]: s for s in specs}
    assert by["hi.i_ua"]["deck_lines"][0] == "let i_ua = -v.x1.vsense#branch[0]*1e6"
    assert "derived_from" not in by["hi.i_ua"]
    assert by["hi.total"]["deck_lines"][0] == (
        "let total = v.x1.vsense#branch[0] * 1e6 + {$klt_plot_0}.vout"
    )
    assert by["hi.total"]["derived_from"] == ["lo.vout"]
    assert by["hi.others"]["deck_lines"][0] == (
        "let others = vin#branch[0] - l.x1.l1#branch + v(x1.tap)"
    )


def test_branch_vector_outranks_a_step_sharing_its_leading_segments():
    request = {
        "netlist": "body.spice",
        "analysis_steps": [
            {
                "name": "v",
                "analysis": {"kind": "op", "args": ""},
                "measurements": [{"name": "x1", "expr": "v(out)"}],
            },
            {
                "name": "hi",
                "analysis": {"kind": "op", "args": ""},
                "measurements": [
                    {"name": "i_ua", "expr": "v.x1.vsense#branch[0]*1e6"},
                    {"name": "again", "expr": "v.x1"},
                ],
            },
        ],
        "measurements": [],
    }
    _, specs = _resolve(request)
    by = {s["name"]: s for s in specs}
    assert by["hi.i_ua"]["deck_lines"][0] == "let i_ua = v.x1.vsense#branch[0]*1e6"
    assert "derived_from" not in by["hi.i_ua"]
    assert by["hi.again"]["deck_lines"][0] == "let again = {$klt_plot_0}.x1"


@pytest.mark.parametrize(
    "expr, match",
    [
        ("v.x1.vsense#brnch[0]", r"only three-part step reference"),
        ("v.x1.vsense#branch:tap[0]", r"only three-part step reference"),
        ('"v.xadc-1.vsense#brnch"[0]', r"'v' is not an earlier step"),
        ("hi.vsense#brnch[0]", r"'hi' is not an earlier step"),
    ],
)
def test_only_the_exact_branch_suffix_leaves_step_parsing(expr, match):
    request = _two_point_request()
    request["analysis_steps"][1]["measurements"].append({"name": "typo", "expr": expr})
    request["measurements"] = []
    with pytest.raises(sim.SimError, match=match) as exc:
        _resolve(request)
    assert "'hi.typo'" in str(exc.value)


def test_step_and_spectrum_references_still_resolve_alongside_a_branch_vector():
    """The two reference forms the tokenizer exists for are unchanged."""
    request = _two_point_request()
    request["analysis_steps"][0]["measurements"].append(
        {"name": "drop", "expr": "vout - v(x1.out)"}
    )
    request["analysis_steps"][1]["measurements"] += [
        {"name": "i_ua", "expr": "v.x1.vsense#branch[0]*1e6 + lo.drop"},
    ]
    _, specs = _resolve(request)
    by = {s["name"]: s for s in specs}
    assert by["lo.drop"]["deck_lines"][0] == "let drop = vout - v(x1.out)"
    assert by["hi.i_ua"]["deck_lines"][0] == (
        "let i_ua = v.x1.vsense#branch[0]*1e6 + {$klt_plot_0}.drop"
    )
    assert by["hi.i_ua"]["derived_from"] == ["lo.drop"]
    assert by["line_sens"]["deck_lines"][0] == (
        "let line_sens = ({$klt_plot_1}.vout - {$klt_plot_0}.vout) / 0.3"
    )
    noise = _noise_request()
    noise["analysis_steps"][1]["measurements"].append(
        {"name": "spot", "expr": "v.x1.vsense#branch[0]*1e6 + a.spectrum.frequency[1]"}
    )
    _, specs = _resolve(noise)
    spot = next(s for s in specs if s["name"] == "b.spot")
    assert spot["deck_lines"][0] == (
        "let spot = v.x1.vsense#branch[0]*1e6 + {$klt_plot_0_spectrum}.frequency[1]"
    )
    assert spot["spectrum_steps"] == ["a"]


#: A subcircuit-internal sense source: `Rload` draws 1 mA from `VIN` through
#: `Vsense`, whose branch current (defined into its `tap` + node) is -1 mA.
#: ngspice names it `v.x1.vsense#branch`.
_SENSE_BODY = (
    "VIN in 0 1\nX1 in sense\n.subckt sense in\n"
    "Vsense tap in 0\nRload tap 0 1k\n.ends\n"
)


@_SKIP_NO_NGSPICE
@pytest.mark.parametrize(
    "kind, args, index",
    [
        pytest.param("op", "", "", id="op-scalar"),
        pytest.param("dc", "VIN 1 2 1", "[0]", id="dc-indexed"),
        # ngspice 42 rejects indexing a length-one vector. Keep the exact
        # issue reproduction on ngspice 47, where it works, and exercise the
        # same indexed expression on a two-point sweep on every version.
        pytest.param(
            "op", "", "[0]", marks=requires_ngspice(min_major=47), id="op-indexed"
        ),
    ],
)
def test_real_ngspice_reads_a_hierarchical_branch_current(tmp_path, kind, args, index):
    _write_body(tmp_path, _SENSE_BODY)
    request = {
        "netlist": "body.spice",
        "analysis_steps": [
            {
                "name": "main",
                "analysis": {"kind": kind, "args": args},
                "measurements": [
                    {
                        "name": "branch_ua",
                        "expr": f"-v.x1.vsense#branch{index}*1e6",
                        "unit": "uA",
                        "limits": {"min": 999, "max": 1001},
                    },
                    {"name": "tap_v", "expr": f"v(x1.tap){index}", "unit": "V"},
                ],
            }
        ],
        "measurements": [],
    }
    report = sim.run_sim(str(_write_request(tmp_path, request)))
    corner = report["corners"][0]
    assert corner["status"] == "pass", corner["diagnostics"]
    values = {m["name"]: m["value"] for m in corner["measurements"]}
    assert values["main.branch_ua"] == pytest.approx(1000.0)
    assert values["main.tap_v"] == pytest.approx(1.0)
    assert [s["status"] for s in corner["steps"]] == ["ok"]


@_SKIP_NO_NGSPICE
@pytest.mark.parametrize(
    "instance, source, vector",
    [
        ("X1", "Vsense:tap", "v.x1.vsense:tap#branch"),
        ("Xadc:1", "Vsense", "v.xadc:1.vsense#branch"),
        ("Xadc-1", "Vsense", '"v.xadc-1.vsense#branch"'),
        ("Xadc!1", "Vsense", "v.xadc!1.vsense#branch"),
    ],
)
def test_punctuated_branch_vector_next_to_a_step_reference(
    tmp_path, instance, source, vector
):
    _write_body(tmp_path, _SENSE_BODY.replace("X1", instance).replace("Vsense", source))
    request = {
        "netlist": "body.spice",
        "analysis_steps": [
            {
                "name": "baseline",
                "analysis": {"kind": "op"},
                "measurements": [{"name": "zero", "expr": "0", "unit": "uA"}],
            },
            {
                "name": "main",
                "analysis": {"kind": "dc", "args": "VIN 1 2 1"},
                "measurements": [
                    {
                        "name": "branch_ua",
                        "expr": f"baseline.zero-{vector}[0]*1e6",
                        "unit": "uA",
                        "limits": {"min": 999, "max": 1001},
                    }
                ],
            },
        ],
    }
    corner = sim.run_sim(str(_write_request(tmp_path, request)))["corners"][0]
    assert corner["status"] == "pass", corner["diagnostics"]
    branch = next(m for m in corner["measurements"] if m["name"] == "main.branch_ua")
    assert branch["value"] == pytest.approx(1000.0)
    assert branch["derived_from"] == ["baseline.zero"]
