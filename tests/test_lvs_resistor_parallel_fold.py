"""``device.parallel_fold_offset_absorbed``: a parallel resistor fold applies
the layout deck's width offset once at the combined width (issue #12413).

``options.combine_devices`` folds N identical parallel resistors of width
``w`` into one device of width ``N * w``, and the post-combine correction
then applies the deck row's ``width_offset_um`` once at that width. The
compare is unchanged; the warning puts the compared resistance and the
resistance of N separately modeled units side by side.

The expected numbers are the issue's own table (sg13g2, L = 10 µm, w = 2 µm),
kept as literals so a deck or formula change names itself here. Fixtures:
``tests/lvs_resistor_offset_support.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import klayout.db as kdb
import pytest

import lvs_resistor_offset_support as fx
import lvs_tmp_repo
from klayout_tools import lvs, lvs_resistor_offset
from klayout_tools.cli import main
from klayout_tools.lvs import run_lvs
from klayout_tools.lvs_resistor_parallel_fold import (
    CATEGORY_DEVICE_PARALLEL_FOLD_OFFSET_ABSORBED as _CATEGORY,
)
from klayout_tools.lvs_resistor_parallel_fold import (
    parallel_fold_offset_absorbed_warnings,
)
from test_lvs import _COMBINE_DEVICES_PARTIAL_MATCH_ERROR, _write, _write_request

tmp_path = lvs_tmp_repo.tmp_path

_SCHEMA = json.loads(
    (
        Path(__file__).resolve().parents[1] / "docs/schemas/lvs-response.schema.json"
    ).read_text()
)
_ON = {"combine_devices": True}
_L_UM = 10.0
_W_UM = 2.0

#: The issue's table: ``(class, N)`` -> the body-only unit ``r``, the signed
#: deck ``width_offset_um``, the folded ``R(N*w)`` the compare uses and the
#: unit model ``R(w) / N``, all in ohms.
_TABLE = {
    ("rhigh", 2): (6800.0, -0.04, 3474.34343434, 3509.38775510),
    ("rhigh", 20): (6800.0, -0.04, 344.34034034, 350.93877551),
    ("rsil", 2): (35.0, 0.01, 19.70635910, 19.66293532),
}
_ROWS = sorted(_TABLE)

#: Extra implant and block layers that select each flavour over the marker.
_FLAVOUR_LAYERS = {"rsil": ((24, 0),), "rhigh": ((14, 0), (7, 0), (28, 0))}


def _cards(flavour, count, *, r_ohm, nets=("A", "B"), w_um=_W_UM, first=1) -> str:
    """``count`` parallel ``X`` cards in ``klt extract``'s own shape."""
    return "".join(
        f"X${first + i} {nets[0]} {nets[1]} BULK {flavour} "
        f"r={r_ohm:.10g} L={_L_UM:g}U W={w_um:g}U\n"
        for i in range(count)
    )


def _subckt(body: str, ports: str = "A B BULK") -> str:
    return f".SUBCKT TOP {ports}\n{body}.ENDS TOP\n"


def _reference(flavour: str, r_ohm: float, count: int) -> str:
    """The one-element reference stating the folded geometry."""
    return _subckt(
        f"R1 A B BULK {r_ohm:.10g} {flavour} L={_L_UM:g}U W={count * _W_UM:g}U\n"
    )


def _run(tmp_path, name, layout, reference, options=_ON, **kwargs) -> dict:
    kwargs.setdefault("layout_deck", "sg13g2")
    return fx.run_fixture(tmp_path, name, layout, reference, options, **kwargs)


def _run_row(tmp_path, flavour, count, *, reference_ohm=None, options=_ON) -> dict:
    unit_r, _, folded, _ = _TABLE[flavour, count]
    return _run(
        tmp_path,
        f"{flavour}{count}",
        _subckt(_cards(flavour, count, r_ohm=unit_r)),
        _reference(flavour, folded if reference_ohm is None else reference_ohm, count),
        options,
    )


def _entries(report: dict) -> list[dict]:
    return fx.entries(report, _CATEGORY)


