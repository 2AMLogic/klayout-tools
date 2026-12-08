"""``options.device_class_pairs`` for ``klt lvs`` (issue #9361).

An ideal schematic passive -- a plain ``C1 a vss 100f`` card, which KLayout's
reader files under its generic ``CAP`` class -- against a deck-typed layout
passive. ``NetlistComparer`` pairs device classes by name only, so before this
issue no request could reach ``match``; the option lets the caller declare
the two classes to be the same device. The pairing is disclosed, echoed and
replayed, and a reference that carries a real value is still compared.

The fixtures and request helpers are shared with the topology-only scope and
the layout-placeholder modules (``helpers/lvs_ideal_passive_fixtures.py``).
"""

from __future__ import annotations

import json

import pytest

import lvs_tmp_repo
from helpers.lvs_ideal_passive_fixtures import (
    DECK_CAP,
    DECK_RES,
    IDEAL_CAP_REFERENCE,
    IDEAL_RESISTOR_PAIR_REFERENCE,
    RESISTOR_PAIR_LAYOUT,
)
from helpers.lvs_ideal_passive_fixtures import cap_request as _cap_request
from helpers.lvs_ideal_passive_fixtures import entries as _entries
from helpers.lvs_ideal_passive_fixtures import property_names as _property_names
from helpers.lvs_ideal_passive_fixtures import run as _run
from klayout_tools import lvs
from klayout_tools.lvs import LvsError, rerun_lvs_report, run_lvs
from test_lvs_layout_form_netgen import validate_schema

tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by module-level name


def test_ideal_cap_never_pairs_without_the_option(tmp_path):
    """The baseline the issue reports: same device, same topology, and the
    comparer cannot pair the class at all."""
    report = run_lvs(_cap_request(tmp_path))

    assert report["status"] == "mismatch"
    assert report["error_count"] > 0
    assert "device_class_pairs" not in report["options"]


def test_case_a_ideal_cap_matches_with_a_pair_and_a_topology_only_scope(tmp_path):
    report = run_lvs(
        _cap_request(
            tmp_path,
            device_class_pairs={DECK_CAP: "CAP"},
            compare_parameters={DECK_CAP: []},
        )
    )

    assert report["status"] == "match", report["mismatches"]
    assert report["error_count"] == 0
    assert report["counts"]["devices"] == {"layout": 1, "reference": 1, "matched": 1}
    validate_schema(report)
    # The pairing is a caller assertion: disclosed, never silent.
    [paired] = _entries(report, "device.class_paired")
    assert paired["severity"] == "warning"
    assert paired["side"] == "both"
    assert paired["device"] == {"layout": None, "reference": None, "class": DECK_CAP}
    assert paired["details"] == {
        "layout_class": DECK_CAP,
        "reference_class": "CAP",
        "layout_devices": 1,
        "reference_devices": 1,
    }
    assert "options.device_class_pairs" in paired["description"]
    # The topology-only scope is disclosed like any other narrowed parameter
    # and, through the pair, reached the reference's generic class too.
    [excluded] = _entries(report, "device.parameter_excluded")
    assert excluded["severity"] == "warning"
    assert excluded["device"]["class"] == DECK_CAP
    assert excluded["details"] == {"parameter": "C", "compared_parameters": []}
    assert "to compare no parameters" in excluded["description"]
    coverage = {c["class"]: c["compared"] for c in report["device_parameter_coverage"]}
    assert coverage == {DECK_CAP: [], "CAP": []}
    assert report["category_counts"]["device.class_paired"] == 1


def test_pair_is_echoed_and_replayed(tmp_path):
    options = {
        "device_class_pairs": {DECK_CAP: "CAP"},
        "compare_parameters": {DECK_CAP: []},
    }
    report = run_lvs(_cap_request(tmp_path, **options))

    assert report["options"]["device_class_pairs"] == {DECK_CAP: "CAP"}
    assert report["options"]["compare_parameters"] == {DECK_CAP: []}
    committed = tmp_path / "committed.json"
    committed.write_text(json.dumps(report))

    request = lvs._reconstruct_lvs_request(report)
    assert request["options"]["device_class_pairs"] == {DECK_CAP: "CAP"}
    assert request["options"]["compare_parameters"] == {DECK_CAP: []}

    # Replaying without the pair would re-run the by-name compare and report
    # its (expected) class mismatch as drift.
    result = rerun_lvs_report(str(committed))
    assert result["status"] == "match", result


