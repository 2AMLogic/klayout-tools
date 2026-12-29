"""Diode participation in `klt lvs`'s ``device.geometry_not_compared`` warning
and ``device_parameter_coverage`` block (issue #12000).

``kdb.DeviceClassDiode`` declares ``A``/``P`` and marks *neither* primary, so
unlike a resistor (whose ``R`` is compared) or a capacitor (whose ``C`` is), a
diode has **no** parameter in a default compare at all. Before this fix the
class was in neither of ``lvs_coverage``'s kind tables, so a reference diode
card with a wrong area read ``status: "match"`` with ``error_count: 0``, an
empty ``device_parameter_coverage`` and nothing in ``mismatches[]`` -- the one
geometry-disclosure gap the report was silent about.

The diode is now a geometry-disclosure kind beside resistor and capacitor, and
the warning's "nothing was compared" sentence -- which used to attribute an
empty ``compared`` to a *separate* exclusion entry -- says which of the two
causes is true. Lives in its own module so no file-size-ratcheted test file
grows (the same split as ``test_lvs_device_parameter_coverage.py``).
"""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest

from klayout_tools.lvs import run_lvs
from klayout_tools.lvs_coverage import WARNING_ABSENT_REASON
from test_lvs import _geometry_entries, _placeholder_request, _write, _write_request

_SCHEMA = json.loads(
    (
        Path(__file__).resolve().parents[1]
        / "docs"
        / "schemas"
        / "lvs-response.schema.json"
    ).read_text()
)

#: The issue's reproduction in plain-element form: one antenna diode on a
#: two-pin block. The layout side states a 2 um^2 junction; the reference
#: states half of it. Nothing else differs.
_DIODE_LAYOUT = ".subckt dio A K\nD1 A K dantenna A=2P P=6U\n.ends\n"
_DIODE_REFERENCE_WRONG_AREA = ".subckt dio A K\nD1 A K dantenna A=1P P=6U\n.ends\n"

#: How ``NetlistSpiceReader`` spells the deck class it reads back.
_DIODE_CLASS = "DANTENNA"

#: The sentence that attributes an empty ``compared`` to every parameter being
#: secondary -- true for a diode under the default scope, and for no resistor
#: or capacitor, whose primary is only ever empty because it was *excluded*.
_EVERY_PARAMETER_SECONDARY = "Every parameter is secondary in this comparison scope."

#: The sentence reserved for the other cause of an empty ``compared``: a
#: primary parameter excluded from this run, with a ``mismatches[]`` entry of
#: its own to point at. A diode never has one, so it must never be said.
_SEPARATELY_EXCLUDED = (
    "No parameter of this class was compared at all: the remaining "
    "parameter(s) were separately excluded from this run (see the "
    "device.placeholder_value/device.parameter_excluded entries), so the two "
    "sides were paired on topology alone."
)


def _diode_request(
    tmp_path: Path,
    reference_text: str = _DIODE_REFERENCE_WRONG_AREA,
    options: dict | None = None,
    **reference: str,
) -> str:
    request = {
        "layout": {"netlist": _write(tmp_path / "layout.spice", _DIODE_LAYOUT)},
        "reference": {
            "netlist": _write(tmp_path / "ref.spice", reference_text),
            **reference,
        },
    }
    for side in request.values():
        side["top"] = "dio"
    if options is not None:
        request["options"] = options
    return _write_request(tmp_path / "request.json", request)


def _property_errors(report: dict) -> list[str]:
    return [
        entry["property"]["name"]
        for entry in report["mismatches"]
        if entry["category"] == "device.property"
    ]


def _exclusion_categories(report: dict) -> set[str]:
    return {
        entry["category"]
        for entry in report["mismatches"]
        if entry["category"]
        in ("device.placeholder_value", "device.parameter_excluded")
    }


def test_diode_area_difference_matches_but_is_now_disclosed(tmp_path):
    """Issue #12000's negative control under default options: identical
    topology, a reference diode whose ``A`` is half the layout's.

    The verdict is unchanged and correct -- ``NetlistComparer`` compares
    primary parameters only and ``DeviceClassDiode`` has none -- so the two
    netlists really are equivalent as far as this compare goes. What changes
    is that the report now *says* the geometry took no part in it, where on
    ``main`` it reported a bare ``match`` with an empty ``mismatches[]``.
    """
    report = run_lvs(_diode_request(tmp_path))

    assert report["status"] == "match"
    assert report["error_count"] == 0
    assert _property_errors(report) == []

    (entry,) = _geometry_entries(report)
    assert entry["severity"] == "warning"
    assert entry["side"] == "both"
    assert entry["device"]["class"] == _DIODE_CLASS
    assert entry["details"] == {
        "device_kind": "diode",
        "compared_parameters": [],
        "not_compared_parameters": ["A", "P"],
        "layout_devices": 1,
        "reference_devices": 1,
    }
    assert "['A', 'P'] parameter(s)" in entry["description"]
    assert "diode class 'DANTENNA'" in entry["description"]
    assert "NOT verified" in entry["description"]

    assert report["mismatch_count"] == 1
    assert report["category_counts"] == {"device.geometry_not_compared": 1}
    assert report["category_error_counts"] == {}


