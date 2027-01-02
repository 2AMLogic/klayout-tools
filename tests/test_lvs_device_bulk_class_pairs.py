"""``reference.device_bulk`` together with ``options.device_class_pairs``
(issue #12622).

A schematic draws a resistor as a plain two-terminal ``R1 a b 800k`` card,
which KLayout's reader files under its generic ``RES`` class; the layout
carries the same device as a three-terminal deck class with a bulk terminal.
Matching them takes both options: the pair lets the comparer consider the two
classes, and ``device_bulk`` gives the reference class the bulk terminal its
cards do not have. Before this issue ``device_bulk`` looked for a layout
class *named like the reference class* and ignored the declared pair, so the
two could not be used together without editing the reference netlist.

``tests/test_lvs.py`` pins ``device_bulk`` on same-named classes and
``tests/test_lvs_device_class_pairs.py`` pins the pairing on its own.
"""

from __future__ import annotations

import json

import pytest

import lvs_tmp_repo
from helpers.lvs_ideal_passive_fixtures import entries as _entries
from helpers.lvs_ideal_passive_fixtures import property_names as _property_names
from helpers.lvs_ideal_passive_fixtures import request as _request
from helpers.lvs_ideal_passive_fixtures import run as _run
from klayout_tools.cli import main
from klayout_tools.lvs import LvsError
from test_lvs_layout_form_netgen import validate_schema

tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by module-level name

#: The issue's reproduction: two deck-typed resistors with a bulk terminal on
#: ``GND`` against the schematic's plain two-terminal cards.
LAYOUT = """\
.subckt block A B C GND
R1 A B GND 800000 ppolyf_u L=80U W=1U
R2 B C GND 400000 ppolyf_u L=40U W=1U
.ends
"""
REFERENCE = """\
.subckt block A B C GND
R1 A B 800k L=80U W=1U
R2 B C 400k L=40U W=1U
.ends
"""
PAIR = {"ppolyf_u": "RES"}
BULK = {"RES": "GND"}

_ALL_MATCHED = {"layout": 2, "reference": 2, "matched": 2}


def _compare(
    tmp_path,
    *,
    layout: str = LAYOUT,
    reference: str = REFERENCE,
    device_bulk: dict | None = BULK,
    reference_extra: dict | None = None,
    **options,
) -> dict:
    reference_spec = {"netlist": reference, "top": "block", **(reference_extra or {})}
    if device_bulk is not None:
        reference_spec["device_bulk"] = device_bulk
    return _run(
        tmp_path, {"netlist": layout, "top": "block"}, reference_spec, **options
    )


def _reconciled(report: dict) -> dict:
    [entry] = _entries(report, "device.bulk_reconciled")
    return entry


def test_plain_resistor_cards_match_a_bulk_bearing_layout_resistor(tmp_path):
    report = _compare(tmp_path, device_class_pairs=PAIR)

    assert report["status"] == "match", report["mismatches"]
    assert report["error_count"] == 0
    assert report["counts"]["devices"] == _ALL_MATCHED
    validate_schema(report)
    # `device_bulk` stays keyed on, and reports, the reference class; the
    # terminal list it reconciled against is the paired layout class's.
    reconciled = _reconciled(report)
    assert reconciled["severity"] == "warning"
    assert reconciled["device"]["class"] == "RES"
    assert reconciled["details"] == {
        "terminal": "W",
        "reference_net": "GND",
        "reference_net_created": False,
        "devices": 2,
        "layout_terminals": ["A", "B", "W"],
        "reference_terminals": ["A", "B"],
    }
    [paired] = _entries(report, "device.class_paired")
    assert paired["details"]["layout_class"] == "PPOLYF_U"
    assert paired["details"]["reference_class"] == "RES"


def test_each_option_alone_behaves_as_before(tmp_path):
    """Neither option is enough on its own, and ``device_bulk`` is still
    keyed on the reference class name, never the layout class of the pair."""
    paired_only = _compare(tmp_path, device_bulk=None, device_class_pairs=PAIR)
    assert paired_only["status"] == "mismatch"
    assert paired_only["counts"]["devices"]["matched"] == 0
    assert _entries(paired_only, "device.unmatched")
    assert not _entries(paired_only, "device.bulk_reconciled")

    with pytest.raises(LvsError) as bulk_only:
        _compare(tmp_path)
    assert (
        "request.reference.device_bulk: device class 'RES' not found in the "
        "layout netlist (classes present: PPOLYF_U)" in str(bulk_only.value)
    )

    with pytest.raises(LvsError) as keyed_on_layout_class:
        _compare(tmp_path, device_bulk={"ppolyf_u": "GND"}, device_class_pairs=PAIR)
    assert "'ppolyf_u' not found in the reference netlist" in str(
        keyed_on_layout_class.value
    )