def _write_strapped_units(path: Path, flavour: str, count: int) -> str:
    """``count`` drawn sg13g2 poly resistor bodies of ``_W_UM`` x ``_L_UM``,
    stacked and strapped end to end in Metal1 so they are in parallel."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")

    def draw(layer, datatype, box):
        top.shapes(layout.layer(layer, datatype)).insert(box)

    w, length, head, pitch = 2000, 10000, 3000, 4000
    total = length + 2 * head
    pads = (head // 2, total - head // 2)
    for index in range(count):
        y = index * pitch
        draw(5, 0, kdb.Box(0, y, total, y + w))  # GatPoly
        marked = kdb.Box(head, y, head + length, y + w)
        draw(128, 0, marked)  # polyres
        for layer, datatype in ((111, 0), *_FLAVOUR_LAYERS[flavour]):
            draw(layer, datatype, marked.enlarged(200, 200))
        for x in pads:  # Cont
            draw(6, 0, kdb.Box(x - 100, y + w // 2 - 100, x + 100, y + w // 2 + 100))
    for x, label in zip(pads, ("A", "B"), strict=True):
        draw(8, 0, kdb.Box(x - 400, 0, x + 400, (count - 1) * pitch + w))  # Metal1
        top.shapes(layout.layer(8, 25)).insert(kdb.Text(label, kdb.Trans(x, w // 2)))
    layout.write(str(path))
    return str(path)


# ---------------------------------------------------------------------------
# The warning and its numbers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("flavour", "count"), _ROWS)
def test_pre_extracted_fold_reports_both_resistances(tmp_path, flavour, count):
    """AC: each table row, both offset signs. The compare still matches on
    the folded value, and the entry carries that value beside the unit
    model's, with every input the two were derived from."""
    unit_r, width_offset, folded, unit_model = _TABLE[flavour, count]
    report = _run_row(tmp_path, flavour, count)
    assert report["status"] == "match"
    (entry,) = _entries(report)
    assert (entry["severity"], entry["side"]) == ("warning", "layout")
    details = entry["details"]
    assert details["layout_r_ohm"] == pytest.approx(folded, rel=1e-9)
    assert details["unit_model_r_ohm"] == pytest.approx(unit_model, rel=1e-9)
    # rhigh's negative offset folds low, rsil's positive offset folds high.
    assert (details["layout_r_ohm"] < details["unit_model_r_ohm"]) == (width_offset < 0)
    assert {k: v for k, v in details.items() if not k.endswith("_r_ohm")} == {
        "circuit": "TOP",
        "device": entry["device"]["layout"],
        "class": flavour,
        "folded_primitives": count,
        "unit_w_um": _W_UM,
        "combined_w_um": count * _W_UM,
        "width_offset_um": width_offset,
        "unit_model_assumption": "unit_r_is_body_only",
    }
    assert details["unit_r_ohm"] == unit_r
    assert entry["device"] == {
        "layout": details["device"],
        "reference": None,
        "class": flavour,
    }
    assert details["device"]
    assert "body-only" in entry["description"]
    assert f"{details['layout_r_ohm']:.12g} ohm" in entry["description"]
    jsonschema.validate(report, _SCHEMA, cls=jsonschema.Draft202012Validator)


@pytest.mark.parametrize(("flavour", "count"), [("rhigh", 20), ("rsil", 2)])
def test_inline_extraction_reports_the_same_numbers(tmp_path, flavour, count):
    """AC: the ``layout.file`` shape. Inline extraction leaves the correction
    to the post-combine pass, so the drawn strapped bodies reach the table's
    values as well."""
    _, _, folded, unit_model = _TABLE[flavour, count]
    request = {
        "layout": {
            "file": _write_strapped_units(tmp_path / "units.gds", flavour, count),
            "deck": "sg13g2",
        },
        "reference": {
            "netlist": _write(
                tmp_path / "ref.spice",
                _reference(flavour, folded, count).replace("BULK", "vsubs"),
            )
        },
        "options": _ON,
    }
    report = run_lvs(_write_request(tmp_path / "inline.json", request))
    assert report["status"] == "match", report["mismatches"]
    (entry,) = _entries(report)
    details = entry["details"]
    assert details["class"] == flavour
    assert details["folded_primitives"] == count
    assert (details["unit_w_um"], details["combined_w_um"]) == (_W_UM, count * _W_UM)
    assert details["layout_r_ohm"] == pytest.approx(folded, rel=1e-9)
    assert details["unit_model_r_ohm"] == pytest.approx(unit_model, rel=1e-9)


