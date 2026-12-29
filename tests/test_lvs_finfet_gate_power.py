"""The FinFET gate-level route's derived ``power_connectivity`` verdict
(issues #5757, #11263).

Split out of ``test_lvs.py`` to respect the per-file size ratchet: the
derivation lives in :mod:`klayout_tools.lvs_finfet_power`, is wired into
``assemble_lvs_report``, and these tests pin both the derivation rules and
the wiring -- including the device-less macro whose pins take no part in
the compare and withhold the verdict (#11263; its end-to-end ``run_lvs``
cases live in ``test_lvs_finfet_macro_power.py``).
"""

from __future__ import annotations

import os
import tempfile
from types import SimpleNamespace
from typing import Any

from klayout_tools.lvs_finfet_power import (
    derive_finfet_gate_level_power,
    paired_supply_names,
    ungraded_device_less_cells,
)
from klayout_tools.lvs_supply import DEFAULT_SUPPLY_NETS, parse_supply_nets

#: The ``unchecked`` stub ``lvs_reference_stage`` writes on the FinFET
#: gate-level route (shape per ``_power_connectivity_unchecked``).
FINFET_STUB = {
    "status": "unchecked",
    "reason": (
        "reference.form is 'gate-level-verilog' on a FinFET layout.deck: "
        "each library cell was expanded to its transistor-level CDL body "
        "with its own power/ground pins, so supply connectivity takes part "
        "in the ordinary compare (a 'match' evidences it) and the "
        "stub-form power-pin check does not apply"
    ),
    "power_pins": [],
    "power_pins_derivation": None,
    "instance_count": 0,
    "expected_nets": None,
    "unchecked_expected_pins": [],
    "excluded_pins": [],
    "well_pin_method": None,
    "substrate_pin_method": None,
    "findings": [],
    "finding_count": 0,
}

#: ``net_correspondence`` rows proving both declared supplies: the layout
#: side carries the merged-alias spelling a real routed grid extracts as
#: (issue #2405), paired to non-empty reference-side nets.
SUPPLY_PAIRS = [
    {"layout": layout, "reference": reference}
    | {"layout_circuit": "TOP", "reference_circuit": "TOP"}
    for layout, reference in (
        ("G_VPWR_M1|MNT_G|VPWR", "VPWR"),
        ("VGND", "VGND"),
        ("net_a", "net_a"),
    )
]

_FINFET = dict(
    finfet_layout=True,
    reference_form="gate-level-verilog",
    power_connectivity_enabled=True,
    supply_nets=["VPWR", "VGND"],
)

# Real input files: `assemble_lvs_report` hashes the layout side and reads
# the reference side (``reference_module_names``) on every call.
_TMPDIR = tempfile.mkdtemp(prefix="klt-lvs-finfet-power-")
LAYOUT_PATH = os.path.join(_TMPDIR, "top.gds")
REFERENCE_PATH = os.path.join(_TMPDIR, "top.v")
with open(LAYOUT_PATH, "wb") as _handle:
    _handle.write(b"stub layout")
with open(REFERENCE_PATH, "w", encoding="utf-8") as _handle:
    _handle.write("module TOP(a, y);\n  input a;\n  output y;\nendmodule\n")


def _derive(**overrides):
    kwargs = {**_FINFET, **overrides}
    return derive_finfet_gate_level_power(
        kwargs.pop("power_connectivity", dict(FINFET_STUB)),
        kwargs.pop("status", "match"),
        kwargs.pop("net_correspondence", SUPPLY_PAIRS),
        **kwargs,
    )


def test_derived_match_on_a_matched_compare_with_supplies_paired():
    block = _derive()

    assert block["status"] == "match"
    assert "expanded-cell compare" in block["reason"]
    assert "derived" in block["reason"]
    # The stub's key set is the block's contract -- flipped in place, no
    # new field, and the evidence-free counts stay put.
    assert sorted(block) == sorted(FINFET_STUB)
    assert block["power_pins"] == []
    assert block["instance_count"] == 0
    assert block["findings"] == []
    assert block["finding_count"] == 0


def test_mismatched_compare_stays_unchecked_unchanged():
    stub = dict(FINFET_STUB)
    block = _derive(status="mismatch", power_connectivity=stub)

    assert block is stub
    assert block["status"] == "unchecked"
    assert block["reason"] == FINFET_STUB["reason"]


def test_explicit_false_stays_unchecked():
    stub = dict(FINFET_STUB)
    block = _derive(power_connectivity_enabled=False, power_connectivity=stub)

    assert block is stub
    assert block["status"] == "unchecked"


