"""An open top-level layout pin keeps its ``pin.open`` under
``options.anchor_top_level_pins`` (issue #9928).

``pin.open`` (issue #9194) used to stand down for a pin whose anchor the
comparer refused, so with anchoring on a cut top-level wire was reported
only as that refusal -- whose text blamed a permuted bus and advised turning
anchoring off. The audit now runs whatever anchoring did, and the refused
anchor of an open pin stays beside it, marked ``details.pin_open: true`` and
worded for the open pin. An anchor refused for any other reason (a permuted
bus) is untouched. Lives apart from ``test_lvs_open_top_level_pin.py`` to
respect the file-size ratchet.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import test_lvs as base
import test_lvs_open_top_level_pin as open_pin
import test_lvs_regular_array as ra
from klayout_tools.cli import lvs_cmd
from klayout_tools.lvs import run_lvs
from klayout_tools.lvs_base import CATEGORY_HINTS_REJECTED, CATEGORY_PIN_OPEN
from klayout_tools.lvs_mismatch import _mismatch
from klayout_tools.lvs_pin_interface import _open_pin_findings
from klayout_tools.lvs_same_nets_rejections import (
    _mark_open_pin_anchor_refusals,
    _same_nets_rejection_description,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_OPEN = "pin.open"
_DERIVED = {"derived_net_anchor": "connectivity_refinement"}
_PERMUTED = "permuted bus"
_OPT_OUT = "options.anchor_top_level_pins: false"


def _rejected(details: dict | None) -> dict:
    """A ``hints.rejected`` entry as the compare classifies it: with the
    description its own provenance is built with, before any marking."""
    return _mismatch(
        CATEGORY_HINTS_REJECTED,
        "error",
        _same_nets_rejection_description(details, False),
        "both",
        details=details,
    )


def _entries(report: dict, category: str) -> list[dict]:
    return [m for m in report["mismatches"] if m["category"] == category]


# --------------------------------------------------------------------------- #
# The rule and the adapter, on circuits built in memory
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("spelled", ["IN", "in"], ids=["upper", "lower"])
def test_only_the_refused_anchor_of_the_open_pin_is_marked(spelled):
    """The pin pairs by its upper-cased name, the spelling an anchor carries;
    the ``pin.open`` entry spells it as the reference does."""
    refused_in = _rejected({"anchored_top_level_pin": "IN"})
    untouched = [
        _rejected({"anchored_top_level_pin": "OUT"}),
        _rejected(None),
        _rejected(_DERIVED),
    ]
    before = [(entry["description"], entry["details"]) for entry in untouched]
    finding = _mismatch(
        CATEGORY_PIN_OPEN,
        "error",
        "open",
        "layout",
        net={"layout": "IN", "reference": "IN"},
        details={"pin": spelled},
    )

    _mark_open_pin_anchor_refusals([refused_in, *untouched], [finding])

    assert refused_in["details"] == {"anchored_top_level_pin": "IN", "pin_open": True}
    assert "top-level pin 'IN' is declared on both sides" in refused_in["description"]
    assert "because the layout pin is open" in refused_in["description"]
    assert "pin.open" in refused_in["description"]
    assert _PERMUTED not in refused_in["description"]
    assert _OPT_OUT not in refused_in["description"]
    assert [(entry["description"], entry["details"]) for entry in untouched] == before
    assert _PERMUTED in untouched[0]["description"]
    assert _OPT_OUT in untouched[0]["description"]


def test_nothing_is_marked_when_no_pin_is_open():
    refused = _rejected({"anchored_top_level_pin": "IN"})
    before = (refused["description"], dict(refused["details"]))

    _mark_open_pin_anchor_refusals([refused], [])

    assert (refused["description"], refused["details"]) == before


def test_the_adapter_marks_the_compare_s_own_refused_anchor():
    """The refusal is classified before the circuits are read for open pins,
    so ``run_lvs``'s adapter marks it in the compare's own ``mismatches``;
    an engine that emits no ``pin.open`` reads nothing and marks nothing."""
    layout = open_pin._top([("in", "STUB")], [])
    reference = open_pin._top([("IN", "IN")], [["IN", "X"]])
    circuits = (layout.circuit_by_name("TOP"), reference.circuit_by_name("TOP"))
    refused = _rejected({"anchored_top_level_pin": "IN"})
    compare = SimpleNamespace(status="match", mismatches=[refused])

    findings = _open_pin_findings("klayout", compare, *circuits, None)

    assert [entry["details"] for entry in findings] == [{"pin": "IN"}]
    assert refused["details"] == {"anchored_top_level_pin": "IN", "pin_open": True}
    unmarked = _rejected({"anchored_top_level_pin": "IN"})
    compare = SimpleNamespace(status="match", mismatches=[unmarked])
    for engine in ("netgen", "klayout-runset"):
        assert _open_pin_findings(engine, compare, None, None, None) == []
    assert unmarked["details"] == {"anchored_top_level_pin": "IN"}
    assert _PERMUTED in unmarked["description"]


# --------------------------------------------------------------------------- #
# Through ``klt lvs``
# --------------------------------------------------------------------------- #


def test_a_cut_pin_with_anchoring_on_keeps_pin_open_and_marks_the_refused_anchor(
    tmp_path, capsys
):
    """The two-buffer array with ``IN`` cut and anchoring on: the comparer
    refuses the ``IN`` anchor, and the report carries both -- the ``pin.open``
    for ``IN``, the specific diagnosis, and the refusal beside it, marked
    ``details.pin_open: true`` and worded for the open pin rather than for a
    permuted bus."""
    gds = open_pin._open_pin_gds(tmp_path / "open.gds")

    exit_code, report = ra._two_buffer_lvs(
        tmp_path, capsys, gds, anchor_top_level_pins=True
    )

    assert exit_code == lvs_cmd.EXIT_MISMATCH == 3
    assert report["status"] == "mismatch"
    assert report["top_level_pin_anchoring"]["enabled"] is True
    (open_entry,) = _entries(report, _OPEN)
    assert open_entry["severity"] == "error"
    assert open_entry["side"] == "layout"
    assert open_entry["net"] == {"layout": "IN", "reference": "IN"}
    assert open_entry["details"] == {"pin": "IN"}
    (rejected,) = _entries(report, CATEGORY_HINTS_REJECTED)
    assert rejected["severity"] == "error"
    assert (rejected["net"]["layout"], rejected["net"]["reference"]) == ("IN", "IN")
    assert rejected["details"] == {"anchored_top_level_pin": "IN", "pin_open": True}
    assert "top-level pin 'IN' is declared on both sides" in rejected["description"]
    assert "because the layout pin is open" in rejected["description"]
    assert "pin.open" in rejected["description"]
    assert _PERMUTED not in rejected["description"]
    assert _OPT_OUT not in rejected["description"]
    assert report["category_error_counts"][_OPEN] == 1
    base._assert_lvs_report_conforms(report)


def test_the_pin_open_entry_is_the_same_whether_anchoring_ran_or_not(tmp_path, capsys):
    """Anchoring adds the refusal; it never changes the open pin's own
    entry."""
    gds = open_pin._open_pin_gds(tmp_path / "open.gds")

    _, unanchored = ra._two_buffer_lvs(
        tmp_path, capsys, gds, anchor_top_level_pins=False
    )
    _, anchored = ra._two_buffer_lvs(tmp_path, capsys, gds, anchor_top_level_pins=True)

    assert unanchored["category_error_counts"] == {_OPEN: 1}
    assert _entries(unanchored, CATEGORY_HINTS_REJECTED) == []
    assert _entries(anchored, _OPEN) == _entries(unanchored, _OPEN)


def test_a_permuted_bus_refusal_keeps_its_wording_and_gains_no_pin_open(tmp_path):
    """The refusal anchoring exists to produce: every bit of the bit-reversed
    bus is refused exactly as before -- blamed on the permuted bus, with the
    opt-out advice -- and a wired pin gains no ``pin.open``."""
    report = run_lvs(
        base._macro_bus_request(tmp_path, base._MACRO_BUS_LAYOUT_SPICE_REVERSED)
    )

    assert report["status"] == "mismatch"
    assert _entries(report, _OPEN) == []
    assert _OPEN not in report["category_counts"]
    rejected = _entries(report, CATEGORY_HINTS_REJECTED)
    assert [m["details"] for m in rejected] == [
        {"anchored_top_level_pin": f"DIN[{bit}]"} for bit in range(4)
    ]
    assert all(m["severity"] == "error" for m in rejected)
    assert all(_PERMUTED in m["description"] for m in rejected)
    assert all(_OPT_OUT in m["description"] for m in rejected)
