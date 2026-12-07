"""``options.device_class_pairs``, ``compare_parameters: []`` and the layout-side
placeholder exclusion for ``klt lvs`` (issue #9361).

An ideal schematic passive -- a plain ``R1 a b 300k`` or ``C1 a vss 100f``
card, which KLayout's reader files under its generic ``RES``/``CAP`` class --
against a deck-typed layout passive. ``NetlistComparer`` pairs device classes by
name only, so before this issue no request could reach ``match``. Three
request-level mechanisms close it: a declared class pairing, a topology-only
``compare_parameters`` scope, and the #1907 placeholder exclusion applied to a
``layout.form: "subckt-call"`` conversion. Each is disclosed, echoed and
replayed; a reference that carries a real value is still compared.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import lvs
from klayout_tools.lvs import LvsError, rerun_lvs_report, run_lvs
from test_lvs import (
    _NETGEN_MATCH_LOG,
    _NETGEN_STDOUT_BANNER,
    _stub_netgen_which,
    fake_completed,
)
from test_lvs_layout_form_netgen import validate_schema

#: A ``klt extract --deck sky130`` capacitor class, recovered from the
#: writer's own `* device instance ... <class>` comment on read-back.
DECK_CAP = "sky130_fd_pr__cap_mim_m3_1"
#: A ``klt extract --deck sky130`` two-terminal resistor class.
DECK_RES = "res_xhigh_po"

IDEAL_CAP_LAYOUT = f"""\
.subckt cap_net A VSS
* device instance $1 r0 *1 5,5 {DECK_CAP}
C$1 A VSS 1.007478e-13
.ends
"""

IDEAL_CAP_REFERENCE = ".subckt cap_net A VSS\nC1 A VSS 100f m=1\n.ends\n"

#: Two deck-typed resistors on their own net pairs against ideal cards: enough
#: surrounding structure for the comparer to pair the devices before it
#: compares their values, so a value defect surfaces as ``device.property``.
#: The ideal cards state the same geometry, so only the value can differ.
RESISTOR_PAIR_LAYOUT = f"""\
.subckt res_net A B C
R1 A B 120000 {DECK_RES} L=48.2U W=1U
R2 B C 60000 {DECK_RES} L=24.1U W=1U
.ends
"""
IDEAL_RESISTOR_PAIR_REFERENCE = (
    ".subckt res_net A B C\nR1 A B 120k L=48.2U W=1U\nR2 B C 60k L=24.1U W=1U\n.ends\n"
)

#: A Magic-style deck-typed resistor call (three terminals, a deck-computed
#: ``r``) against the schematic's ideal two-terminal card. ``device_map``
#: gives the converted card the reference's class name and ``device_bulk``
#: reconciles the reference's terminal list; before this issue the remaining
#: ``device.property`` errors on ``r``/``l_um``/``w_um`` then had no fix.
RESISTOR_CALL_LAYOUT = {
    "netlist": (
        ".subckt res_net A B VSS\n"
        "X1 A B VSS sky130_fd_pr__res_high_po_0p35 r=251639.7 L=269.99U W=0.35U\n"
        ".ends\n"
    ),
    "top": "res_net",
    "form": "subckt-call",
    "deck": "sky130",
    "device_map": {
        "sky130_fd_pr__res_high_po_0p35": {"kind": "resistor", "class": "RES"}
    },
}
IDEAL_RESISTOR_REFERENCE = {
    "netlist": ".subckt res_net A B VSS\nR1 A B 300k m=1\n.ends\n",
    "top": "res_net",
    "device_bulk": {"RES": "VSS"},
}


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    # A `.git` marker makes tmp_path its own repo root, so `--check --rerun`
    # can resolve a committed report's inputs (as test_lvs.py).
    (tmp_path / ".git").mkdir()
    return tmp_path


def _request(layout: dict, reference: dict, *path: Path, **options) -> str:
    """A request document; a spec whose ``netlist`` is inline SPICE is
    written under ``path`` (when given) and replaced by its path."""

    def resolve(spec: dict, name: str) -> dict:
        spec = dict(spec)
        if "\n" in spec["netlist"] and path:
            (path[0] / f"{name}.spice").write_text(spec["netlist"])
            spec["netlist"] = str(path[0] / f"{name}.spice")
        return spec

    request = {
        "layout": resolve(layout, "layout"),
        "reference": resolve(reference, "ref"),
    }
    if options:
        request["options"] = options
    return json.dumps(request)


def _run(tmp_path: Path, layout: dict, reference: dict, **options) -> dict:
    return run_lvs(_request(layout, reference, tmp_path, **options))


def _cap_request(tmp_path: Path, **options) -> str:
    return _request(
        {"netlist": IDEAL_CAP_LAYOUT, "top": "cap_net"},
        {"netlist": IDEAL_CAP_REFERENCE, "top": "cap_net"},
        tmp_path,
        **options,
    )


def _entries(report: dict, category: str) -> list[dict]:
    return [e for e in report["mismatches"] if e["category"] == category]


def _property_names(report: dict) -> set[str]:
    return {e["property"]["name"] for e in _entries(report, "device.property")}


def _stub_netgen_lvs(monkeypatch, setups: list[str]) -> None:
    """Stub netgen's own ``-batch lvs`` call to report a clean match, handing
    the generated setup file's text to ``setups`` before its work directory
    is removed. Any other ``subprocess.run`` caller (the provenance code's
    ``git``) still reaches the real one."""
    from klayout_tools import lvs_netgen

    real_run = lvs_netgen.subprocess.run

    def fake_run(cmd, *args, **kwargs):
        if cmd[1:3] != ["-batch", "lvs"]:
            return real_run(cmd, *args, **kwargs)
        setups.append(Path(cmd[-2]).read_text())
        Path(cmd[-1]).write_text(_NETGEN_MATCH_LOG)
        return fake_completed(_NETGEN_STDOUT_BANNER)

    _stub_netgen_which(monkeypatch)
    monkeypatch.setattr(lvs_netgen.subprocess, "run", fake_run)


# --------------------------------------------------------------------------- #
# options.device_class_pairs
# --------------------------------------------------------------------------- #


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


# --------------------------------------------------------------------------- #
# options.compare_parameters: [] (topology only)
# --------------------------------------------------------------------------- #


#: Same-named classes on both sides, so this group isolates the ``[]`` scope
#: from the class pairing above.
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


# --------------------------------------------------------------------------- #
# The layout-side placeholder (layout.form: "subckt-call")
# --------------------------------------------------------------------------- #


def test_layout_placeholder_exclusion_is_what_takes_the_value_out(
    tmp_path, monkeypatch
):
    """Negative control: the baseline the issue reports, reached by switching
    the exclusion off -- with the class and terminal already reconciled by
    hand, the layout conversion's ``0`` is compared as a real value, and the
    drawn geometry against the ideal card's."""
    from klayout_tools import lvs_klayout_compare

    monkeypatch.setattr(
        lvs_klayout_compare,
        "_apply_layout_placeholder_values",
        lambda *args, **kwargs: [],
    )

    report = _run(tmp_path, RESISTOR_CALL_LAYOUT, IDEAL_RESISTOR_REFERENCE)

    assert report["status"] == "mismatch"
    assert _property_names(report) == {"r", "l_um", "w_um"}
    assert not _entries(report, "device.placeholder_value")


