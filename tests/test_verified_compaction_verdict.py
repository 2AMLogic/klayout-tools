"""The verification and request-facing pieces of verified compaction (#11307).

``layout_verdict`` (the LVS-plus-curated-DRC acceptance the baseline and every
candidate pass), the channel-demand and reference helpers, the ``compact``
flag's shape check, ``klt gen-compose``'s refusal to opt in without a
reference netlist, and both commands' text summary of a compaction. The
search loop is ``tests/test_verified_compaction.py``; the real-deck
acceptance is ``tests/test_verified_compaction_sky130.py``.
"""

from __future__ import annotations

import pytest

from klayout_tools import verified_compaction as vc
from klayout_tools.drc import DrcError
from klayout_tools.gen_compose import GenComposeError, compose
from klayout_tools.lvs import LvsError
from klayout_tools.verified_compaction import (
    Verdict,
    compaction_requested,
    family_mfg_grid_um,
    layout_verdict,
    lvs_reference,
)
from klayout_tools.verified_compaction_problem import channel_demand, nested, snap_up

_GRID = 0.005
_MATCH = {"status": "match", "body_verification": {"status": "verified"}}
_CLEAN = {"status": "clean", "violation_count": 0, "coverage": {"skipped": []}}


def _request(output: str) -> dict:
    """A minimal explicit request with one ``cell`` block per id."""
    return {
        "blocks": [
            {"id": name, "cell": {"gds_path": f"{name}.gds", "cell_name": name}}
            for name in "abc"
        ],
        "placement": {
            "strategy": "explicit",
            "order": ["a", "b", "c"],
            "origins_um": {
                name: {"x": 5.0 * i, "y": 0.0} for i, name in enumerate("abc")
            },
        },
        "routing": {"layer_role": "metal", "width_um": 0.17},
        "options": {"cell_name": "block_0", "output": output},
    }


def test_layout_verdict_accepts_match_with_a_finding_free_deck():
    partial = {
        "status": "clean_partial",
        "violation_count": 0,
        "coverage": {"skipped": [{"reason": "unmodeled_rule_family"}]},
    }
    assert layout_verdict(
        "x.gds", "sky130", {}, lvs=lambda p: _MATCH, drc=lambda p, d: _CLEAN
    ).ok
    assert layout_verdict(
        "x.gds", "sky130", {}, lvs=lambda p: _MATCH, drc=lambda p, d: partial
    ).ok


@pytest.mark.parametrize(
    ("lvs_report", "drc_report", "reason"),
    [
        ({"status": "mismatch"}, None, "LVS status is mismatch, not match"),
        (
            {"status": "match", "body_verification": {"status": "unverified"}},
            None,
            "LVS left device bodies unverified",
        ),
        (
            None,
            {"status": "violations", "violation_count": 2, "coverage": {"skipped": []}},
            "curated DRC reports 2 violation(s) under deck 'sky130'",
        ),
        (
            None,
            {
                "status": "clean",
                "violation_count": 0,
                "coverage": {"skipped": [{"reason": "grid"}]},
            },
            "curated DRC reports 0 violation(s) under deck 'sky130'",
        ),
    ],
)
def test_layout_verdict_rejects(lvs_report, drc_report, reason):
    verdict = layout_verdict(
        "x.gds",
        "sky130",
        {},
        lvs=lambda p: lvs_report or _MATCH,
        drc=lambda p, d: drc_report or _CLEAN,
    )
    assert verdict == Verdict(False, (reason,))


def test_layout_verdict_reports_engine_errors():
    def failing(payload):
        raise LvsError("netgen missing")

    assert layout_verdict("x.gds", "sky130", {}, lvs=failing) == Verdict(
        False, ("LvsError: netgen missing",)
    )

    def failing_drc(path, deck):
        raise DrcError("no deck")

    assert layout_verdict(
        "x.gds", "sky130", {}, lvs=lambda p: _MATCH, drc=failing_drc
    ) == Verdict(False, ("DrcError: no deck",))


def test_layout_verdict_reads_this_modules_engine_names(monkeypatch):
    monkeypatch.setattr(vc, "run_lvs", lambda payload: {"status": "mismatch"})
    assert not layout_verdict("x.gds", "sky130", {}).ok


