"""``mos_array`` ``gate_contacts`` (issue #10573): a contacted parallel unit's
gate comb takes one contact per finger under one continuous local-metal strap
in ``"per_finger"`` mode, and keeps the pre-change single centred contact
otherwise."""

from __future__ import annotations

import pytest

from helpers.pdk_install_fixtures import make_install
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools import gen
from klayout_tools.drc import run_drc
from klayout_tools.extract import run_extract
from klayout_tools.gen import GenError, generate, list_generators
from klayout_tools.gen_layer_params import PDK_ROLE_LAYERS

pytestmark = pytest.mark.usefixtures("pdk_isolation")

VARIANT = {"sky130": "sky130A", "gf180mcu": "gf180mcuD", "sg13g2": "ihp-sg13g2"}
PAD_UM = gen.CONTACT_SIZE_UM + 2 * gen.ENCLOSURE_MARGIN_UM


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    for variant in VARIANT.values():
        make_install(root, variant, assets=())
    return root


def _generate(tmp_path, pdk_root, name, deck="sky130", **params):
    """A one-unit `mos_array` (rows=cols=1, no dummies), the shape of the
    issue's own repro; returns the GDS path and the `klt gen` report."""
    output = tmp_path / f"{name}.gds"
    report = generate(
        {
            "generator": "mos_array",
            "pdk": {"variant": VARIANT[deck], "root": str(pdk_root)},
            "params": {
                "w_um": 1.0,
                "l_um": 0.28,
                "rows": 1,
                "cols": 1,
                "dummy": 0,
                **params,
            },
            "options": {"output": str(output)},
        }
    )
    return output, report


def _port(report, name):
    return next(p for p in report["ports"] if p["name"] == name)


def _layer(deck, role):
    return {
        "layer": PDK_ROLE_LAYERS[deck][role][0],
        "datatype": PDK_ROLE_LAYERS[deck][role][1],
        "name": None,
    }


def _geometry(gds_path, deck):
    """``(dbu, {role: Region})`` of a generated cell, recursive over its
    sub-cells, on the deck's own role layers. The shapes are copied out of
    the stream, so the regions do not depend on the layout staying alive."""
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.read(str(gds_path))
    top = layout.top_cell()
    regions = {}
    for role in ("active", "poly", "contact", "metal"):
        region = kdb.Region()
        region.insert(top.begin_shapes_rec(layout.layer(*PDK_ROLE_LAYERS[deck][role])))
        regions[role] = region
    return layout.dbu, regions


def _gate_cuts(regions):
    """The cuts sitting on poly -- the gate comb's own, never an S/D or tap
    cut (none of those touches poly)."""
    return regions["contact"].overlapping(regions["poly"].merged())


def _gate_stripes(regions):
    """``(left, right)`` of every gate stripe where it crosses the diffusion."""
    import klayout.db as kdb

    diffusion = max(regions["active"].merged().each(), key=lambda p: p.area())
    box = diffusion.bbox()
    mid = (box.bottom + box.top) // 2
    band = kdb.Region(kdb.Box(box.left, mid, box.right, mid + 1))
    crossing = (band & regions["poly"]).merged()
    return sorted((p.bbox().left, p.bbox().right) for p in crossing.each())


def _under(dbu, regions, role, port):
    """The one merged ``role`` polygon under a ``U<i>_G`` port -- the gate
    strap on ``metal``, the gate comb on ``poly`` -- or ``None``."""
    import klayout.db as kdb

    point = kdb.Point(round(port["x_um"] / dbu), round(port["y_um"] / dbu))
    return next((p for p in regions[role].merged().each() if p.inside(point)), None)


def _assert_encloses(container, cuts, dbu, count):
    """``container`` is one polygon holding all ``count`` cuts, each enclosed
    by at least ``ENCLOSURE_MARGIN_UM`` on every side -- both ends included."""
    import klayout.db as kdb

    assert container is not None, "gate port is not on the drawn conductor"
    region = kdb.Region(container)
    assert cuts.inside(region).count() == count
    margin = round(gen.ENCLOSURE_MARGIN_UM / dbu)
    assert region.enclosing_check(cuts, margin).count() == 0


