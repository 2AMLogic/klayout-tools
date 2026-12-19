"""`--top-cell-pins` demotes by net identity, not by label string (issue #8236).

The flag's below-top set is a *string* set difference (the recursive flatten
of every label layer minus the strings drawn directly in the top cell), so a
label string drawn both in the top cell (a genuine port) and inside an
instanced sub-cell (an internal island) never enters it -- and the island net
was promoted to a second pin of the same name (`vdd`, `vdd$1`). Demotion is
now also decided per net: a label-named net none of whose own labels is drawn
directly in the top cell stays internal, whatever other nets are called.
"""

from __future__ import annotations

from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.extract import run_extract
from klayout_tools.extract_netlist_write import write_spice_netlist
from klayout_tools.extract_top_cell_pins import _reconcile_top_pins
from test_extract import (
    _make_gf180mcu_diode_with_substrate_tie,
    _make_inverter_layout,
    _write_gds,
)


def _make_island_layout(
    *island_labels: str,
    with_device: bool = False,
    connect_to_vpwr: bool = False,
    island_trans: kdb.Trans | None = None,
) -> kdb.Layout:
    """The sky130 inverter plus an instanced ``ISLAND`` sub-cell holding one
    isolated li1 pad, labelled with ``island_labels`` *inside the sub-cell*
    (issue #8236).

    The pad is placed well clear of the inverter (at ``island_trans``, by
    default x 5000..5400, y 0..600), so it touches no other conductor: every
    label on it names a net of its own. Labelling it ``VPWR`` reproduces the
    issue -- the top cell already draws ``VPWR`` on the PMOS source pad, so
    the string is not below-top, yet the island is an internal node.

    ``with_device`` makes the pad the contacted source of an isolated NMOS
    drawn in the same sub-cell (a diffusion strip crossed by a poly gate), so
    the labelled net has a device terminal: once demoted it survives the
    purge as a named internal node, where a device-free pad has no SPICE
    representation at all.

    ``connect_to_vpwr`` routes the pad to the PMOS source pad with top-cell
    li1 strips clear of every other pad (up out of ``VPWR``, across above the
    poly gate bar, down onto the island), so the sub-cell label lands on a
    net that also carries a top-cell label.
    """
    layout = _make_inverter_layout()
    top = layout.top_cell()
    island = layout.create_cell("ISLAND")
    li1 = layout.layer(67, 20)
    labels = layout.layer(67, 5)
    if with_device:
        island.shapes(layout.layer(65, 20)).insert(kdb.Box(0, 0, 1400, 600))
        island.shapes(layout.layer(66, 20)).insert(kdb.Box(600, -200, 800, 800))
        island.shapes(layout.layer(66, 44)).insert(kdb.Box(150, 200, 350, 400))
        pad = kdb.Box(0, 100, 500, 500)
    else:
        pad = kdb.Box(0, 0, 400, 600)
    island.shapes(li1).insert(pad)
    for index, text in enumerate(island_labels):
        island.shapes(labels).insert(kdb.Text(text, kdb.Trans(200 + 10 * index, 300)))
    if connect_to_vpwr:
        for box in (
            kdb.Box(100, 2700, 200, 4000),
            kdb.Box(100, 3900, 5200, 4000),
            kdb.Box(5100, 400, 5200, 4000),
        ):
            top.shapes(li1).insert(box)
    top.insert(
        kdb.CellInstArray(island.cell_index(), island_trans or kdb.Trans(5000, 0))
    )
    return layout


def _pins(report: dict) -> list[str]:
    return [n["name"] for n in report["nets"] if n["pin"]]


def _nets_named(report: dict, *components: str) -> list[dict]:
    """``nets[]`` rows whose pipe-joined name has exactly ``components``
    (KLayout's join order is not specified)."""
    return [n for n in report["nets"] if set(n["name"].split("|")) == set(components)]


def _subckt_header(spice: Path) -> str:
    return next(
        line for line in spice.read_text().splitlines() if line.startswith(".SUBCKT")
    )