def test_already_corrected_input_reports_the_actual_final_r(tmp_path):
    """AC: a default-extracted netlist already has the correction in each
    written ``r``. The entry still reports the resistance the compare really
    used (the issue's 355.29006558 ohm), shows the written unit value and
    labels what the unit model assumed about it."""
    default_extracted_unit = 6800.0 * 2.0 / 1.96 + 160.0 / 2.0
    report = _run(
        tmp_path,
        "default",
        _subckt(_cards("rhigh", 20, r_ohm=default_extracted_unit)),
        _reference("rhigh", 344.34034034, 20),
    )
    assert report["status"] == "mismatch"
    (entry,) = _entries(report)
    details = entry["details"]
    assert details["layout_r_ohm"] == pytest.approx(355.29006558, rel=1e-9)
    assert details["layout_r_ohm"] == fx.r_property(report)["layout"]
    assert details["unit_r_ohm"] == pytest.approx(default_extracted_unit)
    assert details["unit_model_assumption"] == "unit_r_is_body_only"
    assert "default-extracted" in entry["description"]


def test_two_independent_groups_yield_two_entries(tmp_path):
    """AC: one entry per folded group, each naming its own survivor."""
    layout = _subckt(
        _cards("rhigh", 2, r_ohm=6800.0)
        + _cards("rhigh", 3, r_ohm=6800.0, nets=("C", "D"), first=3),
        "A B C D BULK",
    )
    reference = _subckt(
        "R1 A B BULK 3474.34343434 rhigh L=10U W=4U\n"
        "R2 C D BULK 2308.5458613 rhigh L=10U W=6U\n",
        "A B C D BULK",
    )
    report = _run(tmp_path, "groups", layout, reference)
    assert report["status"] == "match", report["mismatches"]
    entries = _entries(report)
    assert sorted(e["details"]["folded_primitives"] for e in entries) == [2, 3]
    assert len({e["details"]["device"] for e in entries}) == 2
    assert report["category_counts"][_CATEGORY] == 2


def test_inclusive_class_list_still_reports_the_fold(tmp_path):
    """AC: a list-valued ``options.combine_devices`` naming the class."""
    report = _run_row(tmp_path, "rhigh", 2, options={"combine_devices": ["rhigh"]})
    assert report["status"] == "match"
    assert len(_entries(report)) == 1


# ---------------------------------------------------------------------------
# The compared values and both verdicts are unchanged
# ---------------------------------------------------------------------------


def test_match_keeps_its_verdict_and_counts_the_warning(tmp_path):
    """AC: the match still exits 0 with zero errors; the warning is counted
    as a finding and never as an error."""
    report = _run_row(tmp_path, "rhigh", 2)
    assert report["status"] == "match"
    assert report["error_count"] == 0
    assert report["category_error_counts"] == {}
    assert report["category_counts"][_CATEGORY] == 1
    assert report["mismatch_count"] == sum(report["category_counts"].values())
    assert report["mismatch_count"] == len(report["mismatches"])
    # The compare without the disclosure's inputs reads the same values.
    assert fx.fold_entries(report) == []
    assert main(["lvs", str(tmp_path / "rhigh2.json"), "--format", "json"]) == 0


def test_mismatch_keeps_its_verdict_and_single_property_error(tmp_path):
    """AC: a reference stating the unit model still mismatches (exit 3) on
    exactly one ``device.property`` error, whose layout value is the entry's
    ``layout_r_ohm`` and whose device is the entry's survivor."""
    _, _, folded, unit_model = _TABLE["rhigh", 2]
    report = _run_row(tmp_path, "rhigh", 2, reference_ohm=unit_model)
    assert report["status"] == "mismatch"
    assert report["error_count"] == 1
    assert report["category_error_counts"] == {"device.property": 1}
    assert report["category_counts"][_CATEGORY] == 1
    assert report["mismatch_count"] == sum(report["category_counts"].values())
    (entry,) = _entries(report)
    compared = fx.r_property(report)
    assert compared["layout"] == pytest.approx(folded, rel=1e-9)
    assert compared["layout"] == entry["details"]["layout_r_ohm"]
    assert compared["reference"] == pytest.approx(entry["details"]["unit_model_r_ohm"])
    (error,) = fx.entries(report, "device.property")
    assert error["device"]["layout"] == entry["device"]["layout"]
    assert main(["lvs", str(tmp_path / "rhigh2.json"), "--format", "json"]) == 3


