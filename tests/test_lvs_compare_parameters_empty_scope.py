"""An empty ``options.compare_parameters`` list scopes a device class to no
parameters at all -- topology only (issue #9361).

The route to ``match`` for a deck-typed layout passive against a schematic's
ideal card, whose geometry-derived parameters no named subset can state
identically. Every parameter that was being compared is disclosed as excluded
like any other the option narrowed away, a typo is still a request error, and
scoping parameters away never hides a topology defect.

Same-named classes on both sides throughout, so the
``options.device_class_pairs`` pairing has no part here; the fixtures are
shared with ``tests/test_lvs_device_class_pairs.py``
(``helpers/lvs_ideal_passive_fixtures.py``).
"""

from __future__ import annotations

import pytest

import lvs_tmp_repo
from helpers.lvs_ideal_passive_fixtures import DECK_RES, RESISTOR_PAIR_LAYOUT
from helpers.lvs_ideal_passive_fixtures import entries as _entries
from helpers.lvs_ideal_passive_fixtures import property_names as _property_names
from helpers.lvs_ideal_passive_fixtures import run as _run
from klayout_tools.lvs import LvsError

tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by module-level name


#: Same-named classes on both sides, so the ``[]`` scope is exercised without
#: a declared class pair. The layout's values differ from these by ~1 %.
SAME_CLASS_REFERENCE = f"""
.subckt res_net A B C
R1 A B 121000 {DECK_RES} L=48.2U W=1U
R2 B C 61000 {DECK_RES} L=24.1U W=1U
.ends
"""


def test_empty_compare_parameters_scope_is_topology_only(tmp_path):
    layout = {"netlist": RESISTOR_PAIR_LAYOUT, "top": "res_net"}
    reference = {"netlist": SAME_CLASS_REFERENCE, "top": "res_net"}

    # The values really do differ, so the default compare cannot match.
    compared = _run(tmp_path, layout, reference)
    assert compared["status"] == "mismatch"
    assert compared["error_count"] > 0

    scoped = _run(tmp_path, layout, reference, compare_parameters={DECK_RES: []})
    assert scoped["status"] == "match", scoped["mismatches"]
    assert scoped["options"]["compare_parameters"] == {DECK_RES: []}
    # Each parameter that was being compared is disclosed as narrowed away.
    [excluded] = _entries(scoped, "device.parameter_excluded")
    assert excluded["severity"] == "warning"
    assert excluded["details"] == {"parameter": "R", "compared_parameters": []}
    [coverage] = scoped["device_parameter_coverage"]
    assert coverage["compared"] == []
    # The secondary geometry was never in the compare; it keeps its own reason.
    assert {p["parameter"]: p["reason"] for p in coverage["not_compared"]} == {
        "R": "compare_parameters",
        "L": "secondary",
        "W": "secondary",
        "A": "secondary",
        "P": "secondary",
    }


def test_empty_scope_still_reports_a_topology_defect(tmp_path):
    """Negative control: scoping parameters away never hides a missing or
    extra device."""
    layout = {
        "netlist": (
            f".subckt res_net A B\nR1 A B 120000 {DECK_RES}\n"
            f"R2 A B 120000 {DECK_RES}\n.ends\n"
        ),
        "top": "res_net",
    }
    reference = {
        "netlist": f".subckt res_net A B\nR1 A B 120000 {DECK_RES}\n.ends\n",
        "top": "res_net",
    }

    report = _run(tmp_path, layout, reference, compare_parameters={DECK_RES: []})

    assert report["status"] == "mismatch"
    assert report["error_count"] > 0
    assert not _property_names(report)


def test_empty_scope_rejects_a_typo_in_the_class_name(tmp_path):
    with pytest.raises(LvsError, match="options.compare_parameters"):
        _run(
            tmp_path,
            {"netlist": RESISTOR_PAIR_LAYOUT, "top": "res_net"},
            {"netlist": SAME_CLASS_REFERENCE, "top": "res_net"},
            compare_parameters={"no_such_class": []},
        )


def test_empty_scope_leaves_a_tolerance_nothing_to_absorb(tmp_path):
    """``[]`` composes with ``options.parameter_tolerance`` without conflict:
    the two sides' values differ by far more than the tolerance, yet with
    every parameter out of the compare there is nothing for it to absorb, and
    the difference beyond it is not an error either -- the class is topology
    only whatever the tolerance says."""
    report = _run(
        tmp_path,
        {"netlist": RESISTOR_PAIR_LAYOUT, "top": "res_net"},
        {"netlist": SAME_CLASS_REFERENCE, "top": "res_net"},
        compare_parameters={DECK_RES: []},
        parameter_tolerance=0.001,
    )

    assert report["status"] == "match", report["mismatches"]
    assert not _property_names(report)
    assert not _entries(report, "device.parameter_tolerated")
    [excluded] = _entries(report, "device.parameter_excluded")
    assert excluded["details"] == {"parameter": "R", "compared_parameters": []}
    assert report["parameter_tolerance"] == 0.001
