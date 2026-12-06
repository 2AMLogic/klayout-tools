"""Well-tap repair for a bare well pin in ``klt gen-compose`` (#8879).

Each family's fixture is one imported stream with three cells: ``WELL`` (a
PFET in a well nobody tied, with a port declared on the bare well), ``PAD``
(a first-metal pad) and ``TIED`` (the same PFET in a well its author tied to
``VDD``). Ordinary compose must leave the net open and name the repair; the
replayed repair must put the first PFET's body on the routed net while the
adjacent tied well stays on ``VDD``, under the family's own extraction, LVS
and curated DRC decks.

The electrical oracle is the extracted PFET body net plus LVS
``body_verification``: ``klt lvs`` alone still reports ``match`` for a
floating body, so the contact-removal control below is what shows the check
is real. ``test_gen_compose_well_tap_site.py`` and
``test_gen_compose_well_tap_search.py`` import these fixtures for the site
and layer-search halves.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools import pdk
from klayout_tools.cli import main
from klayout_tools.decks import get_extraction_deck
from klayout_tools.drc import run_drc
from klayout_tools.extract import run_extract
from klayout_tools.gen_compose import compose
from klayout_tools.gen_compose_well_tap_site import stack_for
from klayout_tools.lvs import run_lvs
from test_gen_compose import _make_install

#: Per family: its deck and variant names, the drawn layers of the fixture's
#: own geometry, the implant margins the block author drew that geometry
#: with, the contact cut's side, and the gate length with its SPICE spelling.
_FAMILIES = {
    "sky130": {
        "variant": "sky130A",
        "well": (64, 20),
        "active": (65, 20),
        "tap": (65, 44),
        "implant": (93, 44),
        "poly": (66, 20),
        "pimplant": (94, 20),
        "contact": (66, 44),
        "cut": 0.17,
        "metal": (67, 20),
        "sd_margin": 0.125,
        "gate": 0.15,
        "length": "0.15u",
    },
    "gf180mcu": {
        "variant": "gf180mcuD",
        "well": (21, 0),
        "active": (22, 0),
        "tap": None,
        "implant": (32, 0),
        "poly": (30, 0),
        "pimplant": (31, 0),
        "contact": (33, 0),
        "cut": 0.22,
        "metal": (34, 0),
        "sd_margin": 0.25,
        "gate": 0.30,
        "length": "0.3u",
    },
    "sg13g2": {
        "variant": "sg13g2",
        "well": (31, 0),
        "active": (1, 0),
        "tap": None,
        "implant": (7, 0),
        "poly": (5, 0),
        "pimplant": (14, 0),
        "contact": (6, 0),
        "cut": 0.16,
        "metal": (8, 0),
        "sd_margin": 0.18,
        "gate": 0.30,
        "length": "0.3u",
    },
}

#: The well tie's diffusion and first-conductor squares, the 0.42um every
#: via-drop landing pad draws by default, and how far the TIED cell's author
#: extended its implant past the tie.
_TAP = 0.42
_TIE_MARGIN = {"sky130": 0.125, "gf180mcu": 0.16, "sg13g2": 0.18}
#: The well-tap request, as ``well_taps.suggested`` spells it.
_TIE = {"block": "WELL", "port": "B"}


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    """Scrub PDK env vars and empty the host search space (test_pdk.py)."""
    monkeypatch.delenv("PDK_ROOT", raising=False)
    monkeypatch.delenv("PDK", raising=False)
    monkeypatch.setattr(pdk, "STORE_DIRS", [])
    monkeypatch.setattr(pdk, "CONVENTIONAL_PREFIXES", [])


def _install(tmp_path, family):
    f = _FAMILIES[family]
    root = tmp_path / "pdk"
    _make_install(root, f["variant"])
    return f | {"deck": family, "root": str(root)}


def _pfet(f, box):
    """A PFET in a 3.2 x 2 well at the origin: diffusion, its p+ implant and
    a gate -- nothing ties the well."""
    box(f["well"], 0, 0, 3.2, 2)
    box(f["active"], 0.4, 0.6, 1.6, 1.4)
    margin = f["sd_margin"]
    box(f["pimplant"], 0.4 - margin, 0.6 - margin, 1.6 + margin, 1.4 + margin)
    box(f["poly"], 0.85, 0.45, 0.85 + f["gate"], 1.55)


def _tie(f, box, margin):
    """The tie the TIED cell's author drew at (2.6, 1.0): diffusion, its
    implant, a contact and a first-conductor pad."""
    half, grown = _TAP / 2, _TAP / 2 + margin
    diffusion = f["tap"] or f["active"]
    box(diffusion, 2.6 - half, 1 - half, 2.6 + half, 1 + half)
    if f["implant"]:
        box(f["implant"], 2.6 - grown, 1 - grown, 2.6 + grown, 1 + grown)
    box(
        f["contact"],
        2.6 - f["cut"] / 2,
        1 - f["cut"] / 2,
        2.6 + f["cut"] / 2,
        1 + f["cut"] / 2,
    )
    box(f["metal"], 2.6 - half, 1 - half, 2.6 + half, 1 + half)


def _cells(tmp_path, f, family, extra=()):
    """The three-cell stream: WELL, PAD and TIED. ``extra`` adds
    ``(layer key, x0, y0, x1, y1)`` boxes of the block author's own to WELL."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    for name in ("WELL", "PAD", "TIED"):
        cell = layout.create_cell(name)

        def box(layer, x0, y0, x1, y1, cell=cell):
            cell.shapes(layout.layer(*layer)).insert(kdb.DBox(x0, y0, x1, y1))

        if name != "PAD":
            _pfet(f, box)
        if name == "PAD":
            box(f["metal"], 0, 0, 2, 2)
        if name == "TIED":
            _tie(f, box, _TIE_MARGIN[family])
        for key, x0, y0, x1, y1 in extra if name == "WELL" else ():
            box(f[key], x0, y0, x1, y1)
    source = tmp_path / "cells.gds"
    layout.write(str(source))
    return source


