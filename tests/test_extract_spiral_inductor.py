"""Generated spiral inductors recognised on sky130, gf180mcu and sg13cmos5l
(issue #10072), with sg13g2's native markers through the same pipeline.

Each ``klt gen spiral_inductor --params '{"recognition_marker": true}'``
winding, both topologies and both shapes, passes ``klt drc``, extracts as one
``inductor``/``inductor3`` whose signal nets are the routes attached to the
advertised ports, and matches a reference ``X`` card under ``klt lvs``. The
recognition layers come from each deck's ``InductorDevice`` entry; the
fixtures here restate them so a deck edit cannot move a convention silently.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

import lvs_tmp_repo
from helpers.drc_verdicts import assert_transcribed_rules_pass
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.decks import get_deck, get_extraction_deck
from klayout_tools.decks.history import _rule_pairs
from klayout_tools.drc import run_drc
from klayout_tools.extract import run_extract
from klayout_tools.gen import GenError
from klayout_tools.gen_spiral_inductor import SHAPES
from klayout_tools.gen_spiral_inductor_spec import _RECOGNITION
from klayout_tools.lvs import run_lvs
from test_gen_spiral_inductor import _gen, _layout, _region, _texts
from test_gen_spiral_inductor import pdk_root as pdk_root

pytestmark = pytest.mark.usefixtures("pdk_isolation", "real_build_identity_git")
tmp_path = lvs_tmp_repo.tmp_path

#: ``variant, deck, marker, pin, pin label, device text, winding, underpass``.
_FAMILIES = (
    ("sky130A", "sky130", (82, 24), (82, 26), (82, 25), (82, 25), (72, 20), (71, 20)),
    (
        "gf180mcuD",
        "gf180mcu",
        (151, 5),
        (151, 6),
        (151, 10),
        (151, 10),
        (81, 0),
        (46, 0),
    ),
    (
        "ihp-sg13cmos5l",
        "sg13cmos5l",
        (27, 0),
        (27, 2),
        (27, 25),
        (63, 0),
        (126, 0),
        (50, 0),
    ),
    ("ihp-sg13g2", "sg13g2", (27, 0), (27, 2), (27, 25), (63, 0), (134, 0), (126, 0)),
)
_TURNS = {"single": 3.0, "symmetric_ct": 1.5}
_LABELS = {"single": ("LA", "LB"), "symmetric_ct": ("LA", "LB", "LC")}
_CLASS = {"single": "inductor", "symmetric_ct": "inductor3"}
#: The device text drawn at the marker's centre: the PDK's family name.
_TEXT = {"single": "inductor2", "symmetric_ct": "inductor3"}
_PORTS = {
    "single": ("PLUS_EXT", "MINUS_EXT"),
    "symmetric_ct": ("PLUS_EXT", "MINUS_EXT", "CT_EXT"),
}
_CASES = [
    (variant, shape, topology)
    for variant, *_ in _FAMILIES
    for shape in SHAPES
    for topology in _TURNS
]
#: The generator's cell name, which is also the reference netlist's top.
_TOP = "spiral_inductor_0"


def _pair(layer):
    return f"{layer[0]}/{layer[1]}"


def _family(variant):
    return next(f for f in _FAMILIES if f[0] == variant)


def _generate(tmp_path, root, variant, topology, shape="square", **params):
    return _gen(
        tmp_path,
        root,
        variant,
        name=f"{variant}_{topology}_{shape}",
        topology=topology,
        turns=_TURNS[topology],
        shape=shape,
        recognition_marker=True,
        **params,
    )


def _route_ports(gds, report, deck_name):
    """A named external route below every advertised port, on the port's own
    metal, labelled ``<PORT>_EXT`` on that metal's deck label layer."""
    layout = _layout(gds)
    top, deck = layout.top_cell(), get_extraction_deck(deck_name)
    ports = _PORTS[report["inductor"]["topology"]]
    for port, net in zip(report["ports"], ports, strict=True):
        x, y = round(port["x_um"] / layout.dbu), round(port["y_um"] / layout.dbu)
        half = round(port["width_um"] / (2 * layout.dbu))
        metal = (port["layer"]["layer"], port["layer"]["datatype"])
        route = kdb.Box(x - half, y - 4 * half, x + half, y)
        top.shapes(layout.layer(*metal)).insert(route)
        top.shapes(layout.layer(*deck.metal_labels[deck.metals.index(metal)])).insert(
            kdb.Text(net, kdb.Trans(route.center()))
        )
    layout.write(gds)


