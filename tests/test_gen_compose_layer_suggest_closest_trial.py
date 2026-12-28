"""The closest trial of an incomplete layer search (#9071).

``routing.suggest_layers`` publishes ``layer_suggestions.closest_trial``
when no assignment routed every net but a trial left fewer nets open than
the original request. Every fixture replays the partial mapping through the
ordinary command and checks that it reproduces the trial's open nets.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.cli import main
from klayout_tools.gen_compose_layer_suggest_closest import note_closest_trial
from test_gen_compose import pdk_root as pdk_root
from test_gen_compose_blocking_net import _three_net_crossing_request
from test_gen_compose_layer_suggest_baseline import _run_cli
from test_gen_compose_well_tap import _TIE
from test_gen_compose_well_tap import _request as _well_pin_request

pytestmark = pytest.mark.usefixtures("pdk_isolation")


def _mode(request, **routing):
    """A deep copy of ``request`` with the suggestion mode switched on."""
    mode_on = json.loads(json.dumps(request))
    mode_on["routing"]["suggest_layers"] = True
    mode_on["routing"].update(routing)
    return mode_on


def _duplicate(request, report, block_id, origin):
    """Place a second instance of the block whose generator report is ``report``."""
    request["blocks"].append({"id": block_id, "generator_report": report})
    request["placement"]["order"].append(block_id)
    request["placement"]["origins_um"][block_id] = origin


def _lane_net(blocks, waypoints, **entry):
    """A vertical net between a bn1- and a bs1-style duplicate, on the lane
    its waypoints name."""
    top, bottom = blocks
    return {
        "pins": [{"block": top, "port": "P2"}, {"block": bottom, "port": "P1"}],
        "waypoints_um": waypoints,
        **entry,
    }


def _two_open_verticals(tmp_path, pdk_root):
    """The three-net crossing without its cross-block retry: NET_V1 and
    NET_V2 both cross NET_H on the primary plane and stay open."""
    request, reports = _three_net_crossing_request(
        tmp_path, pdk_root, tmp_path / "result.gds"
    )
    del request["routing"]["cross_block_layer_role"]
    return request, reports


def _replay(request, trial):
    """The ordinary command's request with a closest trial's roles pinned
    and its well taps requested: the replay the docs describe."""
    replay = json.loads(json.dumps(request))
    for key in ("suggest_layers", "suggest_layers_budget"):
        replay["routing"].pop(key, None)
    for entry in replay["connectivity"]:
        if entry["net"] in trial["assignments"]:
            entry["layer_role"] = trial["assignments"][entry["net"]]
        for tap in trial.get("well_taps", {}).get(entry["net"], ()):
            entry.setdefault("well_taps", []).append(dict(tap))
    return replay


def _replayed_open_nets(path, request, trial, capsys):
    """Top-level ``unrouted_nets`` of replaying ``trial`` through the CLI."""
    replay = _run_cli(path, _replay(request, trial), capsys, 3)
    assert "layer_suggestions" not in replay
    return replay["unrouted_nets"]


def test_budget_exhausted_publishes_the_closest_trial_and_it_replays(
    tmp_path, pdk_root, capsys
):
    request, _ = _two_open_verticals(tmp_path, pdk_root)
    path = tmp_path / "suggest.json"
    mode_on = _mode(request, suggest_layers_budget=2)
    result = _run_cli(path, mode_on, capsys, 3)
    suggestions = result["layer_suggestions"]
    assert suggestions["status"] == "budget_exhausted"
    # The baseline and one candidate: NET_V2 alone moves to metal2.
    assert suggestions["candidates_evaluated"] == 2
    assert result["unrouted_nets"] == ["NET_V1", "NET_V2"]
    assert suggestions["assignments"] == {}
    assert suggestions["closest_trial"] == {
        "assignments": {"NET_V2": "metal2"},
        "unresolved_nets": ["NET_V1"],
        "nets_closed": ["NET_V2"],
        "nets_opened": [],
    }
    assert suggestions["unresolved_nets"] == ["NET_V1"]
    # The response is still the request's own (mode-off) outcome, and two
    # runs of the same request publish the same closest trial.
    plain = _run_cli(path, request, capsys, 3)
    assert {k: v for k, v in result.items() if k != "layer_suggestions"} == plain
    assert _run_cli(path, mode_on, capsys, 3) == result

    trial = suggestions["closest_trial"]
    assert _replayed_open_nets(tmp_path / "replay.json", request, trial, capsys) == [
        "NET_V1"
    ]

    # The default text output names the partial mapping.
    assert main(["gen-compose", str(path)]) == 3
    text = capsys.readouterr().out
    assert "closest trial (partial): NET_V2 -> metal2" in text
    assert "unresolved in closest trial: NET_V1" in text
    assert "suggested:" not in text

    # Pinning the partial mapping and searching again covers the smaller space.
    pinned = _mode(request)
    pinned["connectivity"][2]["layer_role"] = trial["assignments"]["NET_V2"]
    resolved = _run_cli(path, pinned, capsys, 0)["layer_suggestions"]
    assert resolved["status"] == "resolved"
    assert resolved["assignments"] == {"NET_V1": "metal3"}
    assert resolved["candidate_space"] < suggestions["candidate_space"]
    assert "closest_trial" not in resolved


def test_conflict_publishes_the_closest_trial_and_it_replays(
    tmp_path, pdk_root, capsys
):
    request, reports = _three_net_crossing_request(
        tmp_path, pdk_root, tmp_path / "result.gds"
    )
    # NET_V2 is pinned over NET_V1's lane on the same plane, so it can never
    # be drawn: no assignment routes every net. X is a third net on the
    # shared lane, pinned to the primary plane, where it crosses NET_H.
    request["connectivity"][1]["layer_role"] = "metal2"
    request["connectivity"][2]["layer_role"] = "metal2"
    _duplicate(request, reports["bn1"], "xn", {"x": 10.0, "y": 35.0})
    _duplicate(request, reports["bs1"], "xs", {"x": 18.0, "y": -5.0})
    request["connectivity"].append(
        {
            "net": "X",
            **_lane_net(
                ("xn", "xs"), [[16.0, 35.21], [16.0, -5.21]], layer_role="metal"
            ),
        }
    )
    result = _run_cli(tmp_path / "suggest.json", _mode(request), capsys, 3)
    suggestions = result["layer_suggestions"]
    assert suggestions["status"] == "conflict"
    assert result["unrouted_nets"] == ["NET_V2", "X"]
    # Only NET_H is searchable: the baseline and its five alternative planes.
    assert suggestions["candidates_evaluated"] == suggestions["candidate_space"] == 6
    # NET_H on metal2 crosses the pinned lanes and opens NET_V1 as well; on
    # metal3 it frees X and only NET_V2 stays open, the best any trial does.
    assert suggestions["closest_trial"] == {
        "assignments": {"NET_H": "metal3"},
        "unresolved_nets": ["NET_V2"],
        "nets_closed": ["X"],
        "nets_opened": [],
    }
    assert _replayed_open_nets(
        tmp_path / "replay.json", request, suggestions["closest_trial"], capsys
    ) == ["NET_V2"]


def test_closest_trial_names_the_nets_it_opened(tmp_path, pdk_root, capsys):
    request, reports = _two_open_verticals(tmp_path, pdk_root)
    # NET_V2 leaves the shared lane for x=22, so neither vertical blocks the
    # other once NET_H leaves the primary plane.
    request["connectivity"][2]["waypoints_um"] = [[22.0, 45.21], [22.0, -15.21]]
    for entry in request["connectivity"][1:]:
        entry["layer_role"] = "metal"
    # Q is routed first and owns metal2, the plane the one candidate moves
    # NET_H to.
    _duplicate(request, reports["bn1"], "qn", {"x": 2.0, "y": 25.0})
    _duplicate(request, reports["bs1"], "qs", {"x": 8.0, "y": 5.0})
    request["connectivity"].insert(
        0,
        {
            "net": "Q",
            **_lane_net(("qn", "qs"), [[8.0, 25.21], [8.0, 5.21]], layer_role="metal2"),
        },
    )
    mode_on = _mode(request, suggest_layers_budget=2)
    suggestions = _run_cli(tmp_path / "suggest.json", mode_on, capsys, 3)[
        "layer_suggestions"
    ]
    assert suggestions["status"] == "budget_exhausted"
    # The trial frees both verticals, but its own backbone crosses Q: fewer
    # nets open, yet not a subset of the original request's open nets.
    assert suggestions["closest_trial"] == {
        "assignments": {"NET_H": "metal2"},
        "unresolved_nets": ["NET_H"],
        "nets_closed": ["NET_V1", "NET_V2"],
        "nets_opened": ["NET_H"],
    }
    replay = _run_cli(
        tmp_path / "replay.json",
        _replay(request, suggestions["closest_trial"]),
        capsys,
        3,
    )
    assert replay["unrouted_nets"] == ["NET_H"]
    assert all(net["routed"] for net in replay["nets"] if net["net"] != "NET_H")


def test_closest_trial_carries_the_well_taps_its_request_ran_with(tmp_path, capsys):
    request = _well_pin_request(tmp_path, "sky130")
    well = next(block for block in request["blocks"] if block["id"] == "WELL")
    pad = next(block for block in request["blocks"] if block["id"] == "PAD")
    # N2 ends at the same cell's pin at x=3.0, where the well tie does not
    # fit: every trial leaves it open, so the search has no winner.
    request["blocks"] += [
        {
            **well,
            "id": "STUCK",
            "cell": {
                **well["cell"],
                "ports": [{**well["cell"]["ports"][0], "x_um": 3.0}],
            },
        },
        {**pad, "id": "PAD2"},
    ]
    request["placement"]["order"] += ["STUCK", "PAD2"]
    request["placement"]["origins_um"].update(
        {"STUCK": {"x": 0, "y": 12}, "PAD2": {"x": 10, "y": 12}}
    )
    request["connectivity"].append(
        {
            "net": "N2",
            "pins": [{"block": "STUCK", "port": "B"}, {"block": "PAD2", "port": "P"}],
        }
    )
    # With N pinned, the space is N2's five planes and the repaired request.
    request["connectivity"][0]["layer_role"] = "metal"
    result = _run_cli(tmp_path / "suggest.json", _mode(request), capsys, 3)
    suggestions = result["layer_suggestions"]
    assert suggestions["status"] == "conflict"
    assert suggestions["candidates_evaluated"] == suggestions["candidate_space"] == 7
    assert result["unrouted_nets"] == ["N", "N2"]
    # Nothing completed with the ties, so the block itself still carries none.
    assert "well_taps" not in suggestions
    assert suggestions["closest_trial"] == {
        "assignments": {},
        "unresolved_nets": ["N2"],
        "nets_closed": ["N"],
        "nets_opened": [],
        "well_taps": {"N": [dict(_TIE)], "N2": [{"block": "STUCK", "port": "B"}]},
    }
    replay = _run_cli(
        tmp_path / "replay.json",
        _replay(request, suggestions["closest_trial"]),
        capsys,
        3,
    )
    assert replay["unrouted_nets"] == ["N2"]
    assert replay["well_taps"]["applied"] == {"N": [dict(_TIE)]}
    # A trial that moved no net names no mapping in the text output either.
    assert main(["gen-compose", str(tmp_path / "suggest.json")]) == 3
    text = capsys.readouterr().out
    assert "unresolved in closest trial: N2" in text
    assert "closest trial (partial)" not in text


def test_closest_trial_is_absent_when_no_trial_left_fewer_nets_open(
    tmp_path, pdk_root, capsys
):
    request, _ = _three_net_crossing_request(
        tmp_path, pdk_root, tmp_path / "result.gds"
    )
    # A verified conflict whose only open net no assignment moves.
    pinned = _mode(request)
    pinned["connectivity"][1]["layer_role"] = "metal2"
    pinned["connectivity"][2]["layer_role"] = "metal2"
    # The budget spent on the baseline alone: no trial ran.
    baseline_only = _mode(request, suggest_layers_budget=1)
    del baseline_only["routing"]["cross_block_layer_role"]
    # Resolved searches, with a mapping and without one.
    solved = _mode(request)
    already_routing = _mode(request)
    for entry in already_routing["connectivity"]:
        entry["layer_role"] = "metal2"
    already_routing["connectivity"][0]["layer_role"] = "metal"
    already_routing["connectivity"][2]["layer_role"] = "metal3"

    path = tmp_path / "suggest.json"
    cases = [
        ("conflict", pinned, 3),
        ("budget_exhausted", baseline_only, 3),
        ("resolved", solved, 0),
        ("resolved", already_routing, 0),
    ]
    for status, mode_on, code in cases:
        suggestions = _run_cli(path, mode_on, capsys, code)["layer_suggestions"]
        assert suggestions["status"] == status
        assert "closest_trial" not in suggestions


def test_closed_and_opened_nets_follow_declaration_order():
    connectivity = [{"net": net} for net in ("X", "Z", "B", "A")]
    search = SimpleNamespace(best_climbs=(0, 1), best_unrouted=["A"])
    block = {}
    note_closest_trial(block, search, connectivity, (0, 1), ("metal2",), ["B", "Z"], {})
    assert block["closest_trial"] == {
        "assignments": {"Z": "metal2"},
        "unresolved_nets": ["A"],
        "nets_closed": ["Z", "B"],
        "nets_opened": ["A"],
    }
    # Nothing records a trial that left as many nets open, or none at all.
    for climbs, open_nets in (((1, 0), ["B", "Z"]), (None, ["B", "Z"])):
        block = {}
        search = SimpleNamespace(best_climbs=climbs, best_unrouted=open_nets)
        note_closest_trial(
            block, search, connectivity, (0, 1), ("metal2",), ["B", "Z"], {}
        )
        assert block == {}