def test_unmatched_diode_warning_describes_only_parameter_scope(tmp_path):
    reference = ".subckt dio A K\nD1 A A dantenna A=1P P=6U\n.ends\n"
    report = run_lvs(_diode_request(tmp_path, reference))

    assert report["status"] == "mismatch"
    assert report["counts"]["devices"] == {"layout": 1, "reference": 1, "matched": 0}
    assert report["category_counts"]["device.unmatched"] > 0
    (warning,) = _geometry_entries(report)
    assert warning["details"]["not_compared_parameters"] == ["A", "P"]
    assert _EVERY_PARAMETER_SECONDARY in warning["description"]
    assert "were paired" not in warning["description"]
    assert "would still report 'match'" not in warning["description"]


def test_diode_parameter_coverage_agrees_with_what_was_compared(tmp_path):
    """The machine-checkable counterpart: one entry for the diode class,
    ``compared: []`` outright and both parameters under ``"secondary`` -- the
    honest reason, not ``"compare_parameters"``/``"placeholder_value"``, which
    would claim an exclusion entry this report does not have. The report still
    conforms to the shipped schema, whose ``device_kind`` enum now admits
    ``"diode"``."""
    report = run_lvs(_diode_request(tmp_path))

    assert report["device_parameter_coverage"] == [
        {
            "class": _DIODE_CLASS,
            "device_kind": "diode",
            "layout_devices": 1,
            "reference_devices": 1,
            "compared": [],
            "not_compared": [
                {"parameter": "A", "reason": "secondary"},
                {"parameter": "P", "reason": "secondary"},
            ],
        }
    ]
    # A warning-bearing kind carries the disclosure itself, never the
    # coverage-only kind's stand-in prose (issue #11267).
    assert WARNING_ABSENT_REASON not in report["device_parameter_coverage"][0]
    jsonschema.validate(report, _SCHEMA, cls=jsonschema.Draft202012Validator)


def test_diode_warning_attributes_an_empty_compare_to_the_class_itself(tmp_path):
    """The wording criterion: for a class whose ``compared`` is ``[]`` only
    because every parameter is secondary, the warning must say *that* -- not
    the pre-existing sentence, which points the reader at a
    ``device.placeholder_value``/``device.parameter_excluded`` entry that a
    diode run does not have and could not have.
    """
    report = run_lvs(_diode_request(tmp_path))

    (entry,) = _geometry_entries(report)
    assert _EVERY_PARAMETER_SECONDARY in entry["description"]
    assert _SEPARATELY_EXCLUDED not in entry["description"]
    assert "separately excluded" not in entry["description"]
    assert "device.placeholder_value" not in entry["description"]
    assert "device.parameter_excluded" not in entry["description"]
    # The pointer really would have been false: no exclusion entry exists.
    assert _exclusion_categories(report) == set()
    # The remedy is accurate for a diode: naming them really does compare
    # them (the next test).
    assert "Name them in options.compare_parameters" in entry["description"]


def test_compare_parameters_naming_a_diode_compares_its_area_and_perimeter(tmp_path):
    """``options.compare_parameters`` naming the diode class turns the silent
    control into a real finding, and raises no "not compared" warning for the
    parameters it names -- the row of the issue's table that already worked,
    pinned so the disclosure cannot start contradicting it."""
    report = run_lvs(
        _diode_request(
            tmp_path,
            options={"compare_parameters": {_DIODE_CLASS: ["A", "P"]}},
        )
    )

    assert report["status"] == "mismatch"
    assert report["error_count"] == 1
    assert _property_errors(report) == ["a"]
    assert _geometry_entries(report) == []
    (entry,) = report["device_parameter_coverage"]
    assert entry["device_kind"] == "diode"
    assert entry["compared"] == ["A", "P"]
    assert entry["not_compared"] == []
    assert WARNING_ABSENT_REASON not in entry


