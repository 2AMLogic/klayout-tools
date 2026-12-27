"""`klt pex --digital-in-place`: the coupled post-layout run a `mixed-signal`
block's T1 item 7 analog claim needs (issue #10244).

Unit tests, no ngspice needed: the declaration refusals, the placement
check, the switching-source check and the report block. Through the entry
points and the committed example:
`tests/test_pex_digital_in_place_example.py`. The signoff side of the opt-in
is `tests/test_signoff_digital_in_place.py`; the merged runset route's
statement is `tests/test_pex_boundary_paths.py` and its end-to-end run
`tests/test_pex_digital_in_place_merged.py`.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools.extract_base import PARASITIC_MODEL_SCOPE
from klayout_tools.pex import PexError
from klayout_tools.pex_boundary_paths import merged_boundary_paths
from klayout_tools.pex_digital_in_place import (
    STIMULUS_VERIFICATION,
    DigitalInPlace,
    boundary_paths,
    extraction_top,
    placement_count,
    report_block,
    require_parasitics,
    switching_sources,
    validate_declaration,
)
from klayout_tools.pex_runset import PexRunset, refuse_unsupported

_DECL = DigitalInPlace(cell="DIGI", sources=("Vclk", "Vdata"))
_PULSE_CARD = "Vsw A 0 PULSE(0 1.8 2n 0.5n 0.5n 40n 80n)"


def _declaration(cell="DIGI", sources=("Vclk",), **overrides):
    kwargs = {
        "multi_top": False,
        "measure_command": None,
        "extract_only": False,
        **overrides,
    }
    return validate_declaration(cell, sources, **kwargs)


# --- The declaration ------------------------------------------------------- #


def test_no_declaration_is_none_and_the_report_block_is_null():
    assert _declaration(cell=None, sources=None) is None
    assert (
        report_block(
            None,
            top="T",
            instance_count=0,
            cards=None,
            device_only_leg=False,
            parasitics={},
        )
        is None
    )


@pytest.mark.parametrize(
    ("cell", "sources", "message"),
    [
        (None, ["Vclk"], "requires --digital-in-place"),
        ("DIGI", None, "requires --digital-switch-source"),
        ("DIGI", [], "requires --digital-switch-source"),
        ("  ", ["Vclk"], "requires --digital-in-place"),
        ("DIGI", ["Vclk", "  "], "empty source name"),
    ],
)
def test_half_a_declaration_is_refused(cell, sources, message):
    with pytest.raises(PexError, match=message):
        _declaration(cell=cell, sources=sources)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"multi_top": True}, "exactly one --top"),
        ({"measure_command": ["harness"]}, "--measure-command"),
        ({"extract_only": True}, "--extract-only"),
    ],
)
def test_modes_that_cannot_carry_the_run_are_refused(overrides, message):
    with pytest.raises(PexError, match=message):
        _declaration(**overrides)


def test_declaration_is_normalised_and_deduplicated_in_declaration_order():
    assert _declaration(
        sources=[" Vclk ", "vdata", "clk", "vCLK", "Vdata"]
    ) == DigitalInPlace(cell="DIGI", sources=("Vclk", "vdata"))


def test_runset_engine_refuses_the_declaration_by_name_on_a_plain_leg():
    with pytest.raises(PexError, match="--digital-in-place"):
        refuse_unsupported(
            object.__new__(PexRunset),
            device_only_leg=False,
            tie_nets=None,
            digital_in_place=True,
        )


def test_the_plain_leg_refusal_names_the_merged_route_as_the_one_that_carries_it():
    with pytest.raises(
        PexError, match=r"merged route \(--deck <curated> or --parasitics-file\)"
    ):
        refuse_unsupported(
            object.__new__(PexRunset),
            device_only_leg=False,
            tie_nets=None,
            digital_in_place=True,
        )


def test_the_merged_route_carries_the_declaration_and_still_refuses_the_rest():
    """``--deck <curated>`` attaches the curated parasitic network, so the
    declaration has something to disclose (issue #11089); the three options
    the merged writer cannot serve are refused on both shapes."""
    runset = object.__new__(PexRunset)
    refuse_unsupported(
        runset, device_only_leg=False, tie_nets=None, digital_in_place=True, merged=True
    )
    with pytest.raises(PexError) as refused:
        refuse_unsupported(
            runset,
            device_only_leg=True,
            tie_nets=[("a", "b")],
            digital_in_place=True,
            merged=True,
        )
    assert "cannot honour --device-only-leg, --tie-net -- " in str(refused.value)


# --- Placement: the cell must be under the extracted top ------------------- #


def _two_cell_layout(top_instances=1, *, reach_digi=True) -> kdb.Layout:
    layout = kdb.Layout()
    digi = layout.create_cell("DIGI")
    digi.shapes(layout.layer(67, 20)).insert(kdb.Box(0, 0, 100, 100))
    top = layout.create_cell("TOP")
    if reach_digi:
        top.insert(
            kdb.CellInstArray(
                digi.cell_index(),
                kdb.Trans(0, 0),
                kdb.Vector(200, 0),
                kdb.Vector(0, 0),
                top_instances,
                1,
            )
        )
    else:
        layout.create_cell("ORPHAN").insert(
            kdb.CellInstArray(digi.cell_index(), kdb.Trans(0, 0))
        )
    top.shapes(layout.layer(67, 20)).insert(kdb.Box(0, 0, 10, 10))
    return layout


@pytest.fixture
def two_cell_gds(tmp_path):
    def write(name, **kwargs):
        path = tmp_path / name
        _two_cell_layout(**kwargs).write(str(path))
        return str(path)

    return write


def test_placement_counts_every_array_element_under_the_top(two_cell_gds):
    assert placement_count(two_cell_gds("one.gds"), "TOP", _DECL) == 1
    assert placement_count(two_cell_gds("four.gds", top_instances=4), "TOP", _DECL) == 4
    assert placement_count(two_cell_gds("sole.gds"), None, _DECL) == 1


def test_placement_refuses_a_cell_the_top_does_not_instantiate(two_cell_gds):
    with pytest.raises(
        PexError, match="'DIGI' is not instantiated under top cell 'TOP'"
    ):
        placement_count(two_cell_gds("orphan.gds", reach_digi=False), "TOP", _DECL)


def test_placement_refuses_the_top_itself_and_an_absent_cell(two_cell_gds):
    path = two_cell_gds("c.gds")
    with pytest.raises(PexError, match="names the extracted top itself"):
        placement_count(path, "TOP", DigitalInPlace("TOP", ("Vclk",)))
    with pytest.raises(PexError, match="'NOWHERE' is not instantiated"):
        placement_count(path, "TOP", DigitalInPlace("NOWHERE", ("Vclk",)))


def test_placement_is_a_no_op_without_a_declaration(tmp_path):
    assert placement_count(str(tmp_path / "absent.gds"), None, None) == 0


# --- Switching sources: every bench, every source, time-varying ------------ #


def _bodies(tmp_path, *texts):
    paths = []
    for index, text in enumerate(texts):
        path = tmp_path / f"tb{index}.spice"
        path.write_text(text)
        paths.append((f"tb{index}.json", str(path)))
    return paths


_PULSE = "Vclk A 0 PULSE(0 1.8 2n 0.5n 0.5n 40n 80n)\n"
_PWL = "Vclk A 0 PWL(0 0 10n 1.8 20n 0)\n"


def test_switching_sources_quotes_each_card_in_testbench_order(tmp_path):
    bodies = _bodies(tmp_path, f"* title\n{_PULSE}Vdata B 0 DC 0\n", _PWL)

    found = switching_sources(DigitalInPlace("DIGI", ("Vclk",)), bodies)

    assert [(entry["testbench"], entry["source"]) for entry in found] == [
        (0, "Vclk"),
        (1, "Vclk"),
    ]
    assert [entry["card"] for entry in found] == [_PULSE.strip(), _PWL.strip()]


def test_switching_source_name_is_case_insensitive_and_may_omit_the_v(tmp_path):
    bodies = _bodies(tmp_path, _PULSE)
    assert (
        switching_sources(DigitalInPlace("D", ("clk",)), bodies)[0]["source"] == "clk"
    )
    assert (
        switching_sources(DigitalInPlace("D", ("VCLK",)), bodies)[0]["source"] == "VCLK"
    )


@pytest.mark.parametrize(
    "card",
    [
        "Vclk A 0 DC 1.8",
        "Vclk A 0 1.8",
        "Vclk A 0 SIN(0 1 1meg)",
        "Vclk A 0 AC 1",
        "Vclk A 0 DC 1.8 $ a PULSE( in a comment does not count",
        "Vclk A 0 DC 1.8 ; PWL( likewise",
        "Vclk A 0 DC {pulse_level}",
        "Vclk A 0 DC 1.8\n+ ; former PULSE(0 1)",
        "Vclk A 0 DC 1.8\n+  // PWL(0 0 1n 1)",
        "Vclk A 0 DC 1.8\n+  $former PULSE(0 1)",
        "Vclk A 0 DC 0;former PULSE(0 1)",
        "Vclk PULSE(0) 0 DC 1",
        "Vclk A 0 DC {my_PULSE(0)}",
    ],
)
def test_a_source_that_is_not_time_varying_is_refused(tmp_path, card):
    with pytest.raises(PexError, match="not a PULSE or PWL card -- a switching source"):
        switching_sources(
            DigitalInPlace("D", ("Vclk",)), _bodies(tmp_path, card + "\n")
        )


def test_the_refusal_names_what_the_card_carries(tmp_path):
    with pytest.raises(PexError, match="'tb0.json' drives it with 'DC'"):
        switching_sources(
            DigitalInPlace("D", ("Vclk",)), _bodies(tmp_path, "Vclk A 0 DC 1.8\n")
        )


def test_a_source_missing_from_any_testbench_is_refused(tmp_path):
    with pytest.raises(PexError, match="'tb1.json' has no V-source by that name"):
        switching_sources(
            DigitalInPlace("D", ("Vclk",)),
            _bodies(tmp_path, _PULSE, "Vdd VPWR 0 DC 1.8\n"),
        )


def test_continuation_lines_join_the_card_and_a_dut_is_not_a_source(tmp_path):
    bodies = _bodies(tmp_path, '.include "dut.spice"\nVclk A 0 PWL(\n+ 0 0 10n 1.8)\n')
    assert switching_sources(DigitalInPlace("D", ("Vclk",)), bodies)[0]["card"] == (
        "Vclk A 0 PWL( 0 0 10n 1.8)"
    )
    with pytest.raises(PexError, match="has no V-source"):
        switching_sources(DigitalInPlace("D", ("Vdd",)), bodies)


@pytest.mark.parametrize(
    "scope",
    [
        ".subckt unused A\n{}\n.ends",
        ".MaCrO unused A\n{}\n.EoM unused",
        ".lib unused\n{}\n.endl",
        ".control\n{}\n.endc",
    ],
)
def test_only_the_top_level_card_is_quoted(tmp_path, scope):
    body = scope.format("Vclk A 0 DC 0") + "\n" + _PULSE
    assert (
        switching_sources(DigitalInPlace("D", ("clk",)), _bodies(tmp_path, body))[0][
            "card"
        ]
        == _PULSE.strip()
    )


@pytest.mark.parametrize(
    "body", [_PULSE + _PWL, ".if(0)\n" + _PULSE + ".endif\n" + _PWL]
)
def test_duplicate_and_conditional_source_definitions_are_refused(tmp_path, body):
    with pytest.raises(PexError, match="once at unconditional top level"):
        switching_sources(DigitalInPlace("D", ("clk",)), _bodies(tmp_path, body))


def test_real_waveform_on_a_continuation_after_comments(tmp_path):
    body = (
        ".if (0)\nVunused A 0 DC 0\n.endif\nVclk A$1 0 DC 0 ; comment\n"
        "+ PWL (0 0\n+ 10n 1.8) ; end"
    )
    assert (
        switching_sources(DigitalInPlace("D", ("clk",)), _bodies(tmp_path, body))[0][
            "card"
        ]
        == "Vclk A$1 0 DC 0 PWL (0 0 10n 1.8)"
    )


def test_switching_sources_is_a_no_op_without_a_declaration():
    assert switching_sources(None, [("x", "/nonexistent")]) is None


# --- The report block ------------------------------------------------------ #


def test_report_block_states_placement_stimulus_and_boundary_paths():
    block = report_block(
        _DECL,
        top="MIXED_TOP",
        instance_count=2,
        cards=[{"testbench": 0, "source": "Vclk", "card": _PULSE.strip()}],
        device_only_leg=True,
        parasitics={
            "critical_nets": ["A"],
            "nets": [{"net": "A", "rc_model": "distributed"}],
            "lateral_coupling": "computed",
            "substrate_dc_tie": {"resistance_ohm": 1e12, "mode": "shunt"},
        },
    )

    assert (block["top"], block["cell"], block["instance_count"]) == (
        "MIXED_TOP",
        "DIGI",
        2,
    )
    assert block["stimulus"] == {
        "sources": ["Vclk", "Vdata"],
        "cards": [{"testbench": 0, "source": "Vclk", "card": _PULSE.strip()}],
        "legs": ["schematic", "extracted", "device-only"],
        "verification": STIMULUS_VERIFICATION,
    }
    paths = block["boundary_paths"]
    assert {name: entry["modelled"] for name, entry in paths.items()} == {
        "inter_block_coupling": True,
        "shared_supply_ground": False,
        "substrate": False,
    }
    assert paths["inter_block_coupling"]["lateral"] is True
    assert paths["shared_supply_ground"]["distributed_rc"] is True
    assert paths["substrate"]["dc_tie"] == {"resistance_ohm": 1e12, "mode": "shunt"}


def test_boundary_paths_quote_the_models_own_scope_statement():
    paths = boundary_paths(
        lateral_coupling=False, distributed_rc=False, substrate_dc_tie=None
    )

    assert paths["inter_block_coupling"]["scope"] == PARASITIC_MODEL_SCOPE["coupling"]
    assert paths["shared_supply_ground"]["scope"].startswith(
        PARASITIC_MODEL_SCOPE["resistance"]
    )
    assert paths["shared_supply_ground"]["scope"].endswith("not a power-grid solve")
    assert "share no impedance" in paths["shared_supply_ground"]["scope"]
    assert paths["substrate"]["dc_tie"] is None
    assert "no substrate network" in paths["substrate"]["scope"]
    # The floating common node is a real cross-block path in transient.
    assert "couples nets across the block boundary" in paths["substrate"]["scope"]


def test_extraction_top_is_echoed_only_for_a_declared_run():
    assert extraction_top(_DECL, "MIXED_TOP") == {"top": "MIXED_TOP"}
    assert extraction_top(None, "MIXED_TOP") == {}


@pytest.mark.parametrize(
    ("capability", "lateral"),
    [("computed", True), ("unmodelled", False)],
)
def test_a_selected_lumped_net_never_claims_a_ladder(capability, lateral):
    block = report_block(
        _DECL,
        top="MIXED_TOP",
        instance_count=1,
        cards=[],
        device_only_leg=False,
        parasitics={
            "critical_nets": ["A"],
            "nets": [{"net": "A", "rc_model": "lumped"}],
            "distributed_rc": True,
            "lateral_coupling": capability,
        },
    )
    paths = block["boundary_paths"]
    assert paths["inter_block_coupling"]["lateral"] is lateral
    assert paths["shared_supply_ground"]["distributed_rc"] is False


# --- The merged runset leg (issue #11089) ----------------------------------- #


def test_report_block_quotes_the_merged_statement_when_given_the_correspondence():
    """AC 1: given a merged leg's correspondence the block's boundary paths
    are that leg's own statement, whatever the curated inputs beside it."""
    correspondence = {"matched": [], "omitted_couplings": [], "attached_card_count": 3}
    block = report_block(
        _DECL,
        top="MIXED_TOP",
        instance_count=1,
        cards=[],
        device_only_leg=False,
        parasitics={
            "critical_nets": ["A"],
            "nets": [{"net": "A", "rc_model": "distributed"}],
            "lateral_coupling": "computed",
        },
        correspondence=correspondence,
    )

    assert block["boundary_paths"] == merged_boundary_paths(correspondence)
    assert block["boundary_paths"]["inter_block_coupling"]["lateral"] is False


def test_require_parasitics_refuses_only_a_declared_leg_that_attached_nothing():
    """AC 5: the refusal is the declared merged run's alone."""
    attached = {
        "unmatched_runset_nets": ["\\$7"],
        "disagreements": [],
        "attached_card_count": 3,
    }

    require_parasitics(
        None, {"net_correspondence": {**attached, "attached_card_count": 0}}
    )
    require_parasitics(_DECL, {"parasitics": {"model": "curated"}})
    require_parasitics(_DECL, {"engine": "klayout-runset"})  # a plain leg
    require_parasitics(_DECL, {"net_correspondence": attached})
    with pytest.raises(PexError, match="attached no parasitic card") as refused:
        require_parasitics(
            _DECL, {"net_correspondence": {**attached, "attached_card_count": 0}}
        )
    message = str(refused.value)
    assert message.startswith("--digital-in-place: the merged runset leg")
    assert "1 runset net(s) unmatched, 0 disagreement(s)" in message
    assert "re-run without --digital-in-place" in message