def test_case_b_layout_placeholder_matches_with_a_topology_only_scope(tmp_path):
    report = _run(
        tmp_path,
        RESISTOR_CALL_LAYOUT,
        IDEAL_RESISTOR_REFERENCE,
        compare_parameters={"RES": []},
    )

    assert report["status"] == "match", report["mismatches"]
    assert report["error_count"] == 0
    assert not _property_names(report)
    validate_schema(report)
    assert {e["category"] for e in report["mismatches"]} == {
        "device.bulk_reconciled",
        "device.placeholder_value",
        "device.parameter_excluded",
        "device.geometry_not_compared",
    }


def test_case_b_layout_placeholder_matches_on_its_own(tmp_path):
    """The exclusion alone closes case B: with the placeholder ``0`` out of
    the compare the pair differs on nothing the comparer reads (a resistor's
    ``L``/``W`` are secondary), so the topology-only scope is not required."""
    report = _run(tmp_path, RESISTOR_CALL_LAYOUT, IDEAL_RESISTOR_REFERENCE)

    assert report["status"] == "match", report["mismatches"]
    assert report["error_count"] == 0
    assert not _property_names(report)
    assert {e["category"] for e in report["mismatches"]} == {
        "device.bulk_reconciled",
        "device.placeholder_value",
        "device.geometry_not_compared",
    }


