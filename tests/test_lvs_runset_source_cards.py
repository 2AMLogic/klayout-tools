"""``reference.source_cards`` on the ``klayout-runset`` engine (issue #9316).

A block whose reference carries an independent source card (a bias ``I``, a
supply ``V``) and whose devices only the PDK's own runset recognises had no
route: the curated engine could drop the card, the runset engine refused the
field. The runset engine now stages the same filter, ``"open"`` only: the
policy's cards leave the caller's text before top handling and device
conversion, the changed text takes the engine's work-dir copy, and each
removed card is disclosed exactly as the curated engine discloses it. This
module pins the staged text for both SPICE forms, the disclosures and their
coordinates, the verdict against a source-free control, the echo,
``--check``/``--rerun`` and the refusals; the shared validation and text
filter are ``tests/test_lvs_source_cards.py``'s.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import jsonschema
import klayout.db as kdb
import pytest

import lvs_tmp_repo
import test_lvs_klayout_runset as base
from helpers import lvs_runset_fixtures as fx
from klayout_tools import lvs, runset_launch
from klayout_tools.lvs import LvsError, check_lvs_report, rerun_lvs_report, run_lvs
from klayout_tools.lvs_source_cards import (
    CATEGORY_REFERENCE_SOURCE_CARD_APPLIED,
    SourceCard,
    apply_source_cards,
    parse_source_cards,
)
from test_lvs_klayout_runset_xschem_top import MINIMAL_ALIGN_DECK

fake_klayout = base.fake_klayout  # pytest collects the fixture by module-level name
tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by module-level name

#: The caller's reference directory: its name needs quoting in a SPICE string,
#: so a staged copy that resolved the include against any other directory --
#: or lost the quoting -- could not open it.
REF_DIR = "customer's ref"

#: A schematic-flow reference: a device the fake runset recognises, a bias
#: source with a continuation line, a supply source, and a relative include.
PLAIN_SPICE = """\
* bias and supply sources beside the device
.subckt TOP
.include lib/cells.sp
M1 c b a d NMOS L=0.2u W=0.4u
I1 a d dc 1m
+ ac 1
V1 e a 1.2
.ends TOP
"""

#: The same lines with the two source cards blanked out -- what a schematic
#: flow that emitted no sources would have written, and the control every
#: verdict below is compared against.
SOURCE_FREE_SPICE = PLAIN_SPICE.replace("I1 a d dc 1m\n+ ac 1\nV1 e a 1.2\n", "\n\n\n")

#: A schematic-flow (``subckt-call``) reference: a curated device call the
#: conversion turns into an ``NMOS`` card, the bias source, and a PDK inductor
#: call the deck's ``DEVICE_LIST`` leaves for the runset's own reader.
SUBCKT_CALL_SPICE = """\
* device call, bias source and a PDK inductor
.subckt TOP c b a d
.include lib/cells.sp
XM1 c b a d sky130_fd_pr__nfet_01v8 W=0.4u L=0.2u
I1 a d dc 1m
+ ac 1
XL1 e a inductor W=10u L=5u
.ends TOP
"""
SOURCE_FREE_SUBCKT_CALL = SUBCKT_CALL_SPICE.replace("I1 a d dc 1m\n+ ac 1\n", "\n\n")

_POLICY = {"I": "open", "V": "open"}

#: The two cards of :data:`PLAIN_SPICE`, as read off the caller's file.
_BIAS = SourceCard("I", "I1", ("a", "d"), "TOP", 5, "open")
_SUPPLY = SourceCard("V", "V1", ("e", "a"), "TOP", 7, "open")

_SCHEMA = json.loads(
    (
        Path(__file__).resolve().parents[1] / "docs/schemas/lvs-response.schema.json"
    ).read_text()
)


def _request(tmp_path: Path, text: str, *, policy=None, name="ref.sp", **reference):
    """A one-device runset request whose reference ``text`` sits in
    ``REF_DIR`` beside the include it names; ``policy`` is
    ``reference.source_cards`` and the reference echoes the caller's path."""
    gds = tmp_path / "l.gds"
    fx.make_gds(str(gds), 1)
    ref_dir = tmp_path / REF_DIR
    (ref_dir / "lib").mkdir(parents=True, exist_ok=True)
    (ref_dir / "lib" / "cells.sp").write_text("* included: nothing instantiated\n")
    deck = tmp_path / "pdk.lvs"
    deck.write_text('DEVICE_LIST = ["inductor".upcase]\n# runset\n')
    ref = ref_dir / name
    ref.write_text(text)
    if policy is not None:
        reference["source_cards"] = policy
    return {
        "engine": "klayout-runset",
        "layout": {"file": str(gds)},
        "reference": {"netlist": str(ref), **reference},
        "deck_file": str(deck),
    }