def test_unpaired_supply_stays_unchecked():
    # `VPWR` and `VGND` never pair: rails floating under names the
    # allowlist does not cover prove nothing about the top-level grid.
    stub = dict(FINFET_STUB)
    block = _derive(
        net_correspondence=[
            {"layout": "cell_internal_rail_1", "reference": "VPWR"},
            {"layout": "net_a", "reference": "net_a"},
        ],
        power_connectivity=stub,
    )

    assert block is stub
    assert block["status"] == "unchecked"
    assert block["reason"] == FINFET_STUB["reason"]


def test_partial_supply_pairing_derives_and_names_what_paired():
    # The allowlist is a candidate universe, not a declaration of this
    # block's rails: the guard grades the intersection, so a matched
    # compare that proves only `VGND` of {`VPWR`, `VGND`} still derives --
    # with a reason naming exactly the supply the compare proved.
    block = _derive(
        supply_nets=["VPWR", "VGND"],
        net_correspondence=[
            {"layout": "VGND", "reference": "VGND"},
            {"layout": "net_a", "reference": "net_a"},
        ],
    )

    assert block["status"] == "match"
    paired_note = block["reason"].rsplit("(", 1)[1].split(")")[0]
    assert paired_note == "VGND"


def test_supply_paired_to_an_empty_reference_side_does_not_count():
    assert paired_supply_names([{"layout": "VPWR", "reference": ""}], ["VPWR"]) == []


def test_alias_membership_and_case_insensitivity():
    assert paired_supply_names(
        [{"layout": "g_vpwr_m1|mnt_g|vpwr", "reference": "VPWR"}], ["vpwr"]
    ) == ["VPWR"]
    assert (
        paired_supply_names(
            [{"layout": "g_vpwr_m1|mnt_g", "reference": "VPWR"}], ["VPWR"]
        )
        == []
    )


def test_default_supply_allowlist_resolves_and_derives():
    """The shipped default: `run_lvs` resolves `options.supply_nets` through
    `parse_supply_nets({})` -- the whole six-name fragmentation universe --
    and a real routed grid pairs only the rails it actually has. The
    derivation must fire on that default path (this is the shape of the
    tiers doc's own recipe), grading the intersection."""
    supply_nets = parse_supply_nets({})
    assert supply_nets == sorted(DEFAULT_SUPPLY_NETS)

    block = _derive(
        supply_nets=supply_nets,
        net_correspondence=[
            {"layout": "VDD|VDD_strap|G_VDD_M2", "reference": "VDD"},
            {"layout": "VSS", "reference": "VSS"},
            {"layout": "net_a", "reference": "net_a"},
        ],
    )

    assert block["status"] == "match"
    assert "VDD" in block["reason"]
    assert "VSS" in block["reason"]
    # The allowlist's non-rails (GND, VCC, VGND, VPWR) are not claimed as
    # proven: the reason names exactly the intersection.
    paired_note = block["reason"].rsplit("(", 1)[1].split(")")[0]
    assert paired_note == "VDD, VSS"


def test_empty_supply_allowlist_never_derives():
    """`options.supply_nets: []` -- the documented way to disable the
    supply-fragmentation finding -- must never grade as power evidence: the
    vacuous-truth hole (an empty `all(...)` deriving `match` on an empty
    `net_correspondence`) is closed by construction."""
    stub = dict(FINFET_STUB)
    block = _derive(supply_nets=[], net_correspondence=[], power_connectivity=stub)

    assert block is stub
    assert block["status"] == "unchecked"
    assert block["reason"] == FINFET_STUB["reason"]


def test_non_finfet_and_other_reference_forms_are_untouched():
    stub = dict(FINFET_STUB)
    block = _derive(finfet_layout=False, power_connectivity=stub)
    assert block is stub

    stub = dict(FINFET_STUB)
    block = _derive(reference_form="plain-element", power_connectivity=stub)
    assert block is stub


def test_already_graded_block_is_never_rederived():
    graded = {**FINFET_STUB, "status": "mismatch", "reason": None}
    block = _derive(power_connectivity=graded)

    assert block is graded


