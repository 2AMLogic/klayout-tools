"""A ``--pdk`` run under ``--omit-antenna-tables`` keeps every gate that did
not pass and summarises the rest (issue #10216). Split out of
``tests/test_erc.py`` to respect the per-file size ratchet; the layout
fixtures are imported from there and from the two sibling antenna modules.

Two kinds of fixture. The synthetic one feeds hand-built gate dicts straight
to the summary helpers: a real run resolves one role-keyed limit map per
stackup and applies it to every non-exempt gate, so no routed layout can
yield graded and unchecked gates at one role. The real CLI runs then cover
projection, equality with the unflagged run and ``--check --rerun`` replay
on fully graded, partially graded and ungraded ``--pdk`` stackups.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools.cli import main
from klayout_tools.erc import rerun_erc_report, run_erc
from klayout_tools.erc_antenna_summary import antenna_summary, project_gates
from klayout_tools.signoff_classify import _is_erc_shape
from test_erc import (
    _basic_fixture,
    _basic_spec,
    _limit,
    _limits_spec,
    _passive_gds,
    _passive_spec,
    _sg13g2_fixture,
    _sg13g2_spec,
    _write_spec,
)
from test_erc_antenna_gf180mcu import _fixture as _gf180_fixture
from test_erc_antenna_gf180mcu import _spec as _gf180_spec
from test_erc_antenna_supply_net import SUPPLY
from test_erc_antenna_supply_net import _fixture as _supply_fixture

DROPPED = {"pass", "pass_partial"}


# --- synthetic mixed fixture (the issue's five-gate example) -----------------


def _level(layer, verdict, ratio=1.0, area=1.0):
    return {
        "layer": layer,
        "step_area_um2": area,
        "cumulative_area_um2": 1.0,
        "antenna_ratio": ratio,
        "antenna_ratio_max": None if verdict == "unchecked" else 10.0,
        "antenna_ratio_source": None,
        "verdict": verdict,
        "remedy": None,
    }


def _gate(n, verdict, met1, met2, exempt=False):
    gate = {
        "gate_id": f"gate{n}",
        "net": f"N{n}",
        "gate_area_um2": 1.0,
        "antenna_verdict": verdict,
        "levels": [_level("poly", "unchecked"), met1, met2],
    }
    if exempt:
        gate["antenna_exemption"] = {"reason": "supply_net", "nets": ["VDD"]}
    return gate


def _mixed_gates():
    return [
        _gate(1, "pass", _level("met1", "pass", 2.0, 2.0), _level("met2", "pass", 3.0)),
        _gate(
            2,
            "pass_partial",
            _level("met1", "pass", 2.5, 2.0),
            _level("met2", "unchecked", 1.5, 0.0),
        ),
        _gate(
            3,
            "violate",
            _level("met1", "violate", 12.0, 5.0),
            _level("met2", "pass", 4.0),
        ),
        _gate(
            4,
            "unchecked",
            _level("met1", "unchecked", 7.0, 3.0),
            _level("met2", "unchecked", 7.0, 0.0),
        ),
        _gate(
            5,
            "unchecked",
            _level("met1", "unchecked", None, None),
            _level("met2", "unchecked", None, None),
            exempt=True,
        ),
    ]


def test_project_gates_keeps_non_passing_rows_verbatim():
    gates = _mixed_gates()

    kept = project_gates(gates)

    assert [gate["gate_id"] for gate in kept] == ["gate3", "gate4", "gate5"]
    assert all(gate in gates for gate in kept)
    assert [id(gate) for gate in kept] == [id(gates[i]) for i in (2, 3, 4)]


def test_antenna_summary_mixed_fixture_counts():
    summary = antenna_summary(_mixed_gates())

    assert summary["gates"] == {
        "pass": 1,
        "pass_partial": 1,
        "violate": 1,
        "unchecked": 1,
        "exempt": 1,
    }
    assert summary["levels"] == [
        {
            "layer": "met1",
            "pass": 2,
            "violate": 1,
            "unchecked": 1,
            "gates_with_conductor": 4,
            "worst": {"antenna_ratio": 12.0, "gate_id": "gate3"},
        },
        {
            "layer": "met2",
            "pass": 2,
            "violate": 0,
            "unchecked": 2,
            "gates_with_conductor": 2,
            "worst": {"antenna_ratio": 4.0, "gate_id": "gate3"},
        },
    ]


def test_antenna_summary_worst_tie_takes_the_lowest_gate_id():
    gates = [
        _gate(1, "pass", _level("met1", "pass", 5.0), _level("met2", "pass")),
        _gate(2, "pass", _level("met1", "pass", 5.0), _level("met2", "pass")),
        _gate(3, "pass", _level("met1", "pass", 4.0), _level("met2", "pass")),
    ]

    assert antenna_summary(gates)["levels"][0]["worst"] == {
        "antenna_ratio": 5.0,
        "gate_id": "gate1",
    }
    assert project_gates(gates) == []


@pytest.mark.parametrize("gates", [[], [_mixed_gates()[-1]]])
def test_antenna_summary_without_a_graded_level_has_no_worst(gates):
    summary = antenna_summary(gates)

    assert sum(summary["gates"].values()) == len(gates)
    assert all(level["worst"] is None for level in summary["levels"])


# --- real CLI runs -----------------------------------------------------------


def _fully_graded(tmp_path):
    """sky130 on the basic four-level stack; the spec's met1 limit of 1.0
    overrides the PDK's, so gate0 violates and the unstrapped gate1 passes."""
    gds, spec = tmp_path / "basic.gds", tmp_path / "basic.erc.json"
    _basic_fixture(gds)
    _basic_spec(spec)
    limits = tmp_path / "limits.erc.json"
    _limits_spec(limits, [_limit("met1", 1.0)])
    return gds, limits, "sky130"


