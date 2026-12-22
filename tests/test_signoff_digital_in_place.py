"""The item-7 opt-in ``require_digital_in_place`` (issue #10244): a
``mixed-signal`` block's analog item 7 grades ``met`` on a coupled ``klt
pex`` report -- one that declares the placed, switching digital block in its
own ``digital_in_place`` block -- and ``unmet`` / ``digital_not_in_place`` on
a passing report of the analog cell alone. A manifest that does not set the
opt-in grades exactly as before. Mirrors ``test_signoff_sdf_annotation.py``,
the other entry-level opt-in's file.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.cli.pex_text import _print_digital_in_place
from klayout_tools.pex_digital_in_place import DigitalInPlace, report_block
from klayout_tools.signoff import build_signoff, build_tier_report
from klayout_tools.signoff_details import _format_digital_in_place, _pex_citation_lines
from klayout_tools.signoff_pex_disclosure import (
    DIGITAL_IN_PLACE_OPTION,
    HINT_DIGITAL_IN_PLACE,
    REASON_DIGITAL_NOT_IN_PLACE,
    digital_in_place_block,
    digital_in_place_refusal,
)
from test_pex_runset_signoff import PEX_RUNSET_PASS_ENVELOPE
from test_signoff import (
    DRC_CLEAN_ENVELOPE,
    PEX_PASS_ENVELOPE,
    SIM_PASS_ENVELOPE,
    _manifest,
    _mixed_signal_manifest,
    _write,
)

SIGNOFF_DOC = Path(__file__).parent.parent / "docs" / "cli" / "signoff.md"

_OPTION = {DIGITAL_IN_PLACE_OPTION: True}

#: The block `klt pex --digital-in-place INV --digital-switch-source Vsw`
#: writes, in the shape `examples/signoff/digital-in-place/pex.json` carries.
_BLOCK = {
    "top": "MIXED_TOP",
    "cell": "INV",
    "instance_count": 1,
    "stimulus": {
        "sources": ["Vsw"],
        "cards": [
            {
                "testbench": 0,
                "source": "Vsw",
                "card": "Vsw A 0 PULSE(0 1.8 2n 0.5n 0.5n 40n 80n)",
            }
        ],
        "legs": ["schematic", "extracted"],
        "verification": "source_cards_only",
    },
    "boundary_paths": {
        "inter_block_coupling": {"modelled": True, "lateral": False, "scope": "c"},
        "shared_supply_ground": {
            "modelled": False,
            "distributed_rc": False,
            "scope": "r",
        },
        "substrate": {"modelled": False, "scope": "s", "dc_tie": None},
    },
}

_COUPLED = {
    **PEX_PASS_ENVELOPE,
    "testbenches": [{"request": "bench.json"}],
    "extraction": {"top": "MIXED_TOP"},
    "digital_in_place": _BLOCK,
}

_GAP7 = {
    "id": "digital_neighbour_switching",
    "gap": "the digital block is not placed in this stream",
}


def _item7(tmp_path, envelope, entry=None, **manifest):
    pex = _write(tmp_path, "pex.json", envelope)
    spec = {"file": pex, **(entry or {})}
    report = build_tier_report(_manifest(evidence={"7": spec}, **manifest))
    return next(i for i in report["items"] if i["id"] == 7)


# --- The opt-in grades the digital-in-place claim -------------------------- #


def test_opt_in_accepts_a_coupled_report_and_quotes_the_block(tmp_path):
    item = _item7(tmp_path, _COUPLED, _OPTION)

    assert (item["status"], item["reason"]) == ("met", None)
    assert item["citation"]["kind"] == "pex"
    assert item["citation"]["digital_in_place"] == _BLOCK
    assert "detail" not in item


def test_opt_in_refuses_an_analog_only_report(tmp_path):
    item = _item7(tmp_path, PEX_PASS_ENVELOPE, _OPTION)

    assert (item["status"], item["reason"]) == ("unmet", REASON_DIGITAL_NOT_IN_PLACE)
    assert item["citation"] is None
    assert item["detail"] == {"hint": HINT_DIGITAL_IN_PLACE}


@pytest.mark.parametrize(
    "block",
    [
        "placed",
        1,
        [],
        None,
        {"cell": "", "stimulus": _BLOCK["stimulus"]},
        {"cell": "INV"},
        {"cell": "INV", "stimulus": "Vsw"},
        {"cell": "INV", "stimulus": {"sources": [], "legs": ["extracted"]}},
        {"cell": "INV", "stimulus": {"sources": "Vsw", "legs": ["extracted"]}},
        {"cell": "INV", "stimulus": {"sources": ["Vsw"], "legs": "extracted"}},
        {"cell": "INV", "stimulus": {"sources": ["Vsw"], "legs": ["schematic"]}},
    ],
)
def test_opt_in_fails_closed_on_a_malformed_block(tmp_path, block):
    """An opt-in requirement never fails open: anything but a block naming
    a cell, a source, and the extracted leg reads as no statement."""
    assert digital_in_place_block({"digital_in_place": block}) is None
    envelope = {**PEX_PASS_ENVELOPE, "digital_in_place": block}
    assert _item7(tmp_path, envelope, _OPTION)["reason"] == REASON_DIGITAL_NOT_IN_PLACE


def _edited(**changes):
    return {**_BLOCK, **changes}


def _stimulus(**changes):
    return {**_BLOCK["stimulus"], **changes}


def _paths(name, **changes):
    paths = _BLOCK["boundary_paths"]
    return {**paths, name: {**paths[name], **changes}}


@pytest.mark.parametrize(
    "block",
    [
        _edited(instance_count=0),
        _edited(instance_count="many"),
        _edited(instance_count=True),
        _edited(top="SOME_OTHER_TOP"),
        _edited(top=None),
        {k: v for k, v in _BLOCK.items() if k != "boundary_paths"},
        _edited(boundary_paths="all"),
        _edited(boundary_paths={}),
        _edited(boundary_paths=_paths("substrate", modelled=True)),
        _edited(boundary_paths=_paths("substrate", modelled="no")),
        _edited(boundary_paths=_paths("shared_supply_ground", modelled=True)),
        _edited(boundary_paths=_paths("inter_block_coupling", modelled=1)),
        _edited(stimulus=_stimulus(verification="observed_toggling")),
        _edited(stimulus=_stimulus(verification=None)),
        _edited(stimulus=_stimulus(planned_legs=["schematic", "extracted"])),
        _edited(stimulus=_stimulus(sources=["Vsw", "Vsw"])),
        _edited(stimulus=_stimulus(sources=[5])),
    ],
)
def test_opt_in_refuses_a_block_klt_pex_could_not_have_written(tmp_path, block):
    """One field wrong in an otherwise well-formed block is enough."""
    envelope = {**_COUPLED, "digital_in_place": block}
    assert digital_in_place_block(envelope) is None
    assert _item7(tmp_path, envelope, _OPTION)["reason"] == REASON_DIGITAL_NOT_IN_PLACE


def test_opt_in_refuses_an_envelope_that_names_no_extracted_top(tmp_path):
    envelope = {**PEX_PASS_ENVELOPE, "digital_in_place": _BLOCK}

    assert _item7(tmp_path, envelope, _OPTION)["reason"] == REASON_DIGITAL_NOT_IN_PLACE


def test_the_producers_own_block_stands_as_the_claim():
    """The grader restates what `klt pex` writes; hold the two together."""
    block = report_block(
        DigitalInPlace(cell="INV", sources=("Vsw",)),
        top="MIXED_TOP",
        instance_count=1,
        cards=_BLOCK["stimulus"]["cards"],
        device_only_leg=False,
        lateral_coupling=False,
        distributed_rc=False,
    )
    envelope = {**_COUPLED, "digital_in_place": block}

    assert digital_in_place_block(envelope) == block


@pytest.mark.parametrize(
    "block",
    [
        _edited(boundary_paths="all"),
        _edited(boundary_paths={**_BLOCK["boundary_paths"], "substrate": "no"}),
        _edited(stimulus=["Vsw"]),
        _edited(stimulus=_stimulus(sources=5, legs=7, verification=["x"])),
    ],
)
@pytest.mark.parametrize("entry", [{}, _OPTION])
def test_text_output_survives_a_malformed_block(tmp_path, capsys, entry, block):
    """The citation quotes the block with or without the opt-in."""
    pex = _write(tmp_path, "pex.json", {**_COUPLED, "digital_in_place": block})
    manifest = _write(
        tmp_path, "m.json", _manifest(evidence={"7": {"file": pex, **entry}})
    )

    assert main(["signoff", "--manifest", manifest, "--format", "text"]) == 3
    assert "#7" in capsys.readouterr().out


def test_an_absent_key_is_no_statement_either(tmp_path):
    assert digital_in_place_block(PEX_PASS_ENVELOPE) is None
    assert digital_in_place_block({"digital_in_place": None}) is None


# --- Without the opt-in, nothing changes ----------------------------------- #


@pytest.mark.parametrize("entry", [{}, {DIGITAL_IN_PLACE_OPTION: False}])
def test_option_absent_or_false_grades_an_analog_only_report_as_before(tmp_path, entry):
    plain = _item7(tmp_path, PEX_PASS_ENVELOPE)
    opted_out = _item7(tmp_path, PEX_PASS_ENVELOPE, entry)

    assert (plain["status"], plain["reason"]) == ("met", None)
    assert json.dumps(opted_out, sort_keys=True) == json.dumps(plain, sort_keys=True)
    assert "digital_in_place" not in plain["citation"]


def test_without_the_opt_in_a_coupled_report_still_discloses_the_block(tmp_path):
    """Reported, never graded: the block rides the citation so a reader
    sees what the run covered, and `substrate: not modelled` with it."""
    item = _item7(tmp_path, _COUPLED)

    assert (item["status"], item["reason"]) == ("met", None)
    assert item["citation"]["digital_in_place"]["boundary_paths"]["substrate"] == {
        "modelled": False,
        "scope": "s",
        "dc_tie": None,
    }


# --- Ordering against the other item-7 refusals ---------------------------- #


def test_no_parasitics_outranks_the_opt_in(tmp_path):
    item = _item7(tmp_path, PEX_RUNSET_PASS_ENVELOPE, _OPTION)

    assert item["reason"] == "no_parasitics"


def test_wrong_kind_outranks_the_opt_in(tmp_path):
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_ENVELOPE)
    report = build_tier_report(_manifest(evidence={"7": {"file": drc, **_OPTION}}))

    assert next(i for i in report["items"] if i["id"] == 7)["reason"] == "wrong_kind"


def test_a_failing_report_keeps_its_own_reason(tmp_path):
    failing = {**_COUPLED, "status": "fail", "passed": 2, "failed": 1}

    assert _item7(tmp_path, failing, _OPTION)["reason"] == "check_failed"


def test_non_boolean_option_is_invalid_evidence(tmp_path):
    item = _item7(tmp_path, _COUPLED, {DIGITAL_IN_PLACE_OPTION: "true"})

    assert (item["status"], item["reason"]) == ("unmet", "invalid_evidence")


def test_option_is_a_no_op_on_other_items_and_kinds(tmp_path):
    sim = _write(tmp_path, "sim.json", SIM_PASS_ENVELOPE)
    report = build_tier_report(_manifest(evidence={"5": {"file": sim, **_OPTION}}))
    item = next(i for i in report["items"] if i["id"] == 5)

    assert (item["status"], item["reason"]) == ("met", None)
    assert digital_in_place_refusal({**_OPTION}, {"digital_in_place": "placed"}) == (
        REASON_DIGITAL_NOT_IN_PLACE
    )
    assert digital_in_place_refusal({}, {"digital_in_place": "placed"}) is None


# --- A declared gap still keeps item 7 unmet -------------------------------- #


def test_a_declared_gap_still_keeps_item_7_unmet_beside_a_coupled_report(tmp_path):
    """AC 4: the gap row is the manifest author's statement that the claim
    is not being made; a coupled report beside it does not retire the row,
    the author does."""
    pex = _write(tmp_path, "pex.json", _COUPLED)
    report = build_tier_report(
        _manifest(
            evidence={"7": {"file": pex, **_OPTION}},
            spec_rows={"7": [_GAP7]},
        )
    )
    item = next(i for i in report["items"] if i["id"] == 7)

    assert (item["status"], item["reason"]) == ("unmet", "partial_coverage")
    assert item["detail"]["declared_gaps"] == [_GAP7]
    assert [(g["status"], g["reason"]) for g in item["citations_graded"]] == [
        ("met", None)
    ]


def test_retiring_the_gap_row_leaves_the_coupled_report_met(tmp_path):
    pex = _write(tmp_path, "pex.json", _COUPLED)
    report = build_tier_report(_manifest(evidence={"7": {"file": pex, **_OPTION}}))
    item = next(i for i in report["items"] if i["id"] == 7)

    assert (item["status"], item["reason"]) == ("met", None)


# --- Per-cell lists, partitions, aggregation mode -------------------------- #


def test_a_per_cell_list_names_the_analog_only_member(tmp_path):
    coupled = _write(tmp_path, "coupled.json", _COUPLED)
    alone = _write(tmp_path, "alone.json", PEX_PASS_ENVELOPE)
    report = build_tier_report(
        _manifest(evidence={"7": [{"file": coupled}, {**_OPTION, "file": alone}]})
    )
    item = next(i for i in report["items"] if i["id"] == 7)

    assert item["reason"] == REASON_DIGITAL_NOT_IN_PLACE
    assert item["detail"]["failed_citations"] == [alone]


def test_opt_in_reaches_only_the_partition_it_is_cited_for(tmp_path):
    coupled = _write(tmp_path, "coupled.json", _COUPLED)
    alone = _write(tmp_path, "alone.json", PEX_PASS_ENVELOPE)
    report = build_tier_report(
        _mixed_signal_manifest(
            evidence={"7.analog": {"file": coupled, **_OPTION}, "7.digital": alone}
        )
    )
    by_partition = {i["partition"]: i for i in report["items"] if i["id"] == 7}

    assert (by_partition["analog"]["status"], by_partition["analog"]["reason"]) == (
        "met",
        None,
    )
    assert (by_partition["digital"]["status"], by_partition["digital"]["reason"]) == (
        "met",
        None,
    )


def test_aggregation_mode_quotes_the_block_on_the_check(tmp_path):
    coupled = _write(tmp_path, "coupled.json", _COUPLED)
    alone = _write(tmp_path, "alone.json", PEX_PASS_ENVELOPE)

    check = build_signoff([coupled])["checks"][0]
    assert check["passed"] is True
    assert check["detail"]["digital_in_place"] == _BLOCK
    assert "digital_in_place" not in build_signoff([alone])["checks"][0]["detail"]


# --- Text rendering -------------------------------------------------------- #


def test_citation_lines_put_digital_in_place_after_body_bias():
    lines = _pex_citation_lines(
        {
            "pex_extraction": {"engine": "klayout-runset", "parasitics_carried": True},
            "body_bias": {"status": "biased"},
            "digital_in_place": _BLOCK,
        }
    )

    assert [line.split(":")[0] for line in lines] == [
        "pex extraction",
        "body bias",
        "digital in place",
    ]
    assert _pex_citation_lines({"kind": "pex"}) == []


def test_digital_in_place_line_names_cell_sources_legs_and_each_path():
    line = _format_digital_in_place(_BLOCK)

    assert line == (
        "cell=INV x1  switched_by=Vsw  legs=schematic, extracted  "
        "(source_cards_only)  boundary_paths: "
        "inter_block_coupling=modelled(lateral=off)  "
        "shared_supply_ground=not_modelled(distributed_rc=off)  "
        "substrate=not_modelled"
    )


@pytest.mark.parametrize("reach", [False, True])
def test_pex_and_signoff_text_render_the_boundary_paths_alike(capsys, reach):
    block = report_block(
        DigitalInPlace(cell="INV", sources=("Vsw",)),
        top="MIXED_TOP",
        instance_count=1,
        cards=[],
        device_only_leg=False,
        lateral_coupling=reach,
        distributed_rc=reach,
    )

    _print_digital_in_place(block)

    printed = capsys.readouterr().out.splitlines()[1].strip()
    assert _format_digital_in_place(block).endswith(printed)
    assert ("lateral=critical_nets_only" in printed) is reach


def test_planned_legs_are_labelled_in_both_text_formats(capsys):
    stimulus = _stimulus(planned_legs=["schematic", "extracted"])
    del stimulus["legs"]
    block = _edited(stimulus=stimulus)
    _print_digital_in_place(block)
    assert "planned_legs=schematic,extracted" in capsys.readouterr().out
    assert "planned_legs=schematic, extracted" in _format_digital_in_place(block)


def test_a_malformed_line_never_claims_a_path_was_modelled():
    line = _format_digital_in_place({"cell": "INV", "boundary_paths": {"x": None}})

    assert "switched_by=unknown" in line and "(unverified)" in line
    assert line.endswith("boundary_paths: x=not_modelled")


def test_text_output_names_the_refusal_and_the_count(tmp_path, capsys):
    pex = _write(tmp_path, "pex.json", PEX_PASS_ENVELOPE)
    manifest = _write(
        tmp_path, "m.json", _manifest(evidence={"7": {"file": pex, **_OPTION}})
    )

    assert main(["signoff", "--manifest", manifest, "--format", "json"]) == 3
    report = json.loads(capsys.readouterr().out)
    assert report["unmet_reason_counts"][REASON_DIGITAL_NOT_IN_PLACE] == 1
    assert main(["signoff", "--manifest", manifest, "--format", "text"]) == 3
    assert f"reason: {REASON_DIGITAL_NOT_IN_PLACE}" in capsys.readouterr().out


def test_text_output_quotes_the_block_on_a_met_item(tmp_path, capsys):
    pex = _write(tmp_path, "pex.json", _COUPLED)
    manifest = _write(
        tmp_path, "m.json", _manifest(evidence={"7": {"file": pex, **_OPTION}})
    )

    assert main(["signoff", "--manifest", manifest, "--format", "text"]) == 3
    assert (
        f"digital in place: {_format_digital_in_place(_BLOCK)}"
        in capsys.readouterr().out
    )


# --- The documentation grades as documented -------------------------------- #


def test_documented_opt_in_grades_as_documented(tmp_path, monkeypatch):
    heading = "#### Item 7: a coupled run grades the digital-in-place claim"
    section = SIGNOFF_DOC.read_text(encoding="utf-8").split(heading, 1)[1]
    example = json.loads(section.split("```json\n", 1)[1].split("```", 1)[0])

    monkeypatch.chdir(tmp_path)
    (tmp_path / "pex").mkdir()
    (tmp_path / "pex" / "mixed.json").write_text(json.dumps(_COUPLED))
    (tmp_path / "pex" / "ota-alone.json").write_text(json.dumps(PEX_PASS_ENVELOPE))

    report = build_tier_report(example)
    by_key = {(i["id"], i["partition"]): i for i in report["items"]}
    assert (by_key[(7, "analog")]["status"], by_key[(7, "analog")]["reason"]) == (
        "met",
        None,
    )
    # The same opt-in on a report of the analog cell alone.
    alone = build_tier_report(
        {
            **example,
            "evidence": {
                "7.analog": {
                    **example["evidence"]["7.analog"],
                    "file": "pex/ota-alone.json",
                }
            },
        }
    )
    item = next(
        i for i in alone["items"] if i["id"] == 7 and i["partition"] == "analog"
    )
    assert (item["status"], item["reason"]) == ("unmet", REASON_DIGITAL_NOT_IN_PLACE)
