"""Issue #10071: the sg13g2 centre-tapped spiral inductor (``inductor3``)
extracts as a four-terminal ``inductor3`` device, not as a net merge.

``A``/``B`` are the winding's outer ends and ``C`` its centre tap: ``A`` and
``B`` are declared equivalent (the winding is symmetric) and ``C`` is
distinct. Before this the marker was rejected as "a different inductor
family" and its three terminals merged through the winding.

The fixtures follow IHP's ``inductor3`` PyCell layer contract as the PDK's
own ``ind_devices`` unit-test layout draws it -- the outer ends are TopMetal1
legs, the tap a TopMetal2 strip under the winding, and all three pins sit on
the marker's bottom edge -- built in a 1 nm database so no PDK install is
needed. The real IHP layout is checked separately, against a fetched PDK, at
the end of this file. The two-terminal ``inductor2`` fixtures live in
``test_extract_sg13g2_inductor.py``; the LVS side in ``test_lvs_inductor3.py``.
"""

from __future__ import annotations

import re
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.decks import InductorDevice, get_extraction_deck
from klayout_tools.extract import run_extract
from klayout_tools.extract_inductor_device import inductor_device_class
from test_extract_sg13g2_inductor import (
    IND,
    IND_PIN,
    IND_TEXT,
    TEXT,
    UM,
    _add_winding,
    _gds,
    _merged,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

TOPMETAL1, TOPMETAL1_TEXT, TOPMETAL2 = (126, 0), (126, 25), (134, 0)
TOPMETAL2_TEXT = (134, 25)
TOPVIA1, NWELL = (133, 0), (31, 0)
NAMES = ("a", "b", "tap")


def _add_tapped(
    top: kdb.Cell,
    dx: int,
    names: tuple[str, str, str] = NAMES,
    *,
    device_text: str = "inductor3",
    winding: bool = True,
    tap: bool = True,
    extra_tap: bool = False,
    tap_metal: tuple[int, int] = TOPMETAL2,
    tap_lead: tuple[int, int] = TOPMETAL1,
    partial_tap_overlap: bool = False,
) -> None:
    """One ``IND``-marked symmetric winding at x offset ``dx`` (dbu): a
    TopMetal1 inverted U whose legs end in ``LA``/``LB`` pins and a
    ``tap_metal`` strip under it ending in an ``LC`` pin (``extra_tap`` adds a
    second one beside it; ``tap=False`` draws neither; ``winding=False``
    leaves only the marker and its ``device_text`` label). Every pin sits on
    the marker's bottom edge over an external lead carrying a net label from
    ``names`` (``LA``, ``LB``, ``LC`` order): the tap's lead is on
    ``tap_lead``, a TopMetal2 one continuing the strip, a TopMetal1 one tied
    to it through TopVia1; the strip is tied up to the winding likewise."""
    layout = top.layout()

    def box(layer: tuple[int, int], x1: int, y1: int, x2: int, y2: int) -> None:
        top.shapes(layout.layer(*layer)).insert(kdb.Box(dx + x1, y1, dx + x2, y2))

    def text(layer: tuple[int, int], string: str, x: int, y: int) -> None:
        top.shapes(layout.layer(*layer)).insert(kdb.Text(string, kdb.Trans(dx + x, y)))

    def lead(x: int, label: str, net: str) -> None:
        box(IND_PIN, x - UM, 0, x + UM, 2 * UM)
        text(IND_TEXT, label, x, UM)
        box(TOPMETAL1, x - UM, -10 * UM, x + UM, 0)
        text(TOPMETAL1_TEXT, net, x, -5 * UM)

    box(IND, 0, 0, 40 * UM, 40 * UM)
    text(TEXT, device_text, 20 * UM, 20 * UM)
    if not winding:
        return
    box(TOPMETAL1, 2 * UM, 0, 6 * UM, 30 * UM)
    box(TOPMETAL1, 2 * UM, 26 * UM, 38 * UM, 30 * UM)
    box(TOPMETAL1, 34 * UM, 0, 38 * UM, 30 * UM)
    lead(3 * UM, "LA", names[0])
    lead(37 * UM, "LB", names[1])
    if tap:
        box(tap_metal, 18 * UM, UM if partial_tap_overlap else 0, 24 * UM, 28 * UM)
        if tap_metal == TOPMETAL2:
            box(TOPVIA1, 19 * UM, 26 * UM, 23 * UM, 28 * UM)
        box(IND_PIN, 18 * UM, 0, 20 * UM, 2 * UM)
        text(IND_TEXT, "LC", 19 * UM, UM)
        if tap_lead == TOPMETAL2:
            box(TOPMETAL2, 18 * UM, -10 * UM, 24 * UM, 0)
            text(TOPMETAL2_TEXT, names[2], 19 * UM, -5 * UM)
        else:
            if tap_metal == TOPMETAL2:
                via_lo, via_hi = (1200, 1800) if partial_tap_overlap else (-500, 500)
                box(TOPVIA1, 18500, via_lo, 19500, via_hi)
            lead_end = 2 * UM if partial_tap_overlap else 0
            box(TOPMETAL1, 18 * UM, -10 * UM, 20 * UM, lead_end)
            text(TOPMETAL1_TEXT, names[2], 19 * UM, -5 * UM)
    if extra_tap:
        box(IND_PIN, 21 * UM, 0, 23 * UM, 2 * UM)
        text(IND_TEXT, "LC", 22 * UM, UM)


def _tapped(top: kdb.Cell, **kwargs) -> None:
    _add_tapped(top, 0, **kwargs)


def _extract(tmp_path: Path, build, name: str = "layout") -> dict:
    return run_extract(
        _gds(tmp_path, build, name), "sg13g2", output=str(tmp_path / f"{name}.spice")
    )


def _of_class(report: dict, class_name: str = "inductor3") -> list[dict]:
    return [d for d in report["devices"] if d["class"] == class_name]


def _label_warnings(report: dict) -> list[str]:
    """The diagnostics for inductor-labelled markers no entry recognised."""
    return [w for w in report["warnings"] if "inductor label" in w]


def _leads_joined_through_wire(report: dict) -> set[str]:
    """Every net label merged through plain wire, the control wire's own
    ``c``/``d`` pair aside."""
    return {name for net in _merged(report) if net != "c|d" for name in net.split("|")}


# --------------------------------------------------------------------------- #
# Extraction
# --------------------------------------------------------------------------- #


def test_centre_tapped_winding_extracts_one_four_terminal_inductor(tmp_path):
    report = _extract(tmp_path, _tapped)

    assert report["device_counts"] == {"inductor3": 1}
    (inductor,) = _of_class(report)
    assert inductor["nets"] == {"a": "a", "b": "b", "c": "tap", "sub": "vsubs"}
    assert inductor["params"] == {}
    # Three distinct signal nets: nothing merges except the control wire.
    assert _merged(report) == ["c|d"]
    assert report["unsupported_devices"] == []
    assert "inductor3" in report["device_classes"]
    assert not _label_warnings(report)


def test_recognition_layers_are_read_not_ignored(tmp_path):
    report = _extract(tmp_path, _tapped)

    ignored = {(e["layer"], e["datatype"]) for e in report["ignored_layers"]}
    read_only = {
        (e["layer"], e["datatype"]) for e in report["device_recognition_only_layers"]
    }
    assert not ignored & {IND_TEXT, TEXT}
    assert {IND, IND_PIN, IND_TEXT, TEXT} <= read_only


def test_emitted_card_lists_the_signal_nets_then_the_substrate(tmp_path):
    report = _extract(tmp_path, _tapped)

    spice = Path(report["netlist_path"]).read_text()
    assert re.search(r"^XD_\$1 a b tap vsubs inductor3\b", spice, re.MULTILINE)
    assert ".SUBCKT top a b tap vsubs" in spice


def test_registered_class_declares_the_tap_as_its_own_terminal():
    device_class = inductor_device_class("inductor3", centre_tap=True)

    assert [t.name for t in device_class.terminal_definitions()] == [
        "A",
        "B",
        "C",
        "SUB",
    ]
    assert len(device_class.parameter_definitions()) == 0


@pytest.mark.parametrize(
    "tap_lead", [TOPMETAL1, TOPMETAL2], ids=["topmetal1-lead", "topmetal2-lead"]
)
def test_the_tap_terminal_joins_its_lead_on_either_top_metal(tmp_path, tap_lead):
    """The PCell declares the tap's pin on TopMetal2.pin and the PDK's LVS deck
    connects ``inductor3`` pins on TopMetal1: a lead to the tap on either
    names the terminal, and nothing else moves."""

    def build(top: kdb.Cell) -> None:
        _add_tapped(top, 0, tap_lead=tap_lead)
        _add_winding(top, 100 * UM, ("a2", "b2"))

    report = _extract(tmp_path, build)

    assert report["device_counts"] == {"inductor": 1, "inductor3": 1}
    (inductor,) = _of_class(report)
    assert inductor["nets"] == {"a": "a", "b": "b", "c": "tap", "sub": "vsubs"}
    assert _merged(report) == ["c|d"]


def test_substrate_is_one_terminal_for_the_whole_winding(tmp_path):
    """A marker over an NWell takes the well net (not ``vsubs``) on the one
    device all three of its pins belong to; one outside it takes ``vsubs``."""

    def build(top: kdb.Cell) -> None:
        _add_tapped(top, 0, ("a1", "b1", "t1"))
        _add_tapped(top, 50 * UM, ("a2", "b2", "t2"))
        top.shapes(top.layout().layer(*NWELL)).insert(
            kdb.Box(-5 * UM, -5 * UM, 45 * UM, 45 * UM)
        )

    report = _extract(tmp_path, build)

    subs = {d["nets"]["a"]: d["nets"]["sub"] for d in _of_class(report)}
    assert set(subs) == {"a1", "a2"}
    assert subs["a1"] != "vsubs"
    assert subs["a2"] == "vsubs"
    assert _merged(report) == ["c|d"]


def test_mixed_families_extract_both_devices_without_any_diagnostic(tmp_path):
    """An ``inductor2`` and an ``inductor3`` side by side: one device each,
    five distinct signal nets, and no entry second-guessing the other's
    marker as "a different inductor family"."""

    def build(top: kdb.Cell) -> None:
        _add_winding(top, 0, ("a2", "b2"))
        _add_tapped(top, 50 * UM, ("a3", "b3", "tap"))

    report = _extract(tmp_path, build)

    assert report["device_counts"] == {"inductor": 1, "inductor3": 1}
    (two_terminal,) = _of_class(report, "inductor")
    assert two_terminal["nets"] == {"a": "a2", "b": "b2", "sub": "vsubs"}
    (three_terminal,) = _of_class(report)
    assert three_terminal["nets"] == {
        "a": "a3",
        "b": "b3",
        "c": "tap",
        "sub": "vsubs",
    }
    assert _merged(report) == ["c|d"]
    assert not _label_warnings(report)


# --------------------------------------------------------------------------- #
# Malformed markers: no device, one diagnostic each
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("kwargs", "reason", "joined"),
    [
        ({"tap": False}, "no 'LC' pin", {"a", "b"}),
        ({"extra_tap": True}, "2 'LC' pins", {"a", "b", "tap"}),
        ({"tap_metal": TOPMETAL1}, "its 'LC' pin is not on 134/0", {"a", "b", "tap"}),
        (
            {"tap_metal": TOPMETAL1, "tap_lead": TOPMETAL2},
            "its 'LC' pin is not on 134/0",
            {"a", "b"},
        ),
    ],
    ids=[
        "missing-tap",
        "duplicate-tap",
        "tap-on-the-winding-metal",
        "tap-touching-topmetal2-lead",
    ],
)
def test_malformed_inductor3_is_rejected_once_with_its_own_reason(
    tmp_path, kwargs, reason, joined
):
    report = _extract(tmp_path, lambda top: _tapped(top, **kwargs))

    assert report["device_counts"] == {}
    (warning,) = _label_warnings(report)
    assert "'inductor3'" in warning
    assert "one 'LA', one 'LB' and one 'LC' pin" in warning
    assert reason in warning
    assert "joins the winding's terminals into one net" in warning
    # The winding stays plain wire, so its labelled leads merge through it.
    assert _leads_joined_through_wire(report) == joined