def test_channel_demand_counts_the_nets_joining_each_pair():
    request = {
        "routing": {"width_um": 0.17},
        "connectivity": [
            {
                "net": "n1",
                "pins": [{"block": "a", "port": "p"}, {"block": "b", "port": "p"}],
            },
            {
                "net": "n2",
                "pins": [
                    {"block": "b", "port": "q"},
                    {"block": "c", "port": "q"},
                    {"block": "b", "port": "r"},
                ],
            },
            {
                "net": "n3",
                "pins": [{"block": "a", "port": "s"}, {"block": "b", "port": "s"}],
            },
            {
                "net": "n4",
                "pins": [{"block": "a", "port": "t"}, {"block": "a", "port": "u"}],
            },
        ],
    }
    # One route width to jog through, then one 2 x width track pitch per
    # further net; a self-net joins no pair.
    assert channel_demand(request) == {
        ("a", "b"): pytest.approx(0.17 + 0.34),
        ("b", "c"): pytest.approx(0.17),
    }
    assert channel_demand({"connectivity": request["connectivity"]}) == {}


def test_lvs_reference_resolves_the_path_and_drops_unset_keys():
    spec = {
        "path": "ref.spice",
        "top": "T",
        "form": None,
        "deck": None,
        "device_map": None,
    }
    assert lvs_reference(spec, "/req") == {"top": "T", "netlist": "/req/ref.spice"}
    assert lvs_reference({"path": "/abs/ref.spice"}, "/req") == {
        "netlist": "/abs/ref.spice"
    }


def test_nesting_snapping_and_deck_grid():
    ring = {"x0": 0.0, "y0": 0.0, "x1": 10.0, "y1": 10.0}
    assert nested(ring, {"x0": 1.0, "y0": 1.0, "x1": 9.0, "y1": 9.0})
    assert not nested(ring, {"x0": 0.0, "y0": 1.0, "x1": 9.0, "y1": 9.0})
    assert not nested(ring, {"x0": 1.0, "y0": 1.0, "x1": 9.0, "y1": 11.0})
    assert snap_up(0.511, _GRID) == 0.515
    assert snap_up(0.51, _GRID) == 0.51
    assert snap_up(0.511, 0.0) == 0.511
    assert family_mfg_grid_um("sky130") == _GRID
    assert family_mfg_grid_um("no-such-deck") == 0.0


def test_compaction_requested_flag():
    assert compaction_requested(None, GenComposeError) is False
    assert compaction_requested({}, GenComposeError) is False
    assert compaction_requested({"compact": None}, GenComposeError) is False
    assert compaction_requested({"compact": False}, GenComposeError) is False
    assert compaction_requested({"compact": True}, GenComposeError) is True
    with pytest.raises(GenComposeError, match="options.compact must be a boolean"):
        compaction_requested({"compact": "yes"}, GenComposeError)


def test_compose_refuses_opt_in_without_a_reference_netlist():
    request = _request("block_0.gds")
    request["options"]["compact"] = True
    with pytest.raises(GenComposeError, match="requires request.netlist"):
        compose(request)
    request["options"]["compact"] = "yes"
    with pytest.raises(GenComposeError, match="options.compact must be a boolean"):
        compose(request)


def test_cli_text_prints_the_compaction_block(capsys):
    """Both commands' default text output summarise the search; nothing
    prints for a request that did not opt in."""
    from klayout_tools.cli import gen_compose_cmd, layout_plan_cmd

    block = {
        "status": "no_candidate",
        "reason": "rejected",
        "area_before_um2": 758.13,
        "area_after_um2": 758.13,
        "area_reduction_fraction": 0.0,
        "critical_path_x": {"span_um": 55.5, "gap_um": 3.0},
        "critical_path_y": None,
        "rejections": ["candidate 1 at back-off 0: LVS status is mismatch, not match"],
    }
    gen_compose_cmd._print_compaction({"compaction": block})
    out = capsys.readouterr().out
    assert "compaction:\n  status: no_candidate (rejected)\n" in out
    assert "  bbox area: 758.13 -> 758.13 um2 (0.0% smaller)\n" in out
    assert "  critical path x: span 55.5um, gaps 3um\n" in out
    assert "critical path y" not in out
    assert (
        "  rejected: candidate 1 at back-off 0: LVS status is mismatch, not match\n"
        in out
    )
    layout_plan_cmd._print_compaction({"compaction": block})
    plan = capsys.readouterr().out
    assert "  status: no_candidate (rejected)\n" in plan
    assert (
        "  rejected: candidate 1 at back-off 0: LVS status is mismatch, not match\n"
        in plan
    )
    assert "critical path" not in plan
    gen_compose_cmd._print_compaction({})
    layout_plan_cmd._print_compaction({})
    assert capsys.readouterr().out == ""