def _expected_nets(topology):
    return dict(zip("abc", _PORTS[topology], strict=False), sub="vsubs")


def _reference(topology, nets) -> str:
    nets = nets[: len(_PORTS[topology])]
    return (
        f".SUBCKT {_TOP} {' '.join([*nets, 'vsubs'])}\n"
        f"XD_L1 {' '.join([*nets, 'vsubs', _CLASS[topology]])}\n"
        f".ENDS {_TOP}\n"
    )


def _lvs(tmp_path, gds, deck_name, reference) -> dict:
    reference_path = tmp_path / "reference.spice"
    reference_path.write_text(reference)
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "layout": {"file": gds, "deck": deck_name},
                "reference": {
                    "netlist": str(reference_path),
                    "top": _TOP,
                    "deck": deck_name,
                },
                # A one-device cell otherwise has a pin-relabelling symmetry.
                "options": {"anchor_top_level_pins": True},
            }
        )
    )
    return run_lvs(str(request))


def _devices(report, class_name):
    return [d for d in report["devices"] if d["class"] == class_name]


def _assert_recognised(report, topology):
    assert report["device_counts"] == {_CLASS[topology]: 1}
    assert _devices(report, _CLASS[topology])[0]["nets"] == _expected_nets(topology)
    assert not [
        w
        for w in report["warnings"]
        if "carries an inductor label" in w or "extracts as plain wire" in w
    ]


# --------------------------------------------------------------------------- #
# The twelve new PDK x topology x shape cases, and sg13g2's native markers
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(("variant", "shape", "topology"), _CASES)
def test_recognised_winding_passes_drc_extracts_and_matches_its_reference(
    tmp_path, pdk_root, variant, shape, topology
):
    _, deck, marker, pin, pin_label, device_text, winding, underpass = _family(variant)
    report, gds = _generate(tmp_path, pdk_root, variant, topology, shape)

    assert_transcribed_rules_pass(run_drc(gds, deck))
    layout = _layout(gds)
    assert _region(layout, marker).bbox().width() == round(100.0 / layout.dbu)
    assert _region(layout, pin).count() == len(_LABELS[topology])
    # sky130 and gf180mcu carry the device text on the pin label layer too.
    pin_labels, device_texts = set(_LABELS[topology]), {_TEXT[topology]}
    shared = (device_texts | pin_labels) if pin_label == device_text else set()
    assert {t.string for t in _texts(layout, pin_label).each()} == pin_labels | shared
    assert {t.string for t in _texts(layout, device_text).each()} == (
        device_texts | shared
    )
    assert {(p["layer"]["layer"], p["layer"]["datatype"]) for p in report["ports"]} == {
        winding,
        underpass,
    }
    assert _pair(marker) in report["drc_hints"]["notes"][-1]

    _route_ports(gds, report, deck)
    _assert_recognised(
        run_extract(gds, deck, output=str(tmp_path / "routed.spice")), topology
    )

    matched = _lvs(tmp_path, gds, deck, _reference(topology, _PORTS[topology]))
    assert matched["status"] == "match", matched["mismatches"]
    assert matched["counts"]["devices"] == {"layout": 1, "reference": 1, "matched": 1}
    # `A` and `B` are equivalent: the outer ends swapped still match.
    swapped = ("MINUS_EXT", "PLUS_EXT", "CT_EXT")
    assert _lvs(tmp_path, gds, deck, _reference(topology, swapped))["status"] == "match"


