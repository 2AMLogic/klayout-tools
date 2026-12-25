"""``power_ports`` facts for a ``pins[].conductor_only`` entry (issue
#10916).

The entry has no label, so the label gate alone is skipped for its port:
``label_found`` stays ``false``, ``label_reason`` is ``null`` and the fact
carries ``conductor_only: true``. Every other gate -- drawn geometry, edge
band, approach channel, allowed layers -- still applies, and ``klt signoff``
re-grades the same facts through the pure graders.

The entry's ``pins`` check and the descriptor validation live in
``test_socket_check_conductor_only.py``, whose block fixture is shared here.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools.socket_check import assess_power_port, grade_power_ports
from test_socket_check import MET1, MET1_LABEL, MET4
from test_socket_check_conductor_only import _block, _box, _centre, _check, _run

VSS_BOX = (9.0, 4.0, 10.0, 5.0)
EDGE_RAIL = (0.0, 7.0, 10.0, 8.0)
VDD_BOX = (4.0, 4.0, 6.0, 6.0)


def _supply_layout(
    *,
    rail=EDGE_RAIL,
    vdd_box=VDD_BOX,
    rail_layer=MET1,
    vdd_box_layer=MET1,
    extra_met1=(),
) -> kdb.Layout:
    """A 10x10 um block: VSS drawn and labelled on met1 at the right edge;
    the labelled VDD entry over ``vdd_box`` with its text on 68/5; the
    conductor-only VDD landing on ``rail``. The ``*_layer`` arguments move a
    shape off met1, leaving its label or entry over no met1 conductor."""
    drawn = [
        (MET1, _box(VSS_BOX)),
        (vdd_box_layer, _box(vdd_box)),
        (rail_layer, _box(rail)),
    ]
    drawn += [(MET1, _box(rect)) for rect in extra_met1]
    texts = [
        ("VSS", MET1, _centre(VSS_BOX)),
        ("VDD", MET1_LABEL, _centre(vdd_box)),
    ]
    return _block(drawn, texts=texts, vdd_label=False)


def _supply_pins(*, rail=EDGE_RAIL, vdd_box=VDD_BOX) -> list[dict]:
    return [
        {
            "name": "VDD",
            "layer": list(MET1_LABEL),
            "x": _centre(vdd_box)[0],
            "y": _centre(vdd_box)[1],
            "use": "POWER",
        },
        {
            "name": "VDD",
            "layer": list(MET1),
            "x": _centre(rail)[0],
            "y": _centre(rail)[1],
            "use": "POWER",
            "conductor_only": True,
        },
        {
            "name": "VSS",
            "layer": list(MET1),
            "x": _centre(VSS_BOX)[0],
            "y": _centre(VSS_BOX)[1],
            "use": "GROUND",
        },
    ]


def _run_supply(tmp_path, *, power_ports=None, **layout) -> dict:
    layout_kwargs = {"rail": EDGE_RAIL, "vdd_box": VDD_BOX, **layout}
    return _run(
        tmp_path,
        layout=_supply_layout(**layout_kwargs),
        pins=_supply_pins(rail=layout_kwargs["rail"], vdd_box=layout_kwargs["vdd_box"]),
        outline=(0.0, 0.0, 10.0, 10.0),
        power_ports={} if power_ports is None else power_ports,
    )


def _vdd_ports(report: dict) -> list[dict]:
    return [p for p in report["power_ports"]["ports"] if p["name"] == "VDD"]


def _conductor_port(report: dict) -> dict:
    (port,) = [p for p in _vdd_ports(report) if p.get("conductor_only")]
    return port


def test_edge_accessible_conductor_only_port_counts_for_its_supply_name(tmp_path):
    """The labelled entry's own conductor is interior: the supply passes on
    the conductor-only landing alone."""
    report = _run_supply(tmp_path)

    assert report["status"] == "pass", _check(report, "power_ports")
    assert _check(report, "power_ports")["violations"] == []
    labelled, conductor = _vdd_ports(report)
    assert "conductor_only" not in labelled
    assert labelled["label_found"] is True
    assert labelled["edge_distance_um"]["left"] == 4.0
    assert conductor["conductor_only"] is True
    assert conductor["label_found"] is False
    assert conductor["label_reason"] is None
    assert conductor["geometry_source"] == "drawn"
    assert conductor["metal_layer"] == "68/20"
    assert ["conductor_only" in p for p in report["power_ports"]["ports"]] == [
        False,
        True,
        False,
    ]


def test_conductor_only_port_is_regraded_by_the_pure_graders(tmp_path):
    ports = _run_supply(tmp_path)["power_ports"]["ports"]
    (labelled,) = [
        p
        for p in _vdd_ports({"power_ports": {"ports": ports}})
        if not p.get("conductor_only")
    ]

    assert grade_power_ports(ports, edge_band_um=0.0) == []
    assert assess_power_port(
        _conductor_port({"power_ports": {"ports": ports}}), edge_band_um=0.0
    ) == (
        None,
        ["left", "right"],
    )
    assert assess_power_port(labelled, edge_band_um=0.0) == ("interior_only", [])


NON_LABEL_GATES = [
    ("interior_only", {"rail": (3.0, 7.0, 7.0, 8.0)}, {}, "interior_only"),
    (
        "no_drawn_geometry",
        {"rail_layer": MET4, "vdd_box_layer": MET4},
        {},
        "no_drawn_geometry",
    ),
    (
        "channel_blocked",
        {"rail": (1.0, 7.0, 2.0, 8.0), "extra_met1": [(0.0, 7.2, 0.8, 7.8)]},
        {"edge_band_um": 1.0},
        "channel_blocked",
    ),
    ("layer_disallowed", {}, {"allowed_layers": [[71, 20]]}, "layer_disallowed"),
]


@pytest.mark.parametrize(
    ("case", "layout", "power_ports", "reason"),
    NON_LABEL_GATES,
    ids=[row[0] for row in NON_LABEL_GATES],
)
def test_conductor_only_port_still_meets_every_non_label_gate(
    tmp_path, case, layout, power_ports, reason
):
    report = _run_supply(tmp_path, power_ports=power_ports, **layout)
    parameters = report["power_ports"]["parameters"]
    violations = [
        (v["pin"], v["reason"]) for v in _check(report, "power_ports")["violations"]
    ]

    assert report["status"] == "fail"
    grade = {
        key: parameters[key] for key in ("edge_band_um", "edges", "allowed_layers")
    }
    assert assess_power_port(_conductor_port(report), **grade) == (reason, [])
    assert [
        v["reason"]
        for v in grade_power_ports(report["power_ports"]["ports"], **grade)
        if v["pin"] == "VDD"
    ] == [reason]
    assert ("VDD", reason) in violations
