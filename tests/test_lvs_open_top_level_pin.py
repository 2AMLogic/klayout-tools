"""An open top-level layout pin whose reference pin is wired is a ``klt lvs``
mismatch (issue #9194).

``NetlistComparer`` pairs nets by topology and leaves a pin-only layout net
unmatched *without a finding*: a cut in a top-level wire leaves a labelled
stub that keeps the pin and touches nothing, the reference's same-named pin
net pairs with the other fragment, and the rest of the circuit matches -- so
the run reported ``status: "match"``. ``klt lvs`` now reads the two compared
top circuits after the compare and reports the open pin itself, as one
``pin.open`` error that forces ``"mismatch"``. Lives apart from
``test_lvs.py`` to respect the file-size ratchet.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

import test_extract as te
import test_lvs as base
import test_lvs_regular_array as ra
from klayout_tools.cli import lvs_cmd
from klayout_tools.lvs import run_lvs
from klayout_tools.lvs_base import CATEGORY_HINTS_REJECTED, STATUS_INCONCLUSIVE
from klayout_tools.lvs_mismatch import _mismatch
from klayout_tools.lvs_pin_interface import _open_top_level_pin_findings

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_OPEN = "pin.open"
_DERIVE = {"derive_net_anchors": True}

#: ``IN`` drives ``X1``; the inner ``WIRE`` joins ``X1`` to ``X2``.
_REFERENCE = (
    ".subckt buf A Y\n.ends\n.subckt TOP IN OUT\n"
    "X1 IN WIRE buf\nX2 WIRE OUT buf\n.ends TOP\n"
)
#: The layout of a cut ``IN`` wire: the pin keeps its labelled stub and
#: ``X1``'s input hangs on a dangling net.
_OPEN_LAYOUT = _REFERENCE.replace("X1 IN WIRE buf", "X1 FLOAT WIRE buf")

#: ``XM``'s ``IN`` pin hangs on ``FLOAT``: ``IN`` is declared and unused.
_UNUSED_INPUT_REFERENCE = ra._TWO_BUFFER_REFERENCE.replace(
    "XM IN WIRE WIRE OUT MID", "XM FLOAT WIRE WIRE OUT MID"
)
#: ``IN`` is touched by one pin-only ``STUB`` and nothing else, so flattening
#: the stub away leaves it open on the reference side too.
_STUB_TOUCHED_REFERENCE = _UNUSED_INPUT_REFERENCE.replace(
    ".SUBCKT TOP IN OUT\n",
    ".SUBCKT STUB P\n.ENDS STUB\n.SUBCKT TOP IN OUT\nXS IN STUB\n",
)


# --------------------------------------------------------------------------- #
# The rule, on netlists read back from SPICE
# --------------------------------------------------------------------------- #


def _read(path, text: str) -> kdb.Netlist:
    path.write_text(text)
    netlist = kdb.Netlist()
    netlist.read(str(path), kdb.NetlistSpiceReader())
    return netlist


def _check(
    layout_netlist: kdb.Netlist,
    reference_netlist: kdb.Netlist,
    *,
    status: str = "match",
    mismatches: list[dict] | None = None,
) -> list[dict]:
    """The rule on the two netlists' ``TOP`` circuits, as ``run_lvs`` hands
    them to it once the compare has run. The netlists stay alive for the
    call: a KLayout circuit lives only as long as its netlist."""
    return _open_top_level_pin_findings(
        layout_netlist.circuit_by_name("TOP"),
        reference_netlist.circuit_by_name("TOP"),
        status,
        mismatches or [],
    )


def _findings(
    tmp_path,
    layout_text: str,
    reference_text: str,
    *,
    status: str = "match",
    mismatches: list[dict] | None = None,
) -> list[dict]:
    layout = _read(tmp_path / "layout.spice", layout_text)
    reference = _read(tmp_path / "ref.spice", reference_text)
    return _check(layout, reference, status=status, mismatches=mismatches)


def _rejected(details: dict | None) -> dict:
    return _mismatch(
        CATEGORY_HINTS_REJECTED, "error", "refused", "both", details=details
    )


def test_open_layout_pin_is_one_error_naming_the_pin_and_both_nets(tmp_path):
    (entry,) = _findings(tmp_path, _OPEN_LAYOUT, _REFERENCE)

    assert entry["category"] == _OPEN
    assert entry["severity"] == "error"
    assert entry["side"] == "layout"
    assert entry["net"] == {"layout": "IN", "reference": "IN"}
    assert entry["details"] == {"pin": "IN"}
    assert (
        entry["device"],
        entry["property"],
        entry["circuit"],
        entry["instance"],
        entry["subcircuit"],
    ) == (None, None, None, None, None)
    assert "top-level pin 'IN' is open on the layout side" in entry["description"]
    assert "layout net 'IN'" in entry["description"]
    assert "reference pin's net 'IN'" in entry["description"]


def test_reference_net_wired_through_a_device_terminal_counts(tmp_path):
    """A terminal counts the same way a subcircuit pin does: ``R1``'s ``A``
    terminal is what wires the reference pin here."""
    layout = ".subckt TOP IN OUT\nR1 FLOAT OUT 1k\n.ends TOP\n"
    reference = ".subckt TOP IN OUT\nR1 IN OUT 1k\n.ends TOP\n"

    (entry,) = _findings(tmp_path, layout, reference)

    assert entry["category"] == _OPEN
    assert entry["net"] == {"layout": "IN", "reference": "IN"}
    assert entry["details"] == {"pin": "IN"}


@pytest.mark.parametrize(
    ("layout_text", "reference_text"),
    [
        (_OPEN_LAYOUT, _OPEN_LAYOUT),
        (_REFERENCE, _OPEN_LAYOUT),
        (_REFERENCE, _REFERENCE),
        (
            ".subckt TOP IN OUT\nR1 IN OUT 1k\n.ends TOP\n",
            ".subckt TOP IN OUT\nR1 IN OUT 1k\n.ends TOP\n",
        ),
        (_REFERENCE, ".subckt TOP IN OUT\nR1 IN OUT 1k\n.ends TOP\n"),
    ],
    ids=[
        "both-sides-open",
        "reference-only-open",
        "both-wired",
        "both-wired-through-terminals",
        "wired-differently",
    ],
)
def test_nothing_is_reported_unless_only_the_layout_pin_is_open(
    tmp_path, layout_text, reference_text
):
    """An unused input open on both sides and the mirror case (left to
    ``options.anchor_top_level_pins``) are left alone, and so is a layout
    pin that touches anything at all."""
    assert _findings(tmp_path, layout_text, reference_text) == []


@pytest.mark.parametrize(
    ("mismatches", "reported"),
    [
        ([], ["IN"]),
        ([_rejected({"anchored_top_level_pin": "IN"})], []),
        ([_rejected({"anchored_top_level_pin": "OUT"})], ["IN"]),
        ([_rejected(None)], ["IN"]),
        ([_rejected({"derived_net_anchor": "connectivity_refinement"})], ["IN"]),
    ],
    ids=[
        "no-refusal",
        "this-pins-anchor-refused",
        "another-pins-anchor-refused",
        "hand-written-hint-refused",
        "derived-anchor-refused",
    ],
)
def test_a_refused_pin_anchor_is_not_reported_twice(tmp_path, mismatches, reported):
    """Only the refusal of *this* pin's top-level pin anchor suppresses the
    finding: that ``hints.rejected`` entry names the pin already. A refused
    hand-written hint or derived anchor names nets, not the open pin."""
    findings = _findings(tmp_path, _OPEN_LAYOUT, _REFERENCE, mismatches=mismatches)

    assert [entry["details"]["pin"] for entry in findings] == reported


def test_an_inconclusive_compare_reports_nothing(tmp_path):
    """A timed-out compare reached no verdict; its report carries the
    ``compare.timeout`` entry alone."""
    assert (
        _findings(tmp_path, _OPEN_LAYOUT, _REFERENCE, status=STATUS_INCONCLUSIVE) == []
    )


# --------------------------------------------------------------------------- #
# The name-mapping rule, on circuits built in memory (the SPICE reader
# upper-cases every name, so case cannot be varied through it)
# --------------------------------------------------------------------------- #


def _top(
    pins: list[tuple[str, str | None]], calls: list[list[str | None]]
) -> kdb.Netlist:
    """A netlist whose ``TOP`` sits over one pin-only ``BUF``. ``pins`` lists
    each ``TOP`` pin with the net it sits on (``None`` leaves it without a
    net) and each ``calls`` entry is one ``BUF`` instance, its ``A`` then
    ``Y`` pin on the named nets (``None`` leaves a pin unconnected)."""
    netlist = kdb.Netlist()
    buf = kdb.Circuit()
    buf.name = "BUF"
    buf.create_pin("A")
    buf.create_pin("Y")
    netlist.add(buf)
    top = kdb.Circuit()
    top.name = "TOP"
    nets: dict[str, kdb.Net] = {}

    def net(name: str) -> kdb.Net:
        if name not in nets:
            nets[name] = top.create_net(name)
        return nets[name]

    for pin_name, net_name in pins:
        pin = top.create_pin(pin_name)
        if net_name is not None:
            top.connect_pin(pin.id(), net(net_name))
    for a, y in calls:
        subcircuit = top.create_subcircuit(buf)
        if a is not None:
            subcircuit.connect_pin(0, net(a))
        if y is not None:
            subcircuit.connect_pin(1, net(y))
    netlist.add(top)
    return netlist


def _names(findings: list[dict]) -> list[tuple[dict, dict]]:
    return [(entry["net"], entry["details"]) for entry in findings]


def test_pin_names_pair_without_regard_to_case_and_the_reference_spells_the_pin():
    layout = _top([("in", "STUB"), ("OUT", "O")], [["FLOAT", "W"], ["W", "O"]])
    reference = _top([("IN", "IN"), ("OUT", "O")], [["IN", "W"], ["W", "O"]])

    findings = _check(layout, reference)

    assert _names(findings) == [({"layout": "STUB", "reference": "IN"}, {"pin": "IN"})]
    assert "top-level pin 'IN' is open" in findings[0]["description"]


def test_one_error_per_open_pin_in_pin_name_order():
    layout = _top(
        [("OUT", "O"), ("CLK", "C"), ("IN", "I")], [["FLOAT", "W"], ["W", "O"]]
    )
    reference = _top(
        [("IN", "I"), ("OUT", "O"), ("CLK", "C")], [["I", "W"], ["W", "O"], ["C", "X"]]
    )

    assert _names(_check(layout, reference)) == [
        ({"layout": "C", "reference": "C"}, {"pin": "CLK"}),
        ({"layout": "I", "reference": "I"}, {"pin": "IN"}),
    ]


@pytest.mark.parametrize(
    ("layout_pins", "reference_pins"),
    [
        ([("IN", "N1"), ("IN", "N2")], [("IN", "R")]),
        ([("IN", "N0")], [("IN", "R1"), ("IN", "R2")]),
        ([("IN", None)], [("IN", "R")]),
        ([("IN", "N0")], [("IN", None)]),
        ([("PAD", "N0"), ("PAD$1", "N1")], [("PAD", "R")]),
        ([("PAD", "N0")], [("PAD", "R1"), ("PAD$1", "R2")]),
        ([("PAD", "N0"), ("PAD$1", "N1")], [("PAD", "R0"), ("PAD$1", "R1")]),
    ],
    ids=[
        "layout-name-declared-twice",
        "reference-name-declared-twice",
        "layout-pin-without-a-net",
        "reference-pin-without-a-net",
        "layout-repeated-label-family",
        "reference-repeated-label-family",
        "family-on-both-sides",
    ],
)
def test_an_ambiguous_or_unresolved_pin_name_is_skipped(layout_pins, reference_pins):
    """The anchoring rule: a name declared by more than one pin on either
    side, a pin with no net and a repeated-label family (``BASE``,
    ``BASE$1``, ...) name no single pair of nets, so none is checked -- a
    family on one side is not held to the other side's lone pin either."""
    layout = _top(layout_pins, [["FLOAT", "W"]])
    reference = _top(
        reference_pins, [["R", "W"], ["R0", "W"], ["R1", "W"], ["R2", "W"]]
    )

    assert _check(layout, reference) == []