@pytest.mark.parametrize("deck", ["sky130", "gf180mcu"])
@pytest.mark.parametrize("fingers", [2, 3, 16])
def test_per_finger_draws_one_comb_contact_per_finger_under_one_strap(
    tmp_path, pdk_root, deck, fingers
):
    gds_path, report = _generate(
        tmp_path,
        pdk_root,
        "per_finger",
        deck,
        fingers=fingers,
        gate_contact=True,
        gate_contacts="per_finger",
    )
    dbu, regions = _geometry(gds_path, deck)
    cuts, stripes = _gate_cuts(regions), _gate_stripes(regions)
    gate = _port(report, "U0_G")

    assert len(stripes) == fingers
    assert cuts.count() == fingers
    for left, right in stripes:
        above = [c for c in cuts.each() if left <= c.bbox().center().x <= right]
        assert len(above) == 1, (
            f"stripe at {left}..{right} has {len(above)} cuts above it"
        )

    strap = _under(dbu, regions, "metal", gate)
    _assert_encloses(strap, cuts, dbu, fingers)
    centres = sorted(c.bbox().center().x for c in cuts.each())
    pad_half = round(PAD_UM / 2 / dbu)
    box = strap.bbox()
    assert (box.left, box.right) == (centres[0] - pad_half, centres[-1] + pad_half)
    assert box.height() == pytest.approx(round(PAD_UM / dbu))

    # A stripe narrower than a cut would leave the end cuts overhanging the
    # comb, so the comb grows under the strap to enclose them just as fully.
    comb = _under(dbu, regions, "poly", gate)
    _assert_encloses(comb, cuts, dbu, fingers)
    assert (comb.bbox().left, comb.bbox().right) == (box.left, box.right)


@pytest.mark.parametrize("deck", ["sky130", "gf180mcu"])
@pytest.mark.parametrize("gate_contact", [False, True])
def test_omitting_gate_contacts_and_single_draw_the_same_cell(
    tmp_path, pdk_root, deck, gate_contact
):
    import klayout.db as kdb

    folded = {"fingers": 4, "gate_contact": gate_contact}
    omitted, omitted_report = _generate(tmp_path, pdk_root, "omitted", deck, **folded)
    single, single_report = _generate(
        tmp_path, pdk_root, "single", deck, gate_contacts="single", **folded
    )

    a, b = kdb.Layout(), kdb.Layout()
    a.read(str(omitted))
    b.read(str(single))
    assert kdb.LayoutDiff().compare(a.top_cell(), b.top_cell())
    assert omitted_report["ports"] == single_report["ports"]
    assert omitted_report["drc_hints"] == single_report["drc_hints"]


@pytest.mark.parametrize("deck", ["sky130", "gf180mcu"])
def test_single_is_one_centred_comb_contact_or_a_bare_poly_gate(
    tmp_path, pdk_root, deck
):
    """The default is the cell the issue reported: any finger count, a comb
    no wider than its outermost stripes, and on it one cut at the centre
    under one contact-region pad -- or no cut at all, the gate reported on
    bare poly, when `gate_contact` is false."""
    gds_path, report = _generate(
        tmp_path, pdk_root, "contacted", deck, fingers=16, gate_contact=True
    )
    dbu, regions = _geometry(gds_path, deck)
    cuts, stripes = _gate_cuts(regions), _gate_stripes(regions)
    gate = _port(report, "U0_G")
    assert cuts.count() == 1
    cut = next(cuts.each()).bbox()
    assert cut.center().x * dbu == pytest.approx(gate["x_um"], abs=0.005)
    assert cut.center().y * dbu == pytest.approx(gate["y_um"], abs=0.005)
    strap = _under(dbu, regions, "metal", gate)
    _assert_encloses(strap, cuts, dbu, 1)
    assert strap.bbox().width() == pytest.approx(round(PAD_UM / dbu))
    comb = _under(dbu, regions, "poly", gate)
    assert (comb.bbox().left, comb.bbox().right) == (stripes[0][0], stripes[-1][1])

    bare, bare_report = _generate(tmp_path, pdk_root, "bare", deck, fingers=16)
    _, bare_regions = _geometry(bare, deck)
    assert _gate_cuts(bare_regions).count() == 0
    assert _port(bare_report, "U0_G")["layer"] == _layer(deck, "poly")


