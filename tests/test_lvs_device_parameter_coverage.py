"""MOS participation in `klt lvs`'s ``device_parameter_coverage`` block
(issue #5653): a MOS class's ``L``/``W`` are compared, and the block now says
so positively, while the ``device.geometry_not_compared`` warning stays
resistor/capacitor/diode-only. Issue #11267: such an entry also carries
``warning_absent_reason``, the prose the warning would have carried, so the
report itself says the secondary parameters are not verified. Split out of
test_lvs.py for the file-size ratchet."""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest

from klayout_tools.lvs import run_lvs
from klayout_tools.lvs_coverage import WARNING_ABSENT_REASON
from test_lvs import (
    _INVERTER_SPICE,
    _INVERTER_SUBCKT_CALL_SKY130,
    _geometry_entries,
    _write,
    _write_request,
)

_SCHEMA = json.loads(
    (
        Path(__file__).resolve().parents[1]
        / "docs"
        / "schemas"
        / "lvs-response.schema.json"
    ).read_text()
)


def _mos_report(tmp_path, options=None):
    layout_path = _write(tmp_path / "layout.spice", _INVERTER_SPICE)
    reference_path = _write(tmp_path / "ref.spice", _INVERTER_SPICE)
    payload = {
        "layout": {"netlist": layout_path, "top": "inv"},
        "reference": {"netlist": reference_path, "top": "inv"},
    }
    if options is not None:
        payload["options"] = options
    return run_lvs(_write_request(tmp_path / "request.json", payload))


#: How `warning_absent_reason` opens on every MOS entry under the default
#: scope: the four `secondary` parameters, sorted, named as such.
_MOS_SECONDARY_PREAMBLE = (
    "The ['AD', 'AS', 'PD', 'PS'] parameter(s) of this mos class are *secondary*"
)


def _mos_entry(report, class_name):
    return next(
        e for e in report["device_parameter_coverage"] if e["class"] == class_name
    )


def test_device_parameter_coverage_reports_mos_without_a_warning(tmp_path):
    """Issue #5653: a MOS class's `L`/`W` *are* compared, and the coverage
    block now says so positively (so `[]` is no longer ambiguous) -- but the
    `device.geometry_not_compared` warning stays resistor/capacitor/diode-only
    (#2461), so no per-run noise is added."""
    report = _mos_report(tmp_path)

    assert report["status"] == "match"
    assert report["error_count"] == 0
    assert _geometry_entries(report) == []
    coverage = report["device_parameter_coverage"]
    assert coverage, "participating MOS classes must be reported"
    for entry in coverage:
        assert entry["device_kind"] == "mos"
        assert entry["compared"] == ["L", "W"]
        assert entry["layout_devices"] >= 1
        assert entry["reference_devices"] >= 1
        assert {item["parameter"] for item in entry["not_compared"]} == {
            "AS",
            "AD",
            "PS",
            "PD",
        }
        assert {item["reason"] for item in entry["not_compared"]} == {"secondary"}
    assert [e["class"] for e in coverage] == sorted(e["class"] for e in coverage)


def test_mos_secondary_parameters_carry_the_warning_absent_reason(tmp_path):
    """Issue #11267: the four `secondary` parameters appear in `not_compared`
    but raise no `device.geometry_not_compared` entry, so `mismatches[]`,
    `mismatch_count` and `category_counts` -- where a reader scans for "what
    was not verified" -- omitted them while they did list a resistor's. The
    MOS entry now carries the prose the warning would have had: it names
    those parameters as NOT verified and says why no entry is raised. It
    does not offer the warning's remedy ("name them in
    `options.compare_parameters`"): under `reference.form: "subckt-call"`
    the conversion drops `ad`/`as`/`pd`/`ps`, so that cannot verify them.
    The field is the only addition: the verdict and the counts are the same
    as before, and the report still conforms to the shipped schema."""
    report = _mos_report(tmp_path)

    assert report["status"] == "match"
    assert report["mismatch_count"] == 0
    assert report["category_counts"] == {}
    assert report["category_error_counts"] == {}
    assert _geometry_entries(report) == []
    for entry in report["device_parameter_coverage"]:
        reason = entry[WARNING_ABSENT_REASON]
        secondary = sorted(
            item["parameter"]
            for item in entry["not_compared"]
            if item["reason"] == "secondary"
        )
        assert secondary == ["AD", "AS", "PD", "PS"]
        assert reason.startswith(_MOS_SECONDARY_PREAMBLE)
        assert "none of them took part in this compare" in reason
        assert "each is NOT verified" in reason
        assert "No device.geometry_not_compared entry is raised for them." in reason
        assert "Only this block names these secondary parameters" in reason
        assert "mismatches[] and category_counts carry nothing about them" in reason
        assert "has to read not_compared" in reason
        assert "Name them in options.compare_parameters" not in reason
    jsonschema.validate(report, _SCHEMA, cls=jsonschema.Draft202012Validator)