def test_rerun_reproduces_the_entry_without_drift(tmp_path):
    report = _run_row(tmp_path, "rsil", 2)
    report_path = tmp_path / "lvs.json"
    report_path.write_text(json.dumps(report))
    result = lvs.rerun_lvs_report(str(report_path))
    assert result["status"] == "match", result["drift"]
    assert _entries(result["fresh"]) == _entries(report)


# ---------------------------------------------------------------------------
# No entry where nothing was folded this way
# ---------------------------------------------------------------------------

_PAIR = _subckt(_cards("rhigh", 2, r_ohm=6800.0))
_PAIR_REFERENCE = _reference("rhigh", 3474.34343434, 2)


_WITH_RSIL = _PAIR.replace(".ENDS", "X$9 A B BULK rsil r=35 L=10U W=2U\n.ENDS")


def _plain_pair(model: str, r_ohm: float) -> str:
    """Two parallel three-terminal ``R`` cards, readable without a deck."""
    return _subckt(
        "".join(f"R{i} A B BULK {r_ohm:g} {model} L=10U W=2U\n" for i in (1, 2))
    )


_NOT_APPLIED = {**_ON, "apply_resistor_fixed_offset": False}
_PER_CIRCUIT = {"combine_devices_per_circuit": {"TOP": True}}
_SINGLETON = _subckt(_cards("rhigh", 1, r_ohm=6800.0))


@pytest.mark.parametrize(
    ("layout", "options", "deck", "layout_devices"),
    [
        pytest.param(_SINGLETON, _ON, "sg13g2", 1, id="singleton"),
        pytest.param(_PAIR, {}, "sg13g2", 2, id="combine_disabled"),
        pytest.param(_PAIR, _NOT_APPLIED, "sg13g2", 1, id="correction_not_applied"),
        pytest.param(_PAIR, _PER_CIRCUIT, "sg13g2", 1, id="per_circuit_combine"),
        pytest.param(
            _WITH_RSIL, {"combine_devices": ["rsil"]}, "sg13g2", 3, id="excluded_class"
        ),
        pytest.param(_plain_pair("rhigh", 6800.0), _ON, None, 1, id="missing_deck"),
        pytest.param(
            _plain_pair("res_high_po", 1000.0), _ON, "sky130", 1, id="zero_width_offset"
        ),
    ],
)
def test_no_entry_without_a_corrected_parallel_fold(
    tmp_path, layout, options, deck, layout_devices
):
    """AC: a singleton, a disabled combine, a skipped correction, per-circuit
    combining, a class the combine left out, no deck, and a deck row with no
    width offset. ``layout_devices`` pins whether a fold happened at all, so
    a silent case is silent for the reason its id gives."""
    report = _run(tmp_path, "quiet", layout, _PAIR_REFERENCE, options, layout_deck=deck)
    assert report["counts"]["devices"]["layout"] == layout_devices
    assert _entries(report) == []
    assert _CATEGORY not in report["category_counts"]


_UNIT = "BULK rhigh r=6800 L=10U W=2U\n"


@pytest.mark.parametrize(
    "body",
    [
        # Identical primitives, but two of them reach A and B through M.
        pytest.param(f"X$1 A M {_UNIT}X$2 M B {_UNIT}X$3 A B {_UNIT}", id="series_leg"),
        # An identical parallel pair that then folds in series with a third.
        pytest.param(
            f"X$1 A M {_UNIT}X$2 A M {_UNIT}X$3 M B {_UNIT}", id="pair_then_series"
        ),
        pytest.param(
            f"X$1 A B {_UNIT}X$2 A B BULK rhigh r=3400 L=10U W=4U\n",
            id="unequal_widths",
        ),
        pytest.param(
            f"X$1 A B {_UNIT}X$2 A B BULK rhigh r=13600 L=20U W=2U\n",
            id="unequal_lengths",
        ),
        pytest.param(_cards("rhigh", 2, r_ohm=0.0), id="zero_ohm_units"),
        # Both resistor terminals on one net: nothing is in parallel.
        pytest.param(f"X$1 A A {_UNIT}X$2 A A {_UNIT}", id="shorted_units"),
        pytest.param(
            "".join(f"X${i} A B BULK rhigh r=6800 L=10U\n" for i in (1, 2)),
            id="no_width",
        ),
    ],
)
def test_mixed_or_unequal_folds_are_not_guessed(tmp_path, body):
    """AC: the fold happened (one layout device survives) but it is not a
    pure parallel group of identical units with a width the correction
    could use, so no unit geometry is claimed."""
    report = _run(tmp_path, "mixed", _subckt(body), _PAIR_REFERENCE)
    assert report["counts"]["devices"]["layout"] == 1
    assert _entries(report) == []


