"""Issue #10608: ``layout.label_scope: "top"`` on the ``klayout-runset`` engine.

A strict-port runset that extracts the stream itself joins an instanced
sub-cell's port label to the top-level net name (``D,OUT``) and fails an
otherwise paired compare. The scope hands the runset a copy of the stream with
that text erased on the layers the deck uses only to name nets.

Hermetic: the standalone application is the ``subprocess.run`` fake of
``helpers/lvs_runset_fixtures.py``, with :func:`_strict_port_runset` behind it.
That function extracts the stream it is handed flat, names nets from its text
and runs KLayout's own ``flag_missing_ports``, so the strict-port findings below
are computed from the staged stream, not scripted. The same cases on the pinned
IHP runset are in ``tests/test_lvs_runset_label_scope_pdk.py``.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import jsonschema
import klayout.db as kdb
import pytest

import lvs_tmp_repo
from helpers import lvs_runset_fixtures as fx
from klayout_tools.lvs import LvsError, rerun_lvs_report, run_lvs
from klayout_tools.lvs_runset_label_scope import deck_label_layers

tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by module-level name

SCHEMA = Path(__file__).resolve().parents[1] / "docs/schemas/lvs-response.schema.json"

#: The IHP shape: two layers that only name nets, one that also locates a
#: device's ports, one read by a derivation alone, one the deck never uses.
DECK = """\
metal1_text = labels(8, 25)
count = metal1_text.count()
logger.info("metal1_text has #{count} polygons")
nwell_text = labels(31, 25)
ind_text = labels(27, 25)
text_drw = labels(63, 0)
spare_text = labels(40, 25)
ind_port_la = ind_ports.interacting(ind_text.texts(la_patt))
ind_mk = ind_drw.interacting(text_drw.texts(ind2_patt))
connect(metal1_con, metal1_text)
connect(nwell_drw, nwell_text)
connect(ind_pin, ind_text)
"""

M1, WELL, IND = (8, 25), (31, 25), (27, 25)
#: Where the child's four terminals sit, and the layer that names each.
D, S, G, B = (200, 200), (800, 200), (500, 450), (-500, -500)
CHILD_LABELS = {"D": D, "S": S, "G": G, "B": B}
TOP_LABELS = {"OUT": D, "VSS": S, "IN": G, "VB": B}
SPICE = ".subckt TOP OUT IN VSS VB\nM1 OUT IN VSS VB NMOS L=0.2u W=0.4u\n.ends\n"
SPICE_SERIES = (
    ".subckt TOP OUT IN IN2 VSS VB\nM1 OUT IN MID VB NMOS L=0.2u W=0.4u\n"
    "M2 MID IN2 VSS VB NMOS L=0.2u W=0.4u\n.ends\n"
)


# --- which of the deck's text layers name nets and do nothing else ----------


def _roles(tmp_path, deck: str) -> tuple[list[str], list[str]]:
    path = tmp_path / "roles.lvs"
    path.write_text(deck)
    layers = deck_label_layers(str(path))
    return (
        [str(e) for e in layers if e.connected and not e.derivation],
        [str(e) for e in layers if e.derivation],
    )


@pytest.mark.parametrize(
    ("deck", "scoped", "kept"),
    [
        pytest.param(
            DECK,
            ["8/25 metal1_text", "31/25 nwell_text"],
            ["27/25 ind_text", "63/0 text_drw"],
            id="ihp",
        ),
        pytest.param(
            "comp_label = labels(22, 10)\n"
            "warn('comp_label is ignored') if comp_label != 0\n"
            "metal4_label = labels(46, 10)\ncount = metal4_label.count\n"
            "case METAL_LEVEL\nwhen '4LM'\n  top_metal_label = metal4_label\n"
            "else\n  metal5_label = labels(81, 10)\n"
            "  top_metal_label = metal5_label if METAL5\nend\n"
            "connect(top_metal, top_metal_label)\n",
            ["46/10 metal4_label", "81/10 metal5_label"],
            ["22/10 comp_label"],
            id="gf180mcu-alias",
        ),
        pytest.param(
            "pwell_label     = labels(64 ,59)\npoly_model = labels(66 ,83)\n"
            "txt_label = labels(83 ,44)\n"
            "gate = ngate.not_interacting(poly_model).not(ncm)\n"
            "connect(sub_a      , pwell_label)\nconnect(sub_b , pwell_label)\n",
            ["64/59 pwell_label"],
            ["66/83 poly_model"],
            id="sky130",
        ),
        pytest.param(
            "a = labels(1, 25); b = labels(2, 25)\n"
            "connect(m1.not(res), labels(3, 25))\n"
            "soft_connect(\n  well.sized(2, square_limit),\n  a\n)\n"
            "# connect(m2, b)\nputs 'connect(m2, b)'\n",
            ["1/25 a", "3/25"],
            [],
            id="inline-multiline-commented",
        ),
        pytest.param(
            "a = labels(1, 25)\nb = input_labels(2, 25)\nc = b.merged\n"
            "connect(m1, a.texts('X'))\nconnect(m1, a)\nconnect(m2, b)\n",
            [],
            ["1/25 a", "2/25 b"],
            id="derived-names-are-kept",
        ),
    ],
)
def test_scoped_layers_are_the_ones_that_only_name_nets(tmp_path, deck, scoped, kept):
    assert _roles(tmp_path, deck) == (scoped, kept)


def test_deck_layers_follow_the_include_closure(tmp_path):
    (tmp_path / "uses.lvs").write_text("connect(m1, a)\nconnect(m2, b)\nx = b.dup\n")
    deck = "a = labels(1, 25)\nb = labels(2, 25)\n# %include uses.lvs\n"
    assert _roles(tmp_path, deck) == (["1/25 a"], ["2/25 b"])


def test_a_connected_layer_klt_cannot_read_is_refused(tmp_path):
    unread = "a = labels(1, 25)\nb = labels('M1.text')\nconnect(m1, a)\n"
    assert _roles(tmp_path, unread) == (["1/25 a"], [])
    with pytest.raises(LvsError, match="layer/datatype klt cannot read"):
        _roles(tmp_path, unread + "connect(m2, b)\n")


# --- through the engine -----------------------------------------------------


def _put(cell, layout, labels: dict[str, tuple[int, int]], layer=None) -> None:
    for string, at in labels.items():
        target = layer or (WELL if at[0] < 0 else M1)
        cell.shapes(layout.layer(*target)).insert(kdb.Text(string, *at))


def _stream(path: Path, children=(CHILD_LABELS,), top=TOP_LABELS, extra=None) -> Path:
    """``TOP`` over one transistor cell per entry of ``children``, abutted so
    neighbours share a diffusion. ``extra(layout, top)`` draws anything else."""
    ly = kdb.Layout()
    ly.dbu = 0.001
    cell = ly.create_cell("TOP")
    for i, labels in enumerate(children):
        kid = ly.create_cell(f"NFET{i}")
        kid.shapes(ly.layer(1, 0)).insert(kdb.Box(0, 0, 1000, 400))
        kid.shapes(ly.layer(2, 0)).insert(kdb.Box(400, -100, 600, 500))
        kid.shapes(ly.layer(9, 0)).insert(kdb.Box(-1000, -1000, 2000, 2000))
        _put(kid, ly, labels)
        cell.insert(kdb.CellInstArray(kid.cell_index(), kdb.Trans(i * 600, 0)))
    _put(cell, ly, top)
    if extra:
        extra(ly, cell)
    ly.write(str(path))
    return path


def _texts(path) -> set[tuple[str, tuple[int, int], str]]:
    """Every ``(cell, layer, string)`` text of a stream."""
    ly = kdb.Layout()
    ly.read(str(path))
    return {
        (cell.name, (ly.get_info(i).layer, ly.get_info(i).datatype), text.text_string)
        for cell in ly.each_cell()
        for i in ly.layer_indexes()
        for text in cell.shapes(i).each(kdb.Shapes.STexts)
    }


def _strict_port_runset(gds, schem, out, extract=True, compare=True) -> None:
    """What IHP's deck does with the stream it is handed: flat extraction, nets
    named by the text on them, compare, then ``flag_missing_ports``."""
    ly = kdb.Layout()
    ly.read(gds)
    ly.top_cell().flatten(True)
    l2n = kdb.LayoutVsSchematic(kdb.RecursiveShapeIterator(ly, ly.top_cell(), []))
    act, poly, bulk = (
        l2n.make_layer(ly.layer(n, 0), name)
        for n, name in ((1, "act"), (2, "poly"), (9, "bulk"))
    )
    metal_text = l2n.make_text_layer(ly.layer(*M1), "metal1_text")
    well_text = l2n.make_text_layer(ly.layer(*WELL), "nwell_text")
    gate, sd = act & poly, act - poly
    l2n.extract_devices(
        kdb.DeviceExtractorMOS4Transistor("NMOS"),
        {"SD": sd, "G": gate, "tG": poly, "W": bulk},
    )
    for conductor, text in ((sd, metal_text), (poly, metal_text), (bulk, well_text)):
        l2n.connect(conductor)
        l2n.connect(conductor, text)
    l2n.extract_netlist()
    l2n.netlist().make_top_level_pins()
    l2n.netlist().purge()
    reference = kdb.Netlist()
    reference.read(schem, kdb.NetlistSpiceReader())
    l2n.reference = reference
    if l2n.compare(kdb.NetlistComparer()):
        l2n.flag_missing_ports(l2n.netlist().top_circuit())
    l2n.write(out)


@pytest.fixture
def runset(monkeypatch, tmp_path):
    """The faked application. ``state["read"]`` is the text of the stream the
    runset was handed on its last run."""
    state = fx.install_fake_klayout(monkeypatch, tmp_path)

    def write_lvsdb(gds, *args, **kwargs):
        state["read"] = _texts(gds)
        _strict_port_runset(gds, *args, **kwargs)

    monkeypatch.setattr(fx, "write_lvsdb", write_lvsdb)
    return state


def _request(tmp_path, gds: Path, scope="top", *, spice=SPICE, runset=DECK, **layout):
    (tmp_path / "ref.sp").write_text(spice)
    (tmp_path / "pdk.lvs").write_text(runset)
    layout = {"file": str(gds), **layout}
    if scope != "omit":
        layout["label_scope"] = scope
    return json.dumps(
        {
            "engine": "klayout-runset",
            "deck_file": str(tmp_path / "pdk.lvs"),
            "layout": layout,
            "reference": {"netlist": str(tmp_path / "ref.sp")},
        }
    )


def _ports(report: dict) -> list[str]:
    return sorted(
        m["description"].removeprefix("Port mismatch ")
        for m in report["mismatches"]
        if m["category"] == "port.name_mismatch"
    )


def test_scope_removes_the_leaked_names_and_says_so(tmp_path, runset):
    gds = _stream(tmp_path / "l.gds")
    before = gds.read_bytes()

    drawn = run_lvs(_request(tmp_path, gds, "omit"))
    assert drawn["status"] == "mismatch"
    assert _ports(drawn) == [
        "'B,VB' vs. 'VB'",
        "'D,OUT' vs. 'OUT'",
        "'G,IN' vs. 'IN'",
        "'S,VSS' vs. 'VSS'",
    ]
    assert "label_scope" not in drawn and drawn["warnings"] == []
    assert f"input={gds}" in runset["cmd"]
    # `null` is the unset default: the same report, from the same stream.
    unset = run_lvs(_request(tmp_path, gds, None))
    # Only each run's wall seconds differ (issue #11432).
    unset.pop("timing"), drawn.pop("timing")
    assert unset == drawn

    report = run_lvs(_request(tmp_path, gds))
    assert report["status"] == "match" and report["mismatches"] == []
    assert report["counts"] == drawn["counts"]
    assert report["label_scope"] == "top"
    (warning,) = report["warnings"]
    assert "4 label text(s) inside sub-cells of 'TOP' (B, D, G, S)" in warning
    assert "(8/25 metal1_text, 31/25 nwell_text)" in warning
    assert "(27/25 ind_text, 63/0 text_drw)" in warning
    assert "also names nets from 27/25 ind_text, so" in warning
    assert "diagnostic" in warning and "items 4 and 11" in warning
    declared = json.loads(SCHEMA.read_text())["properties"]
    for field in ("label_scope", "warnings"):
        jsonschema.validate(report[field], declared[field])

    # The runset read a copy; the stream on disk is what the report hashes.
    assert f"input={gds}" not in runset["cmd"]
    assert {cell for cell, _, _ in runset["read"]} == {"TOP"}
    assert gds.read_bytes() == before
    digest = "sha256:" + hashlib.sha256(before).hexdigest()
    assert report["provenance"]["input"]["content_hash"] == digest
    assert report["layout"] == drawn["layout"]


@pytest.mark.parametrize(
    ("top", "ports"),
    [
        ({"VSS": S, "IN": G, "VB": B}, ["'$4' vs. 'OUT'"]),
        (
            {"IN": D, "VSS": S, "OUT": G, "VB": B},
            ["'IN' vs. 'OUT'", "'OUT' vs. 'IN'"],
        ),
    ],
    ids=["missing-label", "swapped-labels"],
)
def test_scope_still_rejects_a_missing_or_wrong_top_label(tmp_path, runset, top, ports):
    gds = _stream(tmp_path / "l.gds", top=top)
    report = run_lvs(_request(tmp_path, gds))
    assert report["status"] == "mismatch"
    assert _ports(report) == ports


def test_a_sub_cell_label_on_an_internal_net_keeps_the_verdict(tmp_path, runset):
    """Two transistors in series; the only sub-cell label is on their shared,
    unported diffusion. As drawn it makes that net an extra layout pin, which
    is a warning; neither run has an error."""
    top = {"OUT": D, "IN": G, "IN2": (1100, 450), "VSS": (1400, 200), "VB": B}
    gds = _stream(tmp_path / "l.gds", ({"X": S}, {}), top)
    drawn = run_lvs(_request(tmp_path, gds, "omit", spice=SPICE_SERIES))
    scoped = run_lvs(_request(tmp_path, gds, spice=SPICE_SERIES))
    assert drawn["status"] == scoped["status"] == "match"
    assert drawn["error_count"] == scoped["error_count"] == 0
    assert drawn["counts"]["nets"]["matched"] == 6
    for field in ("nets", "devices"):
        assert scoped["counts"][field] == drawn["counts"][field], field
    assert [m["category"] for m in drawn["mismatches"]] == ["pin.unmatched"]
    assert scoped["mismatches"] == []


def test_only_sub_cell_text_on_scoped_layers_is_erased(tmp_path, runset):
    """Text two levels down goes, every placement of an array is counted, and
    shapes on a text layer stay, as does text on every other layer."""

    def extra(ly, top):
        leaf, mid = ly.create_cell("LEAF"), ly.create_cell("MID")
        for layer in (M1, IND, (63, 0), (40, 25), (8, 2)):
            _put(leaf, ly, {"deep": (5000, 5000)}, layer)
        leaf.shapes(ly.layer(*M1)).insert(kdb.Box(5000, 5000, 5100, 5100))
        array = kdb.CellInstArray(
            leaf.cell_index(), kdb.Trans(), kdb.Vector(9000, 0), kdb.Vector(), 3, 1
        )
        mid.insert(array)
        top.insert(kdb.CellInstArray(mid.cell_index(), kdb.Trans()))

    gds = _stream(tmp_path / "l.gds", extra=extra)
    drawn = _texts(gds)
    report = run_lvs(_request(tmp_path, gds))
    erased = {t for t in drawn if t[0] != "TOP" and t[1] in (M1, WELL)}
    assert ("LEAF", M1, "deep") in erased
    assert runset["read"] == drawn - erased
    # Four in the transistor cell, three placements of the leaf's one text.
    assert "7 label text(s) inside sub-cells" in report["warnings"][0]
    assert report["status"] == "match"


def test_scope_is_replayed_without_drift(tmp_path, runset):
    report = run_lvs(_request(tmp_path, _stream(tmp_path / "l.gds")))
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(report))
    result = rerun_lvs_report(str(committed))
    assert result["status"] == "match", result
    assert result["drift"] == []


def test_zero_pin_disclosure_names_the_scope(tmp_path, runset):
    """A top with no label of its own: the labels the scope ignored are the
    cause, not the runset's text layer. A label outside it is still named."""
    gds = _stream(tmp_path / "l.gds", top={})
    _, disclosure = run_lvs(_request(tmp_path, gds))["warnings"]
    assert "extracted 0 pins on layout top 'TOP'" in disclosure
    assert "label_scope top ignored 4 label(s) inside sub-cells" in disclosure
    assert "Label the ports in the top cell, or omit" in disclosure
    assert "text layer is not the cause" not in disclosure
    assert "does not read" not in disclosure

    gds = _stream(
        tmp_path / "l.gds",
        top={},
        extra=lambda ly, top: _put(top, ly, {"A": D}, (8, 2)),
    )
    _, disclosure = run_lvs(_request(tmp_path, gds))["warnings"]
    assert "ignored 4 label(s)" in disclosure
    assert "1 label(s) on 8/2 ('A'), which the runset does not read" in disclosure


