"""``layout.abstract_cell_pins``: the pin texts a stripped abstracted cell is
missing, declared in a ``klt lvs`` request instead of restored in a scratch
GDS (issue #9145).

Split from ``test_lvs.py`` (at its per-file size ceiling); the mixed-level
fixture and its request helper are imported from there.
"""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import klayout.db as kdb
import pytest

from klayout_tools import lvs
from klayout_tools.lvs import LvsError, rerun_lvs_report, run_lvs
from test_lvs import (
    _LVS_SCHEMA,
    _matching_netlist_request,
    _mixed_level_request,
    _write_mixed_level_gds,
    _write_report,
    _write_request,
)

#: `SC_STUB`'s two in-cell labels spelled as a declaration: `[layer,
#: datatype, x, y]` on li1.pin (67/5), cell-local database units.
_DECLARED_STUB_PINS = {
    "SC_STUB": {"A": [[67, 5, 1800, 500]], "VGND": [[67, 5, 200, 500]]},
}

#: A LEF for the stub whose own `A` port sits where no conductor is drawn and
#: which adds a LEF-only pin `B` over the `VGND` pad.
_STUB_LEF = """VERSION 5.8 ;
MACRO SC_STUB
  ORIGIN 0.000 0.000 ;
  SIZE 2.000 BY 1.000 ;
  PIN A
    DIRECTION INPUT ;
    PORT
      LAYER li1 ;
        RECT 0.900 0.300 1.100 0.700 ;
    END
  END A
  PIN B
    DIRECTION INPUT ;
    PORT
      LAYER li1 ;
        RECT 0.100 0.300 0.300 0.700 ;
    END
  END B
END SC_STUB
END LIBRARY
"""

#: The LEF-merge reference: `B` is the stub's second pin on `VGND`.
_LEF_MERGE_REFERENCE = """
.subckt mixed A STUB_A VGND VPB VPWR VSUBRING Y
M1 Y A VGND VSUBRING nfet W=0.65U L=0.15U
M2 Y A VPWR VPB pfet W=1.0U L=0.15U
X1 VGND STUB_A VGND SC_STUB
.ends
.subckt SC_STUB VGND A B
.ends
"""


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    """Seed a `.git` marker so a report resolves a repo-scoped layout, the
    override ``test_lvs.py`` documents (issue #2659)."""
    (tmp_path / ".git").mkdir()
    return tmp_path


def _stripped_request(tmp_path: Path, **layout_fields: object) -> dict:
    """The mixed-level request with `SC_STUB`'s own pin texts stripped from the
    GDS, as a macro published without its leaf labels carries the cell."""
    gds = tmp_path / "stripped.gds"
    _write_mixed_level_gds(gds)
    layout = kdb.Layout()
    layout.read(str(gds))
    layout.cell("SC_STUB").shapes(layout.find_layer(67, 5)).clear()
    layout.write(str(gds))
    return _mixed_level_request(tmp_path, file=str(gds), **layout_fields)


def test_abstract_cell_pins_restore_a_stripped_cell(tmp_path):
    """With `SC_STUB`'s own pin texts gone, the declaration gives the same
    verdict, counts and `abstracted_cells` as the labelled fixture, and is
    echoed in request shape."""
    baseline = run_lvs(
        json.dumps(_mixed_level_request(tmp_path, abstract_cells=["SC_STUB"]))
    )
    request = _stripped_request(
        tmp_path, abstract_cells=["SC_STUB"], abstract_cell_pins=_DECLARED_STUB_PINS
    )
    report = run_lvs(json.dumps(request))

    assert report["status"] == "match", report["mismatches"]
    assert report["counts"] == baseline["counts"]
    assert report["mismatches"] == baseline["mismatches"]
    assert report["abstracted_cells"] == baseline["abstracted_cells"]
    assert report["abstract_cell_pins"] == _DECLARED_STUB_PINS
    assert "abstract_cell_pins" not in baseline


def test_abstract_cell_pins_echo_sorted_and_replayed(tmp_path):
    """The echo sorts cells and pins, keeps each pin's points as given, conforms
    to the shipped schema, and `--check --rerun` rebuilds the request from it
    without drift."""
    declared = {"SC_STUB": {"VGND": [[67, 5, 200, 500]], "A": [[67, 5, 1800, 500]]}}
    report = run_lvs(
        json.dumps(
            _stripped_request(
                tmp_path, abstract_cells=["SC_STUB"], abstract_cell_pins=declared
            )
        )
    )

    assert report["abstract_cell_pins"] == {
        "SC_STUB": {"A": [[67, 5, 1800, 500]], "VGND": [[67, 5, 200, 500]]}
    }
    jsonschema.validate(report, _LVS_SCHEMA, cls=jsonschema.Draft202012Validator)
    reconstructed = lvs._reconstruct_lvs_request(report)
    assert reconstructed["layout"]["abstract_cell_pins"] == report["abstract_cell_pins"]
    result = rerun_lvs_report(_write_report(tmp_path / "lvs.json", report))
    assert result["drift"] == []
    assert result["fresh"]["status"] == "match"