def test_layout_placeholder_discloses_the_side_and_the_uncompared_values(tmp_path):
    report = _run(
        tmp_path,
        RESISTOR_CALL_LAYOUT,
        IDEAL_RESISTOR_REFERENCE,
        compare_parameters={"RES": []},
    )
    [placeholder] = _entries(report, "device.placeholder_value")

    assert placeholder["severity"] == "warning"
    assert placeholder["side"] == "layout"
    assert placeholder["device"] == {"layout": None, "reference": None, "class": "RES"}
    assert placeholder["details"] == {
        "parameter": "R",
        "device_kind": "resistor",
        "reference_devices": 1,
        "layout_devices": 1,
        "layout_values": [0.0],
        "placeholder_side": "layout",
        "reference_values": [300000.0],
    }
    assert 'request.layout.form: "subckt-call"' in placeholder["description"]
    assert "on all 1 layout instance(s)" in placeholder["description"]
    assert "(layout: 1 instance(s), R 0)" in placeholder["description"]


def test_layout_placeholder_leaves_the_geometry_scope_to_the_caller(tmp_path):
    """Naming ``L``/``W`` compares them: the drawn geometry against the ideal
    card's ``0`` is still a defect. Naming ``R`` keeps it in the scope, and
    the placeholder exclusion takes it out instead -- and says so."""
    geometry = _run(
        tmp_path,
        RESISTOR_CALL_LAYOUT,
        IDEAL_RESISTOR_REFERENCE,
        compare_parameters={"RES": ["L", "W"]},
    )
    assert geometry["status"] == "mismatch"
    assert _property_names(geometry) == {"l_um", "w_um"}

    value_only = _run(
        tmp_path,
        RESISTOR_CALL_LAYOUT,
        IDEAL_RESISTOR_REFERENCE,
        compare_parameters={"RES": ["R"]},
    )
    assert value_only["status"] == "match", value_only["mismatches"]
    assert not _property_names(value_only)
    assert {e["category"] for e in value_only["mismatches"]} == {
        "device.bulk_reconciled",
        "device.placeholder_value",
        "device.geometry_not_compared",
    }
    [coverage] = value_only["device_parameter_coverage"]
    assert coverage["compared"] == []
    assert {p["parameter"]: p["reason"] for p in coverage["not_compared"]} == {
        "R": "placeholder_value",
        "L": "secondary",
        "W": "secondary",
        "A": "secondary",
        "P": "secondary",
    }


def test_layout_placeholder_is_scoped_to_an_all_zero_class(tmp_path):
    """The correctness guardrail: a converted ``0`` next to a hand-written
    card of the same class carrying a real value is not the conversion's
    placeholder, so the class's value compare is left exactly as it was."""
    layout = dict(RESISTOR_CALL_LAYOUT)
    layout["netlist"] = RESISTOR_CALL_LAYOUT["netlist"].replace(
        ".ends", "R2 B VSS VSS 5k RES L=1U W=1U\n.ends"
    )
    reference = dict(IDEAL_RESISTOR_REFERENCE)
    reference["netlist"] = reference["netlist"].replace(".ends", "R2 B VSS 5k\n.ends")

    report = _run(tmp_path, layout, reference)

    # The layout ``0`` is back in the compare, and nothing else is asserted:
    # the ordinary compare reports the resulting defect.
    assert report["status"] == "mismatch"
    assert report["error_count"] > 0
    assert not _entries(report, "device.placeholder_value")


def test_layout_placeholder_matches_a_reference_placeholder(tmp_path):
    """Both sides converted: each discloses its own placeholder class."""
    layout = dict(RESISTOR_CALL_LAYOUT)
    layout["netlist"] = (
        ".subckt res_net A B VSS\n"
        "X1 A B VSS sky130_fd_pr__res_high_po_0p35 l=1u w=1u\n"
        ".ends\n"
    )
    reference = {
        "netlist": (
            ".subckt res_net A B VSS\n"
            "XR1 A B sky130_fd_pr__res_xhigh_po l=1u w=1u\n"
            ".ends\n"
        ),
        "top": "res_net",
        "form": "subckt-call",
        "deck": "sky130",
        "device_map": {
            "sky130_fd_pr__res_xhigh_po": {"kind": "resistor", "class": "RES"}
        },
        "device_bulk": {"RES": "VSS"},
    }

    report = _run(tmp_path, layout, reference)

    assert report["status"] == "match", report["mismatches"]
    assert {e["side"] for e in _entries(report, "device.placeholder_value")} == {
        "layout",
        "reference",
    }