def _clean_partial(tmp_path):
    """The tie-cell layout: the VPWR gate is exempt, the SIG gate passes li1
    and met3 has no sky130 limit, so the run is ``clean_partial``."""
    gds, spec = tmp_path / "tie.gds", tmp_path / "tie.erc.json"
    _supply_fixture(gds)
    _write_spec(
        spec,
        {
            "stackup": [
                {"name": "poly", "layer": "66/20", "role": "gate"},
                {"name": "li1", "layer": "67/20", "label_layer": "67/5"},
                {"name": "met3", "layer": "99/0"},
            ],
            "vias": [{"name": "licon1", "layer": "66/44", "between": ["poly", "li1"]}],
            "nets": SUPPLY,
        },
    )
    return gds, spec, "sky130"


def _ungraded_ihp(tmp_path):
    """ihp-sg13g2 on a role its table lacks: one gate, nothing graded."""
    gds, spec = tmp_path / "sg13g2.gds", tmp_path / "sg13g2.erc.json"
    _sg13g2_fixture(gds, metal1_um2=10.0)
    _sg13g2_spec(spec, metal_name="met1")
    return gds, spec, "ihp-sg13g2"


def _ungraded_gf180(tmp_path):
    """gf180mcu on the sky130-named basic stack: every level unchecked."""
    gds, spec = tmp_path / "basic.gds", tmp_path / "basic.erc.json"
    _basic_fixture(gds)
    _basic_spec(spec)
    return gds, spec, "gf180mcu"


def _gf180_violation(tmp_path):
    gds, spec = tmp_path / "gf.gds", tmp_path / "gf.erc.json"
    _gf180_fixture(gds, metal1_um2=500.0)
    _gf180_spec(spec)
    return gds, spec, "gf180mcu"


_CASES = {
    "fully_graded": (_fully_graded, {"pass": 1, "violate": 1}, "violations"),
    "clean_partial": (
        _clean_partial,
        {"pass_partial": 1, "exempt": 1},
        "clean_partial",
    ),
    "ungraded_ihp": (_ungraded_ihp, {"unchecked": 1}, "not_checked"),
    "ungraded_gf180": (_ungraded_gf180, {"unchecked": 2}, "violations"),
    "gf180_violation": (_gf180_violation, {"violate": 1}, "violations"),
}


def _non_exempt(report):
    return [gate for gate in report["gates"] if "antenna_exemption" not in gate]