def test_a_lone_suffixed_pin_is_not_a_family_and_an_unnamed_pin_is_ignored():
    layout = _top([("X$1", "N0"), ("", "N1")], [["FLOAT", "W"]])
    reference = _top([("X$1", "R"), ("", "R1")], [["R", "W"]])

    assert _names(_check(layout, reference)) == [
        ({"layout": "N0", "reference": "R"}, {"pin": "X$1"})
    ]


# --------------------------------------------------------------------------- #
# Through ``klt lvs``, from GDS
# --------------------------------------------------------------------------- #


def _open_pin_gds(path) -> str:
    """The two-buffer array (``ra._two_buffer_gds``) with only its ``IN``
    label moved onto an isolated met1 pad: the layout's ``IN`` net carries
    the pin and nothing else, and the first instance's ``A`` pad is an
    unnamed dangling net."""
    layout = kdb.Layout()
    layout.read(ra._two_buffer_gds(path))
    top = layout.top_cell()
    labels = top.shapes(layout.layer(68, 5))
    (label,) = [shape for shape in labels.each() if shape.text.string == "IN"]
    labels.erase(label)
    labels.insert(kdb.Text("IN", kdb.Trans(kdb.Vector(3200, 500))))
    top.shapes(layout.layer(68, 20)).insert(kdb.Box(3000, 300, 3400, 700))
    return te._write_gds(layout, path)