def _base(tmp_path: Path, **kwargs) -> dict:
    """The plain inverter, the island-free reference every test compares to."""
    return run_extract(
        _write_gds(_make_inverter_layout(), tmp_path / "base.gds"),
        "sky130",
        output=str(tmp_path / "base.spice"),
        **kwargs,
    )


def _island(
    tmp_path: Path,
    *labels: str,
    with_device: bool = False,
    connect_to_vpwr: bool = False,
    island_trans: kdb.Trans | None = None,
    name: str = "island",
    **extract_kwargs,
) -> dict:
    """Extract ``_make_island_layout(*labels, ...)`` to ``<name>.spice``."""
    layout = _make_island_layout(
        *labels,
        with_device=with_device,
        connect_to_vpwr=connect_to_vpwr,
        island_trans=island_trans,
    )
    return run_extract(
        _write_gds(layout, tmp_path / f"{name}.gds"),
        "sky130",
        output=str(tmp_path / f"{name}.spice"),
        **extract_kwargs,
    )


def test_same_named_island_net_is_kept_internal_with_top_cell_pins(tmp_path):
    """Core regression (issue #8236): with `--top-cell-pins`, a top-cell pad
    labelled ``VPWR`` plus an instanced sub-cell holding an *isolated* pad
    labelled ``VPWR`` extracts to one ``VPWR`` pin, and the island keeps its
    name as an internal node. Before the fix the string rule saw no
    below-top label and the island became a second ``VPWR`` pin
    (``VPWR$1``)."""
    base = _base(tmp_path, top_cell_pins_only=True)
    report = _island(tmp_path, "VPWR", with_device=True, top_cell_pins_only=True)
    spice = tmp_path / "island.spice"

    assert _pins(report) == _pins(base)
    assert _pins(report).count("VPWR") == 1
    assert _subckt_header(spice) == _subckt_header(tmp_path / "base.spice")
    assert report["pin_count"] == base["pin_count"]
    # Both nets keep the drawn label, but only the real port has a pin.
    named = _nets_named(report, "VPWR")
    assert sorted(n["pin"] for n in named) == [False, True]
    internal = [n for n in named if not n["pin"]]
    assert internal[0]["device_count"] == 1
    assert internal[0]["pin_index"] is None
    assert spice.read_text().count("VPWR$1") == 1
    assert any(
        "kept" in w and "internal" in w and "VPWR" in w for w in report["warnings"]
    )


def test_island_named_like_implicit_substrate_preserves_real_global(tmp_path):
    report = _island(tmp_path, "vsubs", with_device=True, top_cell_pins_only=True)
    named = _nets_named(report, "vsubs")
    assert sorted(n["pin"] for n in named) == [False, True]
    (port,) = [n for n in named if n["pin"]]
    (island,) = [n for n in named if not n["pin"]]
    assert port["label_positions_um"] == []
    assert [label["text"] for label in island["label_positions_um"]] == ["vsubs"]
    assert _subckt_header(tmp_path / "island.spice").split().count("vsubs") == 1


def test_subcell_substrate_tap_with_its_global_label_stays_a_port(tmp_path):
    layout = _make_gf180mcu_diode_with_substrate_tie(pplus=True, label="vsubs")
    child = layout.top_cell()
    parent = layout.create_cell("PARENT")
    parent.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans()))
    report = run_extract(
        _write_gds(layout, tmp_path / "tap.gds"), "gf180mcu", top_cell_pins_only=True
    )
    (port,) = _nets_named(report, "vsubs")
    assert port["pin"]
    assert [label["text"] for label in port["label_positions_um"]] == ["vsubs"]