def _capture(request: dict) -> tuple[dict, dict]:
    """``(report, seen)`` with the reference the runset was handed."""
    seen: dict = {}
    real = runset_launch.run_runset

    def spy(**kw):
        seen["text"] = open(kw["reference"]).read()
        seen["path"] = kw["reference"]
        return real(**kw)

    runset_launch.run_runset = spy
    try:
        report = run_lvs(json.dumps(request))
    finally:
        runset_launch.run_runset = real
    return report, seen


def _disclosures(report: dict) -> list[dict]:
    return [
        m
        for m in report["mismatches"]
        if m["category"] == CATEGORY_REFERENCE_SOURCE_CARD_APPLIED
    ]


def _curated(*records: SourceCard) -> list[dict]:
    """What the curated engine discloses for the same removed ``open`` cards
    (it joins nothing for them, so no netlist is needed)."""
    return apply_source_cards(list(records), None)


def _relocated_include(ref: Path) -> str:
    """The ``.include`` line of the staged copy: the caller's path, quoted."""
    cells = str(ref.parent / "lib" / "cells.sp").replace("'", "\\'")
    return f".include '{cells}'"


def _assert_conforms_to_shipped_schema(report: dict) -> None:
    """``mismatches[]`` and ``reference_conversion`` against the shipped
    schema's own definitions (its top level requires the curated engine's
    fields, which a runset report does not carry)."""
    defs = {"$defs": _SCHEMA["$defs"]}
    for entry in report["mismatches"]:
        jsonschema.validate(entry, {**defs, "$ref": "#/$defs/mismatch"})
    jsonschema.validate(
        report["reference_conversion"],
        {
            **defs,
            "allOf": [_SCHEMA["properties"]["reference_conversion"]],
        },
    )


def _assert_verdict_is_the_controls(report: dict, control: dict, removed: int) -> None:
    """Everything the runset decided is the control's own; only the
    disclosures (warnings, so counted but never errors) tell them apart."""
    for key in (
        "status",
        "counts",
        "coverage",
        "device_census",
        "net_correspondence",
        "error_count",
        "category_error_counts",
    ):
        assert report[key] == control[key], key
    assert [m for m in report["mismatches"] if m not in _disclosures(report)] == (
        control["mismatches"]
    )
    assert _disclosures(control) == []
    assert report["mismatch_count"] == control["mismatch_count"] + removed
    assert report["category_counts"].get(CATEGORY_REFERENCE_SOURCE_CARD_APPLIED) == (
        removed
    )


# --------------------------------------------------------------------------- #
# Staging: what the runset is handed, for both SPICE forms
# --------------------------------------------------------------------------- #