def _lvs(tmp_path, gds: str, *, engine: str = "klayout", **options) -> dict:
    """``run_lvs`` on the two-buffer request, for the outcomes
    ``ra._two_buffer_lvs`` refuses to return (it asserts a verdict)."""
    reference = tmp_path / "ref.spice"
    reference.write_text(ra._TWO_BUFFER_REFERENCE)
    request = {
        "layout": {
            "file": gds,
            "deck": "sky130",
            "top": "TOP",
            "top_cell_pins": True,
            "abstract_cells": ["SC_BUF"],
        },
        "reference": {"netlist": str(reference), "top": "TOP"},
        "engine": engine,
        "options": {"flatten_reference": ["SC_BUF"], **options},
    }
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps(request))
    return run_lvs(str(request_path))


def _open_errors(report: dict) -> list[dict]:
    return [m for m in report["mismatches"] if m["category"] == _OPEN]


@pytest.mark.parametrize("options", [{}, _DERIVE], ids=["default", "derived-anchors"])
def test_open_layout_pin_is_a_mismatch_naming_the_pin_and_both_nets(
    tmp_path, capsys, options
):
    """``MID`` is flattened into ``TOP`` and the ``SC_BUF`` stubs stay
    hierarchical (``flatten_reference`` is a keep list), so only top-level
    pins are in scope: exactly one ``pin.open`` names ``IN`` and both nets,
    and it is the run's only error, with or without derived anchors."""
    gds = _open_pin_gds(tmp_path / "open.gds")

    exit_code, report = ra._two_buffer_lvs(
        tmp_path, capsys, gds, extra_options=dict(options)
    )

    assert exit_code == lvs_cmd.EXIT_MISMATCH == 3
    assert report["status"] == "mismatch"
    assert report["error_count"] == 1
    assert report["category_error_counts"] == {_OPEN: 1}
    (entry,) = _open_errors(report)
    assert entry["severity"] == "error"
    assert entry["side"] == "layout"
    assert entry["net"] == {"layout": "IN", "reference": "IN"}
    assert entry["details"] == {"pin": "IN"}
    assert report["options"].get("derive_net_anchors", False) is (options == _DERIVE)
    base._assert_lvs_report_conforms(report)


