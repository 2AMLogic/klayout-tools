"""``klt drc --deck-define NAME=VALUE``: the deck rewrite itself (issue #11721).

``--deck-var`` reaches only ``-rd`` globals, so a deck that hard-codes its
section switches as Ruby constants -- sky130A's ``sky130A.lydrc`` ships
``FEOL = false`` -- could not be run with that section on without a
hand-edited copy. :mod:`klayout_tools.drc_deck_define` derives the copy from
the installed deck's own text. These tests pin the rewrite without a
``klayout`` binary: what is accepted, every refusal, that the derived bytes
differ from the source by exactly the one literal, and the provenance block.
The CLI paths around it are ``tests/test_drc_deck_define_cli.py``.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from klayout_tools.drc import DrcError
from klayout_tools.drc_deck_define import (
    DeckDefineChange,
    derive_deck,
    plan_defines,
    record_defines,
    validate_deck_defines,
    validated_defines,
)
from klayout_tools.drc_rerun_replay import recorded_deck_defines

FEOL_DECK = """\
# sky130A-shaped deck: section switches are constants, not -rd globals
AL    = true  # do not change
backend_flow = AL

# enable / disable rule groups
FEOL    = false # front-end-of-line checks
BEOL    = true # back-end-of-line checks
OFFGRID = true # manufacturing grid/angle checks

if FEOL
  hvi.isolated(0.7, euclidian).output("hvi.2", "min. hvi spacing")
end
# FEOL    = false # a commented-out copy of the switch
  # FEOL = false # an indented one
logger.info("FEOL = false #{" + "not an assignment"}")
x = FEOL == false
y = FEOL != true
"""

#: sky130A_mr.drc's shape: the switch is set in both branches of an ``if``.
TWO_BRANCH_DECK = """\
if $feol == "0" || $feol == "false"
    FEOL = false
else
    FEOL = true # front-end-of-line checks
end
"""


def _deck(tmp_path: Path, text: str, name: str = "sky130A.lydrc") -> str:
    path = tmp_path / "decks" / name
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    return str(path)


def _scratch(tmp_path: Path) -> str:
    work_dir = tmp_path / "scratch"
    work_dir.mkdir()
    return str(work_dir)


def test_values_are_normalised_to_ruby_booleans():
    assert validated_defines({"FEOL": "TRUE", "beol": " False "}) == {
        "FEOL": "true",
        "beol": "false",
    }
    assert validated_defines(None) == {}


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        ({"FEOL": "1"}, "VALUE must be true or false"),
        ({"FEOL": "yes"}, "VALUE must be true or false"),
        ({"FEOL": ""}, "VALUE must be true or false"),
        ({"A-B": "true"}, "NAME must be a Ruby identifier"),
        ({"A::B": "true"}, "NAME must be a Ruby identifier"),
        ({"": "true"}, "NAME must be a Ruby identifier"),
    ],
)
def test_a_non_boolean_value_or_non_identifier_name_is_refused(entry, expected):
    with pytest.raises(DrcError, match=expected):
        validated_defines(entry)


def test_each_switch_is_planned_once_with_its_line(tmp_path):
    deck = _deck(tmp_path, FEOL_DECK)

    text, changes = plan_defines(
        deck, {"FEOL": "true", "OFFGRID": "false", "AL": "false"}
    )

    assert text == FEOL_DECK
    assert changes == [
        DeckDefineChange("AL", "true", "false", 2),
        DeckDefineChange("FEOL", "false", "true", 6),
        DeckDefineChange("OFFGRID", "true", "false", 8),
    ]


def test_derived_bytes_differ_from_the_source_by_exactly_the_literals(tmp_path):
    deck = _deck(tmp_path, FEOL_DECK)
    source = Path(deck).read_bytes()
    work_dir = _scratch(tmp_path)

    derived = derive_deck(deck, {"FEOL": "true", "BEOL": "false"}, work_dir)

    assert derived.source == deck
    assert derived.path == str(Path(work_dir) / "sky130A.lydrc")
    # Only the live switches move: the commented-out `FEOL    = false` below
    # `end` stays as written.
    expected = source.replace(b"FEOL    = false", b"FEOL    = true", 1).replace(
        b"BEOL    = true", b"BEOL    = false"
    )
    assert Path(derived.path).read_bytes() == expected
    assert Path(deck).read_bytes() == source
    assert derived.changes == (
        DeckDefineChange("FEOL", "false", "true", 6),
        DeckDefineChange("BEOL", "true", "false", 7),
    )
    assert derived.source_content_hash != derived.launched_content_hash
    assert derived.launched_content_hash.startswith("sha256:")


def test_an_override_to_the_current_value_derives_identical_bytes(tmp_path):
    deck = _deck(tmp_path, FEOL_DECK)

    derived = derive_deck(deck, {"BEOL": "true"}, _scratch(tmp_path))

    assert derived.source_content_hash == derived.launched_content_hash
    assert Path(derived.path).read_bytes() == Path(deck).read_bytes()
    assert derived.changes == (DeckDefineChange("BEOL", "true", "true", 7),)


def test_without_defines_nothing_is_read_or_written(tmp_path):
    """No ``--deck-define``: the launched deck is the installed one, and the
    deck's own text is never opened."""
    work_dir = _scratch(tmp_path)
    missing = str(tmp_path / "decks" / "absent.drc")

    derived = derive_deck(missing, None, work_dir)

    assert derived.path == missing == derived.source
    assert derived.changes == ()
    assert list(Path(work_dir).iterdir()) == []