@pytest.mark.parametrize("deck", ["sky130", "gf180mcu"])
def test_each_unit_reports_one_gate_port_on_its_strap(tmp_path, pdk_root, deck):
    fingers = 4
    gds_path, report = _generate(
        tmp_path,
        pdk_root,
        "array",
        deck,
        rows=2,
        cols=2,
        dummy=1,
        fingers=fingers,
        gate_contact=True,
        gate_contacts="per_finger",
    )
    dbu, regions = _geometry(gds_path, deck)
    cuts = _gate_cuts(regions)
    units = sorted(
        {p["name"].split("_")[0] for p in report["ports"] if p["name"].startswith("U")}
    )
    assert units == ["U0", "U1", "U2", "U3"]
    for unit in units:
        assert [p["name"] for p in report["ports"] if p["name"].startswith(unit)] == [
            f"{unit}_S",
            f"{unit}_D",
            f"{unit}_G",
        ]
        gate = _port(report, f"{unit}_G")
        assert gate["layer"] == _layer(deck, "metal")
        _assert_encloses(_under(dbu, regions, "metal", gate), cuts, dbu, fingers)


@pytest.mark.parametrize("fingers", [2, 3, 16])
def test_per_finger_extracts_as_the_same_folded_device(tmp_path, pdk_root, fingers):
    contacted = {"fingers": fingers, "gate_contact": True}
    single, _ = _generate(tmp_path, pdk_root, "single", **contacted)
    per_finger, _ = _generate(
        tmp_path, pdk_root, "per_finger", gate_contacts="per_finger", **contacted
    )

    devices = run_extract(str(per_finger), "sky130")["devices"]
    assert len(devices) == fingers
    assert len({d["nets"]["g"] for d in devices}) == 1
    sd_nets = {n for d in devices for n in (d["nets"]["s"], d["nets"]["d"])}
    assert len(sd_nets) == 2
    assert all({d["nets"]["s"], d["nets"]["d"]} == sd_nets for d in devices)
    assert sum(d["params"]["w_um"] for d in devices) == pytest.approx(fingers)

    reference = run_extract(str(single), "sky130")["devices"]
    assert [d["params"] for d in devices] == [d["params"] for d in reference]
    assert [d["nets"] for d in devices] == [d["nets"] for d in reference]


@pytest.mark.parametrize(
    ("deck", "flavor", "l_um", "ring"),
    [
        ("sky130", "nfet", 0.15, False),
        ("sky130", "pfet", 0.28, True),
        ("gf180mcu", "nfet", 0.28, False),
        ("gf180mcu", "pfet", 0.28, True),
        ("sg13g2", "nfet", 0.13, False),
    ],
)
def test_per_finger_arrays_are_drc_clean(tmp_path, pdk_root, deck, flavor, l_um, ring):
    """The per-finger cuts, their strap and the comb grown under them must
    clear every rule the strapped array already clears on each curated deck,
    at its own minimum gate length and with dummies, a second row and (where
    drawn) a guard ring around them."""
    gds_path, _ = _generate(
        tmp_path,
        pdk_root,
        "drc",
        deck,
        rows=2,
        cols=2,
        dummy=1,
        fingers=16,
        l_um=l_um,
        flavor=flavor,
        add_guard_ring=ring,
        gate_contact=True,
        gate_contacts="per_finger",
    )

    drc_report = run_drc(str(gds_path), deck)
    assert drc_report["status"] == "clean", drc_report["violations"]


def _outer_gate_faces(report):
    """``(west terminal, east terminal, resistance between them)`` of the
    gate net's resistance graph -- the two outermost gate faces."""
    gate_nets = {d["nets"]["g"] for d in report["devices"]}
    assert len(gate_nets) == 1
    graph = next(
        n["resistance_graph"]
        for n in report["parasitics"]["nets"]
        if n["net"] in gate_nets
    )
    assert graph["status"] == "ok", graph["diagnostics"]
    xs = [float(t.split("@", 1)[1].split(",")[0]) for t in graph["terminals"]]
    west, east = xs.index(min(xs)), xs.index(max(xs))
    return (
        graph["terminals"][west],
        graph["terminals"][east],
        graph["pair_resistance_ohm"][west][east],
    )