def test_a_refused_pin_anchor_is_reported_once_without_pin_open(tmp_path, capsys):
    gds = _open_pin_gds(tmp_path / "open.gds")

    exit_code, report = ra._two_buffer_lvs(
        tmp_path, capsys, gds, anchor_top_level_pins=True
    )

    assert exit_code == lvs_cmd.EXIT_MISMATCH == 3
    assert report["status"] == "mismatch"
    (rejected,) = [
        m for m in report["mismatches"] if m["category"] == CATEGORY_HINTS_REJECTED
    ]
    assert rejected["details"] == {"anchored_top_level_pin": "IN"}
    assert _open_errors(report) == []
    assert _OPEN not in report["category_counts"]
    base._assert_lvs_report_conforms(report)


@pytest.mark.parametrize(
    ("open_pin", "reference"),
    [(False, ra._TWO_BUFFER_REFERENCE), (True, _UNUSED_INPUT_REFERENCE)],
    ids=["intact", "input-unused-on-both-sides"],
)
def test_intact_array_and_input_unused_on_both_sides_still_match(
    tmp_path, capsys, open_pin, reference
):
    gds = (_open_pin_gds if open_pin else ra._two_buffer_gds)(tmp_path / "two.gds")

    exit_code, report = ra._two_buffer_lvs(
        tmp_path, capsys, gds, reference_text=reference
    )

    assert exit_code == lvs_cmd.EXIT_MATCH == 0
    assert report["status"] == "match"
    assert report["error_count"] == 0
    assert _OPEN not in report["category_counts"]


