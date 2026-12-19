"""The layer suggestion search with a bare well pin to repair (#8879).

``routing.suggest_layers`` tries the well tap first and replays it through
the ordinary command; a site without room is a verified conflict. Fixtures
come from ``test_gen_compose_well_tap.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.gen_compose import compose
from test_gen_compose_well_tap import (
    _FAMILIES,
    _TIE,
    _assert_connected,
    _request,
    _run,
)

pytestmark = pytest.mark.usefixtures("pdk_isolation")


@pytest.mark.parametrize("family", sorted(_FAMILIES))
def test_suggest_layers_selects_the_well_tap_and_replays_it(tmp_path, capsys, family):
    request = _request(tmp_path, family)
    request["routing"]["suggest_layers"] = True

    report = _run(tmp_path, "suggest.json", request, capsys, 0)
    assert report["unrouted_nets"] == []
    suggestions = report["layer_suggestions"]
    assert suggestions["status"] == "resolved"
    # The repaired request, tried first, routes every net without moving a layer.
    assert suggestions["assignments"] == {}
    assert suggestions["candidates_evaluated"] == 2
    assert suggestions["candidates_evaluated"] <= suggestions["candidate_space"]
    assert suggestions["well_taps"] == {"N": [dict(_TIE)]}
    assert report["well_taps"]["applied"] == {"N": [dict(_TIE)]}
    _assert_connected(
        tmp_path, _FAMILIES[family] | {"deck": family}, Path(report["gds_path"])
    )

    # Replay through the ordinary command, exactly as the report says.
    del request["routing"]["suggest_layers"]
    request["connectivity"][0]["well_taps"] = suggestions["well_taps"]["N"]
    request["options"]["output"] = str(tmp_path / "replay.gds")
    replay = _run(tmp_path, "replay.json", request, capsys, 0)
    for key in ("blocks", "nets", "bbox_um", "well_taps", "unrouted_nets"):
        assert replay[key] == report[key]


def test_suggestion_search_still_tries_the_repair_with_every_net_pinned(
    tmp_path, capsys
):
    request = _request(tmp_path, "sky130")
    request["routing"]["suggest_layers"] = True
    request["connectivity"][0]["layer_role"] = "metal"

    report = _run(tmp_path, "pinned.json", request, capsys, 0)
    assert report["unrouted_nets"] == []
    suggestions = report["layer_suggestions"]
    assert suggestions["well_taps"] == {"N": [dict(_TIE)]}
    # The baseline plus the repaired request: both inside the reported space.
    assert suggestions["candidates_evaluated"] == suggestions["candidate_space"] == 2


def test_suggestion_search_reports_a_site_without_room_as_a_conflict(tmp_path, capsys):
    request = _request(tmp_path, "sky130", port_x=3.0)
    request["routing"]["suggest_layers"] = True

    report = _run(tmp_path, "conflict.json", request, capsys, 3)
    assert report["unrouted_nets"] == ["N"]
    suggestions = report["layer_suggestions"]
    assert suggestions["status"] == "conflict"
    assert suggestions["unresolved_nets"] == ["N"]
    # A conflict covered the whole space, repaired trial included.
    assert suggestions["candidates_evaluated"] == suggestions["candidate_space"]
    # Nothing completed with the tie, so there is nothing to replay.
    assert "well_taps" not in suggestions


def test_bundle_net_names_the_stranded_well_pin(tmp_path):
    request = _request(tmp_path, "sky130")
    del request["pins"]
    request["connectivity"][0]["pins"].append({"block": "TIED", "port": "V"})

    report = compose(request)
    assert report["unrouted_nets"] == ["N"]
    assert report["well_taps"]["suggested"] == {"N": [dict(_TIE)]}
    assert report["nets"][0]["status"] == "partial"
    (note,) = [n for n in report["drc_hints"]["notes"] if n.startswith("net 'N'")]
    assert "1 of 3 pins could not be connected into one net ('WELL.B')" in note
    # The leg the bare-well rejection left open names the repair.
    (open_leg,) = [
        leg
        for leg in report["nets"][0]["legs"]
        if not leg["routed"] and "requires a contacted well tap" in leg["reason"]
    ]
    assert "To connect 'WELL.B'" in open_leg["reason"]

    request["connectivity"][0]["well_taps"] = [dict(_TIE)]
    request["options"]["output"] = str(tmp_path / "replay.gds")
    assert compose(request)["unrouted_nets"] == []