def test_plain_element_runset_reads_a_filtered_copy_and_discloses_each_card(
    tmp_path, fake_klayout
):
    report, seen = _capture(
        _request(tmp_path, PLAIN_SPICE, policy={"i": "open", "V": "open"}, name="a.sp")
    )
    control, _ = _capture(_request(tmp_path, SOURCE_FREE_SPICE, name="b.sp"))

    # The runset read a work-dir copy of the source-free text, its relative
    # include resolved against the caller's directory -- never the file itself.
    original = tmp_path / REF_DIR / "a.sp"
    assert seen["path"] != str(original) and not seen["path"].startswith(str(tmp_path))
    assert seen["text"] == SOURCE_FREE_SPICE.replace(
        ".include lib/cells.sp", _relocated_include(original)
    )
    assert original.read_text() == PLAIN_SPICE
    assert report["reference"] == str(original)
    assert (
        report["environment"]["reference_sha256"]
        == hashlib.sha256(PLAIN_SPICE.encode()).hexdigest()
    )
    # The echo is the normalised policy; the letters were given in two cases.
    assert report["reference_conversion"] == {
        "form": "plain-element",
        "source_cards": _POLICY,
    }
    assert report["status"] == "match"
    # The curated engine's own disclosure, card for card, in file order.
    assert _disclosures(report) == _curated(_BIAS, _SUPPLY)
    assert all(
        m["severity"] == "warning" and m["side"] == "reference"
        for m in _disclosures(report)
    )
    assert [m["details"]["line"] for m in _disclosures(report)] == [5, 7]
    _assert_conforms_to_shipped_schema(report)
    _assert_verdict_is_the_controls(report, control, 2)


def test_subckt_call_filters_before_the_conversion_and_keeps_the_passthrough(
    tmp_path, fake_klayout
):
    converted = {
        "form": "subckt-call",
        "deck": "sky130",
        "device_map": {"sky130_fd_pr__nfet_01v8": "NMOS"},
    }
    report, seen = _capture(
        _request(
            tmp_path,
            SUBCKT_CALL_SPICE,
            policy={"I": "open"},
            name="a.sp",
            **converted,
        )
    )
    control, _ = _capture(
        _request(tmp_path, SOURCE_FREE_SUBCKT_CALL, name="b.sp", **converted)
    )

    # The conversion never saw the card; the curated call is a card, the PDK
    # inductor call is still the runset's own reader's to convert.
    assert "I1" not in seen["text"]
    assert "sky130_fd_pr__nfet_01v8" not in seen["text"]
    assert "XM1" not in seen["text"] and "NMOS" in seen["text"]
    assert "XL1 e a inductor W=10u L=5u" in seen["text"]
    original = tmp_path / REF_DIR / "a.sp"
    assert _relocated_include(original) in seen["text"]  # moved, not dropped
    assert original.read_text() == SUBCKT_CALL_SPICE
    assert report["reference_conversion"] == {
        **converted,
        "source_cards": {"I": "open"},
        "passthrough_callees": ["inductor"],
        "passthrough_cards": 1,
        "native_cards": False,
    }
    _assert_conforms_to_shipped_schema(report)
    assert _disclosures(report) == _curated(
        _BIAS
    )  # the caller's line 5, not the copy's
    _assert_verdict_is_the_controls(report, control, 1)


def test_unselected_cards_stay_and_the_include_resolves_for_a_read(tmp_path):
    """At the staging step itself: a source letter the policy does not name
    is left for the runset's reader exactly as written, the non-source cards
    are byte-identical, and KLayout opens the relocated include."""
    from klayout_tools.lvs_runset_reference import convert_reference

    request = _request(tmp_path, PLAIN_SPICE, policy={"I": "open"})
    work = tmp_path / "work"
    work.mkdir()

    def staged() -> str:
        return convert_reference(
            request["reference"]["netlist"], request, str(work), request["deck_file"]
        )

    lines = Path(staged()).read_text().split("\n")
    original = PLAIN_SPICE.split("\n")
    assert lines[4:6] == ["", ""]  # I1 and its continuation
    assert lines[6] == "V1 e a 1.2"  # not selected: kept
    assert lines[:2] + lines[7:] == original[:2] + original[7:]
    with pytest.raises(RuntimeError, match="Not a known element type: 'V'"):
        kdb.Netlist().read(staged(), kdb.NetlistSpiceReader())
    request["reference"]["source_cards"] = _POLICY
    netlist = kdb.Netlist()
    netlist.read(staged(), kdb.NetlistSpiceReader())
    top = netlist.circuit_by_name("TOP")
    assert [d.device_class().name for d in top.each_device()] == ["NMOS"]
    assert top.net_by_name("A") is not top.net_by_name("D")  # open joins nothing
    assert sorted(n.expanded_name() for n in top.each_net()) == ["A", "B", "C", "D"]


