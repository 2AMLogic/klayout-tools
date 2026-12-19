"""Declared-pin identity under ``pin_source_cells`` (issue #8807).

``pin_source_cells`` picks the top-level pins by the labels drawn inside the
named cell(s); ``declared_pins`` / ``def_pins`` / ``rename_declared_pins`` used
to pick each pin's declared *name* from every label joined onto the net --
including internal labels of non-abstracted child cells. Two physically
separate conductors sharing such an internal label then read as one short
(``declared_pin_short``) and one duplicated name.

Layouts come from ``helpers/pin_source_declared_pin_fixtures``: two
disconnected NMOS gates (``a``, ``b``) that both carry an internal ``VDD``
label, plus a label-only ``boundary`` cell naming the pins.

These live in their own module rather than ``tests/test_extract.py`` /
``tests/test_lvs.py`` because both are over the file-size ratchet's hard
limit and may not grow (``scripts/check_file_size_baseline.py``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import klayout.db as kdb
import pytest

from helpers.pin_source_declared_pin_fixtures import (
    make_pin_source_declared_pin_layout,
)
from klayout_tools.extract import run_extract
from klayout_tools.lvs import run_lvs

DECLARED = frozenset({"VDD", "VDD_SUB_B"})
PIN_SOURCE = frozenset({"boundary"})
DUPLICATE_MARKER = "each matched 2+ physically disconnected nets"


def _write(layout: kdb.Layout, tmp_path: Path, tag: str) -> str:
    path = tmp_path / f"{tag}.gds"
    layout.write(str(path))
    return str(path)


def _extract(
    layout: kdb.Layout, tmp_path: Path, tag: str = "x", **options: Any
) -> dict[str, Any]:
    return run_extract(
        _write(layout, tmp_path, tag),
        "sky130",
        output=str(tmp_path / f"{tag}.spice"),
        **options,
    )


def _pins(report: dict[str, Any]) -> set[str]:
    return {net["name"] for net in report["nets"] if net["pin"]}


def _subckt_ports(report: dict[str, Any]) -> list[str]:
    text = Path(report["netlist_path"]).read_text()
    [header] = (line for line in text.splitlines() if line.startswith(".SUBCKT"))
    return header.split()[2:]


def _duplicate_warnings(report: dict[str, Any]) -> list[str]:
    return [w for w in report["warnings"] if DUPLICATE_MARKER in w]


@pytest.fixture(params=["declared_pins", "def_pins"])
def declared_option(request: pytest.FixtureRequest) -> str:
    """Both declared-name sets feed the same identity logic and the same
    duplicate-name warning (with different wording)."""
    return request.param


# --------------------------------------------------------------------------- #
# Extraction
# --------------------------------------------------------------------------- #


def test_separated_gates_extract_as_distinct_declared_pins(tmp_path, declared_option):
    """The issue's scenario: gate A's boundary label is ``VDD``, gate B's is
    ``VDD_SUB_B`` and gate B also carries an internal ``VDD``. They are two
    pins named ``VDD`` and ``VDD_SUB_B`` -- no short, no duplicate-name
    warning."""
    report = _extract(
        make_pin_source_declared_pin_layout(),
        tmp_path,
        pin_source_cells=PIN_SOURCE,
        rename_declared_pins=True,
        **{declared_option: DECLARED},
    )

    assert _pins(report) == {"VDD", "VDD_SUB_B"}
    assert _subckt_ports(report) == ["VDD", "VDD_SUB_B"]
    assert report["pin_renames"]["findings"] == []
    assert report["pin_renames"]["renamed"] == [
        {"from": "VDD|VDD_SUB_B", "to": "VDD_SUB_B"}
    ]
    assert _duplicate_warnings(report) == []
    assert not any(w.startswith("ERROR:") for w in report["warnings"])


def test_two_selected_declared_labels_on_one_conductor_still_short(tmp_path):
    """Both declared names drawn in ``boundary`` on gate A: that *is* a short
    between interface pins and still reports, naming both."""
    layout = make_pin_source_declared_pin_layout(
        boundary_labels=(
            ("boundary", "VDD", "a"),
            ("boundary", "VDD_SUB_B", "a"),
        )
    )
    report = _extract(
        layout,
        tmp_path,
        pin_source_cells=PIN_SOURCE,
        declared_pins=DECLARED,
        rename_declared_pins=True,
    )

    [finding] = report["pin_renames"]["findings"]
    assert finding["code"] == "declared_pin_short"
    assert finding["severity"] == "error"
    assert finding["net"] == "VDD|VDD_SUB_B"
    assert finding["declared_pins"] == ["VDD", "VDD_SUB_B"]
    assert report["pin_renames"]["renamed"] == []
    assert any(w.startswith("ERROR:") and "VDD_SUB_B" in w for w in report["warnings"])
    # Gate B has no label in `boundary`, so it is not a pin and not a duplicate.
    assert _duplicate_warnings(report) == []


def test_repeated_selected_label_on_one_conductor_counts_once(tmp_path):
    """``VDD`` drawn three times on gate A -- twice in ``boundary``, once in a
    second pin-source cell -- is one name, not a short and not a duplicate."""
    layout = make_pin_source_declared_pin_layout(
        boundary_labels=(
            ("boundary", "VDD", "a"),
            ("boundary", "VDD", "a"),
            ("boundary_2", "VDD", "a"),
            ("boundary", "VDD_SUB_B", "b"),
        )
    )
    report = _extract(
        layout,
        tmp_path,
        pin_source_cells=frozenset({"boundary", "boundary_2"}),
        declared_pins=DECLARED,
        rename_declared_pins=True,
    )

    assert _pins(report) == {"VDD", "VDD_SUB_B"}
    assert report["pin_renames"]["findings"] == []
    assert _duplicate_warnings(report) == []


def test_same_selected_label_on_disconnected_conductors_still_warns(tmp_path):
    """``VDD`` is a pin-source label on gate A *and* on gate B, which are not
    connected: two pins with one name is still the duplicate-name warning."""
    layout = make_pin_source_declared_pin_layout(
        boundary_labels=(("boundary", "VDD", "a"), ("boundary", "VDD", "b"))
    )
    report = _extract(
        layout,
        tmp_path,
        pin_source_cells=PIN_SOURCE,
        declared_pins=frozenset({"VDD"}),
        rename_declared_pins=True,
    )

    [warning] = _duplicate_warnings(report)
    assert "1 declared pin name (--pins / layout.declared_pins)" in warning
    assert ": VDD --" in warning
    assert report["pin_count"] == 2
    assert report["pin_renames"]["findings"] == []


def test_surviving_net_without_its_own_selected_label_keeps_joined_match(tmp_path):
    """The pin-source keep-list is by name, so gate B -- internal ``VDD`` only,
    no label in ``boundary`` -- survives because gate A's pin is also named
    ``VDD``. With no selected label of its own it keeps the joined-name match,
    so the two ``VDD`` pins are still reported."""
    layout = make_pin_source_declared_pin_layout(
        boundary_labels=(("boundary", "VDD", "a"),)
    )
    report = _extract(
        layout,
        tmp_path,
        pin_source_cells=PIN_SOURCE,
        declared_pins=frozenset({"VDD"}),
    )

    assert report["pin_count"] == 2
    assert len(_duplicate_warnings(report)) == 1


def test_unselected_internal_declared_label_is_not_a_pin_name(tmp_path):
    """Gate B is a pin through its ``OTHER_B`` boundary label; its internal
    ``VDD`` was never a pin source, so it neither duplicates gate A's ``VDD``
    nor is renamed to it."""
    layout = make_pin_source_declared_pin_layout(
        boundary_labels=(("boundary", "VDD", "a"), ("boundary", "OTHER_B", "b"))
    )
    report = _extract(
        layout,
        tmp_path,
        pin_source_cells=PIN_SOURCE,
        declared_pins=frozenset({"VDD"}),
        rename_declared_pins=True,
    )

    assert report["pin_count"] == 2
    assert _duplicate_warnings(report) == []
    assert report["pin_renames"]["renamed"] == []
    assert report["pin_renames"]["findings"] == []


def test_without_pin_source_cells_joined_label_matching_is_unchanged(
    tmp_path, declared_option
):
    """No ``pin_source_cells``: every joined label still counts, so the same
    layout keeps its duplicate-name warning and its short."""
    report = _extract(
        make_pin_source_declared_pin_layout(),
        tmp_path,
        rename_declared_pins=True,
        **{declared_option: DECLARED},
    )

    [warning] = _duplicate_warnings(report)
    assert ": VDD --" in warning
    [finding] = report["pin_renames"]["findings"]
    assert finding["code"] == "declared_pin_short"
    assert finding["net"] == "VDD|VDD_SUB_B"
    assert finding["declared_pins"] == ["VDD", "VDD_SUB_B"]
    assert report["pin_renames"]["renamed"] == []


def test_pin_source_filter_still_respects_an_earlier_demotion(tmp_path):
    """Gate B (``OTHER`` / ``VDD_SUB_B``) is demoted by ``declared_pins``
    first; its boundary label cannot bring it back."""
    layout = make_pin_source_declared_pin_layout(
        internal_labels={"a": ("VDD",), "b": ("OTHER",)}
    )
    report = _extract(
        layout,
        tmp_path,
        pin_source_cells=PIN_SOURCE,
        declared_pins=frozenset({"VDD"}),
        rename_declared_pins=True,
    )

    assert _pins(report) == {"VDD"}
    [demoted] = [w for w in report["warnings"] if "already kept internal" in w]
    assert "VDD_SUB_B" in demoted
    assert _duplicate_warnings(report) == []
    assert report["pin_renames"]["findings"] == []


# --------------------------------------------------------------------------- #
# Inline LVS (`layout.pin_source_cells` + `layout.declared_pins`)
# --------------------------------------------------------------------------- #


def _lvs_report(layout: kdb.Layout, tmp_path: Path) -> dict[str, Any]:
    """Compare the layout against its own extraction, both with the same
    declared-pin options -- the issue's reproduction."""
    gds = _write(layout, tmp_path, "lvs")
    reference = str(tmp_path / "ref.spice")
    run_extract(
        gds,
        "sky130",
        output=reference,
        declared_pins=DECLARED,
        pin_source_cells=PIN_SOURCE,
        rename_declared_pins=True,
    )
    request = {
        "layout": {
            "file": gds,
            "deck": "sky130",
            "declared_pins": sorted(DECLARED),
            "pin_source_cells": sorted(PIN_SOURCE),
            "rename_declared_pins": True,
        },
        "reference": {"netlist": reference},
    }
    return run_lvs(json.dumps(request))


def _declared_shorts(report: dict[str, Any]) -> list[dict[str, Any]]:
    return [m for m in report["mismatches"] if m["category"] == "pin.declared_short"]


def test_lvs_separated_gates_report_no_declared_short(tmp_path):
    report = _lvs_report(make_pin_source_declared_pin_layout(), tmp_path)

    assert _declared_shorts(report) == []
    assert report["status"] == "match"


def test_lvs_two_selected_labels_on_one_conductor_report_a_declared_short(tmp_path):
    layout = make_pin_source_declared_pin_layout(
        boundary_labels=(
            ("boundary", "VDD", "a"),
            ("boundary", "VDD_SUB_B", "a"),
        )
    )
    report = _lvs_report(layout, tmp_path)

    [entry] = _declared_shorts(report)
    assert entry["severity"] == "error"
    assert entry["side"] == "layout"
    assert entry["details"]["net"] == "VDD|VDD_SUB_B"
    assert entry["details"]["declared_pins"] == ["VDD", "VDD_SUB_B"]