def test_rerun_reconstructs_no_pair_for_a_report_without_one():
    committed = {
        "options": {"compare_parameters": {"NFET": ["W"]}},
        "layout": "layout.spice",
        "reference": "ref.spice",
        "top": "inv",
    }

    request = lvs._reconstruct_lvs_request(committed)
    assert "device_class_pairs" not in request.get("options", {})
    committed["options"]["device_class_pairs"] = None
    request = lvs._reconstruct_lvs_request(committed)
    assert "device_class_pairs" not in request.get("options", {})


def test_a_real_reference_value_is_still_compared_across_the_pair(tmp_path):
    layout = {"netlist": RESISTOR_PAIR_LAYOUT, "top": "res_net"}
    reference = {"netlist": IDEAL_RESISTOR_PAIR_REFERENCE, "top": "res_net"}
    pairs = {"device_class_pairs": {DECK_RES: "RES"}}

    # Equal values: the pair changes the class pairing, nothing else.
    equal = _run(tmp_path, layout, reference, **pairs)
    assert equal["status"] == "match", equal["mismatches"]
    assert equal["error_count"] == 0
    assert not _property_names(equal)

    # A genuine value defect is still an error naming the parameter.
    reference["netlist"] = IDEAL_RESISTOR_PAIR_REFERENCE.replace(
        "R2 B C 60k", "R2 B C 61k"
    )
    faulty = _run(tmp_path, layout, reference, **pairs)
    assert faulty["status"] == "mismatch"
    [entry] = _entries(faulty, "device.property")
    assert entry["severity"] == "error"
    assert faulty["error_count"] == 1
    # KLayout's reader names a device after its card minus the element letter.
    assert entry["device"] == {
        "layout": "2",
        "reference": "2",
        "class": DECK_RES.upper(),
    }
    assert entry["property"] == {"name": "r", "layout": 60000.0, "reference": 61000.0}


def test_parameter_tolerance_applies_across_a_pair(tmp_path):
    """The caller whose reference carries a real value can still absorb a
    small difference: the compare over the pair is the ordinary one."""
    reference = IDEAL_RESISTOR_PAIR_REFERENCE.replace("R2 B C 60k", "R2 B C 60.5k")

    report = _run(
        tmp_path,
        {"netlist": RESISTOR_PAIR_LAYOUT, "top": "res_net"},
        {"netlist": reference, "top": "res_net"},
        device_class_pairs={DECK_RES: "RES"},
        parameter_tolerance=0.01,
    )

    assert report["status"] == "match", report["mismatches"]
    [tolerated] = _entries(report, "device.parameter_tolerated")
    assert tolerated["details"] == {
        "relative_delta": pytest.approx(0.5 / 60.5),
        "tolerance": 0.01,
    }


def test_a_minimal_cell_value_difference_is_a_property_error_across_a_pair(
    tmp_path,
):
    """One resistor between two pins -- a cell too small for the comparer to
    pair the devices on structure -- against a reference carrying a real,
    different value. The comparer reports an unmatched cascade; the issue
    #282 recovery must read the declared pair the way the comparer did and
    name the number that differs, exactly as it does for same-named classes."""
    layout = {
        "netlist": f".subckt res_net A B\nR1 A B 120000 {DECK_RES}\n.ends\n",
        "top": "res_net",
    }

    report = _run(
        tmp_path,
        layout,
        {"netlist": ".subckt res_net A B\nR1 A B 121k\n.ends\n", "top": "res_net"},
        device_class_pairs={DECK_RES: "RES"},
    )

    assert report["status"] == "mismatch"
    [entry] = _entries(report, "device.property")
    assert entry["severity"] == "error"
    assert entry["device"] == {
        "layout": "1",
        "reference": "1",
        "class": DECK_RES.upper(),
    }
    assert entry["property"] == {"name": "r", "layout": 120000.0, "reference": 121000.0}
    # The cascade is collateral now, not an independent connectivity defect.
    assert all(e["severity"] == "warning" for e in _entries(report, "device.unmatched"))
    assert report["error_count"] == 1


