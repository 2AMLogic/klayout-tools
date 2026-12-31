"""A source layer/datatype that exactly repeats a conductor (issue #11907).

The runset saves metal0 on an unnamed layer, so the correspondence has only
geometry to identify it by, and a ``102/7`` copy of ``102/0`` fits it just as
well. Nets are then withheld, naming both pairs, unless the parasitics file
declares the copy in ``correspondence_ignore_layers``.

The layout and coefficient file are ``tests/test_parasitics_file_pex.py``'s,
whose docstring carries the hand-computed R and C. Its gate is bare poly, so
it is joined through its poly (issue #11841) whatever becomes of the metal0
nets ``D`` and ``S``.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

import test_extract_runset
from helpers.parasitics_file_fixtures import (
    CONTACT,
    LABEL,
    METAL0,
    METAL1,
    POLY,
    V1,
    curated_document,
    write_file,
)
from klayout_tools.cli import main
from klayout_tools.decks import get_extraction_deck
from klayout_tools.extract import ExtractError
from klayout_tools.parasitics_file import resolve_parasitics_file
from klayout_tools.pex import PexError, run_pex
from klayout_tools.pex_net_correspondence import build_probes
from klayout_tools.pex_netlist_text import _subckt_interfaces
from klayout_tools.pex_runset import PexRunset
from test_extract import _write_gds
from test_extract_runset import fake_klayout as fake_klayout
from test_parasitics_file_pex import (
    ACTIVE,
    BULK,
    _cards,
    devices_document,
    make_nmos_layout,
)

IGNORE = "correspondence_ignore_layers"
#: The bare-poly gate's ``(runset, curated)`` pairing and its hand-computed cards.
GATE = ("G", "\\$3")
GATE_R, GATE_C = {"G": 20.0, "vsubs": 1e12}, {"G": 0.088e-15}


def _runset(
    *,
    join_metal0: bool = False,
    read_copy: bool = False,
    metal0_labels: int = LABEL,
    unnamed: int = METAL0,
):
    """A stand-in runset saving the ``unnamed`` metal (metal0 by default) on an
    unnamed layer. ``join_metal0`` wrongly shorts every metal0 pad;
    ``read_copy`` connects ``102/7`` too, and ``metal0_labels`` is the datatype
    metal0 is named from."""

    def write_lvsdb(gds, schem, out, extract=True, extra_circuit=False):
        ly = kdb.Layout()
        ly.read(gds)
        lvs = kdb.LayoutVsSchematic(kdb.RecursiveShapeIterator(ly, ly.top_cell(), []))

        def layer(number: int, name: str, datatype: int = 0):
            return lvs.make_layer(ly.layer(number, datatype), name)

        act, poly = layer(ACTIVE, "act"), layer(POLY, "poly")
        bulk, contact = layer(BULK, "bulk"), layer(CONTACT, "contact")
        v1 = layer(V1, "v1")
        gate, sd = act & poly, act - poly

        def metal(number: int, name: str):
            if number != unnamed:
                return layer(number, name)
            drawn = layer(number, "drawn")
            derived = drawn & drawn
            lvs.register(derived, name)
            return derived

        m0, m1 = metal(METAL0, "m0"), metal(METAL1, "m1")
        lvs.extract_devices(
            kdb.DeviceExtractorMOS4Transistor("NMOS"),
            {"SD": sd, "G": gate, "tG": poly, "W": bulk},
        )
        for region in (sd, poly, gate, bulk, contact, m0, v1, m1):
            lvs.connect(region)
        for lower, upper in ((sd, contact), (contact, m0), (m0, v1), (v1, m1)):
            lvs.connect(lower, upper)
        for conductor, number, datatype in (
            (m0, METAL0, metal0_labels),
            (m1, METAL1, LABEL),
        ):
            text = lvs.make_text_layer(ly.layer(number, datatype), f"text{number}")
            lvs.connect(conductor, text)
        if read_copy:
            copy = layer(METAL0, "copy", 7)
            lvs.connect(copy)
            lvs.connect(m0, copy)
        if join_metal0:
            lvs.connect_global(m0, "JOINED")
        lvs.connect_global(poly, "G")
        lvs.connect_global(bulk, "B")
        lvs.extract_netlist()
        lvs.netlist().make_top_level_pins()
        ref = kdb.Netlist()
        ref.read(schem, kdb.NetlistSpiceReader())
        lvs.reference = ref
        lvs.compare(kdb.NetlistComparer())
        lvs.write(out)

    return write_lvsdb


def _layout(
    *copies: int, copy_label: int | None = None, metal: int = METAL0
) -> kdb.Layout:
    """The NMOS fixture with the ``metal`` shapes (both metal0 pads by default)
    repeated on ``<metal>/<datatype>``, and optionally ``FROM_COPY`` labelling
    the drain pad on ``102/<copy_label>``."""
    layout = make_nmos_layout()
    top = layout.top_cell()
    drawn = top.shapes(layout.layer(metal, 0))
    for datatype in copies:
        top.shapes(layout.layer(metal, datatype)).insert(drawn)
    if copy_label is not None:
        text = kdb.Text("FROM_COPY", kdb.Trans(800, 500))
        top.shapes(layout.layer(METAL0, copy_label)).insert(text)
    return layout


@pytest.fixture
def merged(tmp_path, fake_klayout, monkeypatch):
    """Run the file-backed merged route; return the report and the netlist."""

    def run(
        *copies: int,
        ignore: list[str] | None = None,
        copy_label: int | None = None,
        **runset,
    ):
        monkeypatch.setattr(test_extract_runset, "_write_lvsdb", _runset(**runset))
        work = tmp_path / f"run{len(list(tmp_path.glob('run*')))}"
        work.mkdir()
        deck = work / "pdk.lvs"
        deck.write_text("# runset\n")
        document = devices_document()
        if ignore is not None:
            document[IGNORE] = ignore
        report = run_pex(
            _write_gds(_layout(*copies, copy_label=copy_label), work / "nmos.gds"),
            [],
            None,
            output=str(work / "out.spice"),
            artifacts_dir=str(work / "art"),
            extract_only=True,
            parasitics_file=str(write_file(work, document)),
            runset=PexRunset(deck_file=str(deck)),
        )
        return report, (work / "out.spice").read_text()

    return run


def _pairs(correspondence):
    return [(m["runset"], m["curated"]) for m in correspondence["matched"]]


def _assert_control_parasitics(report, netlist):
    extraction = report["extraction"]
    correspondence = extraction["net_correspondence"]
    assert _pairs(correspondence) == [("D", "D"), GATE, ("S", "S")]
    assert correspondence["incomplete_geometry"] == []
    assert correspondence["attached_card_count"] == 7  # R + C for S, D, G; the tie
    assert extraction["parasitics_carried"] is True
    assert _cards(netlist, "R") == pytest.approx(
        {**GATE_R, "D": 1.0, "S": 4.75}, rel=1e-5
    )
    assert _cards(netlist, "C") == pytest.approx(
        {**GATE_C, "D": 0.072e-15, "S": 0.312e-15}, rel=1e-5
    )
    assert "warnings" not in report


def _assert_withheld(report, netlist, pairs: list[str]):
    extraction = report["extraction"]
    correspondence = extraction["net_correspondence"]
    assert _pairs(correspondence) == [GATE]
    assert correspondence["attached_card_count"] == 3  # G's R + C and the tie
    assert _cards(netlist, "R") == pytest.approx(GATE_R, rel=1e-5)
    assert _cards(netlist, "C") == pytest.approx(GATE_C, rel=1e-5)
    gaps = correspondence["incomplete_geometry"]
    assert sorted((g["runset_net"], g["reason"]) for g in gaps) == [
        ("D", "unidentified_layer"),
        ("S", "unidentified_layer"),
    ]
    assert all(g["coincident_layers"] == pairs for g in gaps)
    (warning,) = report["warnings"]
    assert f"source layers {', '.join(pairs)} equally" in warning
    assert "net(s) D, S." in warning and IGNORE in warning


def test_copy_free_control_attaches_both_nets(merged):
    report, netlist = merged()
    _assert_control_parasitics(report, netlist)
    assert IGNORE not in report["extraction"]["net_correspondence"]


def test_an_exact_copy_withholds_and_names_both_layers(merged):
    report, netlist = merged(7)
    _assert_withheld(report, netlist, ["102/0", "102/7"])


def test_a_declared_copy_recovers_the_control_parasitics(merged):
    control_report, control_netlist = merged()
    report, netlist = merged(7, ignore=["102/7"])
    _assert_control_parasitics(report, netlist)
    correspondence = report["extraction"]["net_correspondence"]
    assert correspondence[IGNORE] == ["102/7"]
    control = control_report["extraction"]["net_correspondence"]
    assert correspondence["matched"] == control["matched"]
    for prefix in ("R", "C"):
        assert _cards(netlist, prefix) == _cards(control_netlist, prefix)


def test_only_the_declared_copy_is_set_aside(merged):
    report, netlist = merged(7, 8, ignore=["102/7"])
    _assert_withheld(report, netlist, ["102/0", "102/8"])
    assert report["extraction"]["net_correspondence"][IGNORE] == ["102/7"]


def test_a_declaration_does_not_hide_a_real_disagreement(merged):
    report, netlist = merged(7, ignore=["102/7"], join_metal0=True)
    correspondence = report["extraction"]["net_correspondence"]
    assert _pairs(correspondence) == [GATE]
    (split,) = [d for d in correspondence["disagreements"] if d["kind"] == "split"]
    assert split["curated_nets"] == ["D", "S"]
    assert set(_cards(netlist, "R")) == set(GATE_R)
    assert set(_cards(netlist, "C")) == set(GATE_C)


def test_a_declaration_the_runset_database_contradicts_is_refused(tmp_path):
    gds = _write_gds(_layout(7), tmp_path / "copy.gds")
    schematic = tmp_path / "stub.cir"
    schematic.write_text(".SUBCKT TOP\n.ENDS\n")
    db = str(tmp_path / "copy.lvsdb")
    _runset(read_copy=True)(gds, str(schematic), db)
    layout = kdb.Layout()
    layout.read(gds)
    metals = [(METAL0, 0), (METAL1, 0)]

    probes, _ = build_probes(db, layout.top_cell(), metals=metals)
    assert probes
    with pytest.raises(PexError, match="102/7 .* connects that layer"):
        build_probes(db, layout.top_cell(), metals=metals, ignored=[(METAL0, 7)])


def test_a_declared_layer_the_runset_only_reads_labels_from_is_refused(
    merged, tmp_path
):
    """A label layer holds no polygons, yet naming a net from it reads it."""
    with pytest.raises(PexError, match="102/7 .* connects that layer"):
        merged(7, ignore=["102/7"], copy_label=7, metal0_labels=7)
    (work,) = tmp_path.glob("run*")
    assert not (work / "out.spice").exists()


def test_a_label_the_runset_does_not_read_leaves_the_declaration_valid(merged):
    report, netlist = merged(7, ignore=["102/7"], copy_label=7)
    _assert_control_parasitics(report, netlist)


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("102/7", "must be an array"),
        (["102"], r"\[0\] must be '<layer>/<datatype>'"),
        (["102/7", "102/7"], r"\[1\] '102/7' is listed twice"),
        (["102/0"], "102/0, a layer the extraction deck reads"),
        ([f"102/{LABEL}"], "a layer the extraction deck reads"),
    ],
)
def test_the_file_refuses_a_bad_declaration(tmp_path, value, message):
    document = devices_document() | {IGNORE: value}
    with pytest.raises(ExtractError, match=message):
        resolve_parasitics_file(
            str(write_file(tmp_path, document)),
            deck_name=None,
            deck_options=None,
            label_layers=None,
        )


def test_the_declaration_is_accepted_beside_a_curated_deck(tmp_path):
    def resolve(value):
        document = curated_document("sg13cmos5l", **{IGNORE: value})
        loaded, _ = resolve_parasitics_file(
            str(write_file(tmp_path, document)),
            deck_name="sg13cmos5l",
            deck_options=None,
            label_layers=None,
        )
        return loaded.correspondence_ignore_layers

    assert resolve(["250/7"]) == ((250, 7),)
    assert resolve(None) == ()
    number, datatype = get_extraction_deck("sg13cmos5l").metals[0]
    with pytest.raises(ExtractError, match="a layer the extraction deck reads"):
        resolve([f"{number}/{datatype}"])


@pytest.fixture
def pinned(tmp_path, fake_klayout, monkeypatch, capsys):
    """``klt pex --pins`` where only the labelled upper metal is unnamed in the
    runset database (issue #12176). Return the exit code, both output streams
    and the output path, which starts with sentinel content."""
    monkeypatch.setattr(test_extract_runset, "_write_lvsdb", _runset(unnamed=METAL1))

    def run(pins: str, *copies: int, ignore: list[str] | None = None):
        work = tmp_path / f"run{len(list(tmp_path.glob('run*')))}"
        work.mkdir()
        deck = work / "pdk.lvs"
        deck.write_text("# runset\n")
        document = devices_document()
        if ignore is not None:
            document[IGNORE] = ignore
        gds = _write_gds(_layout(*copies, metal=METAL1), work / "nmos.gds")
        target = work / "out.spice"
        target.write_text("preserved\n")
        capsys.readouterr()
        code = main(
            ["pex", gds, "--engine", "klayout-runset", "--deck-file", str(deck)]
            + ["--parasitics-file", str(write_file(work, document)), "--top", "TOP"]
            + ["--critical-net-all", "--pins", pins, "--extract-only"]
            + ["--format", "json", "--output", str(target)]
            + ["--outdir", str(work / "art")]
        )
        captured = capsys.readouterr()
        return code, captured.out, captured.err, target

    return run


@pytest.mark.parametrize("pins", ["S", "D,S"])
def test_a_pin_withheld_by_a_copy_names_the_pin_layers_and_remedy(pinned, pins):
    code, _, err, target = pinned(pins, 7)
    assert code == 1
    error = json.loads(err)["error"]
    assert error["code"] == "merged_pin_unresolved"
    assert error["message"].startswith(
        "merged PEX pin 'S': no unique runset correspondence: an unnamed runset "
        "layer on net(s) S fits source layers 103/0, 103/7 equally. "
    )
    assert f"list it in {IGNORE} in the --parasitics-file" in error["message"]
    assert target.read_text() == "preserved\n"


def test_a_declared_copy_binds_the_pin_like_the_copy_free_control(pinned):
    def bound(*copies: int, ignore: list[str] | None = None):
        code, out, _, target = pinned("S", *copies, ignore=ignore)
        assert code == 4  # extract-only grades nothing
        corr = json.loads(out)["extraction"]["net_correspondence"]
        netlist = target.read_text()
        assert _subckt_interfaces(netlist)["top"][1] == ["S"]
        cards = (_cards(netlist, "R"), _cards(netlist, "C"))
        return corr, (corr["declared_ports"], corr["attached_card_count"], cards)

    control, expected = bound()
    declared, actual = bound(7, ignore=["103/7"])
    assert actual == expected
    assert [(p["declared"], p["curated"]) for p in expected[0]] == [("S", "S")]
    assert IGNORE not in control
    assert declared[IGNORE] == ["103/7"]


def test_a_copy_elsewhere_does_not_block_another_pin(pinned):
    code, out, _, _ = pinned("D", 7)
    assert code == 4
    corr = json.loads(out)["extraction"]["net_correspondence"]
    assert [p["curated"] for p in corr["declared_ports"]] == ["D"]