def _request(tmp_path, family, *, port_x=2.6, extra=()):
    """Route the bare well ``WELL.B`` to ``PAD.P`` as net ``N`` and label
    ``TIED.V`` as ``VDD``, at the caller's explicit placement."""
    f = _install(tmp_path, family)
    source = _cells(tmp_path, f, family, extra)

    def block(name, ports):
        cell = {"gds_path": str(source), "cell_name": name, "ports": ports}
        return {"id": name, "cell": cell}

    def port(name, x, y, layer, direction):
        return {
            "name": name,
            "x_um": x,
            "y_um": y,
            "width_um": 1.2,
            "direction_deg": direction,
            "layer": {"layer": layer[0], "datatype": layer[1]},
        }

    return {
        "pdk": {"variant": f["variant"], "root": f["root"]},
        "blocks": [
            block("WELL", [port("B", port_x, 1.0, f["well"], 0)]),
            block("PAD", [port("P", 0.0, 1.0, f["metal"], 180)]),
            block("TIED", [port("V", 2.6, 1.0, f["metal"], 90)]),
        ],
        "placement": {
            "strategy": "explicit",
            "order": ["WELL", "PAD", "TIED"],
            "origins_um": {
                "WELL": {"x": 0, "y": 0},
                "PAD": {"x": 10, "y": 0},
                "TIED": {"x": 0, "y": 6},
            },
        },
        "connectivity": [
            {
                "net": "N",
                "pins": [{"block": "WELL", "port": "B"}, {"block": "PAD", "port": "P"}],
            }
        ],
        "pins": [{"net": "VDD", "block": "TIED", "port": "V"}],
        "routing": {"layer_role": "metal", "width_um": 1.2},
        "options": {"cell_name": "TOP", "output": str(tmp_path / "out.gds")},
    }


def _run(tmp_path, name, request, capsys, expected_exit):
    """The public CLI on ``request``: its exit code and JSON payload."""
    path = tmp_path / name
    path.write_text(json.dumps(request))
    code = main(["gen-compose", str(path), "--format", "json"])
    captured = capsys.readouterr()
    assert code == expected_exit, captured.err or captured.out
    return json.loads(captured.err if code == 1 else captured.out)


def _reference(tmp_path, f):
    """An independent reference: two PFETs, one body on ``N``, one on ``VDD``."""
    path = tmp_path / "ref.spice"
    path.write_text(
        ".subckt TIE N VDD\n"
        f"M0 a b c N pfet W=0.8u L={f['length']}\n"
        f"M1 d e f VDD pfet W=0.8u L={f['length']}\n"
        ".ends\n"
    )
    return path


def _compare(tmp_path, f, gds):
    return run_lvs(
        json.dumps(
            {
                "layout": {"file": str(gds), "deck": f["deck"]},
                "reference": {
                    "netlist": str(_reference(tmp_path, f)),
                    "top": "TIE",
                    "form": "subckt-call",
                    "deck": f["deck"],
                },
            }
        )
    )


def _body_nets(f, gds, tmp_path):
    """Every extracted PFET's body net, straight from extraction."""
    extracted = run_extract(str(gds), f["deck"], output=str(tmp_path / "x.spice"))
    return sorted(device["nets"]["b"] for device in extracted["devices"])