def _assemble(
    status: str,
    *,
    omit_net_correspondence: bool = False,
    ungraded_cells: list[dict[str, Any]] | None = None,
) -> dict:
    """Assemble a FinFET gate-level LVS report."""
    from klayout_tools.lvs_report import assemble_lvs_report

    opts = SimpleNamespace(
        deck_options=None,
        label_layers=None,
        join_same_named_nets=False,
        def_net_names=False,
        def_pins_echo=None,
        layout_abstraction=SimpleNamespace(patterns=(), echo={}),
        ignore_devices_in_cells=(),
        layout_conversion_echo={},
        parameter_tolerance=None,
        combine_devices=False,
        combine_devices_per_circuit=None,
        combine_devices_max_attempts=5,
        apply_resistor_fixed_offset=True,
        flatten_layout=False,
        flatten_reference=True,
        compare_timeout_s=None,
        netgen_setup_echo=None,
        compare_parameters=None,
        device_class_pairs=None,
        source_cards=None,
        power_connectivity_echo=None,
        anchor_top_level_pins_echo=None,
        derive_net_anchors=False,
        strict_top_level_pin_count=False,
        strict_reference_parameters=False,
        compare_mos_flavour=False,
        ignore_mos_bulk=False,
        supply_nets=["VPWR", "VGND"],
        finfet_bulk=None,
        normalize_stacks=False,
        finfet_layout=True,
        power_connectivity_enabled=True,
        hierarchical=False,
    )
    return assemble_lvs_report(
        mismatches=[],
        status=status,
        engine="netgen",
        engine_version="1.0",
        netgen_binary="/usr/bin/netgen",
        layout_deck_name=None,
        layout_hash_source=LAYOUT_PATH,
        layout_coverage={},
        layout_input_role="layout",
        layout_circuit=SimpleNamespace(name="TOP", each_pin=lambda: ()),
        layout_abstracted_cells=[],
        reference_circuit=SimpleNamespace(name="TOP", each_pin=lambda: ()),
        reference_form="gate-level-verilog",
        reference_spec={},
        reference_pdk_info=None,
        reference_pin_order_sources=[],
        reference_pin_order_files=[],
        reference_netlist_path=REFERENCE_PATH,
        extracted_netlist_path=None,
        equivalent_pins_applied=None,
        constant_bindings=[],
        power_connectivity=dict(FINFET_STUB),
        body_verification=None,
        anchor_top_level_pins=False,
        anchored_pins=[],
        device_parameter_coverage=None,
        counts={},
        device_classes={},
        net_correspondence=list(SUPPLY_PAIRS),
        portable_paths=False,
        request_dir=".",
        opts=opts,
        omit_net_correspondence=omit_net_correspondence,
        ungraded_cells=ungraded_cells,
    )


def test_assemble_lvs_report_wires_the_derivation():
    """The report-building call site: a FinFET gate-level run with a matched
    compare and paired supplies ships the derived verdict; the same inputs
    under a mismatched compare ship the stub verbatim."""
    matched = _assemble("match")
    assert matched["status"] == "match"
    assert matched["power_connectivity"]["status"] == "match"
    assert "expanded-cell compare" in matched["power_connectivity"]["reason"]
    # Issue #8197: the block is always present, here as the netgen engine's
    # inapplicable anchoring, whatever the `gate-level-verilog` form defaults.
    assert matched["top_level_pin_anchoring"] == {
        "enabled": False,
        "anchored_pin_count": 0,
    }
    assert matched["net_correspondence_omitted"] is False
    assert matched["net_correspondence_count"] == len(SUPPLY_PAIRS)
    assert matched["net_correspondence"] == SUPPLY_PAIRS

    mismatched = _assemble("mismatch")
    assert mismatched["power_connectivity"] == FINFET_STUB

    # Issue #11263: a device-less macro withholds the verdict of the same
    # matched compare, naming its pins; an empty list derives as above.
    withheld = _assemble("match", ungraded_cells=UNGRADED)["power_connectivity"]
    assert withheld["status"] == "unchecked"
    assert "MACRO (VDD, A)" in withheld["reason"]
    assert (
        _assemble("match", ungraded_cells=[])["power_connectivity"]["status"] == "match"
    )

    compacted = _assemble(
        "match", omit_net_correspondence=True, ungraded_cells=UNGRADED
    )
    assert compacted["net_correspondence"] == []
    assert compacted["power_connectivity"] == withheld


def test_assemble_lvs_report_compaction_derives_from_the_full_list():
    """Issue #11147: ``--omit-net-correspondence`` blanks ``net_correspondence``
    only after the derivation read it. A compacted report ships the derived
    ``match`` beside ``net_correspondence: []`` and the dropped-row count,
    and is otherwise byte-identical to the uncompacted one -- a reader of the
    saved report still gets the verdict the full list proved."""
    plain = _assemble("match")
    compacted = _assemble("match", omit_net_correspondence=True)

    assert compacted["net_correspondence"] == []
    assert compacted["net_correspondence_omitted"] is True
    assert compacted["net_correspondence_count"] == len(SUPPLY_PAIRS)
    assert compacted["power_connectivity"] == plain["power_connectivity"]
    assert compacted["power_connectivity"]["status"] == "match"
    assert {
        key: value
        for key, value in compacted.items()
        if key not in ("net_correspondence", "net_correspondence_omitted")
    } == {
        key: value
        for key, value in plain.items()
        if key not in ("net_correspondence", "net_correspondence_omitted")
    }

    # The mismatched compare is never derived, compacted or not.
    mismatched = _assemble("mismatch", omit_net_correspondence=True)
    assert mismatched["power_connectivity"] == FINFET_STUB
    assert mismatched["net_correspondence"] == []