def test_stripped_cell_without_a_declaration_still_fails(tmp_path):
    """The declaration is the only new pin source: a stripped cell with none
    keeps failing loudly rather than abstracting to a pinless box."""
    request = _stripped_request(tmp_path, abstract_cells=["SC_STUB"])
    with pytest.raises(LvsError, match="no pins could be resolved"):
        run_lvs(json.dumps(request))


@pytest.mark.parametrize("value", [None, {}])
def test_abstract_cell_pins_null_or_empty_is_a_noop(tmp_path, value):
    """`null`/`{}` declares nothing: the report carries no new field."""
    request = _mixed_level_request(
        tmp_path, abstract_cells=["SC_STUB"], abstract_cell_pins=value
    )
    report = run_lvs(json.dumps(request))

    assert report["status"] == "match", report["mismatches"]
    assert "abstract_cell_pins" not in report


def test_abstract_cell_pins_repeating_a_drawn_label_changes_nothing(tmp_path):
    """A declared point that repeats a label the cell already draws merges
    with it: the verdict, the pins and the pin source are the labelled run's."""
    baseline = run_lvs(
        json.dumps(_mixed_level_request(tmp_path, abstract_cells=["SC_STUB"]))
    )
    request = _mixed_level_request(
        tmp_path,
        abstract_cells=["SC_STUB"],
        abstract_cell_pins={"SC_STUB": {"A": [[67, 5, 1800, 500]]}},
    )
    report = run_lvs(json.dumps(request))

    assert report["status"] == "match", report["mismatches"]
    assert report["abstracted_cells"] == baseline["abstracted_cells"]
    assert report["mismatches"] == baseline["mismatches"]


@pytest.mark.parametrize("declared", [False, True], ids=["in-cell", "declared"])
def test_abstract_cell_pins_keep_the_lef_merge_rules(tmp_path, declared):
    """To the LEF merge a declared label is an in-cell label: it wins per pin
    name over the LEF's own `A` port (drawn where no conductor is), and the
    LEF-only pin `B` still merges in."""
    (tmp_path / "cells.lef").write_text(_STUB_LEF)
    layout_fields: dict = {
        "abstract_cells": ["SC_STUB"],
        "abstract_cell_lef": "cells.lef",
    }
    if declared:
        layout_fields["abstract_cell_pins"] = _DECLARED_STUB_PINS
        request = _stripped_request(
            tmp_path, reference=_LEF_MERGE_REFERENCE, **layout_fields
        )
    else:
        request = _mixed_level_request(
            tmp_path, reference=_LEF_MERGE_REFERENCE, **layout_fields
        )
    report = run_lvs(_write_request(tmp_path / "request.json", request))

    assert report["status"] == "match", report["mismatches"]
    (entry,) = report["abstracted_cells"]
    assert entry["resolution_source"] == "in_cell_labels"
    assert entry["pin_count"] == 3
    assert entry["lef_path"] == str(tmp_path / "cells.lef")


@pytest.mark.parametrize(
    ("declared", "message"),
    [
        ({"SC_STUB_*": {"A": [[67, 5, 1800, 500]]}}, "selects no instance of it"),
        ({"SC_STUB": {"A": [[67, 20, 1800, 500]]}}, "67/20 is not a label layer"),
        (
            {"SC_STUB": {"A": [[67, 5, 1800, 500]], "B": [[67, 5, 1800, 500]]}},
            "shares this label layer and point with pin 'A'",
        ),
        ({"SC_STUB": {"B": [[67, 5, 1800, 500]]}}, "already draws the label 'A'"),
    ],
    ids=[
        "unknown-cell",
        "unsupported-layer",
        "conflicting-pins",
        "conflicts-with-drawn-label",
    ],
)
def test_abstract_cell_pins_invalid_for_the_layout_is_a_clean_lvs_error(
    tmp_path, declared, message
):
    """An unknown cell, a layer the deck reads no pin from, and one access
    point naming two pins (declared, or already drawn) each name the entry."""
    request = _mixed_level_request(
        tmp_path, abstract_cells=["SC_STUB"], abstract_cell_pins=declared
    )
    with pytest.raises(LvsError, match=message):
        run_lvs(json.dumps(request))