def _assert_projection(full, omitted):
    assert omitted["antenna_tables_omitted"] is True
    assert "antenna_summary" not in full
    for key in ("status", "erc_findings", "erc_coverage", "coverage", "nets"):
        assert omitted[key] == full[key], key
    assert omitted["gate_count"] == full["gate_count"]
    kept = [
        gate
        for gate in full["gates"]
        if "antenna_exemption" in gate or gate["antenna_verdict"] not in DROPPED
    ]
    assert json.dumps(omitted["gates"]) == json.dumps(kept)
    assert all(gate["antenna_verdict"] not in DROPPED for gate in _non_exempt(omitted))

    graded_gates = _non_exempt(full)
    summary = omitted["antenna_summary"]
    assert sum(summary["gates"].values()) == full["gate_count"]
    assert sum(summary["gates"][k] for k in DROPPED) == full["gate_count"] - len(kept)
    assert summary["gates"]["exempt"] == full["gate_count"] - len(graded_gates)
    assert [level["layer"] for level in summary["levels"]] == [
        level["layer"] for level in graded_gates[0]["levels"][1:]
    ]
    for level in summary["levels"]:
        at_layer = [
            (lvl, gate["gate_id"])
            for gate in graded_gates
            for lvl in gate["levels"][1:]
            if lvl["layer"] == level["layer"]
        ]
        assert level["pass"] + level["violate"] + level["unchecked"] == len(
            graded_gates
        )
        ratios = [
            (lvl["antenna_ratio"], gate_id)
            for lvl, gate_id in at_layer
            if lvl["verdict"] in {"pass", "violate"}
        ]
        worst = max(ratios, key=lambda item: item[0]) if ratios else None
        assert level["worst"] == (
            {"antenna_ratio": worst[0], "gate_id": worst[1]} if worst else None
        )
        assert level["gates_with_conductor"] == sum(
            1 for lvl, _ in at_layer if lvl["step_area_um2"] > 0
        )


@pytest.mark.parametrize("case", sorted(_CASES))
def test_graded_omit_matches_the_unflagged_run(tmp_path, case):
    build, gate_counts, status = _CASES[case]
    gds, spec, pdk = build(tmp_path)

    full = run_erc(str(gds), str(spec), pdk=pdk)
    omitted = run_erc(str(gds), str(spec), pdk=pdk, omit_antenna_tables=True)

    assert full["status"] == status
    _assert_projection(full, omitted)
    counts = omitted["antenna_summary"]["gates"]
    assert {k: v for k, v in counts.items() if v} == gate_counts


def test_graded_omit_summary_shape_is_pinned(tmp_path):
    gds, spec, pdk = _fully_graded(tmp_path)

    omitted = run_erc(str(gds), str(spec), pdk=pdk, omit_antenna_tables=True)

    assert [gate["gate_id"] for gate in omitted["gates"]] == ["gate0"]
    assert omitted["antenna_summary"] == {
        "gates": {
            "pass": 1,
            "pass_partial": 0,
            "violate": 1,
            "unchecked": 0,
            "exempt": 0,
        },
        "levels": [
            {
                "layer": "li1",
                "pass": 2,
                "violate": 0,
                "unchecked": 0,
                "gates_with_conductor": 1,
                "worst": {"antenna_ratio": 2.0, "gate_id": "gate0"},
            },
            {
                "layer": "met1",
                "pass": 1,
                "violate": 1,
                "unchecked": 0,
                "gates_with_conductor": 1,
                "worst": {"antenna_ratio": 2.75, "gate_id": "gate0"},
            },
            {
                "layer": "met2",
                "pass": 2,
                "violate": 0,
                "unchecked": 0,
                "gates_with_conductor": 1,
                "worst": {"antenna_ratio": 3.55, "gate_id": "gate0"},
            },
        ],
    }


def test_gate_row_bbox_is_the_gate_role_extent_and_survives_projection(tmp_path):
    gds, spec, pdk = _fully_graded(tmp_path)

    full = run_erc(str(gds), str(spec), pdk=pdk)
    omitted = run_erc(str(gds), str(spec), pdk=pdk, omit_antenna_tables=True)

    (floating,) = (f for f in full["erc_findings"] if f["rule"] == "erc.floating_gate")
    by_id = {gate["gate_id"]: gate for gate in full["gates"]}
    labelled, unstrapped = by_id["gate0"], by_id[floating["gate_id"]]
    assert labelled["net"] == "GATE_A"
    assert labelled["antenna_verdict"] == "violate"
    assert labelled["bbox"] == {"left": 0, "bottom": 0, "right": 1000, "top": 2000}
    assert unstrapped["net"] is None
    assert unstrapped["antenna_verdict"] == "pass"
    assert (
        unstrapped["bbox"]
        == floating["bbox"]
        == {
            "left": 10000,
            "bottom": 0,
            "right": 10500,
            "top": 1000,
        }
    )
    assert [gate["bbox"] for gate in omitted["gates"]] == [labelled["bbox"]]


