"""Issue #10608 on the **pinned** IHP ``ihp-sg13g2`` runset: the as-drawn,
scoped, missing-label, wrong-label and inductor cases, and the layers the three
pinned PDKs' decks give the scope.

Skips cleanly when the standalone ``klayout`` binary or a matching install is
absent; the hermetic coverage is in ``tests/test_lvs_runset_label_scope.py``.
Measured with KLayout 0.30.12 and the IHP v0.3.0 runset at ``5cccb161``. ``TOP``
places one ``SG13G2_INV_1`` from ``tests/fixtures/runset_pins`` and labels the
four nets with its own port names where the child drew its labels.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import pdk
from klayout_tools._provenance import sha256_file
from klayout_tools.lvs import run_lvs
from klayout_tools.lvs_runset_label_scope import deck_label_layers
from klayout_tools.signoff_runset import PINNED_RUNSETS

FIXTURES = Path(__file__).parent / "fixtures"
INV = FIXTURES / "runset_pins" / "inv1_pin_and_text_labels.gds"
IND = FIXTURES / "runset_inductor" / "ind2_asdrawn.gds"

#: The child's port -> the name the top cell gives the same net.
TOP_NAMES = {"Y": "OUT", "A": "IN", "VDD": "VPWR", "VSS": "VGND"}
INV_CDL = """\
* one inverter under a top with its own port names
.SUBCKT TOP OUT IN VPWR VGND
MN0 OUT IN VGND VGND sg13_lv_nmos w=740.00n l=130.00n ng=1 m=1
MP0 OUT IN VPWR VPWR sg13_lv_pmos w=1.12u l=130.00n ng=1 m=1
.ENDS
"""
IND_CDL = """\
* one two-port inductor under a top with its own port names
.SUBCKT TOP P N
L1 P N sub inductor w=2u s=2.1u d=25.35u nr_r=1
.ENDS
"""

needs_klayout = pytest.mark.skipif(
    shutil.which("klayout") is None, reason="klayout binary absent"
)


def _pinned_deck(variant: str, pinned_as: str, *relative: str) -> str:
    """The installed runset, when it hashes to the pin; skips otherwise."""
    try:
        root = Path(pdk.find_pdk(variant=variant)["assets"]["klayout"])
    except Exception:  # any resolution failure means "absent"
        pytest.skip(f"no {variant} PDK install")
    pins = [h for h, e in PINNED_RUNSETS.items() if e["pdk"] == pinned_as]
    for candidate in (root / path for path in relative):
        if candidate.is_file() and f"sha256:{sha256_file(str(candidate))}" in pins:
            return str(candidate)
    pytest.skip(f"no {pinned_as} runset at its pin in the {variant} install")


def _ihp_deck() -> str:
    return _pinned_deck("ihp-sg13g2", "ihp-sg13g2", "tech/lvs/sg13g2.lvs")


def _under_top(
    tmp_path, child_gds: Path, names: dict[str, str], child_keeps=None
) -> Path:
    """The fixture cell placed once under ``TOP``, with ``names`` drawn in
    ``TOP`` on 8/25 where the child drew the matching label. ``child_keeps``
    limits the 8/25 labels left in the child."""
    ly = kdb.Layout()
    ly.read(str(child_gds))
    child = ly.top_cell()
    top = ly.create_cell("TOP")
    top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans()))
    text_layer = ly.layer(8, 25)
    for text in list(child.shapes(text_layer).each(kdb.Shapes.STexts)):
        if text.text_string in names:
            top.shapes(text_layer).insert(
                kdb.Text(names[text.text_string], text.text_trans)
            )
        if child_keeps is not None and text.text_string not in child_keeps:
            child.shapes(text_layer).erase(text)
    path = tmp_path / "top.gds"
    ly.write(str(path))
    return path


def _run(tmp_path, gds: Path, cdl: str, *, scoped: bool) -> tuple[dict, list[str]]:
    (tmp_path / "ref.cdl").write_text(cdl)
    layout = {"file": str(gds), "top": "TOP"}
    if scoped:
        layout["label_scope"] = "top"
    request = {
        "engine": "klayout-runset",
        "deck_file": _ihp_deck(),
        "layout": layout,
        "reference": {"netlist": str(tmp_path / "ref.cdl"), "top": "TOP"},
    }
    report = run_lvs(json.dumps(request))
    return report, sorted(
        m["description"].removeprefix("Port mismatch ")
        for m in report["mismatches"]
        if m["category"] == "port.name_mismatch"
    )


@needs_klayout
def test_scope_turns_a_leaked_name_mismatch_into_a_strict_port_match(tmp_path):
    gds = _under_top(tmp_path, INV, TOP_NAMES)
    drawn, ports = _run(tmp_path, gds, INV_CDL, scoped=False)
    assert drawn["status"] == "mismatch"
    assert ports == [
        "'A,IN' vs. 'IN'",
        "'OUT,Y' vs. 'OUT'",
        "'VDD,VPWR' vs. 'VPWR'",
        "'VGND,VSS' vs. 'VGND'",
    ]

    report, ports = _run(tmp_path, gds, INV_CDL, scoped=True)
    assert report["status"] == "match" and ports == []
    assert report["provenance"]["runset"]["strict_top_port_mode"] is True
    # The erased text changed names only: the same pairs as the drawn stream.
    assert report["counts"] == drawn["counts"]
    assert report["counts"]["pins"]["matched"] == 4
    assert "4 label text(s) inside sub-cells of 'TOP'" in report["warnings"][0]


@needs_klayout
@pytest.mark.parametrize(
    ("names", "expected"),
    [
        ({"Y": None}, ["'$3' vs. 'OUT'"]),
        ({"Y": "IN2", "A": "OUT"}, ["'IN2' vs. 'OUT'", "'OUT' vs. 'IN'"]),
    ],
    ids=["missing-label", "wrong-labels"],
)
def test_scope_still_rejects_a_missing_or_wrong_label(tmp_path, names, expected):
    names = {k: v for k, v in {**TOP_NAMES, **names}.items() if v}
    gds = _under_top(tmp_path, INV, names)
    report, ports = _run(tmp_path, gds, INV_CDL, scoped=True)
    assert report["status"] == "mismatch"
    assert ports == expected


@needs_klayout
def test_a_sub_cell_label_on_an_internal_net_keeps_the_verdict(tmp_path):
    """The inverter's output is not a port of ``TOP`` and only the child labels
    it."""
    names = {k: v for k, v in TOP_NAMES.items() if k != "Y"}
    gds = _under_top(tmp_path, INV, names, child_keeps={"Y"})
    cdl = INV_CDL.replace(".SUBCKT TOP OUT IN", ".SUBCKT TOP IN")
    for scoped in (False, True):
        report, ports = _run(tmp_path, gds, cdl, scoped=scoped)
        assert report["status"] == "match" and ports == []
        assert report["counts"]["nets"]["matched"] == 4


@needs_klayout
def test_scope_keeps_the_text_an_inductor_is_recognised_by(tmp_path):
    """``ind_text`` (27/25) names nets and locates the winding ports. Kept, the
    inductor is recognised and its texts still name the port nets; erased too
    (the control), the runset recognises no device at all."""
    gds = _under_top(tmp_path, IND, {})
    report, ports = _run(tmp_path, gds, IND_CDL, scoped=True)
    assert report["status"] == "mismatch"
    assert report["device_census"]["layout"] == {"inductor": 1}
    assert ports == ["'LA' vs. 'P'", "'LB' vs. 'N'"]
    assert "also names nets from 27/25 ind_text" in report["warnings"][0]

    ly = kdb.Layout()
    ly.read(str(gds))
    for cell in ly.each_cell():
        shapes = cell.shapes(ly.layer(27, 25))
        for text in list(shapes.each(kdb.Shapes.STexts)):
            shapes.erase(text)
    ly.write(str(gds))
    report, ports = _run(tmp_path, gds, IND_CDL, scoped=True)
    assert report["status"] == "inconclusive" and ports == []
    assert report["category_counts"]["coverage.no_devices_recognized"] == 1


@pytest.mark.parametrize(
    ("variant", "pinned_as", "paths", "scoped", "derived"),
    [
        (
            "ihp-sg13g2",
            "ihp-sg13g2",
            ("tech/lvs/sg13g2.lvs",),
            "8/25 10/25 30/25 31/25 50/25 67/25 126/25 134/25",
            "27/25 63/0",
        ),
        (
            "gf180mcuD",
            "gf180mcu",
            ("tech/lvs/gf180mcu.lvs", "lvs/gf180mcu.lvs"),
            "30/10 34/10 36/10 42/10 46/10 81/10 53/10",
            "22/10",
        ),
        (
            "sky130A",
            "sky130",
            ("lvs/sky130.lvs", "tech/lvs/sky130.lvs"),
            "122/5 64/5 64/59 65/5 65/6 66/5 67/5 68/5 69/5 70/5 71/5 72/5 74/5 76/5",
            "66/83",
        ),
    ],
    ids=["ihp-sg13g2", "gf180mcu", "sky130"],
)
def test_pinned_decks_give_the_expected_layers(
    variant, pinned_as, paths, scoped, derived
):
    layers = deck_label_layers(_pinned_deck(variant, pinned_as, *paths))
    names = {f"{e.layer}/{e.datatype}": e for e in layers}
    assert [
        k for k, e in names.items() if e.connected and not e.derivation
    ] == scoped.split()
    assert [k for k, e in names.items() if e.derivation] == derived.split()