def test_matches_with_the_deck_reference_options_of_the_original_report(tmp_path):
    report = _compare(
        tmp_path,
        reference_extra={"form": "subckt-call", "deck": "gf180mcu"},
        device_class_pairs=PAIR,
        flatten_reference=True,
        combine_devices=["ppolyf_u"],
    )

    assert report["status"] == "match", report["mismatches"]
    assert report["counts"]["devices"] == _ALL_MATCHED
    assert _reconciled(report)["device"]["class"] == "RES"
    assert len(_entries(report, "device.class_paired")) == 1


def test_check_rerun_replays_the_combined_compare(tmp_path, capsys):
    """Both options are echoed in the report, and the rerun resolves the
    pair before the bulk reconciliation exactly as the first run did."""
    report_path = tmp_path / "report.json"
    request = _request(
        {"netlist": LAYOUT, "top": "block"},
        {"netlist": REFERENCE, "top": "block", "device_bulk": BULK},
        tmp_path,
        device_class_pairs=PAIR,
    )
    assert main(["lvs", request, "--format", "json", "-o", str(report_path)]) == 0
    committed = json.loads(report_path.read_text())
    assert committed["status"] == "match"
    assert committed["reference_conversion"]["device_bulk"] == BULK
    assert committed["options"]["device_class_pairs"] == PAIR
    capsys.readouterr()

    assert (
        main(["lvs", "--check", str(report_path), "--rerun", "--format", "json"]) == 0
    )
    rerun = json.loads(capsys.readouterr().out)
    assert rerun["status"] == "match", rerun["drift"]
    assert rerun["drift"] == []
    assert rerun["fresh"]["counts"]["devices"] == _ALL_MATCHED
    assert _reconciled(rerun["fresh"])["details"]["terminal"] == "W"


def test_a_value_defect_is_still_a_property_error(tmp_path):
    report = _compare(
        tmp_path,
        reference=REFERENCE.replace("400k", "500k"),
        device_class_pairs=PAIR,
    )

    assert report["status"] == "mismatch"
    assert _property_names(report) == {"r"}
    [defect] = _entries(report, "device.property")
    assert defect["severity"] == "error"


def test_a_wrong_bulk_net_is_still_a_mismatch(tmp_path):
    """The added terminal is compared like any other: asserting the bulk on a
    net the layout does not tie it to cannot reach ``match``."""
    report = _compare(tmp_path, device_bulk={"RES": "A"}, device_class_pairs=PAIR)

    assert report["status"] == "mismatch"
    assert report["error_count"] > 0
    assert _reconciled(report)["details"]["reference_net"] == "A"


def test_a_declared_pair_takes_precedence_over_a_same_named_layout_class(tmp_path):
    """The layout also registers a two-terminal ``RES`` class of its own (a
    plain ``R2`` card). The pair decides which layout class the reference
    ``RES`` is compared with, so it decides the terminal list too."""
    layout = LAYOUT.replace("R2 B C GND 400000 ppolyf_u", "R2 B C 400000")

    # Without the pair the namesake is the only candidate, and it has no
    # terminal the reference class lacks.
    with pytest.raises(LvsError, match="already declares every terminal"):
        _compare(tmp_path, layout=layout)

    report = _compare(tmp_path, layout=layout, device_class_pairs=PAIR)
    details = _reconciled(report)["details"]
    assert details["terminal"] == "W"
    assert details["layout_terminals"] == ["A", "B", "W"]
    # The pair takes the reference class out of pairing by name, so the
    # layout's own `RES` device has no counterpart: a real mismatch.
    assert report["status"] == "mismatch"
    assert report["counts"]["devices"]["matched"] == 1


def test_a_pair_with_nothing_to_reconcile_is_still_refused(tmp_path):
    """The existing ``device_bulk`` errors read the paired class: a paired
    layout class that has no bulk terminal leaves nothing to add."""
    layout = LAYOUT.replace(" GND 800000", " 800000").replace(" GND 400000", " 400000")

    with pytest.raises(LvsError, match="already declares every terminal"):
        _compare(tmp_path, layout=layout, device_class_pairs=PAIR)