def test_duplicate_tap_on_the_wrong_metal_is_rejected(tmp_path):
    def build(top: kdb.Cell) -> None:
        _tapped(top)
        layout = top.layout()
        top.shapes(layout.layer(*IND_PIN)).insert(kdb.Box(5000, 0, 6000, 2000))
        top.shapes(layout.layer(*IND_TEXT)).insert(
            kdb.Text("LC", kdb.Trans(5500, 1000))
        )

    report = _extract(tmp_path, build)

    assert report["device_counts"] == {}
    (warning,) = _label_warnings(report)
    assert "'inductor3'" in warning
    assert "2 'LC' pins" in warning
    assert _leads_joined_through_wire(report) == {"a", "b", "tap"}


@pytest.mark.parametrize(("moved", "onto"), [("LB", "LA"), ("LC", "LA"), ("LC", "LB")])
def test_two_terminal_labels_on_one_physical_pin_are_rejected(tmp_path, moved, onto):
    def build(top: kdb.Cell) -> None:
        _tapped(top)
        x = {"LA": 3 * UM, "LB": 37 * UM, "LC": 19 * UM}
        layout = top.layout()
        pins = top.shapes(layout.layer(*IND_PIN))
        next(p for p in pins.each() if p.bbox().center().x == x[moved]).delete()
        labels = top.shapes(layout.layer(*IND_TEXT))
        next(s for s in labels.each() if s.text.string == moved).text = kdb.Text(
            moved, kdb.Trans(x[onto], UM)
        )
        if moved == "LC":
            # Both labels qualify on their required metal at the shared pin.
            top.shapes(layout.layer(*TOPMETAL2)).insert(
                kdb.Box(x[onto] - UM, 0, x[onto] + UM, 2 * UM)
            )

    report = _extract(tmp_path, build)

    assert report["device_counts"] == {}
    (warning,) = _label_warnings(report)
    assert "'inductor3'" in warning and "distinct" in warning
    assert _leads_joined_through_wire(report) == {"a", "b", "tap"}


