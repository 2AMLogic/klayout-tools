"""Fold lineage on ``klt lvs`` findings under ``options.combine_devices`` (issue #9208).

A ``device.unmatched`` / ``device.property`` finding names a device by its
**post-combine** id, which is one of the folded devices' own names only by
coincidence. These tests pin the ``details.constituents`` /
``details.combined_parameters`` evidence that traces such a finding back to
the devices as drawn: both finding categories, a fold on either side, the
controls that leave a finding's shape unchanged, the retry paths, and the
``--check --rerun`` comparison.

Kept apart from ``tests/test_lvs.py`` by the per-file size ratchet
(``scripts/check_file_size_baseline.py``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from helpers.pdk_install_fixtures import make_install
from klayout_tools import lvs
from klayout_tools.gen import generate
from klayout_tools.lvs import run_lvs

_PARTIAL_MATCH_ERROR = (
    "Internal error: Terminal still connected after removing device in "
    "device combination: name=, circuit=<top>, terminal=E in "
    "Netlist.combine_devices"
)

#: Two 5 um fingers on the same terminals; the fold's survivor is ``\\$6``.
_TWO_FINGER_LAYOUT = """
.subckt top d g s b
M$6 d g s b nfet W=5u L=0.15u
M$48 d g s b nfet W=5u L=0.15u
.ends top
"""
#: A third device on the same terminals whose gate length keeps it separate.
_TWO_FINGER_WITH_STRAY_LAYOUT = """
.subckt top d g s b
M$6 d g s b nfet W=5u L=0.15u
M$48 d g s b nfet W=5u L=0.15u
M$7 d g s b nfet W=2u L=0.30u
.ends top
"""
_MIRROR_REFERENCE = """
.subckt top d g s b
MMIRROR d g s b nfet W=5u L=0.15u
.ends top
"""
_MIRROR_WITH_STRAY_REFERENCE = """
.subckt top d g s b
MMIRROR d g s b nfet W=5u L=0.15u
M$7 d g s b nfet W=2u L=0.30u
.ends top
"""
_LUMPED_LAYOUT = """
.subckt top d g s b
M1 d g s b nfet W=8u L=0.15u
.ends top
"""
_TWO_FINGER_REFERENCE = """
.subckt top d g s b
MM1 d g s b nfet W=5u L=0.15u
MM2 d g s b nfet W=5u L=0.15u
.ends top
"""
_WITH_PFET_LAYOUT = """
.subckt top d g s b vdd
M1 d g vdd vdd pfet W=1u L=0.15u
M$6 d g s b nfet W=5u L=0.15u
M$48 d g s b nfet W=5u L=0.15u
.ends top
"""
_WITH_PFET_REFERENCE = """
.subckt top d g s b vdd
M1 d g vdd vdd pfet W=2u L=0.15u
MMIRROR d g s b nfet W=5u L=0.15u
.ends top
"""
_HIERARCHICAL_LAYOUT = """
.subckt leaf d g s b
M1 d g s b nfet W=5u L=0.15u
M1B d g s b nfet W=5u L=0.15u
.ends leaf
.subckt top a y
X1 a y vgnd vgnd leaf
X2 y a vgnd vgnd leaf
.ends top
"""
_HIERARCHICAL_REFERENCE = """
.subckt leaf d g s b
M1 d g s b nfet W=5u L=0.15u
.ends leaf
.subckt top a y
X1 a y vgnd vgnd leaf
X2 y a vgnd vgnd leaf
.ends top
"""
_SERIES_STRING_LAYOUT = """
.subckt top a y
R$1 a n1 1k
R$2 n1 y 1k
.ends top
"""

_LAYOUT_FOLD = [
    {"circuit": "TOP", "class": "NFET", "device": "\\$6"},
    {"circuit": "TOP", "class": "NFET", "device": "\\$48"},
]
_MIRROR = [{"circuit": "TOP", "class": "NFET", "device": "MIRROR"}]
_FOLDED_W = {"l_um": 0.15, "w_um": 10.0, "as": 0.0, "ad": 0.0, "ps": 0.0, "pd": 0.0}
_LINEAGE_KEYS = ("constituents", "combined_parameters")

_LVS_SCHEMA = json.loads(
    (
        Path(__file__).resolve().parents[1] / "docs/schemas/lvs-response.schema.json"
    ).read_text()
)


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    """Seed a ``.git`` marker so ``tmp_path`` is this run's repo root: the
    report's ``layout`` then resolves as ``scope: "repo"``, the only shape
    ``--check --rerun`` can locate (the ``tests/test_lvs.py`` convention)."""
    (tmp_path / ".git").mkdir()
    return tmp_path


def _write(path: Path, text: str) -> str:
    path.write_text(text)
    return str(path)


def _run(tmp_path: Path, layout: str, reference: str, options: dict | None = None):
    request: dict[str, Any] = {
        "layout": {"netlist": _write(tmp_path / "layout.spice", layout), "top": "top"},
        "reference": {
            "netlist": _write(tmp_path / "ref.spice", reference),
            "top": "top",
        },
    }
    if options is not None:
        request["options"] = options
    return run_lvs(json.dumps(request))


def _of(report: dict, category: str) -> list[dict]:
    return [m for m in report["mismatches"] if m["category"] == category]


def _device_findings(report: dict) -> list[dict]:
    return _of(report, "device.unmatched") + _of(report, "device.property")


def _has_lineage(entry: dict) -> bool:
    return any(key in (entry.get("details") or {}) for key in _LINEAGE_KEYS)


def _carries_lineage(report: dict) -> bool:
    return any(_has_lineage(m) for m in report["mismatches"])


def test_property_finding_names_the_folded_fingers_and_the_unfolded_mirror(tmp_path):
    report = _run(
        tmp_path, _TWO_FINGER_LAYOUT, _MIRROR_REFERENCE, {"combine_devices": True}
    )

    assert report["schema_version"] == lvs.SCHEMA_VERSION
    assert report["status"] == "mismatch"
    assert report["category_counts"] == {
        "device.property": 1,
        "device.unmatched": 2,
        "net.unmatched": 8,
    }
    (finding,) = _of(report, "device.property")
    assert finding["severity"] == "error"
    assert finding["device"] == {
        "layout": "\\$6",
        "reference": "MIRROR",
        "class": "NFET",
    }
    assert finding["property"] == {"name": "w_um", "layout": 10.0, "reference": 5.0}
    assert finding["details"] == {
        "constituents": {"layout": _LAYOUT_FOLD, "reference": _MIRROR},
        "combined_parameters": {
            "layout": _FOLDED_W,
            "reference": {
                "l_um": 0.15,
                "w_um": 5.0,
                "as": 0.0,
                "ad": 0.0,
                "ps": 0.0,
                "pd": 0.0,
            },
        },
    }

    layout_side, reference_side = sorted(
        _of(report, "device.unmatched"), key=lambda m: m["side"]
    )
    assert [m["severity"] for m in (layout_side, reference_side)] == [
        "warning",
        "warning",
    ]
    assert layout_side["details"]["constituents"] == {"layout": _LAYOUT_FOLD}
    assert reference_side["details"] is None
    assert not any(_has_lineage(m) for m in _of(report, "net.unmatched"))
    jsonschema.validate(report, _LVS_SCHEMA, cls=jsonschema.Draft202012Validator)


def test_unmatched_finding_names_the_fold_but_not_a_same_terminal_device(tmp_path):
    """A folded device with no counterpart reports as an error ``device.unmatched``.
    ``M$7`` shares every terminal with the fold but keeps its own gate length,
    so it is neither folded into ``\\$6`` nor given evidence of its own."""
    report = _run(
        tmp_path,
        _TWO_FINGER_WITH_STRAY_LAYOUT,
        _MIRROR_WITH_STRAY_REFERENCE,
        {"combine_devices": True},
    )

    assert report["status"] == "mismatch"
    folded = [
        m for m in _of(report, "device.unmatched") if m["device"]["layout"] == "\\$6"
    ]
    assert len(folded) == 1
    assert (folded[0]["severity"], folded[0]["side"]) == ("error", "layout")
    assert folded[0]["details"] == {
        "constituents": {"layout": _LAYOUT_FOLD},
        "combined_parameters": {"layout": _FOLDED_W},
    }
    stray = [m for m in _device_findings(report) if "\\$7" in m["device"].values()]
    assert stray
    assert all(m["details"] is None for m in stray)
    assert not any("\\$7" in json.dumps(m["details"]) for m in _device_findings(report))


def test_reference_side_fold_is_reported_with_a_one_member_layout_list(tmp_path):
    report = _run(
        tmp_path, _LUMPED_LAYOUT, _TWO_FINGER_REFERENCE, {"combine_devices": True}
    )

    (finding,) = _of(report, "device.property")
    assert finding["property"] == {"name": "w_um", "layout": 8.0, "reference": 10.0}
    assert finding["details"]["constituents"] == {
        "layout": [{"circuit": "TOP", "class": "NFET", "device": "1"}],
        "reference": [
            {"circuit": "TOP", "class": "NFET", "device": "M1"},
            {"circuit": "TOP", "class": "NFET", "device": "M2"},
        ],
    }
    parameters = finding["details"]["combined_parameters"]
    assert (parameters["layout"]["w_um"], parameters["reference"]["w_um"]) == (
        8.0,
        10.0,
    )


def test_series_fold_names_its_primitives_and_the_combined_resistance(tmp_path):
    reference = ".subckt top a y\nR1 a y 2.5k\n.ends top\n"
    report = _run(tmp_path, _SERIES_STRING_LAYOUT, reference, {"combine_devices": True})

    (finding,) = _of(report, "device.property")
    assert finding["property"] == {"name": "r", "layout": 2000.0, "reference": 2500.0}
    assert finding["details"]["constituents"] == {
        "layout": [
            {"circuit": "TOP", "class": "RES", "device": "\\$1"},
            {"circuit": "TOP", "class": "RES", "device": "\\$2"},
        ],
        "reference": [{"circuit": "TOP", "class": "RES", "device": "1"}],
    }
    assert finding["details"]["combined_parameters"]["layout"]["r"] == 2000.0


def test_constituents_are_circuit_qualified(tmp_path):
    """``M1`` is folded in ``leaf``, which ``top`` instantiates twice; the
    finding itself (``device.layout: "1"``, ``circuit: null``) cannot say so."""
    report = _run(
        tmp_path,
        _HIERARCHICAL_LAYOUT,
        _HIERARCHICAL_REFERENCE,
        {"combine_devices": True},
    )

    (finding,) = _of(report, "device.property")
    assert finding["circuit"] is None
    assert finding["details"]["constituents"]["layout"] == [
        {"circuit": "LEAF", "class": "NFET", "device": "1"},
        {"circuit": "LEAF", "class": "NFET", "device": "1B"},
    ]


@pytest.mark.parametrize(
    "options",
    [{}, {"combine_devices": ["pfet"]}],
    ids=["combine-off", "class-restricted"],
)
def test_without_a_fold_the_findings_keep_their_shape(tmp_path, options):
    report = _run(tmp_path, _WITH_PFET_LAYOUT, _WITH_PFET_REFERENCE, options)

    assert report["status"] == "mismatch"
    assert report["counts"]["devices"]["layout"] == 3
    assert _device_findings(report)
    assert not _carries_lineage(report)


def test_findings_between_unfolded_devices_stay_bare_while_combining(tmp_path):
    """While combining, a finding that names no fold keeps its shape: the
    ``pfet`` entries are bare whether that pair pairs or not, next to a
    ``nfet`` fold that carries its evidence."""
    report = _run(
        tmp_path, _WITH_PFET_LAYOUT, _WITH_PFET_REFERENCE, {"combine_devices": True}
    )

    nfet = [m for m in _device_findings(report) if m["device"]["class"] == "NFET"]
    assert nfet[0]["details"]["constituents"] == {"layout": _LAYOUT_FOLD}
    pfet = [m for m in _device_findings(report) if m["device"]["class"] == "PFET"]
    assert {m["side"] for m in pfet} == {"layout", "reference"}
    assert all(m["details"] is None for m in pfet)

    matching = _WITH_PFET_REFERENCE.replace("W=5u", "W=10u")
    paired = _run(tmp_path, _WITH_PFET_LAYOUT, matching, {"combine_devices": True})
    (finding,) = _of(paired, "device.property")
    assert (finding["device"]["class"], finding["details"]) == ("PFET", None)


def test_inline_extraction_constituents_resolve_to_the_retained_cards(tmp_path):
    """``options.keep_extracted: true`` writes the pre-combine netlist; the
    constituent names are that file's own device cards (``M$<name>``), and the
    reference folds too."""
    from klayout_tools.extract import run_extract

    gds = _two_finger_gds(tmp_path)
    reference_path = str(tmp_path / "ref.spice")
    run_extract(gds, "sky130", output=reference_path)
    Path(reference_path).write_text(
        Path(reference_path).read_text().replace("W=1U", "W=0.75U")
    )
    request = {
        "layout": {"file": gds, "deck": "sky130"},
        "reference": {"netlist": reference_path, "top": "u"},
        "options": {"combine_devices": True, "keep_extracted": True},
    }
    report = run_lvs(_write(tmp_path / "request.json", json.dumps(request)))

    (finding,) = _of(report, "device.property")
    assert finding["property"] == {"name": "w_um", "layout": 2.0, "reference": 1.5}
    layout, reference = (
        finding["details"]["constituents"][s] for s in ("layout", "reference")
    )
    assert len(layout) == 2 and {member["circuit"] for member in layout} == {"u"}
    retained = Path(report["environment"]["extracted_netlist"]).read_text()
    cards = [line.split()[0] for line in retained.splitlines() if line.startswith("M$")]
    assert sorted(card.removeprefix("M") for card in cards) == sorted(
        member["device"].lstrip("\\") for member in layout
    )
    assert retained.count("W=1U") == 2 and "W=2U" not in retained
    reference_cards = sorted(
        line.split()[0].removeprefix("M")
        for line in Path(reference_path).read_text().splitlines()
        if line.startswith("M$")
    )
    assert (
        sorted(member["device"].lstrip("\\") for member in reference) == reference_cards
    )

    request["options"] = {"keep_extracted": True}
    bare = run_lvs(json.dumps(request))
    assert bare["counts"]["devices"]["layout"] == 2
    assert not _carries_lineage(bare)


def test_combined_parameters_carry_the_post_correction_values(tmp_path, monkeypatch):
    """``combined_parameters`` are read after every post-combine correction:
    a capacitor `C` KLayout left wrong is restored by the conservation check
    (issue #1497) before the report sees it."""
    import klayout.db as kdb

    real_combine_devices = kdb.Netlist.combine_devices

    def _combine_then_corrupt_c(self):
        before = sum(1 for c in self.each_circuit() for _ in c.each_device())
        real_combine_devices(self)
        after = sum(1 for c in self.each_circuit() for _ in c.each_device())
        if after < before:
            for circuit in self.each_circuit():
                for device in circuit.each_device():
                    device.set_parameter("C", 1e-15)

    monkeypatch.setattr(kdb.Netlist, "combine_devices", _combine_then_corrupt_c)
    layout = ".subckt top a b\nC$1 a b 1e-15\nC$2 a b 1e-15\n.ends top\n"
    reference = ".subckt top a b\nC1 a b 3e-15\n.ends top\n"
    report = _run(tmp_path, layout, reference, {"combine_devices": True})

    (corrected,) = _of(report, "device.combine_parameter_corrected")
    assert corrected["side"] == "layout"
    assert corrected["details"]["corrected"] == [
        {
            "circuit": "TOP",
            "device": "$1",
            "class": "CAP",
            "parameter": "C",
            "before": 1e-15,
            "after": 2e-15,
        }
    ]
    (finding,) = [m for m in _of(report, "device.unmatched") if m["side"] == "layout"]
    assert finding["device"] == {"layout": "\\$1", "reference": None, "class": "CAP"}
    assert finding["details"]["constituents"]["layout"] == [
        {"circuit": "TOP", "class": "CAP", "device": "\\$1"},
        {"circuit": "TOP", "class": "CAP", "device": "\\$2"},
    ]
    assert finding["details"]["combined_parameters"]["layout"]["c"] == 2e-15


def _two_finger_gds(tmp_path: Path) -> str:
    root = tmp_path / "pdk_install"
    make_install(root, "sky130A", assets=())
    output = tmp_path / "u.gds"
    generate(
        {
            "generator": "mos_array",
            "pdk": {"variant": "sky130A", "root": str(root)},
            "params": {
                "w_um": 1.0,
                "l_um": 0.28,
                "rows": 1,
                "cols": 1,
                "dummy": 0,
                "topology": "array",
                "finger_topology": "parallel",
                "fingers": 2,
            },
            "options": {"cell_name": "u", "output": str(output)},
        }
    )
    return str(output)


def test_lineage_is_collected_from_the_retry_copy(tmp_path, monkeypatch):
    """The accepted attempt runs against a ``Netlist.dup()`` copy whose fold
    record ``Netlist.assign()`` discards; the lineage is read before that."""
    import klayout.db as kdb

    real_combine_devices = kdb.Netlist.combine_devices
    receivers = []

    def _fail_once(self):
        receivers.append(self)
        if len(receivers) == 1:
            raise RuntimeError(_PARTIAL_MATCH_ERROR)
        return real_combine_devices(self)

    monkeypatch.setattr(kdb.Netlist, "combine_devices", _fail_once)
    report = _run(
        tmp_path, _TWO_FINGER_LAYOUT, _MIRROR_REFERENCE, {"combine_devices": True}
    )

    assert len(receivers) == 3 and receivers[0] is not receivers[1]
    assert _of(report, "device.property")[0]["details"]["constituents"] == {
        "layout": _LAYOUT_FOLD,
        "reference": _MIRROR,
    }


def test_an_exhausted_retry_leaves_no_lineage_on_the_restored_netlists(
    tmp_path, monkeypatch
):
    import klayout.db as kdb

    def _raise(self):
        raise RuntimeError(_PARTIAL_MATCH_ERROR)

    monkeypatch.setattr(kdb.Netlist, "combine_devices", _raise)
    combined = _run(
        tmp_path, _TWO_FINGER_LAYOUT, _MIRROR_REFERENCE, {"combine_devices": True}
    )
    monkeypatch.setattr(kdb.Netlist, "combine_devices", kdb.Netlist.combine_devices)
    plain = _run(tmp_path, _TWO_FINGER_LAYOUT, _MIRROR_REFERENCE)

    assert combined["status"] == lvs.STATUS_INCONCLUSIVE
    assert {m["side"] for m in _of(combined, "device.combine_incomplete")} == {
        "layout",
        "reference",
    }
    assert combined["counts"] == plain["counts"]
    assert not _carries_lineage(combined)
    assert _device_findings(combined) == _device_findings(plain)