# --------------------------------------------------------------------------- #
# Issue #11263: a device-less macro's pins take no part in the compare
# --------------------------------------------------------------------------- #

UNGRADED = [{"cell": "MACRO", "pins": ["VDD", "A"]}]


def test_device_less_cell_withholds_the_match_and_names_its_pins():
    block = _derive(ungraded_cells=UNGRADED)

    assert block["status"] == "unchecked"
    assert sorted(block) == sorted(FINFET_STUB)
    reason = block["reason"]
    assert "MACRO (VDD, A)" in reason
    assert "issue #11263" in reason
    # What the compare did prove is still said, beside what it did not.
    assert "(VGND, VPWR)" in reason
    assert "none of their pins took part" in reason
    # Neither the stub's claim nor the derived verdict's is made.
    assert "each library cell was expanded" not in reason
    assert "derived from the expanded-cell compare" not in reason


def test_no_device_less_cell_derives_as_before():
    for ungraded in ([], None):
        block = _derive(ungraded_cells=ungraded)
        assert block["status"] == "match"
        assert block["reason"] == _derive()["reason"]


def test_device_less_cell_leaves_failed_disabled_and_unpaired_runs_untouched():
    stub = dict(FINFET_STUB)
    assert (
        _derive(status="mismatch", ungraded_cells=UNGRADED, power_connectivity=stub)
        is stub
    )
    stub = dict(FINFET_STUB)
    assert (
        _derive(
            power_connectivity_enabled=False,
            ungraded_cells=UNGRADED,
            power_connectivity=stub,
        )
        is stub
    )
    stub = dict(FINFET_STUB)
    assert (
        _derive(net_correspondence=[], ungraded_cells=UNGRADED, power_connectivity=stub)
        is stub
    )


_LIB_SPICE = (
    ".SUBCKT INV A Y VDD\nM0 Y A VDD VDD nmos\n.ENDS\n"
    ".SUBCKT MACRO VDD A\n.ENDS\n"
    ".SUBCKT FILL VDD VSS\n.ENDS\n"
    ".SUBCKT TIE VDD S\n.ENDS\n"
    ".SUBCKT NOPINS\n.ENDS\n"
    ".SUBCKT WRAP VDD A B\nX0 VDD A MACRO\n.ENDS\n"
    ".SUBCKT WRAPD VDD A B\nX1 A B VDD INV\n.ENDS\n"
    ".SUBCKT TOP VDD A B S\n"
    "X0 VDD A MACRO\nX1 VDD VSS FILL\nX2 VDD S TIE\n"
    "X3 VDD A B WRAP\nX4 VDD A B WRAPD\n.ENDS\n"
)


def _library(tmp_path):
    import klayout.db as kdb

    from klayout_tools.lvs import _reachable_circuits

    path = tmp_path / "lib.spice"
    path.write_text(_LIB_SPICE)
    netlist = kdb.Netlist()
    netlist.read(str(path), kdb.NetlistSpiceReader())
    return netlist, _reachable_circuits(netlist, "TOP", "reference")


def test_ungraded_cells_list_the_macro_and_its_wrapper_with_every_pin(tmp_path):
    netlist, reachable = _library(tmp_path)

    # The top comes first; it is the caller's to drop, its pins being the
    # compared ports.
    assert reachable[0].name == "TOP"
    assert ungraded_device_less_cells(reachable[1:], ["S"]) == [
        {"cell": "MACRO", "pins": ["VDD", "A"]},
        # No device of its own, and none through its only sub-call either.
        {"cell": "WRAP", "pins": ["VDD", "A", "B"]},
    ]
    assert ungraded_device_less_cells([netlist.circuit_by_name("NOPINS")], []) == []


def test_ungraded_cells_spare_rail_only_fillers_and_supply_named_pins(tmp_path):
    _, reachable = _library(tmp_path)

    # `FILL` is never listed, whatever the allowlist; `TIE`'s second pin is
    # graded only while the allowlist names it (case-insensitively).
    def listed(supplies):
        return [e["cell"] for e in ungraded_device_less_cells(reachable[1:], supplies)]

    assert listed(["s"]) == ["MACRO", "WRAP"]
    assert listed([]) == ["MACRO", "TIE", "WRAP"]
    assert listed(["vdd", "a", "b", "s"]) == []
