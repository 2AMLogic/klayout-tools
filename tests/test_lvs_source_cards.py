"""``reference.source_cards`` for ``klt lvs`` (issue #9183).

A schematic-derived reference SPICE netlist carries independent source cards
(a bias ``I``, a supply ``V``) that have no layout counterpart, and KLayout's
``NetlistSpiceReader`` rejects each one outright. Before this issue such a
reference failed at the read -- exit 1, empty stdout, no report -- and the
only route was a hand-edited copy, which the committed report then bound
instead of the schematic flow's own file.

``request.reference.source_cards`` opts in per element letter. This module
pins what the reader accepts natively (so a KLayout upgrade is visible on
its own), the request validation, the text filter, and the connectivity each
treatment leaves in the parsed netlist. The compare, the report's disclosure
and digest, the CLI and ``--check``/``--rerun`` are pinned by the companion
``tests/test_lvs_source_cards_report.py`` (split for the per-file size
ratchet), which imports this module's fixtures; the ``klayout-runset`` engine's
staging is ``tests/test_lvs_runset_source_cards.py`` (issue #9316).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import klayout
import klayout.db as kdb
import pytest

import lvs_tmp_repo
import test_lvs as base
from klayout_tools.lvs import LvsError, read_reference_netlist, run_lvs
from klayout_tools.lvs_source_cards import (
    SourceCard,
    apply_source_cards,
    parse_source_cards,
    prepare_reference_text,
    strip_source_cards,
)

tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by module-level name

#: One well-formed card per element letter the issue probed.
_READER_CARDS = {
    "R": "R1 a b 1k",
    "C": "C1 a b 1p",
    "L": "L1 a b 1n",
    "D": "D1 a b dmod",
    "V": "V1 a b 1.2",
    "I": "I1 a b 1m",
    "E": "E1 a b c d 2",
    "G": "G1 a b c d 2",
    "F": "F1 a b vs 2",
    "H": "H1 a b vs 2",
    "K": "K1 l1 l2 0.9",
    "B": "B1 a b v=1",
}

#: What KLayout 0.30's ``NetlistSpiceReader`` reads natively (verified
#: against 0.30.13 and 0.30.14): the passives and the diode. Every source
#: letter is rejected, which is why ``reference.source_cards`` exists.
_READER_ACCEPTS = frozenset("RCLD")

#: The issue's reference, line for line: a comment, a three-pin subcircuit,
#: one resistor, and -- on line 4 -- optionally one source card.
_REPRO_REFERENCE = (
    "* one resistor, plus one optional source card\n"
    ".subckt dut a b p\n"
    "R1 a b 1k\n"
    "{card}"
    ".ends dut\n"
)

#: Two subcircuits each carrying a source card on the same node names, so a
#: net join made in the wrong one shows. ``I1`` has a continuation line.
_PAIR_REFERENCE = """\
* source cards on nodes each used elsewhere too
.subckt dut a b p
R1 a b 1k
R2 b p 2k
I1 p a dc 1m
+ ac 1
.ends dut
.subckt sibling a b p
R3 a b 3k
V1 p a 1.2
.ends sibling
"""

#: The ``dut`` of :data:`_PAIR_REFERENCE` with no source: its drawn layout.
_PAIR_LAYOUT = """\
.subckt dut a b p
R1 a b 1k
R2 b p 2k
.ends dut
"""

_PAIR_POLICY = {"I": "open", "V": "short"}

#: The records of :data:`_PAIR_REFERENCE` under :data:`_PAIR_POLICY`, in
#: file order: every name spelled as the file spells it, and ``line`` the
#: card's first physical line.
_PAIR_RECORDS = [
    SourceCard("I", "I1", ("p", "a"), "dut", 5, "open"),
    SourceCard("V", "V1", ("p", "a"), "sibling", 10, "short"),
]


def _write_repro_gds(path: Path) -> None:
    """The issue's design-free layout: a ``dut`` cell with two Metal1 wires
    labelled ``a`` and ``b`` (the script in the issue body)."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    metal1, label = layout.layer(10, 0), layout.layer(10, 25)
    top = layout.create_cell("dut")
    top.shapes(metal1).insert(kdb.DBox(0, 0, 2, 1))
    top.shapes(metal1).insert(kdb.DBox(4, 0, 6, 1))
    top.shapes(label).insert(kdb.Text("a", kdb.Trans(200, 200)))
    top.shapes(label).insert(kdb.Text("b", kdb.Trans(4200, 200)))
    layout.write(str(path))


