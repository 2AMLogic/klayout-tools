"""Which sources the gates of ``klt netlist`` read as schematics and which
they take for generator programs (issue #10588).

:func:`klayout_tools.netlist_schematic_records.sources` is the one collector
for the five gates that read the schematics. Measured on xschem 3.4.7: it
runs a program for a subcircuit only when the ``schematic=`` attribute names
it with arguments, ``schematic=gen.py(1)``, and then writes ``* expanding
symbol: gen.py(1) # of pins=1`` above the ``** sch_path:`` that names it.
Without the parentheses it reads ``<name>.sch`` in its place.

Before the one collector, the gates disagreed. The dropped-instance gate knew
a generator by that deck line and by a shebang, the empty-reference gate by a
shebang or an executable file without a schematic's first record, the
missing-braces and short-record gates by a shebang or an executable file
without the version record, and the dropped-wire gate by a shebang alone.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools.netlist import NetlistError
from klayout_tools.netlist_diagnostics import check_no_empty_symbol_reference
from klayout_tools.netlist_dropped_instances import (
    _DROPPED_INSTANCE_WARNING,
    check_no_dropped_instance,
)
from klayout_tools.netlist_dropped_wires import (
    _DROPPED_WIRE_WARNING,
    check_no_dropped_wire,
)
from klayout_tools.netlist_record_braces import check_no_record_without_braces
from klayout_tools.netlist_schematic_records import schematics, sources
from klayout_tools.netlist_short_records import (
    _REPORTS,
    check_no_short_record,
)

HEADER = "v {xschem version=3.4.7 file_version=1.2}\nG {}\nK {}\nV {}\nS {}\nE {}\n"
R1 = "C {devices/res.sym} 0 0 0 0 {name=R1 value=1k m=1}"
#: A shell generator with no shebang. Read as a schematic, its first line is
#: an instance record with no placement fields.
SHELL_GENERATOR = "CELL={devices/res.sym}\ncat child.sch\n"
#: The same program, with a shebang.
SCRIPT_GENERATOR = "#!/bin/sh\n" + SHELL_GENERATOR
#: A program whose text holds the defect one gate looks for, on its own line.
_DEFECTS = {
    "dropped-wire": "N 0 30 100 {lab=MID}\ncat child.sch\n",
    "dropped-instance": SHELL_GENERATOR,
    "short-record": "L 4 0 0 10\necho\n",
    "missing-braces": "N 0 30 100 30\ncat {x}\n",
    "empty-reference": "C {} 0 0 0 0 {name=M1}\ncat child.sch\n",
}
_WARNINGS = {
    "dropped-wire": _DROPPED_WIRE_WARNING,
    "dropped-instance": _DROPPED_INSTANCE_WARNING,
    "short-record": _REPORTS[b"L"]["f"],
}


def _file(tmp_path: Path, name: str, text: str, mode: int = 0o644) -> str:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    path.chmod(mode)
    return str(path)


def _deck(tmp_path: Path, *lines: str, name: str = "block.spice") -> str:
    (tmp_path / name).write_text(
        "".join(f"{line}\n" for line in lines), encoding="utf-8"
    )
    return name


def _collected(tmp_path: Path, top: str, *decks: str) -> list[tuple[str, bool]]:
    """``(path, generator)`` of each source the gates collect, in order."""
    return [(path, data is None) for path, data in sources(top, str(tmp_path), decks)]


def test_sources_keep_first_seen_order_and_read_each_distinct_one_once(tmp_path):
    top = _file(tmp_path, "top.sch", HEADER)
    child = _file(tmp_path, "child.sch", HEADER, 0o755)
    (tmp_path / "link.sch").symlink_to(child)
    other = _file(tmp_path, "other.sch", HEADER + R1 + "\n")
    generator = _file(tmp_path, "gen", SCRIPT_GENERATOR)
    decks = [
        _deck(tmp_path, f"** sch_path: {tmp_path / 'link.sch'}", name="a.spice"),
        _deck(
            tmp_path,
            f"** sch_path: {top}",
            f"**   sch_path:   {other}  ",
            name="b.spice",
        ),
        _deck(
            tmp_path,
            "* expanding   symbol:  gen(1) # of pins=1",
            f"** sym_path: {tmp_path / 'child.sym'}",
            f"** sch_path: {generator}",
            f"** sch_path: {child}",
            name="c.spice",
        ),
    ]

    assert _collected(tmp_path, top, *decks) == [
        (top, False),
        (str(tmp_path / "link.sch"), False),
        (other, False),
        (generator, True),
    ]
    assert [path for path, _ in schematics(top, str(tmp_path), decks)] == [
        top,
        str(tmp_path / "link.sch"),
        other,
    ]


@pytest.mark.parametrize(
    ("text", "mode", "declared", "generator"),
    [
        pytest.param(SCRIPT_GENERATOR, 0o755, False, True, id="shebang"),
        pytest.param(SCRIPT_GENERATOR, 0o644, False, True, id="shebang-unexecutable"),
        pytest.param(SHELL_GENERATOR, 0o755, False, True, id="headerless-executable"),
        pytest.param(SHELL_GENERATOR, 0o644, False, False, id="headerless-plain-file"),
        pytest.param(SHELL_GENERATOR, 0o644, True, True, id="deck-metadata"),
        pytest.param(SHELL_GENERATOR, 0o755, True, True, id="deck-metadata-executable"),
        pytest.param(
            HEADER + R1 + "\n", 0o755, False, False, id="executable-version-record"
        ),
    ],
)
def test_which_named_sources_are_generators(tmp_path, text, mode, declared, generator):
    """A named file is a generator when the deck says so, when it starts with
    ``#!``, or when it is executable and has no version record; otherwise it
    is a schematic."""
    top = _file(tmp_path, "top.sch", HEADER)
    child = _file(tmp_path, "gen", text, mode)
    lines = [f"** sch_path: {child}"]
    if declared:
        lines = [
            "* expanding   symbol:  gen(1) # of pins=1",
            f"** sym_path: {tmp_path / 'child.sym'}",
            *lines,
        ]

    assert _collected(tmp_path, top, _deck(tmp_path, *lines)) == [
        (top, False),
        (child, generator),
    ]


def test_the_deck_names_a_generator_only_with_its_arguments(tmp_path):
    """The expanding line names the symbol for a subcircuit that is not a
    generator's, even when it is followed by a ``** sch_path:``."""
    top = _file(tmp_path, "top.sch", HEADER)
    child = _file(tmp_path, "child.sch", HEADER + R1 + "\n")
    deck = _deck(
        tmp_path,
        "* expanding   symbol:  child.sym # of pins=1",
        f"** sym_path: {tmp_path / 'child.sym'}",
        f"** sch_path: {child}",
    )

    assert _collected(tmp_path, top, deck) == [(top, False), (child, False)]