def test_series_chain_keeps_its_own_disclosure_only(tmp_path):
    """AC: ``device.series_fold_offset_absorbed`` stays the series entry and
    the parallel one is not raised for a chain."""
    layout = _subckt(
        "X$1 A M BULK rsil r=35 L=10U W=2U\nX$2 M B BULK rsil r=35 L=10U W=2U\n"
    )
    report = _run(tmp_path, "chain", layout, _reference("rsil", 74.1517412935, 1))
    assert len(fx.fold_entries(report)) == 1
    assert _entries(report) == []


def test_rolled_back_combine_reports_no_fold(tmp_path, monkeypatch):
    """AC: the reference side exhausts its retries, both sides are restored
    to their pre-combine netlists, and no fold is disclosed."""
    real_combine_devices = kdb.Netlist.combine_devices
    state = {"layout_done": False}

    def _layout_ok_reference_always_fails(self):
        if not state["layout_done"]:
            state["layout_done"] = True
            return real_combine_devices(self)
        raise RuntimeError(_COMBINE_DEVICES_PARTIAL_MATCH_ERROR)

    monkeypatch.setattr(
        kdb.Netlist, "combine_devices", _layout_ok_reference_always_fails
    )
    report = _run_row(tmp_path, "rhigh", 2)
    assert report["counts"]["devices"]["layout"] == 2
    assert report["category_counts"]["device.combine_incomplete"] == 1
    assert _entries(report) == []


def test_fold_adopted_from_a_retry_copy_is_still_reported(tmp_path, monkeypatch):
    """The layout side's first attempt raises KLayout's partial-match error,
    so the fold that is adopted was made on a copy of the netlist. Its
    lineage still names the primitives of the pre-combine netlist."""
    real_combine_devices = kdb.Netlist.combine_devices
    calls = []

    def _first_attempt_fails(self):
        calls.append(self)
        if len(calls) == 1:
            raise RuntimeError(_COMBINE_DEVICES_PARTIAL_MATCH_ERROR)
        return real_combine_devices(self)

    monkeypatch.setattr(kdb.Netlist, "combine_devices", _first_attempt_fails)
    report = _run_row(tmp_path, "rhigh", 20)
    assert len(calls) == 3  # layout: failed, retried on a copy; then reference
    assert report["status"] == "match"
    (entry,) = _entries(report)
    assert entry["details"]["folded_primitives"] == 20
    assert entry["details"]["layout_r_ohm"] == pytest.approx(344.34034034, rel=1e-9)


def test_unknown_membership_is_not_reported(tmp_path, monkeypatch):
    """A lineage that names a primitive the pre-combine netlist does not
    hold, or a circuit it does not hold, yields no entry rather than one
    built from the primitives that could be found."""
    real = parallel_fold_offset_absorbed_warnings
    seen = {}

    def _record(pre_combine_netlist, netlist, deck, folds):
        ((survivor, members),) = folds.items()
        renamed = {survivor: (*members[:-1], ("TOP", "rhigh", "absent"))}
        seen["renamed"] = real(pre_combine_netlist, netlist, deck, renamed)
        seen["no_circuit"] = real(kdb.Netlist(), netlist, deck, folds)
        seen["no_folds"] = real(pre_combine_netlist, netlist, deck, {})
        return real(pre_combine_netlist, netlist, deck, folds)

    monkeypatch.setattr(
        lvs_resistor_offset, "parallel_fold_offset_absorbed_warnings", _record
    )
    report = _run_row(tmp_path, "rhigh", 2)
    assert len(_entries(report)) == 1
    assert seen == {"renamed": [], "no_circuit": [], "no_folds": []}