def _dut_reference(card: str) -> str:
    """``dut`` with its two resistors and, on line 4, one optional card."""
    return f".subckt dut a b p\nR1 a b 1k\nR2 b p 2k\n{card}.ends dut\n"


def _request(
    tmp_path: Path,
    reference: str,
    *,
    source_cards: dict | None = None,
    layout: dict | None = None,
    name: str = "request",
) -> str:
    """A pre-extracted-netlist request comparing ``dut`` against
    ``reference``, with the optional ``reference.source_cards`` policy."""
    reference_path = base._write(tmp_path / f"{name}_ref.spice", reference)
    spec: dict = {"netlist": reference_path, "top": "dut"}
    if source_cards is not None:
        spec["source_cards"] = source_cards
    request = {
        "layout": layout
        or {
            "netlist": base._write(tmp_path / f"{name}_layout.spice", _PAIR_LAYOUT),
            "top": "dut",
        },
        "reference": spec,
    }
    return base._write_request(tmp_path / f"{name}.json", request)


def _read(tmp_path: Path, text: str, policy, **kwargs) -> tuple[str, kdb.Netlist]:
    path = base._write(tmp_path / "read.spice", text)
    return path, read_reference_netlist(path, source_cards=policy, **kwargs)


# --------------------------------------------------------------------------- #
# What the reader accepts natively, without the opt-in
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("letter", sorted(_READER_CARDS))
def test_netlist_spice_reader_element_support_is_pinned(letter, tmp_path):
    """The issue's reader-level matrix, pinned letter by letter and
    independently of the opt-in: ``R``/``C``/``L``/``D`` read, every source
    letter is rejected with ``Not a known element type``. A KLayout release
    that changes either half fails here by name, so the capability table in
    ``docs/cli/lvs.md`` is re-verified rather than silently going stale."""
    path = base._write(
        tmp_path / "probe.spice",
        f".subckt probe a b c d\n{_READER_CARDS[letter]}\n.ends probe\n",
    )
    netlist = kdb.Netlist()
    try:
        netlist.read(path, kdb.NetlistSpiceReader())
    except RuntimeError as exc:
        assert letter not in _READER_ACCEPTS, (
            f"KLayout {klayout.__version__} no longer reads the {letter} card: {exc}"
        )
        assert "Not a known element type" in str(exc)
    else:
        assert letter in _READER_ACCEPTS, (
            f"KLayout {klayout.__version__} now reads the {letter} card natively; "
            "re-verify reference.source_cards and the reader table in "
            'docs/cli/lvs.md, "reference.source_cards" (issue #9183)'
        )
        assert sum(1 for _ in netlist.circuit_by_name("PROBE").each_device()) == 1


# --------------------------------------------------------------------------- #
# Request validation
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "value",
    [
        [],
        "I",
        1,
        True,
        {},
        {"E": "open"},
        {"G": "short"},
        {"F": "open"},
        {"H": "open"},
        {"K": "short"},
        {"B": "open"},
        {"I": "dropped"},
        {"V": "OPEN"},
        {"I": None},
        {1: "open"},
        # One letter spelled in two cases with different actions: the second
        # must not silently win (above all not a "short").
        {"I": "open", "i": "short"},
    ],
)
def test_malformed_source_cards_are_request_errors(value):
    """A non-object, an empty object, a letter that is not an independent
    source, or a value that is neither ``"open"`` nor ``"short"`` is an
    application error naming the field -- never a silent no-op."""
    with pytest.raises(LvsError, match="request.reference.source_cards"):
        parse_source_cards(value, "plain-element", "klayout")