@pytest.mark.parametrize(
    ("variant", "shape"), [(v, s) for v, *_ in _FAMILIES for s in SHAPES]
)
def test_centre_tap_swapped_with_an_outer_net_is_a_mismatch(
    tmp_path, pdk_root, variant, shape
):
    """`C` is a terminal of its own: no equivalence lets the tap land on an
    outer end's net."""
    _, deck, *_ = _family(variant)
    report, gds = _generate(tmp_path, pdk_root, variant, "symmetric_ct", shape)
    _route_ports(gds, report, deck)

    mismatch = _lvs(
        tmp_path,
        gds,
        deck,
        _reference("symmetric_ct", ("CT_EXT", "MINUS_EXT", "PLUS_EXT")),
    )

    assert mismatch["status"] == "mismatch"
    assert mismatch["counts"]["devices"]["matched"] == 0


@pytest.mark.parametrize(
    ("variant", "topology"), [(v, t) for v, *_ in _FAMILIES for t in _TURNS]
)
def test_unsupported_metal_pair_is_an_actionable_error(
    tmp_path, pdk_root, variant, topology
):
    """A winding one level below the top leaves a terminal on a metal the
    recognition does not connect; the error names the pair it needs."""
    _, deck, *_ = _family(variant)
    levels = len(get_extraction_deck(deck).metals)

    with pytest.raises(GenError, match=f"{deck} recognition_marker requires"):
        _generate(tmp_path, pdk_root, variant, topology, winding_metal=levels - 1)


# --------------------------------------------------------------------------- #
# Controls
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("variant", [f[0] for f in _FAMILIES if f[1] != "sg13g2"])
def test_unmarked_winding_extracts_as_one_continuous_metal_net(
    tmp_path, pdk_root, variant
):
    """Without the marker nothing is recognised: the spiral's two routed
    terminals are one net, exactly as before."""
    _, deck, marker, pin, pin_label, device_text, *_ = _family(variant)
    report, gds = _gen(
        tmp_path, pdk_root, variant, name=f"{variant}_unmarked", topology="single"
    )
    assert all(
        _region(_layout(gds), layer).is_empty() for layer in (marker, pin, device_text)
    )
    assert _texts(_layout(gds), pin_label).is_empty()

    _route_ports(gds, report, deck)
    extracted = run_extract(gds, deck, output=str(tmp_path / "unmarked.spice"))

    assert extracted["device_counts"] == {}
    assert [m["net"] for m in extracted["merged_net_labels"]] == ["MINUS_EXT|PLUS_EXT"]


#: One drawn poly resistor per deck, each its own golden-pair fixture's
#: shape: ``(class, label layer, [(layer, box um)])``. Labels ``RA``/``RB``
#: sit over the two end pads.
_RESISTORS = {
    "sky130": (
        "res_generic_po",
        (67, 5),
        [
            ((66, 20), (0.0, 0.0, 12.0, 1.0)),
            ((66, 13), (3.0, 0.0, 9.0, 1.0)),
            ((66, 44), (0.1, 0.3, 0.3, 0.7)),
            ((66, 44), (11.7, 0.3, 11.9, 0.7)),
            ((67, 20), (0.0, 0.2, 0.4, 0.8)),
            ((67, 20), (11.6, 0.2, 12.0, 0.8)),
        ],
    ),
    "gf180mcu": (
        "ppolyf_u",
        (34, 10),
        [
            ((30, 0), (0.0, 0.0, 12.0, 1.0)),
            ((110, 5), (3.0, 0.0, 9.0, 1.0)),
            ((31, 0), (2.8, -0.2, 9.2, 1.2)),
            ((49, 0), (2.8, -0.2, 9.2, 1.2)),
            ((33, 0), (0.1, 0.3, 0.3, 0.7)),
            ((33, 0), (11.7, 0.3, 11.9, 0.7)),
            ((34, 0), (0.0, 0.2, 0.4, 0.8)),
            ((34, 0), (11.6, 0.2, 12.0, 0.8)),
        ],
    ),
    "sg13cmos5l": (
        "rsil",
        (8, 2),
        [
            ((5, 0), (0.0, 0.0, 12.0, 1.0)),
            ((128, 0), (3.0, 0.0, 9.0, 1.0)),
            ((111, 0), (2.8, -0.2, 9.2, 1.2)),
            ((24, 0), (2.8, -0.2, 9.2, 1.2)),
            ((6, 0), (0.1, 0.3, 0.3, 0.7)),
            ((6, 0), (11.7, 0.3, 11.9, 0.7)),
            ((8, 0), (0.0, 0.2, 0.4, 0.8)),
            ((8, 0), (11.6, 0.2, 12.0, 0.8)),
        ],
    ),
}