@pytest.mark.parametrize("port_name", ["vdd", "VDD"])
def test_writer_reserves_existing_suffix_and_restores_net_on_error(tmp_path, port_name):
    graph = kdb.Netlist()
    circuit = kdb.Circuit()
    circuit.name = "TOP"
    graph.add(circuit)
    port, island, numbered = [
        circuit.create_net(n) for n in (port_name, "vdd", "vdd$1")
    ]
    for index, net in enumerate((port, island, numbered), start=1):
        net.cluster_id = index
        circuit.connect_pin(circuit.create_pin(net.name), net)
    _reconcile_top_pins(graph, "TOP", set(), demote=True, below_top_ids=frozenset({2}))

    observed = []

    class BrokenWriter(kdb.NetlistSpiceWriterDelegate):
        def write_header(self):
            observed.append(island.name)
            raise ValueError("forced write error")

    writer = kdb.NetlistSpiceWriter(BrokenWriter())
    writer.use_net_names = True
    with pytest.raises(Exception, match="forced write error"):
        write_spice_netlist(graph, str(tmp_path / "broken.spice"), writer, "test")
    assert observed == ["vdd$2"]
    assert [net.name for net in (port, island, numbered)] == [port_name, "vdd", "vdd$1"]


def test_device_free_island_is_dropped_like_every_other_demoted_net(tmp_path):
    """A demoted net with no device terminal has no SPICE representation, so
    the purge drops it -- the pre-existing rule for every demotion
    (`_purge_preserving_named_nets`), which the identity rule inherits: the
    device-free island leaves no `VPWR` net behind, exactly as a device-free
    island named by a below-top-only *string* (`ISL`, demoted by the string
    rule since #291) leaves no `ISL` net."""
    base = _base(tmp_path, top_cell_pins_only=True)
    same_named = _island(tmp_path, "VPWR", name="same", top_cell_pins_only=True)
    string_rule = _island(tmp_path, "ISL", name="string", top_cell_pins_only=True)

    for report in (same_named, string_rule):
        assert _pins(report) == _pins(base)
    assert _subckt_header(tmp_path / "same.spice") == _subckt_header(
        tmp_path / "base.spice"
    )
    assert _nets_named(string_rule, "ISL") == []
    assert _nets_named(same_named, "VPWR") == _nets_named(base, "VPWR")


def test_island_promotion_is_unchanged_without_top_cell_pins(tmp_path):
    """Flag off, the default path is untouched: both same-named nets still
    promote (``VPWR``, ``VPWR$1``) and no below-top warning appears, exactly
    as before -- the string rule alone still sees no below-top label."""
    report = _island(tmp_path, "VPWR")

    assert _pins(report).count("VPWR") == 2
    assert _subckt_header(tmp_path / "island.spice").split().count("VPWR$1") == 1
    assert not any("below the top cell" in w for w in report["warnings"])
    assert not any("kept" in w and "internal" in w for w in report["warnings"])


def test_net_with_a_top_label_and_a_subcell_label_stays_one_pin(tmp_path):
    """Top ``VPWR`` pad wired to a sub-cell pad also labelled ``VPWR``: one
    net, with a label drawn directly in the top cell, so it stays a pin."""
    base = _base(tmp_path, top_cell_pins_only=True)
    report = _island(tmp_path, "VPWR", connect_to_vpwr=True, top_cell_pins_only=True)

    assert _pins(report).count("VPWR") == 1
    assert all(n["pin"] for n in _nets_named(report, "VPWR"))
    assert report["pin_count"] == base["pin_count"]


def test_net_whose_top_label_is_joined_with_a_subcell_label_stays_a_pin(tmp_path):
    """A sub-cell label ``P`` landing on the ``VPWR`` pad's net names it
    ``VPWR,P`` -- a joined name that is no top-cell string. The ``VPWR``
    label drawn directly in the top cell sits on that net, so it is kept."""
    report = _island(tmp_path, "P", connect_to_vpwr=True, top_cell_pins_only=True)

    joined = _nets_named(report, "VPWR", "P")
    assert len(joined) == 1
    assert joined[0]["pin"]