def test_device_parameter_coverage_mos_compare_parameters_narrowing(tmp_path):
    """`compare_parameters` narrowing a MOS class to `W` moves `L` to
    `reason: "compare_parameters"`, not `"secondary"` (issue #2654)."""
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    baseline = _mos_report(tmp_path / "a")
    class_name = baseline["device_parameter_coverage"][0]["class"]
    report = _mos_report(tmp_path / "b", {"compare_parameters": {class_name: ["W"]}})

    entry = _mos_entry(report, class_name)
    assert entry["compared"] == ["W"]
    assert {"parameter": "L", "reason": "compare_parameters"} in entry["not_compared"]
    assert _geometry_entries(report) == []


@pytest.mark.parametrize(
    ("named", "compared", "scope"),
    [
        (["W"], ["W"], "The compared parameter(s) in this run were ['W']."),
        ([], [], "No parameter of this class was compared in this run."),
    ],
    ids=["W-only", "empty-scope"],
)
def test_warning_absent_reason_tracks_the_narrowed_scope(
    tmp_path, named, compared, scope
):
    """Issue #11267: the explanation describes *this* compare, built from
    `compared`, so a class `compare_parameters` narrowed is never said to
    have compared a parameter the option took out -- while the `secondary`
    set it names is the same four as under the default scope."""
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    baseline = _mos_report(tmp_path / "a")
    class_name = baseline["device_parameter_coverage"][0]["class"]
    report = _mos_report(tmp_path / "b", {"compare_parameters": {class_name: named}})

    entry = _mos_entry(report, class_name)
    assert entry["compared"] == compared
    reason = entry[WARNING_ABSENT_REASON]
    assert scope in reason
    assert reason.startswith(_MOS_SECONDARY_PREAMBLE)
    assert "['L', 'W']" not in reason
    assert "were ['L'" not in reason
    assert _geometry_entries(report) == []


def test_no_warning_absent_reason_when_nothing_is_secondary(tmp_path):
    """Naming all six MOS parameters in `compare_parameters` compares them,
    leaving no `secondary` parameter behind: nothing is left to explain, so
    the field is absent rather than an empty or stale string."""
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    baseline = _mos_report(tmp_path / "a")
    class_name = baseline["device_parameter_coverage"][0]["class"]
    report = _mos_report(
        tmp_path / "b",
        {"compare_parameters": {class_name: ["L", "W", "AS", "AD", "PS", "PD"]}},
    )

    entry = _mos_entry(report, class_name)
    assert entry["compared"] == ["L", "W", "AS", "AD", "PS", "PD"]
    assert entry["not_compared"] == []
    assert WARNING_ABSENT_REASON not in entry
    assert _geometry_entries(report) == []


_MIXED_MOS_RESISTOR_SPICE = """
.subckt mix A Y VPWR VGND
M1 Y A VGND VGND nfet W=0.65U L=0.15U
R1 A VGND 1000 L=48.2U W=1U
.ends
"""


