"""Which schematics the ``klt netlist`` short-record gate reads (issue #10586).

The gate reads the schematic given on the command line and each schematic the
export names in a ``** sch_path:`` comment. These cases pin that down against
the stub xschem, and the shape of an error that spans several sheets. The
gate itself is in ``test_netlist_short_records.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools.netlist import NetlistError
from klayout_tools.netlist_short_records import _short_records, check_no_short_record
from test_netlist_short_records import (
    DROPPED_STDERR,
    HEADER,
    LINE,
    LINE_WARNING,
    R1,
    R2,
    _schematic,
    _then_resistors,
)


def _deck(tmp_path: Path, *sheets: str, name: str = "block.spice") -> str:
    """An export that names ``sheets`` the way xschem names a subcircuit's."""
    lines = "".join(f"** sch_path: {sheet}\n" for sheet in sheets)
    (tmp_path / name).write_text(lines + ".end\n", encoding="utf-8")
    return name


def _resistors(*cards: str) -> str:
    return "".join(f"{card}\n" for card in cards)


def _clean_top(tmp_path: Path) -> str:
    return _schematic(tmp_path, HEADER + _resistors(R1, R2), "top.sch")


def _failure(schematic: str, tmp_path: Path, *decks: str) -> NetlistError:
    with pytest.raises(NetlistError) as excinfo:
        check_no_short_record(DROPPED_STDERR, schematic, str(tmp_path), decks)
    assert excinfo.value.code == "short_drawing_record"
    return excinfo.value


@pytest.mark.parametrize("header", [HEADER, ""], ids=["version-record", "headerless"])
def test_a_subcircuit_sheet_in_any_deck_is_read_once(tmp_path, header):
    top = _clean_top(tmp_path)
    child = _schematic(tmp_path, header + _then_resistors(LINE), "child.sch")
    decks = [_deck(tmp_path, top, child), _deck(tmp_path, child, name="child.spice")]

    error = _failure(top, tmp_path, *decks)

    (found,) = error.details["short_drawing_records"]
    assert (found["schematic"], found["line"], found["record"]) == (
        child,
        7 if header else 1,
        LINE,
    )


@pytest.mark.parametrize(
    ("text", "executable"),
    [
        ("#!/bin/sh\nL 4 0 0 10\necho '{name=R1}'\n", False),
        ("L 4 0 0 10\necho\n", True),
    ],
    ids=["shebang", "executable-without-version-record"],
)
def test_a_generator_program_is_not_read_as_a_schematic(tmp_path, text, executable):
    """xschem names the program in ``** sch_path:``. Its text would be a hit."""
    top = _clean_top(tmp_path)
    program = Path(_schematic(tmp_path, text, "gen.sh"))
    assert _short_records(text.encode())
    if executable:
        program.chmod(0o755)

    check_no_short_record(
        DROPPED_STDERR, top, str(tmp_path), [_deck(tmp_path, str(program))]
    )


def test_an_executable_sheet_with_a_version_record_is_read(tmp_path):
    top = _clean_top(tmp_path)
    child = Path(_schematic(tmp_path, HEADER + _then_resistors(LINE), "child.sch"))
    child.chmod(0o755)

    error = _failure(top, tmp_path, _deck(tmp_path, str(child)))

    assert error.details["short_drawing_record_count"] == 1


def test_a_sheet_that_cannot_be_read_here_is_skipped(tmp_path):
    top = _clean_top(tmp_path)

    check_no_short_record(
        DROPPED_STDERR,
        top,
        str(tmp_path),
        [_deck(tmp_path, str(tmp_path / "gone.sch"), "/a\0b.sch")],
    )


def test_the_error_lists_twenty_records_and_counts_all(tmp_path):
    top = _schematic(tmp_path, HEADER + f"{LINE}\n{R1}\n" * 15, "top.sch")
    child = _schematic(tmp_path, HEADER + f"{LINE}\n{R1}\n" * 10, "child.sch")

    error = _failure(top, tmp_path, _deck(tmp_path, child))

    listed = error.details["short_drawing_records"]
    assert [item["schematic"] for item in listed] == [top] * 15 + [child] * 5
    assert error.details["short_drawing_record_count"] == 25
    assert str(error).startswith("25 drawing or text record(s) are short of")
    assert "; ... and 5 more" in str(error)


@pytest.mark.parametrize(
    ("header", "layer_warning"),
    [
        ("L 9999", "WARNING: Wrong or missing layer number for LINE object, ignoring"),
        ("P 9999 2", "WARNING: wrong layer number for POLYGON object, ignoring."),
    ],
)
def test_layer_warning_can_resolve_a_child_record_without_the_native_count(
    tmp_path, header, layer_warning
):
    top = _clean_top(tmp_path)
    child = _schematic(
        tmp_path, HEADER + _then_resistors(header + "\nB 5 0 0 10"), "child.sch"
    )
    stderr = layer_warning + "\nWARNING:  missing fields for xRECT object, ignoring"

    with pytest.raises(NetlistError) as exc:
        check_no_short_record(stderr, top, str(tmp_path), [_deck(tmp_path, child)])

    assert exc.value.code == "short_drawing_record"
    (found,) = exc.value.details["short_drawing_records"]
    assert (found["schematic"], found["line"], found["discarded"]) == (child, 8, R1)


def test_ambiguous_warnings_without_the_native_count_cannot_certify_a_deck(tmp_path):
    # Both possible stopping places have a warning somewhere in the export.
    top = _schematic(tmp_path, HEADER + _then_resistors("L 18\n" + LINE))
    stderr = (
        "WARNING: Wrong or missing layer number for LINE object, ignoring\n"
        + LINE_WARNING
    )

    with pytest.raises(NetlistError) as exc:
        check_no_short_record(stderr, top, str(tmp_path), [])

    assert exc.value.code == "xschem_layer_count_unavailable"