def test_abstract_cell_pins_are_checked_against_an_empty_selection(tmp_path):
    """The cell names are validated against what `abstract_cells` selected
    even when that is nothing: a glob that matched no cell cannot carry pins."""
    request = _mixed_level_request(
        tmp_path,
        abstract_cells=["NO_SUCH_CELL_*"],
        abstract_cell_pins={"SC_STUB": {"A": [[67, 5, 1800, 500]]}},
    )
    with pytest.raises(
        LvsError, match=r"cell 'SC_STUB'.*selects no instance of it.*types: none"
    ):
        run_lvs(json.dumps(request))


@pytest.mark.parametrize(
    "points",
    [
        [[67, 5, 1800]],
        [[67, 5, 1800, 500, 0]],
        [[67, 5, 18.0, 500]],
        [[67, 5, "1800", 500]],
        [[67, 5, True, 500]],
        [[-1, 5, 1800, 500]],
        [[67, -5, 1800, 500]],
        [[67, 5, 1800, 500], [67, 5]],
    ],
    ids=[
        "short",
        "long",
        "float",
        "string",
        "bool",
        "negative-layer",
        "negative-datatype",
        "second-entry-short",
    ],
)
def test_abstract_cell_pins_malformed_point_is_a_clean_lvs_error(tmp_path, points):
    request = _mixed_level_request(
        tmp_path,
        abstract_cells=["SC_STUB"],
        abstract_cell_pins={"SC_STUB": {"A": points}},
    )
    index = 1 if len(points) == 2 else 0
    with pytest.raises(
        LvsError,
        match=rf"layout\.abstract_cell_pins\.SC_STUB\.A\[{index}\] must be a "
        r"\[layer, datatype, x, y\] array of integers",
    ):
        run_lvs(json.dumps(request))


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (3, "must be a JSON object mapping an exact abstracted cell name"),
        ([["SC_STUB", {}]], "must be a JSON object mapping an exact abstracted"),
        (
            {"SC_STUB": [[67, 5, 1800, 500]]},
            r"abstract_cell_pins\.SC_STUB must be a non-empty",
        ),
        ({"SC_STUB": {}}, r"abstract_cell_pins\.SC_STUB must be a non-empty"),
        (
            {"SC_STUB": {"A": {}}},
            r"abstract_cell_pins\.SC_STUB\.A must be a non-empty array",
        ),
        (
            {"SC_STUB": {"A": []}},
            r"abstract_cell_pins\.SC_STUB\.A must be a non-empty array",
        ),
        ({"SC_STUB": {"": [[67, 5, 1800, 500]]}}, "keys must be non-empty pin names"),
        ({"": {"A": [[67, 5, 1800, 500]]}}, "keys must be non-empty cell names"),
    ],
)
def test_abstract_cell_pins_malformed_shape_is_a_clean_lvs_error(
    tmp_path, value, message
):
    request = _mixed_level_request(
        tmp_path, abstract_cells=["SC_STUB"], abstract_cell_pins=value
    )
    with pytest.raises(LvsError, match=message):
        run_lvs(json.dumps(request))


def test_abstract_cell_pins_without_abstract_cells_is_a_clean_lvs_error(tmp_path):
    """A declared pin only has an effect for a cell `abstract_cells` matches."""
    request = _mixed_level_request(tmp_path, abstract_cell_pins=_DECLARED_STUB_PINS)
    with pytest.raises(LvsError, match="abstract_cells is empty"):
        run_lvs(json.dumps(request))


@pytest.mark.parametrize("with_deck", [False, True])
def test_abstract_cell_pins_on_pre_extracted_netlist_is_rejected(tmp_path, with_deck):
    """Extraction-only, like `abstract_cells`: a declaration beside a
    pre-extracted `layout.netlist` is a clean `LvsError`, never a no-op."""
    layout_path, reference_path = _matching_netlist_request(tmp_path)
    layout: dict = {
        "netlist": layout_path,
        "top": "inv",
        "abstract_cell_pins": {"inv": {"A": [[67, 5, 0, 0]]}},
    }
    if with_deck:
        layout["deck"] = "sky130"
    request = {"layout": layout, "reference": {"netlist": reference_path, "top": "inv"}}
    with pytest.raises(
        LvsError, match="layout.abstract_cell_pins applies only to inline"
    ):
        run_lvs(json.dumps(request))


def test_abstract_cell_pins_are_refused_by_the_runset_engine(tmp_path):
    """The runset engine runs its own extraction and takes no declaration:
    the field is refused by name instead of being dropped silently."""
    request = _mixed_level_request(
        tmp_path, abstract_cells=["SC_STUB"], abstract_cell_pins=_DECLARED_STUB_PINS
    )
    request["engine"] = "klayout-runset"
    del request["layout"]["deck"]  # the runset takes a deck_file, not a deck
    with pytest.raises(
        LvsError, match="layout.abstract_cell_pins is not supported by engine"
    ):
        run_lvs(json.dumps(request))