def test_a_name_assigned_in_both_branches_of_an_if_is_refused(tmp_path):
    """The ready case the issue names: ``sky130A_mr.drc`` assigns ``FEOL`` in
    both branches, so there is no single line to rewrite."""
    deck = _deck(tmp_path, TWO_BRANCH_DECK, "sky130A_mr.drc")

    with pytest.raises(DrcError) as excinfo:
        validate_deck_defines(deck, {"FEOL": "true"})

    message = str(excinfo.value)
    assert (
        "--deck-define FEOL=true: sky130A_mr.drc assigns FEOL as a boolean "
        "constant 2 times (lines 2, 4)" in message
    )
    assert "needs exactly one assignment" in message
    assert "--deck-var" in message


def test_a_name_the_deck_assigns_nowhere_is_refused(tmp_path):
    deck = _deck(tmp_path, FEOL_DECK)

    with pytest.raises(DrcError) as excinfo:
        validate_deck_defines(deck, {"NOPE": "true"})

    message = str(excinfo.value)
    assert "--deck-define NOPE=true: sky130A.lydrc assigns NOPE nowhere" in message
    assert "adds none" in message


def test_a_name_assigned_something_other_than_a_boolean_is_refused(tmp_path):
    deck = _deck(tmp_path, FEOL_DECK)

    with pytest.raises(DrcError) as excinfo:
        validate_deck_defines(deck, {"backend_flow": "true"})

    message = str(excinfo.value)
    assert (
        "--deck-define backend_flow=true: sky130A.lydrc assigns backend_flow "
        "at line(s) 3" in message
    )
    assert "not as a lone boolean constant" in message


@pytest.mark.parametrize(
    "line",
    [
        "SW = true && other",
        "SW = false || other",
        "SW = false; other",
        "SW = falsey",
        "SW = truely",
        "SW == false",
        "SW = TRUE",
        "SW = False",
    ],
)
def test_a_literal_that_does_not_end_the_statement_is_not_a_switch(tmp_path, line):
    """Only a lone, lower-case Ruby boolean literal is rewritten: ``SW = false
    || other`` depends on ``other`` and must not become ``SW = true ||
    other``; ``TRUE`` is a Ruby constant lookup, not a literal; ``SW ==
    false`` is no assignment at all."""
    deck = _deck(tmp_path, f"{line}\n")

    with pytest.raises(DrcError, match="--deck-define SW=true: .*assigns SW"):
        validate_deck_defines(deck, {"SW": "true"})


@pytest.mark.parametrize(
    "line",
    [
        "SW\t=\tfalse",
        "SW=false",
        "SW = false#comment",
        "SW = false   \t",
    ],
)
def test_every_spacing_of_the_literal_is_a_switch(tmp_path, line):
    deck = _deck(tmp_path, f"{line}\n")

    derived = derive_deck(deck, {"SW": "true"}, _scratch(tmp_path))

    assert derived.changes[0].from_value == "false"
    assert Path(derived.path).read_text().split("#")[0].strip().endswith("true")