def _outer_gate_resistance(tmp_path, pdk_root, mode):
    gds_path, _ = _generate(
        tmp_path,
        pdk_root,
        mode,
        "gf180mcu",
        fingers=16,
        gate_contact=True,
        gate_contacts=mode,
    )
    report = run_extract(
        str(gds_path),
        "gf180mcu",
        output=str(tmp_path / f"{mode}.spice"),
        parasitics=True,
        resistance_graph=True,
    )
    return _outer_gate_faces(report)


def test_per_finger_lowers_the_outer_gate_face_resistance(tmp_path, pdk_root):
    """The issue's GF180 repro: on a 16-finger unit the resistance graph
    reports less than half the resistance between the same two outer gate
    faces once every finger has its own comb contact (295.21 ohm with one
    centred cut, 85.94 ohm per finger, when this was written)."""
    single = _outer_gate_resistance(tmp_path, pdk_root, "single")
    per_finger = _outer_gate_resistance(tmp_path, pdk_root, "per_finger")

    assert per_finger[:2] == single[:2]
    assert per_finger[2] < single[2] / 2


@pytest.mark.parametrize("mode", ["per-finger", "double", ""])
def test_rejects_unknown_gate_contacts(tmp_path, pdk_root, mode):
    with pytest.raises(GenError) as excinfo:
        _generate(
            tmp_path, pdk_root, "bad", fingers=4, gate_contact=True, gate_contacts=mode
        )
    message = str(excinfo.value)
    assert "params.gate_contacts" in message
    assert "'single'" in message and "'per_finger'" in message


@pytest.mark.parametrize(
    ("params", "missing"),
    [
        ({"gate_contact": False}, "params.gate_contact"),
        ({"finger_topology": "series"}, "params.finger_topology"),
        ({"fingers": 1}, "params.fingers"),
    ],
)
def test_per_finger_needs_a_contacted_parallel_comb(
    tmp_path, pdk_root, params, missing
):
    request = {
        "fingers": 4,
        "gate_contact": True,
        "gate_contacts": "per_finger",
        **params,
    }
    with pytest.raises(GenError) as excinfo:
        _generate(tmp_path, pdk_root, "no_comb", **request)
    message = str(excinfo.value)
    assert "params.gate_contacts='per_finger'" in message
    assert missing in message
    for required in (
        "params.gate_contact=true",
        "params.finger_topology='parallel'",
        "params.fingers > 1",
    ):
        assert required in message


@pytest.mark.parametrize(
    ("gate_contacts", "unit"),
    [
        ("bogus", {}),
        ("per_finger", {"fingers": 1}),
        ("per_finger", {"gate_contact": False}),
        ("per_finger", {"finger_topology": "series"}),
    ],
)
def test_unit_device_guards_gate_contacts(gate_contacts, unit):
    """The unit device itself refuses a mode it cannot draw, whatever route
    reaches it: a direct library call skips the request-level validation."""
    params = {
        "w_um": 1.0,
        "l_um": 0.28,
        "fingers": 4,
        "gate_contact": True,
        "finger_topology": "parallel",
        "gate_contacts": gate_contacts,
        **unit,
    }
    with pytest.raises(GenError, match="gate_contacts"):
        gen._mos_unit_layout(**params)


def test_list_generators_declares_gate_contacts():
    mos_array = next(
        g for g in list_generators()["generators"] if g["name"] == "mos_array"
    )
    param = next(p for p in mos_array["params"] if p["name"] == "gate_contacts")
    assert param["type"] == "string"
    assert param["default"] == "single"


def test_per_finger_is_called_out_in_notes(tmp_path, pdk_root):
    _, report = _generate(
        tmp_path,
        pdk_root,
        "noted",
        fingers=4,
        gate_contact=True,
        gate_contacts="per_finger",
    )
    assert any(
        "gate_contacts" in n and "per_finger" in n for n in report["drc_hints"]["notes"]
    )