def test_compare_parameters_naming_only_area_keeps_perimeter_secondary(tmp_path):
    """A partial scope: ``A`` is promoted and compared, ``P`` stays
    ``"secondary"`` -- not ``"compare_parameters"`` (issue #2654: the option
    can only narrow, and ``P`` was never in a compare to take it out of). The
    warning names ``P`` alone and describes *this* compare, so it must not
    claim nothing was compared.
    """
    report = run_lvs(
        _diode_request(tmp_path, options={"compare_parameters": {_DIODE_CLASS: ["A"]}})
    )

    assert report["status"] == "mismatch"
    assert _property_errors(report) == ["a"]
    assert _exclusion_categories(report) == set()

    (entry,) = report["device_parameter_coverage"]
    assert entry["compared"] == ["A"]
    assert entry["not_compared"] == [{"parameter": "P", "reason": "secondary"}]

    (warning,) = _geometry_entries(report)
    assert warning["details"]["compared_parameters"] == ["A"]
    assert warning["details"]["not_compared_parameters"] == ["P"]
    assert "['P'] parameter(s)" in warning["description"]
    assert "Parameters enabled for comparison: ['A']." in warning["description"]
    assert (
        "No parameter of this class was compared at all" not in (warning["description"])
    )


def test_empty_scope_on_a_diode_claims_no_exclusion_of_its_own(tmp_path):
    """``{<class>: []}`` scopes the class to topology only (issue #9361). On a
    resistor that narrows away its primary ``R`` and raises a
    ``device.parameter_excluded`` entry; on a diode there is no primary to
    narrow, so no such entry exists. Both parameters stay ``"secondary"`` and
    the warning keeps the every-parameter-secondary wording -- the one case
    where the old sentence would have pointed at an entry that is not there
    *because of* the caller's own option, and still must not.
    """
    report = run_lvs(
        _diode_request(tmp_path, options={"compare_parameters": {_DIODE_CLASS: []}})
    )

    assert report["status"] == "match"
    assert report["error_count"] == 0
    assert _exclusion_categories(report) == set()

    (entry,) = report["device_parameter_coverage"]
    assert entry["compared"] == []
    assert entry["not_compared"] == [
        {"parameter": "A", "reason": "secondary"},
        {"parameter": "P", "reason": "secondary"},
    ]
    (warning,) = _geometry_entries(report)
    assert _EVERY_PARAMETER_SECONDARY in warning["description"]
    assert _SEPARATELY_EXCLUDED not in warning["description"]


_SUBCKT_CALL_DIODE_REFERENCE = ".subckt dio A K\nXD1 A K dantenna l=1u w=1u\n.ends\n"


def test_diode_disclosure_on_a_subckt_call_reference(tmp_path):
    """Issue #12000 was observed on the ``sg13g2`` deck, whose ``dantenna``
    is a curated diode subcircuit: under ``reference.form: "subckt-call"`` the
    ``X`` card converts to a ``D`` card stating ``A``/``P`` from its ``l``/``w``
    -- and neither is compared by default, exactly as on the plain-element
    path. The disclosure is present there too, and the coverage entry is
    *identical* to the plain-element one, proving the two forms agree.
    """
    (tmp_path / "plain").mkdir()
    (tmp_path / "subckt").mkdir()
    plain = run_lvs(_diode_request(tmp_path / "plain"))

    subckt = run_lvs(
        _diode_request(
            tmp_path / "subckt",
            reference_text=_SUBCKT_CALL_DIODE_REFERENCE,
            form="subckt-call",
            deck="sg13g2",
        )
    )

    assert subckt["status"] == "match"
    assert subckt["error_count"] == 0
    (warning,) = _geometry_entries(subckt)
    assert warning["device"]["class"] == _DIODE_CLASS
    assert _EVERY_PARAMETER_SECONDARY in warning["description"]
    assert _exclusion_categories(subckt) == set()
    # The conversion read `l`/`w` and dropped nothing, so the only silence
    # about the junction's size is the one this warning discloses.
    assert subckt["reference_parameter_coverage"] == [
        {
            "class": "dantenna",
            "device_kind": "diode",
            "cards": 1,
            "read": ["l", "w"],
            "ignored": [],
            "dropped": [],
        }
    ]
    assert subckt["device_parameter_coverage"] == plain["device_parameter_coverage"]


_PLACEHOLDER_RESISTOR_LAYOUT = (
    ".subckt res_block A B\nR1 A B 17394.465547 res_generic_po L=48.2U W=0.42U\n.ends\n"
)
_PLACEHOLDER_RESISTOR_REFERENCE = (
    ".subckt res_block A B\n"
    "XR1 A B sky130_fd_pr__res_generic_po l=48.2u w=0.35u\n.ends\n"
)