def test_source_cards_are_absent_when_omitted_and_normalised_when_given():
    """``null``/absent is no policy. Letters are normalised to upper case, so
    two spellings of one policy echo and replay identically."""
    assert parse_source_cards(None, "plain-element", "klayout") is None
    assert parse_source_cards(
        {"i": "open", "V": "short"}, "plain-element", "klayout"
    ) == {"I": "open", "V": "short"}
    assert parse_source_cards({"V": "short"}, "subckt-call", "klayout") == {
        "V": "short"
    }


def test_one_letter_spelled_twice_with_the_same_action_is_one_entry():
    """A repeated spelling of one letter with one action is that letter's
    policy -- only disagreeing spellings are an error."""
    assert parse_source_cards(
        {"I": "short", "i": "short"}, "plain-element", "klayout"
    ) == {"I": "short"}
    with pytest.raises(LvsError, match="names 'I' twice with different actions"):
        parse_source_cards({"i": "short", "I": "open"}, "plain-element", "klayout")


def test_source_cards_are_rejected_on_the_netgen_engine_and_gate_level_form():
    """The opt-in filters the reference ``klt lvs`` stages before its own
    compare: it has no meaning for the netgen engine, nor for a Verilog
    reference, and saying so beats ignoring it."""
    with pytest.raises(LvsError, match="only supported for engines 'klayout'"):
        parse_source_cards({"I": "open"}, "plain-element", "netgen")
    with pytest.raises(LvsError, match='"gate-level-verilog" reference'):
        parse_source_cards({"I": "open"}, "gate-level-verilog", "klayout")


def test_source_cards_are_rejected_before_the_engine_runs(tmp_path):
    """Through ``run_lvs`` both boundaries fire before any compare: netgen at
    request parse; ``klayout-runset`` by its request guard, which passes an
    ``"open"`` policy on (issue #9316) and refuses a ``"short"`` first."""
    request_path = _request(tmp_path, _dut_reference(""), source_cards={"I": "short"})
    request = json.loads(Path(request_path).read_text())
    request["engine"] = "netgen"
    with pytest.raises(LvsError, match="only supported for engines 'klayout' and"):
        run_lvs(json.dumps(request))

    request["engine"] = "klayout-runset"
    request["layout"] = {"file": str(tmp_path / "dut.gds")}
    with pytest.raises(LvsError, match=r'"short" is not supported for \'I\''):
        run_lvs(json.dumps(request))
    request["reference"]["source_cards"] = {"I": "open"}
    with pytest.raises(LvsError, match="requires deck_file"):  # past the guard
        run_lvs(json.dumps(request))


# --------------------------------------------------------------------------- #
# The text filter
# --------------------------------------------------------------------------- #


def test_strip_source_cards_records_each_card_and_keeps_every_other_line():
    """Each selected card is recorded before anything reads it -- instance,
    ordered nodes, owning circuit, one-based line -- and its whole logical
    line (the ``+`` continuation included) becomes empty lines, so every
    surviving card keeps the line number the reader reports for it."""
    stripped, records = strip_source_cards(_PAIR_REFERENCE, _PAIR_POLICY, "ref.spice")

    assert records == _PAIR_RECORDS
    before = _PAIR_REFERENCE.split("\n")
    after = stripped.split("\n")
    assert len(after) == len(before)
    removed = {4, 5, 9}
    assert all(after[i] == "" for i in removed)
    assert all(after[i] == before[i] for i in range(len(before)) if i not in removed)


def test_strip_source_cards_matches_letters_in_any_case_and_leaves_the_rest():
    """A lower-case card is matched (its instance name kept as written), a
    card outside every ``.subckt`` belongs to the top level, and a source
    letter the policy does not name is left for the reader."""
    stripped, records = strip_source_cards(
        "i1 p a 1m\nE1 a b c d 2\nv1 a b 1.2\n", _PAIR_POLICY, "ref.spice"
    )

    assert records == [
        SourceCard("I", "i1", ("p", "a"), None, 1, "open"),
        SourceCard("V", "v1", ("a", "b"), None, 3, "short"),
    ]
    assert stripped.split("\n")[1] == "E1 a b c d 2"