def test_disclosure_coordinates_survive_top_handling(tmp_path, fake_klayout):
    """A headerless ``.TOP`` reference is wrapped in a ``.subckt`` the caller
    never wrote, which moves every card down a line: the disclosure still
    names the caller's line, because the cards leave the original text
    before any top handling. A card outside every ``.subckt`` has no
    circuit, here as on the curated engine."""
    spice = (
        "* headerless implicit top\nM1 c b a d NMOS L=0.2u W=0.4u\n"
        "I1 a d dc 1m\n+ ac 1\n"
    )
    request = _request(tmp_path, spice, policy={"I": "open"}, top=".TOP")
    request["layout"]["top"] = "TOP"  # the wrap needs the layout's top name
    report, seen = _capture(request)
    assert seen["text"].startswith("* headerless implicit top\n.subckt TOP\n")
    assert "I1" not in seen["text"]
    assert _disclosures(report) == _curated(
        SourceCard("I", "I1", ("a", "d"), None, 3, "open")
    )
    assert (
        "of the reference's top level (line 3)"
        in _disclosures(report)[0]["description"]
    )


@pytest.mark.parametrize("comment", ["$ a comment line", "; a comment line"])
def test_full_line_comments_are_not_cards(tmp_path, fake_klayout, comment):
    """Issue #9747: ``tokenize`` reads a full-line ``$`` comment as no tokens
    and the filter indexed that empty list -- an ``IndexError`` out of the
    reference pre-pass, so no report and no error envelope. The ``;`` form
    only survived because ``;`` is no policy letter. Neither is a card: each
    stays in the staged text, inside the circuit and after ``.ends``, and the
    ``V`` card is removed and disclosed once, at the caller's line."""
    spice = SOURCE_FREE_SPICE.replace(
        ".ends TOP", f"V1 e a 1.2\n{comment}\n.ends TOP\n{comment}"
    )
    report, seen = _capture(_request(tmp_path, spice, policy={"V": "open"}))
    control, _ = _capture(_request(tmp_path, SOURCE_FREE_SPICE, name="b.sp"))

    assert seen["text"].split("\n")[7:] == ["", comment, ".ends TOP", comment, ""]
    assert _disclosures(report) == _curated(
        SourceCard("V", "V1", ("e", "a"), "TOP", 8, "open")
    )
    _assert_verdict_is_the_controls(report, control, 1)


# --------------------------------------------------------------------------- #
# Absent and no-hit policies keep the existing behaviour
# --------------------------------------------------------------------------- #


def test_without_a_policy_the_runset_reads_the_callers_file_unchanged(
    tmp_path, fake_klayout
):
    report, seen = _capture(_request(tmp_path, SOURCE_FREE_SPICE))
    assert seen["path"] == str(tmp_path / REF_DIR / "ref.sp")
    assert seen["text"] == SOURCE_FREE_SPICE
    assert report["status"] == "match"
    assert "reference_conversion" not in report
    assert _disclosures(report) == []


def test_a_policy_matching_no_card_is_echoed_with_no_disclosure_and_no_copy(
    tmp_path, fake_klayout
):
    report, seen = _capture(_request(tmp_path, SOURCE_FREE_SPICE, policy={"V": "open"}))
    assert seen["path"] == str(tmp_path / REF_DIR / "ref.sp")  # text unchanged
    assert report["status"] == "match"
    assert report["reference_conversion"] == {
        "form": "plain-element",
        "source_cards": {"V": "open"},
    }
    assert _disclosures(report) == []


# --------------------------------------------------------------------------- #
# Refusals, before the launch
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "policy",
    [[], "I", {}, {"E": "open"}, {"I": "dropped"}, {"I": "open", "i": "short"}],
)
def test_malformed_policies_fail_before_the_launch(tmp_path, fake_klayout, policy):
    with pytest.raises(LvsError, match="request.reference.source_cards"):
        run_lvs(json.dumps(_request(tmp_path, SOURCE_FREE_SPICE, policy=policy)))
    assert "cmd" not in fake_klayout  # the runset was never launched