def test_joined_name_from_labels_all_below_top_is_kept_internal(tmp_path):
    """An island labelled ``VPWR`` and ``VGND`` is named ``VPWR,VGND``: each
    component is a top-cell port string and the joined name matches no
    label, so the string rule could not demote it. By identity it is an
    internal node, and both genuine ports stay."""
    base = _base(tmp_path, top_cell_pins_only=True)
    report = _island(
        tmp_path, "VPWR", "VGND", with_device=True, top_cell_pins_only=True
    )

    assert _pins(report) == _pins(base)
    joined = _nets_named(report, "VPWR", "VGND")
    assert len(joined) == 1
    assert not joined[0]["pin"]
    assert joined[0]["device_count"] == 1


def test_subcell_island_under_a_transform_is_kept_internal(tmp_path):
    """The island's labels are found by walking only the top cell's own
    shapes, so a rotated placement is demoted exactly like an identity one."""
    base = _base(tmp_path, top_cell_pins_only=True)
    report = _island(
        tmp_path,
        "VPWR",
        with_device=True,
        island_trans=kdb.Trans(kdb.Trans.R90, kdb.Vector(6000, 0)),
        top_cell_pins_only=True,
    )

    assert _pins(report) == _pins(base)
    assert report["pin_count"] == base["pin_count"]
    assert sorted(n["pin"] for n in _nets_named(report, "VPWR")) == [False, True]


def test_flat_layout_is_untouched_by_the_identity_rule(tmp_path):
    """A layout whose labels all live in the top cell has every label-named
    net anchored there: the flag changes nothing, byte for byte."""
    plain = run_extract(
        _write_gds(_make_inverter_layout(), tmp_path / "flat.gds"),
        "sky130",
        output=str(tmp_path / "off.spice"),
    )
    flagged = run_extract(
        _write_gds(_make_inverter_layout(), tmp_path / "flat.gds"),
        "sky130",
        output=str(tmp_path / "on.spice"),
        top_cell_pins_only=True,
    )

    assert (tmp_path / "on.spice").read_text() == (tmp_path / "off.spice").read_text()
    assert _pins(flagged) == _pins(plain)
    assert not any("kept" in w and "internal" in w for w in flagged["warnings"])


def test_declared_pins_keeps_every_same_named_net_promoted(tmp_path):
    """`declared_pins` keeps its own string rule (issue #2000 keeps every
    physically distinct net of a declared name promoted so a split net stays
    visible): the identity rule does not reach it. Only the flag's own pass,
    which runs first, demotes the island."""
    base = _base(tmp_path)
    declared = frozenset(_pins(base))
    by_name = _island(tmp_path, "VPWR", name="name", declared_pins=declared)
    flagged = _island(
        tmp_path,
        "VPWR",
        name="flag",
        declared_pins=declared,
        top_cell_pins_only=True,
    )

    assert _pins(by_name).count("VPWR") == 2
    assert _pins(flagged).count("VPWR") == 1
    assert _pins(flagged) == _pins(_base(tmp_path, top_cell_pins_only=True))


def test_label_scope_top_keeps_a_child_label_off_a_top_cell_net(tmp_path):
    """Issue #9298: `--top-cell-pins` only demotes *after* naming, so a child
    label landing on the top cell's ``VPWR`` pad still renames that port
    ``P|VPWR``. ``--label-scope top`` keeps the child text off the graph: the
    port keeps its top-cell name and the pin list equals the island-free
    inverter's."""
    demoted = _island(
        tmp_path, "P", with_device=True, connect_to_vpwr=True, top_cell_pins_only=True
    )
    scoped = _island(
        tmp_path, "P", with_device=True, connect_to_vpwr=True, label_scope="top"
    )

    (port,) = [n for n in demoted["nets"] if n["pin"] and "VPWR" in n["name"]]
    assert port["name"] == "P|VPWR"
    (port,) = [n for n in scoped["nets"] if n["pin"] and "VPWR" in n["name"]]
    assert port["name"] == "VPWR"
    assert scoped["merged_net_labels"] == []
    assert scoped["label_scope"] == "top"
    assert _pins(scoped) == _pins(_base(tmp_path))