def _assert_connected(tmp_path, f, gds):
    """The repaired layout: both bodies where the reference says, LVS and
    curated DRC clean."""
    assert _body_nets(f, gds, tmp_path) == ["N", "VDD"]
    report = _compare(tmp_path, f, gds)
    assert report["status"] == "match", report["mismatches"]
    assert report["body_verification"]["status"] == "verified"
    assert run_drc(str(gds), f["deck"])["violation_count"] == 0


@pytest.mark.parametrize("family", sorted(_FAMILIES))
def test_ordinary_compose_names_the_repair_and_replay_connects_the_well(
    tmp_path, capsys, family
):
    request = _request(tmp_path, family)

    open_report = _run(tmp_path, "open.json", request, capsys, 3)
    assert open_report["unrouted_nets"] == ["N"]
    assert open_report["nets"][0]["routed"] is False
    taps = open_report["well_taps"]
    # A replayable request: the endpoint to add to connectivity[0].well_taps.
    assert taps["suggested"] == {"N": [dict(_TIE)]}
    assert taps["applied"] == {} and taps["failed"] == []
    deck = get_extraction_deck(family)
    stack = stack_for(deck, _FAMILIES[family]["variant"])

    def layer_json(layer):
        return None if layer is None else {"layer": layer[0], "datatype": layer[1]}

    assert taps["stack"] == {
        "well": layer_json(stack.well),
        "tap": layer_json(stack.tap),
        "implant": layer_json(stack.implant),
        "contact": layer_json(stack.contact),
        "conductor": layer_json(stack.conductor),
    }
    reason = open_report["nets"][0]["legs"][0]["reason"]
    assert "'B' on block 'WELL'" in reason and str(deck.nwell) in reason
    assert "requires a contacted well tap To connect 'WELL.B'" in reason
    assert '"block": "WELL", "port": "B"' in reason
    assert "request.connectivity[0].well_taps" in reason

    # The text output names the same repair.
    assert main(["gen-compose", str(tmp_path / "open.json")]) == 3
    text = capsys.readouterr().out
    assert "well_taps:" in text
    assert (
        'suggested: add {"block": "WELL", "port": "B"} to connectivity[].well_taps'
        in text
    )

    # Replay: the proposed request, through the same public CLI.
    request["connectivity"][0]["well_taps"] = taps["suggested"]["N"]
    request["options"]["output"] = str(tmp_path / "replay.gds")
    replay = _run(tmp_path, "replay.json", request, capsys, 0)
    assert replay["unrouted_nets"] == [] and replay["nets"][0]["routed"] is True
    assert replay["well_taps"]["applied"] == {"N": [dict(_TIE)]}
    assert (
        replay["well_taps"]["suggested"] == {} and replay["well_taps"]["failed"] == []
    )
    _assert_connected(
        tmp_path, _FAMILIES[family] | {"deck": family}, tmp_path / "replay.gds"
    )
    assert main(["gen-compose", str(tmp_path / "replay.json")]) == 0
    assert "applied: N -> well tap at WELL.B" in capsys.readouterr().out


@pytest.mark.parametrize("family", sorted(_FAMILIES))
def test_removing_the_contact_reopens_the_body_under_the_metal(tmp_path, family):
    """The electrical check is real: with the tie's contact gone the metal
    still overlaps the well, yet the body is no longer on the net."""
    request = _request(tmp_path, family)
    f = _FAMILIES[family] | {"deck": family}
    request["connectivity"][0]["well_taps"] = [dict(_TIE)]
    report = compose(request)
    assert report["unrouted_nets"] == []
    assert _body_nets(f, report["gds_path"], tmp_path) == ["N", "VDD"]

    layout = kdb.Layout()
    layout.read(report["gds_path"])
    top = layout.top_cell()
    probe = kdb.Region(kdb.Box(2500, 900, 2700, 1100))
    metal = kdb.Region(top.shapes(layout.layer(*f["metal"])))
    assert not metal.interacting(probe).is_empty()
    top.shapes(layout.layer(*f["contact"])).clear()
    broken = tmp_path / "broken.gds"
    layout.write(str(broken))

    bodies = _body_nets(f, broken, tmp_path)
    assert "VDD" in bodies and "N" not in bodies and len(bodies) == 2
    assert _compare(tmp_path, f, broken)["body_verification"]["status"] == "unverified"


def test_tie_reaches_a_backbone_above_the_first_conductor(tmp_path):
    """A met2 backbone reaches the tie through li1 and met1, and the tap
    diffusion keeps its full landing pad under ``routing.minimal_ladder``."""
    request = _request(tmp_path, "sky130")
    request["routing"].update(layer_role="metal2", minimal_ladder=True)
    request["connectivity"][0]["well_taps"] = [dict(_TIE)]
    report = compose(request)

    assert report["unrouted_nets"] == []
    assert report["well_taps"]["applied"] == {"N": [dict(_TIE)]}
    _assert_connected(
        tmp_path, _FAMILIES["sky130"] | {"deck": "sky130"}, report["gds_path"]
    )
    layout = kdb.Layout()
    layout.read(report["gds_path"])
    tap = kdb.Region(layout.top_cell().shapes(layout.layer(65, 44)))
    assert tap.bbox().width() * layout.dbu == pytest.approx(_TAP)