@pytest.mark.parametrize("policy", [{"V": "short"}, {"I": "open", "V": "short"}])
def test_a_short_is_refused_naming_the_letter_and_the_route(tmp_path, policy):
    """Mixed open/short is refused for the ``short`` letter alone, and before
    the request's files are even checked."""
    request = _request(tmp_path, SOURCE_FREE_SPICE, policy=policy)
    request["deck_file"] = str(tmp_path / "missing.lvs")
    with pytest.raises(
        LvsError,
        match=r'"short" is not supported for \'V\' by engine \'klayout-runset\'',
    ) as info:
        run_lvs(json.dumps(request))
    assert "'I'" not in str(info.value).split("--")[0]
    assert "export an LVS reference that represents that connectivity" in str(
        info.value
    )


def test_policy_resolution_on_the_runset_engine():
    assert parse_source_cards({"i": "open"}, "plain-element", "klayout-runset") == {
        "I": "open"
    }
    assert parse_source_cards(None, "subckt-call", "klayout-runset") is None
    with pytest.raises(LvsError, match="only supported for engines 'klayout' and"):
        parse_source_cards({"I": "open"}, "plain-element", "netgen")
    with pytest.raises(LvsError, match='"gate-level-verilog" reference'):
        parse_source_cards({"I": "open"}, "gate-level-verilog", "klayout-runset")


# --------------------------------------------------------------------------- #
# --check / --rerun, and a real runset reading the staged copy
# --------------------------------------------------------------------------- #


def test_check_and_rerun_bind_the_original_file_and_replay_the_policy(
    tmp_path, fake_klayout
):
    report = run_lvs(
        json.dumps(_request(tmp_path, PLAIN_SPICE, policy=_POLICY, name="a.sp"))
    )
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(report))
    assert lvs._reconstruct_runset_request(report)["reference"]["source_cards"] == (
        _POLICY
    )
    assert check_lvs_report(str(committed))["status"] == "match"

    replay = rerun_lvs_report(str(committed))

    assert replay["status"] == "match", replay["drift"]
    assert replay["drift"] == []
    assert replay["fresh"]["reference_conversion"]["source_cards"] == _POLICY
    assert _disclosures(replay["fresh"]) == _curated(_BIAS, _SUPPLY)
    # Only the source's value changes: the compare never saw it, but the
    # digest of the original file -- which the report binds -- cannot match.
    reference = tmp_path / REF_DIR / "a.sp"
    reference.write_text(reference.read_text().replace("dc 1m", "dc 2m"))
    check = check_lvs_report(str(committed))
    assert check["status"] == "drifted"
    assert [c["field"] for c in check["checks"] if not c["match"]] == [
        "environment.reference_sha256"
    ]


def test_subckt_call_report_replays_its_policy_without_drift(tmp_path, fake_klayout):
    report = run_lvs(
        json.dumps(
            _request(
                tmp_path,
                SUBCKT_CALL_SPICE,
                policy={"I": "open"},
                form="subckt-call",
                deck="sky130",
                device_map={"sky130_fd_pr__nfet_01v8": "NMOS"},
            )
        )
    )
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(report))
    result = rerun_lvs_report(str(committed))
    assert result["status"] == "match", result["drift"]
    assert result["drift"] == []
    assert _disclosures(result["fresh"]) == _curated(_BIAS)


@pytest.mark.skipif(shutil.which("klayout") is None, reason="klayout binary absent")
def test_real_runset_reads_the_staged_spice(tmp_path):
    """The standalone application, running a deck that reads ``$schematic``
    with KLayout's own reader: the caller's file is rejected outright, the
    staged copy compares, devices and connectivity intact."""
    request = _request(tmp_path, PLAIN_SPICE, policy=_POLICY)
    Path(request["deck_file"]).write_text(MINIMAL_ALIGN_DECK)
    report = run_lvs(json.dumps(request))
    assert report["status"] == "match", report
    assert report["counts"]["devices"] == {"layout": 1, "reference": 1, "matched": 1}
    assert _disclosures(report) == _curated(_BIAS, _SUPPLY)

    request["reference"].pop("source_cards")
    with pytest.raises(LvsError, match="Not a known element type"):
        run_lvs(json.dumps(request))