# --- requests the scope refuses ---------------------------------------------


@pytest.mark.parametrize("value", ["recursive", "TOP", True, ["top"], ""])
def test_any_other_value_is_refused(tmp_path, runset, value):
    gds = _stream(tmp_path / "l.gds")
    with pytest.raises(LvsError, match="request.layout.label_scope must be 'top'"):
        run_lvs(_request(tmp_path, gds, value))
    assert "cmd" not in runset


@pytest.mark.parametrize(
    ("deck", "layout", "message"),
    [
        (DECK, {"abstract_cells": ["NFET*"]}, "cannot be combined with layout.abstr"),
        (DECK, {"deck": "sky130"}, "layout.deck is not supported by engine"),
        (DECK, {"top": "NOPE"}, "cell 'NOPE' not found"),
        ("# runset\n", {}, "no net-naming text layer in pdk.lvs"),
        ("t = labels(8, 25)\nx = y & t\nconnect(m, t)\n", {}, "no net-naming text"),
    ],
    ids=["abstract-cells", "curated-deck", "unknown-top", "no-labels", "all-derived"],
)
def test_a_scope_that_cannot_apply_is_refused(tmp_path, runset, deck, layout, message):
    """Never run unscoped: the runset is not launched."""
    gds = _stream(tmp_path / "l.gds")
    with pytest.raises(LvsError, match=message):
        run_lvs(_request(tmp_path, gds, runset=deck, **layout))
    assert "cmd" not in runset


def test_an_ambiguous_top_is_refused(tmp_path, runset):
    gds = _stream(tmp_path / "l.gds", extra=lambda ly, top: ly.create_cell("OTHER"))
    with pytest.raises(LvsError, match="layout.top is required for layout.label_scope"):
        run_lvs(_request(tmp_path, gds))
    assert "cmd" not in runset