def test_reference_only_open_produces_no_pin_open(tmp_path, capsys):
    """The mirror case stays with ``options.anchor_top_level_pins``."""
    intact = ra._two_buffer_gds(tmp_path / "intact.gds")

    _, report = ra._two_buffer_lvs(
        tmp_path, capsys, intact, reference_text=_UNUSED_INPUT_REFERENCE
    )

    assert _open_errors(report) == []
    assert _OPEN not in report["category_counts"]


def test_a_reference_pin_opened_by_flatten_is_open_on_both_sides(tmp_path, capsys):
    """The check reads the circuits after ``flatten_reference``: with the
    ``STUB`` flattened away the reference's ``IN`` touches nothing either;
    kept (``flatten_reference`` is a keep list), it wires ``IN`` and the
    stub itself is reported unmatched."""
    gds = _open_pin_gds(tmp_path / "open.gds")

    _, flattened = ra._two_buffer_lvs(
        tmp_path, capsys, gds, reference_text=_STUB_TOUCHED_REFERENCE
    )
    _, kept = ra._two_buffer_lvs(
        tmp_path,
        capsys,
        gds,
        reference_text=_STUB_TOUCHED_REFERENCE,
        extra_options={"flatten_reference": ["SC_BUF", "STUB"]},
    )

    assert flattened["status"] == "match"
    assert _open_errors(flattened) == []
    assert kept["status"] == "mismatch"
    assert [entry["details"] for entry in _open_errors(kept)] == [{"pin": "IN"}]
    assert any(
        m["category"] == "topology"
        and m["severity"] == "error"
        and m["side"] == "reference"
        for m in kept["mismatches"]
    )


def test_a_compare_timeout_keeps_its_inconclusive_verdict(tmp_path):
    gds = _open_pin_gds(tmp_path / "open.gds")

    report = _lvs(tmp_path, gds, compare_timeout_s=1e-9)

    assert report["status"] == STATUS_INCONCLUSIVE
    errors = [m for m in report["mismatches"] if m["severity"] == "error"]
    assert [m["category"] for m in errors] == ["compare.timeout"]
    assert _OPEN not in report["category_counts"]
    base._assert_lvs_report_conforms(report)


@base._SKIP_NO_NETGEN
def test_netgen_engine_reports_no_pin_open(tmp_path):
    gds = _open_pin_gds(tmp_path / "open.gds")

    report = _lvs(tmp_path, gds, engine="netgen")

    assert report["engine"] == "netgen"
    assert _open_errors(report) == []
    assert _OPEN not in report["category_counts"]