_TWO_BULK_CLASSES = LAYOUT.replace("400000 ppolyf_u", "400000 npolyf_u")
_BULK_AND_PLAIN_CLASS = LAYOUT.replace(
    "R2 B C GND 400000 ppolyf_u", "R2 B C 400000 rm1"
)


@pytest.mark.parametrize(
    "pairs",
    [
        {"ppolyf_u": "RES", "npolyf_u": "RES"},
        {"npolyf_u": "RES", "ppolyf_u": "RES"},
    ],
)
def test_layout_classes_sharing_a_terminal_list_reconcile_once(tmp_path, pairs):
    report = _compare(tmp_path, layout=_TWO_BULK_CLASSES, device_class_pairs=pairs)

    assert report["status"] == "match", report["mismatches"]
    assert report["counts"]["devices"] == _ALL_MATCHED
    assert _reconciled(report)["details"]["devices"] == 2
    assert len(_entries(report, "device.class_paired")) == 2


@pytest.mark.parametrize(
    "pairs",
    [
        {"ppolyf_u": "RES", "rm1": "RES"},
        {"rm1": "RES", "ppolyf_u": "RES"},
    ],
)
def test_layout_classes_with_different_terminal_lists_are_refused(tmp_path, pairs):
    """One added terminal cannot make ``RES`` match both a three-terminal and
    a two-terminal layout class. Decided on the whole set: taking the first
    pair would reconcile in one order and refuse in the other."""
    with pytest.raises(LvsError) as excinfo:
        _compare(tmp_path, layout=_BULK_AND_PLAIN_CLASS, device_class_pairs=pairs)

    message = str(excinfo.value)
    assert "request.reference.device_bulk" in message
    assert "options.device_class_pairs" in message
    assert "reference device class 'RES'" in message
    assert "'PPOLYF_U': ['A', 'B', 'W']; 'RM1': ['A', 'B']" in message

    # The refusal is `device_bulk`'s: the same pairs without it are a valid
    # request (and an ordinary mismatch, as the cards lack the bulk).
    paired_only = _compare(
        tmp_path,
        layout=_BULK_AND_PLAIN_CLASS,
        device_bulk=None,
        device_class_pairs=pairs,
    )
    assert paired_only["status"] == "mismatch"


def test_pairing_the_namesake_too_counts_it_among_the_paired_classes(tmp_path):
    """``{"RES": "RES"}`` beside the deck pair puts the layout's own
    two-terminal ``RES`` back in the compare, and so in the terminal check."""
    layout = LAYOUT.replace("R2 B C GND 400000 ppolyf_u", "R2 B C 400000")

    with pytest.raises(LvsError, match="different terminal lists") as excinfo:
        _compare(
            tmp_path,
            layout=layout,
            device_class_pairs={"RES": "RES", "ppolyf_u": "RES"},
        )
    assert "'PPOLYF_U': ['A', 'B', 'W']; 'RES': ['A', 'B']" in str(excinfo.value)


@pytest.mark.parametrize("device_bulk", [BULK, None])
@pytest.mark.parametrize(
    "pairs, missing",
    [
        ({"no_such_class": "RES"}, "layout 'no_such_class'"),
        ({"ppolyf_u": "no_such_class"}, "reference 'no_such_class'"),
    ],
)
def test_unknown_class_in_a_pair_is_a_request_error_with_or_without_device_bulk(
    tmp_path, pairs, missing, device_bulk
):
    with pytest.raises(LvsError) as excinfo:
        _compare(tmp_path, device_bulk=device_bulk, device_class_pairs=pairs)

    message = str(excinfo.value)
    assert "options.device_class_pairs" in message
    assert missing in message
    assert "layout device classes available: PPOLYF_U" in message
    assert "reference device classes available: RES" in message


def test_a_pair_for_another_class_leaves_a_same_named_reconcile_alone(tmp_path):
    """A reference class no pair names still takes its terminal list from the
    layout class of the same name."""
    report = _compare(
        tmp_path,
        layout=(
            ".subckt block A B C GND\n"
            "R1 A B GND 800000 res_x L=80U W=1U\n"
            "C1 B C 1e-13 cap_mim\n"
            ".ends\n"
        ),
        reference=(
            ".subckt block A B C GND\n"
            "R1 A B 800k res_x L=80U W=1U\n"
            "C1 B C 100f\n"
            ".ends\n"
        ),
        device_bulk={"res_x": "GND"},
        device_class_pairs={"cap_mim": "CAP"},
    )

    assert report["status"] == "match", report["mismatches"]
    assert report["counts"]["devices"] == _ALL_MATCHED
    assert _reconciled(report)["device"]["class"] == "RES_X"