def test_the_top_sheet_is_a_schematic_whatever_its_permissions(tmp_path):
    """xschem is given the top sheet to read; only a shebang makes it a program."""
    sheet = _file(tmp_path, "top.sch", SHELL_GENERATOR, 0o755)
    assert _collected(tmp_path, sheet) == [(sheet, False)]

    script = _file(tmp_path, "gen.sch", SCRIPT_GENERATOR)
    assert _collected(tmp_path, script) == [(script, True)]


def test_a_deck_declared_generator_need_not_exist_here(tmp_path):
    """The dropped-instance gate names the program whose output it cannot
    read, whether or not klt can open it."""
    top = _file(tmp_path, "top.sch", HEADER)
    gone = str(tmp_path / "gone.py")
    deck = _deck(
        tmp_path,
        "* expanding   symbol:  gone.py(1) # of pins=2",
        f"** sym_path: {tmp_path / 'child.sym'}",
        f"** sch_path: {gone}",
    )

    assert _collected(tmp_path, top, deck) == [(top, False), (gone, True)]


_GATES = {
    "short-record": check_no_short_record,
    "missing-braces": check_no_record_without_braces,
    "empty-reference": check_no_empty_symbol_reference,
}


@pytest.mark.parametrize("defect", list(_DEFECTS))
@pytest.mark.parametrize(
    ("program", "mode", "declared"),
    [
        pytest.param(SCRIPT_GENERATOR, 0o755, False, id="shebang"),
        pytest.param(SHELL_GENERATOR, 0o755, False, id="headerless-executable"),
        pytest.param(SHELL_GENERATOR, 0o644, True, id="deck-metadata"),
    ],
)
def test_no_gate_reads_generator_source_as_a_schematic(
    tmp_path, program, mode, declared, defect
):
    """Each gate's own defect is in the program's text. A gate that fails on
    xschem's warning still fails, and names the generator's output as the
    place to look; none of them reports the record in the program."""
    top = _file(tmp_path, "top.sch", HEADER + R1 + "\n")
    command = _file(tmp_path, "gen", program + _DEFECTS[defect], mode)
    lines = [f"** sch_path: {command}"]
    if declared:
        lines = [
            "* expanding   symbol:  gen(1) # of pins=1",
            f"** sym_path: {tmp_path / 'child.sym'}",
            *lines,
        ]
    deck = _deck(tmp_path, *lines)
    work_dir = str(tmp_path)

    if defect == "dropped-wire":
        with pytest.raises(NetlistError) as excinfo:
            check_no_dropped_wire(_WARNINGS[defect], top, work_dir, [deck])
        assert excinfo.value.details["incomplete_wire_records"] == []
        assert f"klt located 0 of them in {top}. " in str(excinfo.value)
    elif defect == "dropped-instance":
        with pytest.raises(NetlistError) as excinfo:
            check_no_dropped_instance(_WARNINGS[defect], top, work_dir, [deck])
        assert excinfo.value.details["incomplete_instance_records"] == []
        assert (
            f"klt found no such record in {top}. "
            f"Check the generator output for {command}. "
        ) in str(excinfo.value)
    else:
        gate = _GATES[defect]
        if defect == "short-record":
            gate(_WARNINGS[defect], top, work_dir, [deck])
        else:
            gate(top, work_dir, [deck])