def _top_shapes(gds, layer):
    """Shapes drawn directly in the composed top cell on ``layer`` -- what
    compose itself drew, not the imported blocks' own geometry."""
    layout = kdb.Layout()
    layout.read(str(gds))
    index = layout.find_layer(*layer)
    return 0 if index is None else layout.top_cell().shapes(index).size()


def _bundle_request(tmp_path):
    """``WELL.B``, ``PAD.P`` and ``TIED.V`` as one net, placed so both legs
    from the bare well pin reach the via-drop resolution and are rejected."""
    request = _request(tmp_path, "sky130")
    del request["pins"]
    request["connectivity"][0]["pins"].append({"block": "TIED", "port": "V"})
    request["placement"]["origins_um"].update(
        WELL={"x": 0, "y": 4}, PAD={"x": 10, "y": 4}, TIED={"x": 5, "y": 0}
    )
    return request


def test_bundle_suggestion_names_each_endpoint_once_and_replays_verbatim(tmp_path):
    """Several legs open at one bare well pin suggest its tie once: the list
    is the exact value a caller copies into ``connectivity[].well_taps``,
    which rejects a repeated endpoint."""
    request = _bundle_request(tmp_path)
    report = compose(request)

    open_legs = [
        leg
        for leg in report["nets"][0]["legs"]
        if not leg["routed"] and "requires a contacted well tap" in leg["reason"]
    ]
    assert len(open_legs) == 2
    assert report["well_taps"]["suggested"] == {"N": [dict(_TIE)]}

    request["connectivity"][0]["well_taps"] = report["well_taps"]["suggested"]["N"]
    request["options"]["output"] = str(tmp_path / "replay.gds")
    assert compose(request)["unrouted_nets"] == []


def test_a_tie_is_applied_only_where_a_routed_leg_drew_it(tmp_path):
    """Positive control: the replayed tie is listed, and its tap and contact
    are in the layout."""
    request = _request(tmp_path, "sky130")
    request["connectivity"][0]["well_taps"] = [dict(_TIE)]
    report = compose(request)

    assert report["well_taps"]["applied"] == {"N": [dict(_TIE)]}
    for layer in (_FAMILIES["sky130"]["tap"], _FAMILIES["sky130"]["contact"]):
        assert _top_shapes(report["gds_path"], layer) > 0


def test_a_tie_on_a_net_that_stays_open_is_not_reported_as_drawn(tmp_path):
    """The tie is readied before routing, but a net whose route plane is off
    the deck's metals draws nothing -- ``applied`` must not say it did."""
    request = _request(tmp_path, "sky130")
    request["routing"]["layer_role"] = "poly"
    request["connectivity"][0]["well_taps"] = [dict(_TIE)]
    report = compose(request)

    assert report["unrouted_nets"] == ["N"]
    assert not report.get("well_taps", {}).get("applied")
    for layer in (_FAMILIES["sky130"]["tap"], _FAMILIES["sky130"]["contact"]):
        assert _top_shapes(report["gds_path"], layer) == 0


def test_sky130_tie_carries_nsdm_and_the_well_encloses_it_as_the_deck_demands(
    tmp_path,
):
    """Issue #9037: sky130A's tie is ``tap`` under ``nsdm``, drawn with the
    margin a ``klt gen`` ring tie gets, and the site holds it to the deck's
    own ``difftap.10`` well enclosure."""
    request = _request(tmp_path, "sky130")
    request["connectivity"][0]["well_taps"] = [dict(_TIE)]
    report = compose(request)

    assert report["well_taps"]["stack"]["implant"] == {"layer": 93, "datatype": 44}
    layout = kdb.Layout()
    layout.read(report["gds_path"])
    top = layout.top_cell()
    tap = kdb.Region(top.shapes(layout.layer(65, 44)))
    (nsdm,) = list(kdb.Region(top.shapes(layout.layer(93, 44))).each())
    assert nsdm.bbox() == tap.bbox().enlarged(125, 125)

    drc = run_drc(report["gds_path"], "sky130")
    assert drc["violation_count"] == 0, drc["rule_counts"]
    assert "tap.enclosed.nwell.1" not in drc["coverage"]["rules_skipped"]
    assert drc["rule_counts"].get("tap.enclosed.nwell.1", 0) == 0