def test_distinct_pins_can_share_an_externally_routed_net(tmp_path):
    def build(top: kdb.Cell) -> None:
        _tapped(top)
        top.shapes(top.layout().layer(*TOPMETAL1)).insert(
            kdb.Box(3 * UM, -10 * UM, 19 * UM, -9 * UM)
        )

    report = _extract(tmp_path, build)

    (inductor,) = _of_class(report)
    assert inductor["nets"] == {"a": "a|tap", "b": "b", "c": "a|tap", "sub": "vsubs"}
    assert not _label_warnings(report)


def test_one_pin_polygon_touching_separate_winding_legs_is_rejected(tmp_path):
    def build(top: kdb.Cell) -> None:
        _tapped(top)
        # Join the pin shapes outside IND. Clipping to the winding alone
        # would make three separate shapes out of this continuous pin.
        top.shapes(top.layout().layer(*IND_PIN)).insert(
            kdb.Box(2 * UM, -UM, 38 * UM, 0)
        )

    report = _extract(tmp_path, build)

    assert report["device_counts"] == {}
    (warning,) = _label_warnings(report)
    assert "distinct" in warning


def test_label_naming_no_recognised_family_is_rejected_once(tmp_path):
    report = _extract(tmp_path, lambda top: _tapped(top, device_text="inductor4"))

    assert report["device_counts"] == {}
    (warning,) = _label_warnings(report)
    assert "a different inductor family" in warning
    assert "'inductor2*'" in warning and "'inductor3*'" in warning