def test_graded_omit_keeps_an_exempt_gate_and_names_its_level(tmp_path):
    gds, spec, pdk = _clean_partial(tmp_path)

    omitted = run_erc(str(gds), str(spec), pdk=pdk, omit_antenna_tables=True)

    (exempt,) = omitted["gates"]
    assert exempt["net"] == "VPWR"
    assert exempt["bbox"] == {"left": 0, "bottom": 0, "right": 1000, "top": 500}
    assert omitted["antenna_summary"]["levels"] == [
        {
            "layer": "li1",
            "pass": 1,
            "violate": 0,
            "unchecked": 0,
            "gates_with_conductor": 1,
            "worst": {"antenna_ratio": 7.0, "gate_id": "gate1"},
        },
        {
            "layer": "met3",
            "pass": 0,
            "violate": 0,
            "unchecked": 1,
            "gates_with_conductor": 0,
            "worst": None,
        },
    ]


def test_graded_omit_all_pass_keeps_no_gate(tmp_path):
    gds, spec = tmp_path / "basic.gds", tmp_path / "basic.erc.json"
    _basic_fixture(gds)
    _basic_spec(spec)

    full = run_erc(str(gds), str(spec), pdk="sky130")
    omitted = run_erc(str(gds), str(spec), pdk="sky130", omit_antenna_tables=True)

    _assert_projection(full, omitted)
    assert omitted["gates"] == []
    assert omitted["antenna_summary"]["gates"]["pass"] == full["gate_count"] == 2


def test_graded_omit_zero_gates_keeps_the_no_gates_coverage(tmp_path):
    gds = _passive_gds(tmp_path)
    spec = tmp_path / "passive.erc.json"
    _write_spec(spec, _passive_spec(nets=[{"name": "VDD", "kind": "supply"}]))

    full = run_erc(str(gds), str(spec), pdk="sky130")
    omitted = run_erc(str(gds), str(spec), pdk="sky130", omit_antenna_tables=True)

    assert omitted["gates"] == []
    assert omitted["antenna_summary"] == {
        "gates": {
            "pass": 0,
            "pass_partial": 0,
            "violate": 0,
            "unchecked": 0,
            "exempt": 0,
        },
        "levels": [],
    }
    assert omitted["coverage"] == full["coverage"]
    assert [e["reason"] for e in omitted["coverage"]["inapplicable"]] == ["no_gates"]


@pytest.mark.parametrize("case", sorted(_CASES))
def test_graded_omit_rerun_replays_the_flag(tmp_path, case):
    build, _gate_counts, _status = _CASES[case]
    (tmp_path / ".git").mkdir()
    gds, spec, pdk = build(tmp_path)
    report = tmp_path / "report.json"
    report.write_text(
        json.dumps(run_erc(str(gds), str(spec), pdk=pdk, omit_antenna_tables=True))
    )

    assert rerun_erc_report(str(report))["status"] == "match"
    assert main(["erc", "--check", str(report), "--rerun", "--format", "json"]) == 0


def test_graded_omit_cli_exits_per_the_verdict(tmp_path, capsys):
    gds, spec, pdk = _fully_graded(tmp_path)
    base = ["erc", str(gds), str(spec), "--pdk", pdk, "--format", "json"]

    code_full = main(base)
    capsys.readouterr()
    code_omit = main([*base, "--omit-antenna-tables"])

    envelope = json.loads(capsys.readouterr().out)
    assert code_full == code_omit == 3
    assert envelope["antenna_tables_omitted"] is True
    assert envelope["antenna_summary"]["gates"]["violate"] == 1
    assert _is_erc_shape(envelope)
    assert main([*base, "--omit-antenna-tables", "--format", "text"]) == 3
    text = capsys.readouterr().out
    assert (
        "antenna_summary (gates): pass=1 pass_partial=0 violate=1 unchecked=0 exempt=0"
        in text
    )
    assert "antenna_summary met1: pass=1 violate=1 unchecked=0" in text


def test_ungraded_omission_modes_carry_no_summary(tmp_path):
    gds, spec = tmp_path / "basic.gds", tmp_path / "basic.erc.json"
    _basic_fixture(gds)
    _basic_spec(spec)

    findings_only = run_erc(
        str(gds), str(spec), findings_only=True, omit_antenna_tables=True
    )
    ungraded = run_erc(str(gds), str(spec), omit_antenna_tables=True)
    compact = run_erc(
        str(gds),
        str(spec),
        findings_only=True,
        omit_antenna_tables=True,
        compact=True,
    )

    for report in (findings_only, ungraded, compact):
        assert "antenna_summary" not in report
        assert report["gates"] == []
    assert findings_only["coverage"]["skipped"][0]["id"] == "antenna:[]"
    assert ungraded["coverage"]["skipped"][0]["id"] == "antenna:[]"