def test_parameter_tolerance_reaches_a_minimal_cell_across_a_pair(tmp_path):
    """The issue's Case A exactly: the deck's capacitance sits 0.75 % off the
    schematic's card, and the caller whose reference carries that real value
    asks for a 1 % tolerance. The same single-device request absorbs it for
    same-named classes; across a declared pair it must too."""
    report = run_lvs(
        _cap_request(
            tmp_path,
            device_class_pairs={DECK_CAP: "CAP"},
            parameter_tolerance=0.01,
        )
    )

    assert report["status"] == "match", report["mismatches"]
    assert report["error_count"] == 0
    [tolerated] = _entries(report, "device.parameter_tolerated")
    assert tolerated["device"]["class"] == DECK_CAP
    assert tolerated["property"]["name"] == "c"

    # The same shape and numbers under same-named classes: the same verdict
    # and the same absorbed difference.
    control = _run(
        tmp_path,
        {
            "netlist": ".subckt cap_net A VSS\nC$1 A VSS 1.007478e-13\n.ends\n",
            "top": "cap_net",
        },
        {"netlist": IDEAL_CAP_REFERENCE, "top": "cap_net"},
        parameter_tolerance=0.01,
    )
    assert control["status"] == "match", control["mismatches"]
    [control_tolerated] = _entries(control, "device.parameter_tolerated")
    assert (control_tolerated["property"], control_tolerated["details"]) == (
        tolerated["property"],
        tolerated["details"],
    )
    assert tolerated["details"] == {
        "relative_delta": pytest.approx(0.7478 / 100.7478),
        "tolerance": 0.01,
    }

    # A tolerance too tight to cover the difference still reports it.
    tight = run_lvs(
        _cap_request(
            tmp_path,
            device_class_pairs={DECK_CAP: "CAP"},
            parameter_tolerance=0.001,
        )
    )
    assert tight["status"] == "mismatch"
    assert tight["error_count"] > 0
    assert not _entries(tight, "device.parameter_tolerated")


def test_pair_names_are_resolved_case_insensitively(tmp_path):
    report = run_lvs(
        _cap_request(
            tmp_path,
            device_class_pairs={DECK_CAP.upper(): "cap"},
            compare_parameters={DECK_CAP.upper(): []},
        )
    )

    assert report["status"] == "match", report["mismatches"]
    [paired] = _entries(report, "device.class_paired")
    assert paired["details"]["reference_class"] == "CAP"


@pytest.mark.parametrize(
    "pairs, missing",
    [
        ({"no_such_layout_class": "CAP"}, "layout 'no_such_layout_class'"),
        ({DECK_CAP: "no_such_reference_class"}, "reference 'no_such_reference_class'"),
        (
            {"no_such_layout_class": "no_such_reference_class"},
            "layout 'no_such_layout_class', reference 'no_such_reference_class'",
        ),
    ],
)
def test_unknown_class_in_a_pair_is_a_request_error(tmp_path, pairs, missing):
    """A typo must be visible: a silently-ignored name would leave the classes
    pairing by name and report a class mismatch that reads like a defect."""
    with pytest.raises(LvsError) as excinfo:
        run_lvs(_cap_request(tmp_path, device_class_pairs=pairs))

    message = str(excinfo.value)
    assert "options.device_class_pairs" in message
    assert missing in message
    assert "layout device classes available: sky130_fd_pr__cap_mim_m3_1" in message
    assert "reference device classes available: CAP" in message


@pytest.mark.parametrize(
    "value",
    [[], {}, "CAP", 1, {"": "CAP"}, {DECK_CAP: ""}, {DECK_CAP: 3}],
)
def test_pair_rejects_wrong_shaped_values(tmp_path, value):
    with pytest.raises(LvsError, match="options.device_class_pairs"):
        run_lvs(_cap_request(tmp_path, device_class_pairs=value))


def test_pair_is_refused_on_the_netgen_engine(tmp_path):
    """Netgen compares SPICE through its own device model: no class-pairing
    hook, so the option is a request error rather than silently ignored."""
    request = json.loads(_cap_request(tmp_path, device_class_pairs={DECK_CAP: "CAP"}))
    request["engine"] = "netgen"

    with pytest.raises(LvsError, match="options.device_class_pairs") as excinfo:
        run_lvs(json.dumps(request))
    assert "only supported for engine 'klayout'" in str(excinfo.value)


def test_pairing_structurally_different_classes_cannot_force_a_match(tmp_path):
    """The declaration only lets the comparer consider the two classes; it
    cannot make a resistor out of a capacitor."""
    report = _run(
        tmp_path,
        {"netlist": f".subckt net A B\nR1 A B 5 {DECK_RES}\n.ends\n", "top": "net"},
        {"netlist": ".subckt net A B\nC1 A B 1e-13\n.ends\n", "top": "net"},
        device_class_pairs={DECK_RES: "CAP"},
    )

    assert report["status"] == "mismatch"
    assert report["error_count"] > 0