def test_placeholder_resistor_keeps_the_separately_excluded_wording(tmp_path):
    """The other cause of an empty ``compared`` is unchanged: a resistor under
    ``subckt-call`` compares nothing because its primary ``R`` was excluded as
    a placeholder, and that exclusion *does* have its own entry. The warning
    still points at it, and never claims every parameter is secondary.
    """
    report = run_lvs(
        json.dumps(
            _placeholder_request(
                tmp_path,
                _PLACEHOLDER_RESISTOR_LAYOUT,
                _PLACEHOLDER_RESISTOR_REFERENCE,
                "res_block",
            )
        )
    )

    assert report["status"] == "match"
    (warning,) = _geometry_entries(report)
    assert warning["details"]["compared_parameters"] == []
    assert _SEPARATELY_EXCLUDED in warning["description"]
    assert _EVERY_PARAMETER_SECONDARY not in warning["description"]
    # ...and the pointer is true: the entry it names is really there.
    assert "device.placeholder_value" in _exclusion_categories(report)


_MIXED_SPICE = """
.subckt mix A Y VPWR VGND
M1 Y A VGND VGND nfet W=0.65U L=0.15U
R1 A VPWR 1000 L=48.2U W=1U
D1 VGND A dantenna A=2P P=6U
.ends
"""


def test_diode_beside_resistor_and_mos_leaves_their_disclosures_unchanged(tmp_path):
    """The three kinds together: each resistor and diode class raises exactly
    one warning (sorted by class name), the MOS class raises none and keeps
    ``warning_absent_reason`` instead, and every entry's ``compared`` is what
    its class's own primary set makes it -- the resistor's ``R`` and the MOS
    ``L``/``W`` exactly as before the diode joined the table.
    """
    layout = _write(tmp_path / "layout.spice", _MIXED_SPICE)
    reference = _write(tmp_path / "ref.spice", _MIXED_SPICE)
    report = run_lvs(
        _write_request(
            tmp_path / "request.json",
            {
                "layout": {"netlist": layout, "top": "mix"},
                "reference": {"netlist": reference, "top": "mix"},
            },
        )
    )

    assert report["status"] == "match"
    assert report["error_count"] == 0
    geometry = _geometry_entries(report)
    assert [entry["device"]["class"] for entry in geometry] == [
        "DANTENNA",
        "RES",
    ]
    assert {entry["details"]["device_kind"] for entry in geometry} == {
        "diode",
        "resistor",
    }
    assert report["category_counts"] == {"device.geometry_not_compared": 2}

    coverage = report["device_parameter_coverage"]
    assert [entry["class"] for entry in coverage] == sorted(
        entry["class"] for entry in coverage
    )
    by_kind = {entry["device_kind"]: entry for entry in coverage}
    assert by_kind["diode"]["compared"] == []
    assert by_kind["resistor"]["compared"] == ["R"]
    assert by_kind["mos"]["compared"] == ["L", "W"]
    assert {item["reason"] for item in by_kind["mos"]["not_compared"]} == {"secondary"}
    assert WARNING_ABSENT_REASON in by_kind["mos"]
    assert WARNING_ABSENT_REASON not in by_kind["diode"]
    assert WARNING_ABSENT_REASON not in by_kind["resistor"]
    # The MOS prose names the warning's full set of classes, the diode included.
    assert (
        "reserved for resistor, capacitor and diode classes"
        in by_kind["mos"][WARNING_ABSENT_REASON]
    )


@pytest.mark.parametrize(
    ("card", "top", "class_name"),
    [
        (".subckt bjt C B E\nQ1 C B E pnp area=1\n.ends\n", "bjt", "PNP"),
        (".subckt ind A B\nL1 A B 1n\n.ends\n", "ind", "IND"),
    ],
    ids=["bipolar", "inductor"],
)
def test_non_participating_kinds_still_report_no_coverage(
    tmp_path, card, top, class_name
):
    """``[]`` keeps its documented meaning (issue #6105): a run with no
    resistor, capacitor, diode or MOS class reports an empty list and no
    warning. A bipolar's ``AE`` and an inductor's ``L`` are primary, so there
    is nothing to disclose -- the diode joining the tables did not widen them
    to every class with a secondary parameter. The device is really matched on
    both sides, so the empty block is not a vacuous one."""
    netlist = _write(tmp_path / "both.spice", card)
    report = run_lvs(
        _write_request(
            tmp_path / "request.json",
            {
                "layout": {"netlist": netlist, "top": top},
                "reference": {"netlist": netlist, "top": top},
            },
        )
    )

    assert report["status"] == "match"
    assert report["counts"]["devices"] == {"layout": 1, "reference": 1, "matched": 1}
    assert report["device_correspondence"][0]["layout"]["class"] == class_name
    assert report["device_parameter_coverage"] == []
    assert _geometry_entries(report) == []