def test_strip_source_cards_with_no_selected_card_is_the_identity():
    """A letter the reference simply does not use filters nothing: the text
    comes back as the same object and nothing is disclosed."""
    assert strip_source_cards(_PAIR_LAYOUT, _PAIR_POLICY, "ref.spice") == (
        _PAIR_LAYOUT,
        [],
    )


def test_strip_source_cards_refuses_a_selected_card_with_fewer_than_two_nodes():
    """An independent source has two nodes; a selected card naming fewer is
    not something the policy can treat, so it is an error naming the card
    and its line."""
    with pytest.raises(
        LvsError, match=r"card 'I1' at ref.spice, line 2 names fewer than two nodes"
    ):
        strip_source_cards("* c\nI1 p\n", {"I": "open"}, "ref.spice")


# --------------------------------------------------------------------------- #
# The parsed netlist
# --------------------------------------------------------------------------- #


def _net_names(circuit) -> list[str]:
    return sorted(net.expanded_name() for net in circuit.each_net())


def test_open_leaves_two_nets_and_short_joins_only_in_the_owning_circuit(tmp_path):
    """The connectivity of the parsed reference, circuit by circuit: the
    ``I`` card's ``p`` and ``a`` stay two nets in ``dut``, the ``V`` card's
    are one net in ``sibling``, and ``sibling``'s join never reaches the
    same-named nodes of ``dut``."""
    records: list[SourceCard] = []
    _, netlist = _read(
        tmp_path, _PAIR_REFERENCE, _PAIR_POLICY, source_card_records=records
    )

    assert records == _PAIR_RECORDS
    apply_source_cards(records, netlist)
    dut, sibling = netlist.circuit_by_name("DUT"), netlist.circuit_by_name("SIBLING")
    assert dut.net_by_name("A") is not dut.net_by_name("P")
    assert _net_names(dut) == ["A", "B", "P"]
    assert sibling.net_by_name("A") is sibling.net_by_name("P")
    assert _net_names(sibling) == ["A,P", "B"]
    # The continuation line went with the card; every other device survived.
    assert sum(1 for _ in dut.each_device()) == 2
    assert sum(1 for _ in sibling.each_device()) == 1


def test_a_top_level_short_joins_the_nets_of_the_top_level_circuit(tmp_path):
    records: list[SourceCard] = []
    _, netlist = _read(
        tmp_path, "V1 a b 1.2\nR1 a b 1k\n", {"V": "short"}, source_card_records=records
    )

    assert records == [SourceCard("V", "V1", ("a", "b"), None, 1, "short")]
    (entry,) = apply_source_cards(records, netlist)
    assert entry["details"]["joined"] is True
    top = netlist.circuit_by_name(".TOP")
    assert top.net_by_name("A") is top.net_by_name("B")


@pytest.mark.parametrize(
    ("card", "letter"), [("I1 p a 1m\n", "I"), ("V1 p a 1.2\n", "V")]
)
def test_without_the_opt_in_the_read_fails_naming_it(tmp_path, card, letter):
    """The issue's original failure, kept: the reader rejects the card and
    the message now names the remedy and the card's own line."""
    with pytest.raises(LvsError, match="reference.source_cards") as info:
        _read(tmp_path, _REPRO_REFERENCE.format(card=card), None)

    assert f"Not a known element type: '{letter}'" in str(info.value)
    assert "line 4" in str(info.value)


def test_selecting_one_letter_still_fails_on_the_other(tmp_path):
    """Omitting a letter preserves the reader's behaviour for it -- and the
    line number it reports is the original file's, because the removed
    card's lines were blanked rather than deleted."""
    with pytest.raises(LvsError, match="Not a known element type: 'V'") as info:
        _read(tmp_path, _PAIR_REFERENCE, {"I": "open"})

    assert "line 10" in str(info.value)


def test_an_unrelated_parser_error_keeps_its_own_diagnostic(tmp_path):
    """The valueless foundry resistor keeps its ``subckt-call`` hint, and
    the source-card hint is not added to a diagnostic it does not explain."""
    reference = ".subckt dut a b p\nR1 a b res_model W=1 L=1\nI1 p a 1m\n.ends dut\n"
    with pytest.raises(LvsError, match='reference.form: "subckt-call"') as info:
        _read(tmp_path, reference, {"I": "open"})

    assert "reference.source_cards" not in str(info.value)