def test_inductor2_label_on_a_tapped_winding_gets_only_the_two_terminal_reject(
    tmp_path,
):
    """The two families are told apart by text: a marker that says
    ``inductor2`` but carries a tap is neither, and only the two-terminal
    rule's own reason is given -- the ``inductor3`` entry does not add a
    second, contradictory one."""

    report = _extract(
        tmp_path, lambda top: _add_winding(top, 0, ("a", "b"), centre_tap=True)
    )

    assert report["device_counts"] == {}
    (warning,) = _label_warnings(report)
    assert "centre-tap" in warning
    assert "a different inductor family" not in warning
    assert _leads_joined_through_wire(report) == {"a", "b"}


def test_a_bad_marker_beside_a_good_one_keeps_the_good_device(tmp_path):
    def build(top: kdb.Cell) -> None:
        _add_tapped(top, 0, ("a1", "b1", "t1"))
        _add_tapped(top, 50 * UM, ("a2", "b2", "t2"), tap=False)

    report = _extract(tmp_path, build)

    assert report["device_counts"] == {"inductor3": 1}
    (inductor,) = _of_class(report)
    assert inductor["nets"]["a"] == "a1"
    (warning,) = _label_warnings(report)
    assert "no 'LC' pin" in warning


def test_isolated_inductor3_label_is_silent(tmp_path):
    """A marker and its ``inductor3`` label with no winding metal under them:
    nothing is shorted, so nothing is said."""

    report = _extract(tmp_path, lambda top: _tapped(top, winding=False))

    assert report["device_counts"] == {}
    assert not [w for w in report["warnings"] if "inductor" in w.lower()]