def test_a_namespaced_constant_is_not_the_name(tmp_path):
    deck = _deck(tmp_path, "DRC::SW = false\nSW = false\n")

    derived = derive_deck(deck, {"SW": "true"}, _scratch(tmp_path))

    assert derived.changes == (DeckDefineChange("SW", "false", "true", 2),)
    assert Path(derived.path).read_text() == "DRC::SW = false\nSW = true\n"


def test_crlf_line_endings_are_preserved(tmp_path):
    deck = _deck(tmp_path, "FEOL = false\r\nif FEOL\r\nend\r\n")

    derived = derive_deck(deck, {"FEOL": "true"}, _scratch(tmp_path))

    assert Path(derived.path).read_bytes() == b"FEOL = true\r\nif FEOL\r\nend\r\n"
    assert derived.changes == (DeckDefineChange("FEOL", "false", "true", 1),)


def test_a_deck_with_includes_is_refused(tmp_path):
    """The derived copy lives in a scratch directory, where an include
    relative to the deck would not resolve: refuse rather than run a deck
    that silently lost its rule files."""
    (tmp_path / "decks").mkdir()
    (tmp_path / "decks" / "rules.drc").write_text("SW = false\n", encoding="utf-8")
    deck = _deck(tmp_path, "# %include rules.drc\nSW = false\n", "main.drc")

    with pytest.raises(DrcError) as excinfo:
        validate_deck_defines(deck, {"SW": "true"})

    message = str(excinfo.value)
    assert "includes other files" in message and "main.drc loads 1 more" in message
    assert "--deck-file" in message


def test_an_unreadable_deck_is_a_clean_error(tmp_path):
    deck = _deck(tmp_path, "SW = false\n")
    Path(deck).write_bytes(b"SW = \xff\xfe false\n")

    with pytest.raises(DrcError, match="cannot read deck"):
        validate_deck_defines(deck, {"SW": "true"})

    os.chmod(deck, 0)
    if os.access(deck, os.R_OK):  # running as root reads anything
        pytest.skip("cannot make the deck unreadable on this host")
    with pytest.raises(DrcError, match="cannot read deck"):
        validate_deck_defines(deck, {"SW": "true"})


def test_provenance_block_records_both_hashes_and_each_change(tmp_path):
    deck = _deck(tmp_path, FEOL_DECK)
    derived = derive_deck(deck, {"FEOL": "true"}, _scratch(tmp_path))
    provenance = {"deck": {"name": "sky130A.lydrc", "content_hash": "sha256:src"}}

    record_defines(provenance, derived)

    assert provenance["deck"]["defines"] == {
        "source_content_hash": derived.source_content_hash,
        "launched_content_hash": derived.launched_content_hash,
        "changes": [{"name": "FEOL", "from": "false", "to": "true", "line": 6}],
    }
    assert provenance["deck"]["content_hash"] == "sha256:src"


def test_no_defines_leaves_provenance_untouched(tmp_path):
    provenance = {"deck": {"name": "d", "content_hash": "sha256:x"}}

    record_defines(provenance, derive_deck("d", None, _scratch(tmp_path)))

    assert "defines" not in provenance["deck"]


def test_replay_reads_the_overrides_back_off_the_record():
    committed = {
        "provenance": {
            "deck": {
                "defines": {
                    "changes": [
                        {"name": "FEOL", "from": "false", "to": "true", "line": 46}
                    ]
                }
            }
        }
    }

    assert recorded_deck_defines(committed) == {"FEOL": "true"}
    assert recorded_deck_defines({"provenance": {"deck": {}}}) is None


@pytest.mark.parametrize(
    "block",
    [
        {},
        {"changes": []},
        {"changes": "FEOL"},
        {"changes": [{"name": "FEOL", "to": "1"}]},
        {"changes": [{"name": 3, "to": "true"}]},
    ],
)
def test_a_malformed_recorded_block_is_refused_rather_than_dropped(block):
    """Replaying the run *without* its overrides would surface as drift on
    rules the committed run never reached, so a broken record is an error."""
    with pytest.raises(DrcError, match="provenance.deck.defines.changes"):
        recorded_deck_defines({"provenance": {"deck": {"defines": block}}})