def test_a_selected_card_inside_an_included_file_is_named(tmp_path):
    """The policy filters the top-level reference file only. A selected card
    that survives it is therefore in a file an ``.include`` pulls in, and
    the message says so instead of repeating the remedy."""
    base._write(tmp_path / "sources.spice", "I1 a b 1m\n")
    reference = ".include sources.spice\n.subckt dut a b p\nR1 a b 1k\n.ends dut\n"
    with pytest.raises(LvsError, match="already selects 'I'") as info:
        _read(tmp_path, reference, {"I": "open"})

    assert "sources.spice" in str(info.value)
    assert "hint:" not in str(info.value)


# --------------------------------------------------------------------------- #
# The read's text pre-pass
# --------------------------------------------------------------------------- #


def test_prepare_reference_text_reads_a_temp_copy_and_leaves_the_file(tmp_path):
    """A plain-element reference whose card was removed is read from a temp
    copy holding the filtered text; the caller's file stays as written."""
    path = base._write(tmp_path / "ref.spice", _dut_reference("I1 p a 1m\n"))
    original = Path(path).read_text()
    records: list[SourceCard] = []

    text, read_path, tmp = prepare_reference_text(
        original, path, "plain-element", {"I": "open"}, records
    )

    assert records == [SourceCard("I", "I1", ("p", "a"), "dut", 4, "open")]
    assert read_path == tmp and read_path != path
    assert "I1" not in text
    assert Path(read_path).read_text() == text
    os.remove(read_path)  # the read's own `finally` removes it in practice
    assert Path(path).read_text() == original


def test_prepare_reference_text_without_a_policy_is_the_include_quoting():
    """No policy: the pre-pass is exactly the ``.include`` quoting that ran
    before the issue -- here a no-op returning the caller's own path."""
    assert prepare_reference_text(
        _PAIR_REFERENCE, "ref.spice", "plain-element", None, None
    ) == (_PAIR_REFERENCE, "ref.spice", None)
    # A `subckt-call` reference hands its text to the converter, which writes
    # its own file: the cards are gone from the text, and no temp file here.
    records: list[SourceCard] = []
    prepared = prepare_reference_text(
        _PAIR_REFERENCE, "ref.spice", "subckt-call", _PAIR_POLICY, records
    )

    assert prepared == (
        strip_source_cards(_PAIR_REFERENCE, _PAIR_POLICY, "ref.spice")[0],
        "ref.spice",
        None,
    )
    assert records == _PAIR_RECORDS


def test_source_cards_compose_with_include_quoting(tmp_path):
    """Issue #4605's ``.include`` quoting and the source-card removal are one
    pre-pass on the same text: a reference needing both reads with its
    include resolved and its card gone, and the file on disk is untouched."""
    inc_dir = tmp_path / "a-b"
    inc_dir.mkdir()
    (inc_dir / "c.spice").write_text(".subckt foo a b\nR1 a b 1k\n.ends\n")
    path = base._write(
        tmp_path / "ref.spice",
        f".include {inc_dir / 'c.spice'}\n.subckt t a b\nI1 a b 1m\nR1 a b 2k\n.ends\n",
    )
    original = Path(path).read_text()
    records: list[SourceCard] = []

    netlist = read_reference_netlist(
        path, source_cards={"I": "open"}, source_card_records=records
    )

    assert Path(path).read_text() == original
    assert records == [SourceCard("I", "I1", ("a", "b"), "t", 3, "open")]
    assert {"FOO", "T"} <= {c.name for c in netlist.each_circuit()}
    assert sum(1 for _ in netlist.circuit_by_name("T").each_device()) == 1


def test_prepare_reference_text_leaves_a_verilog_reference_alone(tmp_path):
    """A Verilog reference carries no SPICE source cards, so the policy never
    filters its text (the CLI rejects the combination with the request)."""
    text = "module dut (input wire a, output wire b);\nendmodule\n"
    path = base._write(tmp_path / "ref.v", text)

    assert prepare_reference_text(
        text, path, "gate-level-verilog", {"I": "open"}, []
    ) == (text, path, None)