def test_device_parameter_coverage_agrees_across_reference_forms(tmp_path):
    """Issue #5653 was filed from a `subckt-call` reference, so the curated
    Test Plan requires the MOS coverage entry on that path too -- and it must
    be *identical* to the plain-element path's, proving the two agree.

    The sky130 subckt-call normalisation keeps `L`/`W` and drops the
    parasitic-only parameters (`ad`/`as`/`pd`/`ps`/`nf`), and
    `placeholder_value_classes` records only resistor/capacitor classes, so
    the MOS class is never placeholder-excluded there and the compare really
    does cover its geometry. This is the executed form of that argument."""
    (tmp_path / "plain").mkdir()
    (tmp_path / "subckt").mkdir()
    plain = _mos_report(tmp_path / "plain")

    layout_path = _write(tmp_path / "subckt" / "layout.spice", _INVERTER_SPICE)
    reference_path = _write(
        tmp_path / "subckt" / "ref.spice", _INVERTER_SUBCKT_CALL_SKY130
    )
    subckt = run_lvs(
        _write_request(
            tmp_path / "subckt" / "request.json",
            {
                "layout": {"netlist": layout_path, "top": "inv"},
                "reference": {
                    "netlist": reference_path,
                    "top": "inv",
                    "form": "subckt-call",
                },
            },
        )
    )

    assert subckt["status"] == "match"
    assert subckt["error_count"] == 0
    assert _geometry_entries(subckt) == []
    assert subckt["device_parameter_coverage"], "MOS classes must be reported"
    assert subckt["device_parameter_coverage"] == plain["device_parameter_coverage"]


def test_device_parameter_coverage_mixed_mos_and_resistor(tmp_path):
    """The one case where the coverage block's class filter (#5653) and the
    #2461 warning's own gate interact: both kinds participate, entries sorted
    by class name, and only the resistor raises
    `device.geometry_not_compared` -- exactly once, never for the MOS.
    Issue #11267: the resistor's secondary geometry is disclosed by that
    warning, so only the MOS entry carries `warning_absent_reason`, and the
    field adds nothing to the counts the warning drives."""
    report = run_lvs(
        _write_request(
            tmp_path / "request.json",
            {
                "layout": {
                    "netlist": _write(
                        tmp_path / "layout.spice", _MIXED_MOS_RESISTOR_SPICE
                    ),
                    "top": "mix",
                },
                "reference": {
                    "netlist": _write(
                        tmp_path / "ref.spice", _MIXED_MOS_RESISTOR_SPICE
                    ),
                    "top": "mix",
                },
            },
        )
    )

    assert report["status"] == "match"
    assert report["error_count"] == 0

    geometry = _geometry_entries(report)
    assert len(geometry) == 1, "the warning is resistor/capacitor/diode-only"
    assert geometry[0]["device"]["class"] == "RES"

    coverage = report["device_parameter_coverage"]
    assert [e["class"] for e in coverage] == sorted(e["class"] for e in coverage)
    by_kind = {e["device_kind"]: e for e in coverage}
    assert by_kind["mos"]["compared"] == ["L", "W"]
    assert {item["parameter"] for item in by_kind["mos"]["not_compared"]} == {
        "AS",
        "AD",
        "PS",
        "PD",
    }
    assert by_kind["resistor"]["compared"] == ["R"]
    assert WARNING_ABSENT_REASON not in by_kind["resistor"]
    assert WARNING_ABSENT_REASON in by_kind["mos"]
    assert report["mismatch_count"] == 1
    assert report["category_counts"] == {"device.geometry_not_compared": 1}
    assert report["category_error_counts"] == {}


_BJT_ONLY_SPICE = """
.subckt bjt C B E
Q1 C B E pnp area=1
.ends
"""


def test_device_parameter_coverage_is_empty_without_a_participating_class(tmp_path):
    """The documented meaning of `[]` (issue #6105): a run with no
    participating MOS, resistor, capacitor or diode class reports an empty
    list -- not `null` (that is `"engine": "netgen"` only) and not an absent
    key. A bipolar is neither a geometry-disclosure kind nor a coverage-only
    kind: its `AE` is primary and compared. (Before issue #12000 this fixture
    was a diode; a diode now *is* a geometry-disclosure kind -- see
    `test_lvs_diode_coverage.py`.)"""
    report = run_lvs(
        _write_request(
            tmp_path / "request.json",
            {
                "layout": {
                    "netlist": _write(tmp_path / "layout.spice", _BJT_ONLY_SPICE),
                    "top": "bjt",
                },
                "reference": {
                    "netlist": _write(tmp_path / "ref.spice", _BJT_ONLY_SPICE),
                    "top": "bjt",
                },
            },
        )
    )

    assert report["status"] == "match"
    assert report["error_count"] == 0
    assert report["counts"]["devices"] == {"layout": 1, "reference": 1, "matched": 1}
    assert report["device_parameter_coverage"] == []
    assert _geometry_entries(report) == []