def test_winding_free_marker_beside_valid_inductor_is_silent(tmp_path):
    def build(top: kdb.Cell) -> None:
        _add_winding(top, 0, ("a2", "b2"))
        _add_tapped(top, 50 * UM, winding=False)

    report = _extract(tmp_path, build)

    assert report["device_counts"] == {"inductor": 1}
    assert _merged(report) == ["c|d"]
    assert not _label_warnings(report)


def test_legacy_positional_inductor_constructor_preserves_provenance():
    two_terminal = get_extraction_deck("sg13g2").inductors[0]
    rebuilt = InductorDevice(
        two_terminal.name,
        two_terminal.marker,
        two_terminal.pin,
        two_terminal.pin_label,
        two_terminal.device_text,
        two_terminal.windings,
        two_terminal.port_metal,
        two_terminal.device_text_glob,
        two_terminal.any_family_text_glob,
        two_terminal.port_a_label,
        two_terminal.port_b_label,
        two_terminal.centre_tap_label,
        two_terminal.provenance,
        pins_join_every_winding=two_terminal.pins_join_every_winding,
    )

    assert rebuilt == two_terminal
    assert rebuilt.terminals == ("A", "B", "SUB")


def test_deck_declares_both_families_with_their_own_shape():
    deck = get_extraction_deck("sg13g2")
    (two_terminal, three_terminal) = deck.inductors

    assert [e.name for e in deck.inductors] == ["inductor", "inductor3"]
    assert two_terminal.terminals == ("A", "B", "SUB")
    assert two_terminal.port_labels == ("LA", "LB")
    assert two_terminal.port_metals == (None, None)
    assert three_terminal.terminals == ("A", "B", "C", "SUB")
    assert three_terminal.port_labels == ("LA", "LB", "LC")
    assert three_terminal.port_metals == (TOPMETAL1, TOPMETAL1, TOPMETAL2)
    assert deck.device_classes[-2:] == ("inductor", "inductor3")
    assert three_terminal.provenance is not None
    assert three_terminal.provenance.commit == two_terminal.provenance.commit


# --------------------------------------------------------------------------- #
# The real IHP reproduction (needs the fetched PDK; skipped otherwise)
# --------------------------------------------------------------------------- #

_IHP_INDUCTOR3_GDS = (
    Path(__file__).resolve().parents[1]
    / "pdks/ihp-open-pdk/ihp-sg13g2/libs.tech/klayout/tech/lvs/testing"
    / "testcases/unit/ind_devices/layout/inductor3.gds"
)


@pytest.mark.skipif(
    not _IHP_INDUCTOR3_GDS.is_file(), reason="IHP-Open-PDK v0.3.0 not fetched"
)
def test_ihp_reference_layout_extracts_every_centre_tapped_winding(tmp_path):
    """The PDK's own ``inductor3`` unit-test layout: nine ``inductor3``
    instances (its reference CDL has nine four-node ``L`` cards), each
    recognised with no diagnostic and four separate nets."""
    report = run_extract(
        str(_IHP_INDUCTOR3_GDS), "sg13g2", output=str(tmp_path / "inductor3.spice")
    )

    inductors = _of_class(report)
    assert report["device_counts"] == {"inductor3": 9}
    assert len(inductors) == 9
    assert not _label_warnings(report)
    assert all(len(set(d["nets"].values())) == 4 for d in inductors)
    # Each winding's own TopVia2 array is not dead metal (issue #10235).
    assert report["dead_metal"] == []
