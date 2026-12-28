"""Which files ``klt netlist`` reads to name a dropped instance record, and
what its error says when the record is in generator output (issue #10552).

The gate fails a run on xschem's warning and then reads schematics only to
name the record. A generator such as ``schematic=gen.py(1)`` is a program:
its source is not a schematic, and what it printed is not on disk.

Split from ``test_netlist_dropped_instances.py`` to keep both files under the
file-size limit.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from klayout_tools.netlist import NetlistError
from klayout_tools.netlist_dropped_instances import (
    _incomplete_instance_records,
    check_no_dropped_instance,
)
from klayout_tools.netlist_schematic_records import read_sources
from test_netlist_dropped_instances import (
    _FOUR_FIELDS,
    _HEADER,
    _TWO_FIELDS,
    _WARNING,
    _schematic,
)


def test_sources_reads_each_file_once_and_skips_what_it_cannot_read(tmp_path):
    """The shared collector, which this gate reads along with the others."""
    first = _schematic(tmp_path, "first")
    link = tmp_path / "link.sch"
    link.symlink_to(first)
    latin = tmp_path / "latin.sch"
    latin.write_bytes(b"caf\xe9")
    paths = [
        first,
        str(link),
        str(tmp_path / "absent.sch"),
        "nul\0byte.sch",
        str(tmp_path),
        str(latin),
    ]

    assert [
        (path, None if data is None else data.decode("utf-8", errors="replace"))
        for path, data in read_sources((path, False) for path in paths)
    ] == [
        (first, "first"),
        (str(latin), "caf\ufffd"),
    ]


def _generator_deck(tmp_path: Path, command: str) -> str:
    """A deck that names ``command`` the way xschem 3.4.7 does for an
    instance with ``schematic=gen(1)``. Returns the deck's file name."""
    deck = tmp_path / "child.spice"
    deck.write_text(
        f"* expanding   symbol:  {os.path.basename(command)}(1) # of pins=1\n"
        f"** sym_path: {tmp_path / 'child.sym'}\n** sch_path: {command}\n",
        encoding="utf-8",
    )
    return deck.name


#: A generator with no ``#!`` line, which /bin/sh runs. Read as a schematic,
#: its first line is an instance record with no placement fields.
_SHELL_GENERATOR = "CELL={devices/res.sym}\ncat child.sch\n"
_GENERATOR_REMEDY = (
    "Add the missing fields, or remove the record. A record in generator "
    "output is fixed in the generator."
)


def test_generator_sources_are_skipped_with_and_without_expansion_metadata(tmp_path):
    # A shebang distinguishes a script even when its name ends in .sch.
    script = _schematic(tmp_path, "#!/bin/sh\nC {source only} 0 0 {}\n", "gen.sch")
    # An explicit generator call can also run a shell script with no shebang.
    # Only the deck says that this one is a generator.
    command = _schematic(tmp_path, _SHELL_GENERATOR, "gen")
    assert _incomplete_instance_records(_SHELL_GENERATOR.encode()) == [
        (1, "CELL={devices/res.sym}")
    ]
    deck = _generator_deck(tmp_path, command)

    with pytest.raises(NetlistError) as excinfo:
        check_no_dropped_instance(_WARNING, script, str(tmp_path), [deck])

    assert excinfo.value.details["incomplete_instance_records"] == []
    assert (
        "klt could not locate the record in a readable schematic. Check the "
        f"generator output for {script}, {command}. "
    ) in str(excinfo.value)
    assert str(excinfo.value).endswith(_GENERATOR_REMEDY)


def test_a_record_only_a_generator_can_hold_points_at_the_generator(tmp_path):
    """The top sheet is complete, so the dropped record is in what the
    generator printed. The message does not tell the reader to add fields
    to a sheet where klt found nothing to fix."""
    schematic = _schematic(tmp_path, _HEADER + _FOUR_FIELDS + "\n")
    command = _schematic(tmp_path, _SHELL_GENERATOR, "gen")
    deck = _generator_deck(tmp_path, command)

    with pytest.raises(NetlistError) as excinfo:
        check_no_dropped_instance(_WARNING, schematic, str(tmp_path), [deck])

    assert excinfo.value.details["incomplete_instance_records"] == []
    assert (
        f"klt found no such record in {schematic}. Check the generator output "
        f"for {command}. "
    ) in str(excinfo.value)
    assert str(excinfo.value).endswith(_GENERATOR_REMEDY)


def test_a_generator_is_not_blamed_for_a_record_klt_located(tmp_path):
    """One warning and one record located on the top sheet: the generator
    the deck also names is not mentioned."""
    schematic = _schematic(tmp_path, _HEADER + _TWO_FIELDS + "\n")
    command = _schematic(tmp_path, _SHELL_GENERATOR, "gen")
    deck = _generator_deck(tmp_path, command)

    with pytest.raises(NetlistError) as excinfo:
        check_no_dropped_instance(_WARNING, schematic, str(tmp_path), [deck])

    assert excinfo.value.details["incomplete_instance_records"] == [
        {"schematic": schematic, "line": 7, "record": _TWO_FIELDS}
    ]
    assert "generator output" not in str(excinfo.value)
    assert str(excinfo.value).endswith(
        "nothing was written. Add the missing fields, or remove the record."
    )