@pytest.mark.parametrize("deck_name", sorted(_RESISTORS))
def test_collision_control_keeps_the_deck_s_device_recognition_intact(
    tmp_path, pdk_root, deck_name
):
    """A recognised inductor beside one of the deck's own poly resistors:
    both extract, the resistor on its own labelled nets."""
    variant = next(f[0] for f in _FAMILIES if f[1] == deck_name)
    class_name, label_layer, shapes = _RESISTORS[deck_name]
    report, gds = _generate(tmp_path, pdk_root, variant, "single")
    _route_ports(gds, report, deck_name)
    layout = _layout(gds)
    top = layout.top_cell()
    for layer, (x0, y0, x1, y1) in shapes:
        top.shapes(layout.layer(*layer)).insert(
            kdb.Box(
                round((x0 + 200.0) * 1000),
                round(y0 * 1000),
                round((x1 + 200.0) * 1000),
                round(y1 * 1000),
            )
        )
    for name, x in (("RA", 200.2), ("RB", 211.8)):
        top.shapes(layout.layer(*label_layer)).insert(
            kdb.Text(name, kdb.Trans(round(x * 1000), 500))
        )
    layout.write(gds)

    extracted = run_extract(gds, deck_name, output=str(tmp_path / "collision.spice"))

    assert extracted["device_counts"] == {"inductor": 1, class_name: 1}
    resistor = _devices(extracted, class_name)[0]
    assert (resistor["nets"]["a"], resistor["nets"]["b"]) == ("RA", "RB")
    assert _devices(extracted, "inductor")[0]["nets"] == _expected_nets("single")


def _device_layers(device) -> set[tuple[int, int]]:
    """Every ``(layer, datatype)`` a device entry names."""
    layers = set()
    for value in vars(device).values():
        if isinstance(value, tuple) and value and isinstance(value[0], int):
            layers.add(value)
        elif isinstance(value, tuple):
            layers.update(v for v in value if isinstance(v, tuple))
    return layers


@pytest.mark.parametrize("deck_name", sorted({f[1] for f in _FAMILIES}))
def test_recognition_layers_share_no_other_device_role_or_drc_rule(deck_name):
    """The layers the entries read belong to no other device family of the
    deck and to no curated DRC rule, with sg13g2's one intended overlap: its
    MIM capacitors exclude ``IND.drawing``/``IND.pin``, the PDK's own
    ``mimcap_exclude``. cmos5l declares no MIM capacitor, so its ``IND``
    layers are the inductors' alone."""
    deck = get_extraction_deck(deck_name)
    inductors = set().union(
        *(set(inductor.recognition_layers) for inductor in deck.inductors)
    )
    entries = (
        *deck.bipolars,
        *deck.capacitors,
        *deck.mom_capacitors,
        *deck.resistors,
        *deck.diodes,
        *deck.mos_capacitors,
        *deck.mos_flavours,
        *deck.unmodelled_families,
        *deck.unsupported_device_markers,
    )
    others = set().union(*map(_device_layers, entries))
    others -= {None}
    others.update(
        layer
        for layer in (deck.dummy, deck.poly_interconnect, deck.substrate_isolation)
        if layer is not None
    )
    rule_layers = {pair for rule in get_deck(deck_name) for pair in _rule_pairs(rule)}

    mim_exclusion = {(27, 0), (27, 2)} if deck_name == "sg13g2" else set()
    assert inductors & others == mim_exclusion
    assert not inductors & rule_layers


def test_a_family_without_a_curated_rule_is_refused(tmp_path, pdk_root, monkeypatch):
    monkeypatch.delitem(_RECOGNITION, "sky130")

    with pytest.raises(GenError, match="recognition_marker is only drawn.*not sky130"):
        _generate(tmp_path, pdk_root, "sky130A", "single")
