"""Device dimensions that suggest a missing SPICE length suffix (#7494)."""

import json

import pytest

from klayout_tools.lvs import run_lvs
from klayout_tools.lvs_coverage import _implausible_dimensions


class _Parameter:
    def __init__(self, name, param_id):
        self.name = name
        self._id = param_id

    def id(self):
        return self._id


class _DeviceClass:
    """Stands in for a `kdb.DeviceClass` that reports a fixed `id()`.

    A copied class (a `Netlist.dup()` clone, the extractor's) carries an
    indeterminate id, so two classes of one netlist can report the same one;
    that cannot be forced deterministically on real objects (the value is
    heap garbage on Linux), so the collision is forced here instead."""

    def __init__(self, name, class_id, parameters):
        self.name = name
        self._id = class_id
        self._parameters = parameters

    def id(self):
        return self._id

    def parameter_definitions(self):
        return [_Parameter(name, param_id) for name, param_id in self._parameters]


class _Device:
    def __init__(self, name, device_class, values):
        self._name = name
        self._device_class = device_class
        self._values = values

    def expanded_name(self):
        return self._name

    def device_class(self):
        return self._device_class

    def parameter(self, param_id):
        return self._values[param_id]


class _Circuit:
    def __init__(self, name, devices):
        self.name = name
        self._devices = devices

    def each_device(self):
        return list(self._devices)


class _Netlist:
    def __init__(self, device_classes):
        self._device_classes = device_classes

    def each_device_class(self):
        return list(self._device_classes)


def compare(tmp_path, layout, reference, *, deck=None, options=None):
    request = {"engine": "klayout", "options": options or {}}
    for side, text in (("layout", layout), ("reference", reference)):
        path = tmp_path / f"{side}.spice"
        path.write_text(text)
        request[side] = {"netlist": str(path), "top": "top"}
        if deck is not None:
            request[side]["deck"] = deck
    path = tmp_path / "lvs.json"
    path.write_text(json.dumps(request))
    report = run_lvs(str(path))
    warnings = [
        finding
        for finding in report["mismatches"]
        if finding["category"] == "device.implausible_dimensions"
    ]
    return report, warnings


def test_reports_both_oversized_dimensions_on_the_reference_capacitor(tmp_path):
    text = ".subckt top x y\nXC1 x y cap_cmomi W=40U L=10U\n.ends top\n"
    bare = text.replace("40U", "40").replace("10U", "10")
    report, warnings = compare(tmp_path, text, bare, deck="sg13cmos5l")
    assert report["status"] == "mismatch"
    (finding,) = warnings
    assert finding["severity"] == "warning"
    assert finding["side"] == "reference"
    assert finding["device"] == {
        "layout": None,
        "reference": "C1",
        "class": "cap_cmomi",
    }
    assert finding["details"] == {
        "circuit": "TOP",
        "dimensions_um": {"W": 40_000_000, "L": 10_000_000},
    }
    assert "40U" in finding["description"]


@pytest.mark.parametrize("flatten", [False, True])
@pytest.mark.parametrize(
    "length, expected, measured",
    [
        ("1", True, 1_000_000),
        ("100000U", True, 100_000),
        ("99999U", False, None),
    ],
)
def test_shared_mos_at_threshold_preserves_match_and_error_counts(
    tmp_path, length, expected, measured, flatten
):
    text = (
        f".subckt child d g s b\nM1 d g s b nch W=10U L={length}\n.ends child\n"
        ".subckt top a b c d\nX1 a b c d child\nX2 a b c d child\n.ends top\n"
        ".subckt unused a b c d\nM2 a b c d nch W=40 L=40\n.ends unused\n"
    )
    report, warnings = compare(
        tmp_path,
        text,
        text,
        options={"flatten_layout": flatten, "flatten_reference": flatten},
    )
    assert report["status"] == "match"
    assert report["error_count"] == 0
    assert sorted(f["side"] for f in warnings) == (
        ["layout", "reference"] if expected else []
    )
    for finding in warnings:
        assert finding["details"] == {
            "circuit": "CHILD",
            "dimensions_um": {"L": measured},
        }


def test_plausible_dimensions_and_megohm_resistance_are_quiet(tmp_path):
    text = ".subckt top a b\nR1 a b 40meg\nXC1 a b cap_cmomi W=40U L=10U\n.ends top\n"
    report, warnings = compare(tmp_path, text, text, deck="sg13cmos5l")
    assert report["status"] == "match"
    assert not warnings


@pytest.mark.parametrize(
    "options",
    [{"combine_devices": True}, {"combine_devices_per_circuit": {"TOP": True}}],
)
def test_combined_parallel_width_does_not_flag_the_source_devices(tmp_path, options):
    # Each source finger sits under the threshold; only their combined
    # 120000 um width crosses it, which must stay unreported.
    text = (
        ".subckt top d g s b\n"
        "M1 d g s b nch W=60000U L=1U\nM2 d g s b nch W=60000U L=1U\n.ends top\n"
    )
    report, warnings = compare(tmp_path, text, text, options=options)
    assert report["counts"]["devices"] == {"layout": 1, "reference": 1, "matched": 1}
    assert not warnings


def test_reference_hint_names_the_option_scale_directive(tmp_path):
    # Issue #9069: the reference-side hint says a suffixed literal is read
    # as absolute SI and where an ambient scale has to be declared.
    text = ".subckt top d g s b\nM1 d g s b nch W=420000U L=150000U\n.ends top\n"
    report, warnings = compare(tmp_path, text, text)
    assert report["status"] == "match"
    by_side = {finding["side"]: finding["description"] for finding in warnings}
    assert set(by_side) == {"layout", "reference"}
    assert "W=420000 µm" in by_side["reference"]
    assert ".option scale" in by_side["reference"]
    assert ".option scale" not in by_side["layout"]
    assert all("Check SPICE length suffixes" in d for d in by_side.values())


def test_classes_reporting_the_same_id_keep_the_implausible_dimension_warning():
    # Issue #9470: the W/L table was keyed on `DeviceClass.id()`, which two
    # classes of one netlist can share. The later-iterated class -- here the
    # parameterless `bjt`, as in the gf180mcu deck -- overwrote the MOS
    # entry and the warning for every MOS device silently disappeared.
    nfet = _DeviceClass("nfet", 0, [("L", 0), ("W", 1)])
    bjt = _DeviceClass("bjt", 0, [])
    m0 = _Device("M0", nfet, {0: 0.15, 1: 1_000_000})
    netlist = _Netlist([nfet, bjt])
    findings = _implausible_dimensions(netlist, [_Circuit("top", [m0])], "layout")
    assert [finding["category"] for finding in findings] == [
        "device.implausible_dimensions"
    ]
    assert findings[0]["severity"] == "warning"
    assert findings[0]["side"] == "layout"
    assert findings[0]["device"] == {
        "layout": "M0",
        "reference": None,
        "class": "nfet",
    }
    assert findings[0]["details"] == {
        "circuit": "top",
        "dimensions_um": {"W": 1_000_000},
    }