def test_a_plain_element_layout_zero_is_still_compared(tmp_path):
    """The exclusion is proven by a conversion, never by a coincidental zero:
    a plain-element layout's real ``0`` stays in the compare."""
    report = _run(
        tmp_path,
        {"netlist": ".subckt res_net A B\nR1 A B 0 res_x\n.ends\n", "top": "res_net"},
        {
            "netlist": ".subckt res_net A B\nR1 A B 120k res_x\n.ends\n",
            "top": "res_net",
        },
    )

    assert report["status"] == "mismatch"
    assert not _entries(report, "device.placeholder_value")


def test_layout_placeholder_is_excluded_on_netgen_too(tmp_path, monkeypatch):
    """The netgen branch carries the proven exclusion into its generated setup
    the same way it does a reference-side one."""
    setups: list[str] = []
    _stub_netgen_lvs(monkeypatch, setups)
    layout = {
        "netlist": (
            ".subckt res_net A B\nXR1 A B sky130_fd_pr__res_xhigh_po l=1u w=1u\n.ends\n"
        ),
        "top": "res_net",
        "form": "subckt-call",
        "deck": "sky130",
        "device_map": {
            "sky130_fd_pr__res_xhigh_po": {"kind": "resistor", "class": "RES"}
        },
    }
    reference = {
        "netlist": ".subckt res_net A B\nR1 A B 120k\n.ends\n",
        "top": "res_net",
    }
    request = json.loads(_request(layout, reference, tmp_path))
    request["engine"] = "netgen"

    report = run_lvs(json.dumps(request))

    # One `property ... delete` per side's class, both naming the same pair.
    [setup] = setups
    assert "property [list -circuit1 RES] delete value" in setup
    assert "property [list -circuit2 RES] delete value" in setup
    (placeholder,) = _entries(report, "device.placeholder_value")
    assert placeholder["side"] == "layout"


def test_netgen_direct_source_route_writes_no_layout_exclusion(tmp_path, monkeypatch):
    """The direct-source route (issue #8306) hands Netgen the original ``X``
    cards, whose classes are the PDK subcircuit names a converted class never
    reaches, so the layout placeholder is not turned into a ``property ...
    delete`` there: the run script keeps the caller's own setup."""
    from klayout_tools import lvs_netgen
    from test_lvs_layout_form_netgen import (
        BUF_LAYOUT,
        MINI_NETGEN_SETUP,
        _buf_gate_request,
    )

    scripts: list[str] = []
    real_run = lvs_netgen.subprocess.run

    def fake_run(cmd, *args, **kwargs):
        if cmd[1:3] != ["-batch", "source"]:
            return real_run(cmd, *args, **kwargs)
        # The compare's log path is the last word of the script's own `lvs`
        # line.
        script = Path(cmd[-1]).read_text()
        scripts.append(script)
        Path(script.splitlines()[-1].split()[-1].strip("{}")).write_text(
            _NETGEN_MATCH_LOG
        )
        return fake_completed(_NETGEN_STDOUT_BANNER)

    _stub_netgen_which(monkeypatch)
    monkeypatch.setattr(lvs_netgen.subprocess, "run", fake_run)
    layout = BUF_LAYOUT.replace(
        "Xbuf VGND VPWR X A VPWR VGND sky130_fd_sc_hd__buf_1\n",
        "Xbuf VGND VPWR X A VPWR VGND sky130_fd_sc_hd__buf_1\n"
        "XR1 A VGND sky130_fd_pr__res_xhigh_po l=1u w=1u\n",
    )
    request, _library = _buf_gate_request(
        tmp_path, engine="netgen", layout_text=layout, setup=MINI_NETGEN_SETUP
    )

    report = run_lvs(json.dumps(request))

    (source_script,) = [s for s in scripts if "klt_find_cell" in s]
    lvs_line = source_script.splitlines()[-1]
    assert "setup.tcl" in lvs_line
    assert "klt_setup.tcl" not in lvs_line
    assert not _entries(report, "device.placeholder_value")
