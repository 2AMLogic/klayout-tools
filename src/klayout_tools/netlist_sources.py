"""Which files xschem read for a ``klt netlist`` run.

The schematics are the sheet klt was given and each one the exported decks
name; the symbol files are those the instances' references load. The gates of
``klt netlist`` that read them walk each with
:func:`klayout_tools.netlist_schematic_records.records`.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Iterator, Sequence
from itertools import chain

from .netlist_search_path import symbol_file

#: Each ``** sch_path:`` of an exported deck, with the two lines xschem
#: writes above it for a subcircuit: ``* expanding   symbol:  gen.py(1) # of
#: pins=1``, naming the program when a generator printed the subcircuit and
#: the symbol otherwise, then ``** sym_path:``.
_DECK_SOURCES_RE = re.compile(
    rb"^(?:\*[ \t]+expanding[ \t]+symbol:[ \t]+([^\r\n]+?)"
    rb"[ \t]+#[ \t]+of[ \t]+pins=\d+\r?\n"
    rb"\*\*[ \t]*sym_path:[^\n]*\n)?\*\*[ \t]*sch_path:[ \t]*(.*?)[ \t]*\r?$",
    re.MULTILINE,
)
#: A file whose first record is xschem's version record, after the white
#: space C's ``isspace()`` knows.
_VERSION_RECORD_RE = re.compile(rb"[ \t\n\r\f\v]*v[ \t\n\r\f\v]*\{")


def _generator(symbol: bytes, path: bytes) -> bool:
    """Whether the deck says xschem ran ``path`` as a generator: its
    ``* expanding symbol:`` line names the program, with its arguments."""
    command, opening, _ = symbol.partition(b"(")
    return (
        bool(opening)
        and symbol.endswith(b")")
        and os.path.basename(command) == os.path.basename(path)
    )


def deck_sources(work_dir: str, decks: Iterable[str]) -> Iterator[tuple[str, bool]]:
    """``(path, generator)`` for each ``** sch_path:`` of the exported
    ``decks`` (file names in ``work_dir``), in the order xschem wrote them.
    ``generator`` is set when the deck names a generator xschem ran."""
    for name in decks:
        with open(os.path.join(work_dir, name), "rb") as handle:
            for symbol, path in _DECK_SOURCES_RE.findall(handle.read()):
                yield os.fsdecode(path), _generator(symbol, path)


def _program(real: str, data: bytes, top: bool) -> bool:
    """Whether xschem ran ``real`` instead of reading it as a schematic. A
    file that starts with ``#!`` is a program wherever it is named. One
    without that line has to be executable to be run, so a file that is
    executable is a schematic only when it starts with xschem's version
    record, which every schematic xschem saves does. The top sheet, ``top``,
    xschem reads whatever its permissions."""
    if data.startswith(b"#!"):
        return True
    return not top and os.access(real, os.X_OK) and not _VERSION_RECORD_RE.match(data)


def read_sources(
    named: Iterable[tuple[str, bool]],
) -> Iterator[tuple[str, bytes | None]]:
    """``(path, content)`` of each distinct source in ``named``, a
    ``(path, generator)`` pair per candidate in first-seen order.

    A generator's content is ``None``: its text is a program, never a
    schematic, and what it printed is not on disk. A deck says so with
    ``generator``; otherwise :func:`_program` decides from the file. A path
    that cannot be read here is skipped.
    """
    seen: set[str] = set()
    for index, (path, generator) in enumerate(named):
        try:
            real = os.path.realpath(path)
            if real in seen:
                continue
            if generator:
                data = None
            else:
                with open(real, "rb") as handle:
                    data = handle.read()
        except (OSError, ValueError):  # ValueError: a NUL byte in the path
            continue
        seen.add(real)
        if data is not None and _program(real, data, index == 0):
            data = None
        yield path, data


def sources(
    schematic: str, work_dir: str, decks: Iterable[str]
) -> Iterator[tuple[str, bytes | None]]:
    """``(path, content)`` of each distinct source of the run in the order
    xschem read it: ``schematic``, then each one the exported ``decks`` name
    in a ``** sch_path:`` comment. A generator's content is ``None``; see
    :func:`read_sources` for which sources are generators."""
    return read_sources(chain([(schematic, False)], deck_sources(work_dir, decks)))


def schematics(
    schematic: str, work_dir: str, decks: Iterable[str]
) -> Iterator[tuple[str, bytes]]:
    """``(path, content)`` of each distinct schematic xschem read as a file:
    :func:`sources` without the generator programs."""
    for path, data in sources(schematic, work_dir, decks):
        if data is not None:
            yield path, data


def symbols(
    references: Iterable[bytes | None], directories: Sequence[str] | None
) -> Iterator[tuple[str, bytes]]:
    """``(path, content)`` of each distinct symbol file xschem loaded from
    disk for the instances' ``{...}`` ``references`` (issue #10619).

    Each reference is looked up on ``directories``, xschem's symbol search
    path in order (:func:`klayout_tools.netlist_search_path.symbol_file`).
    ``None`` means klt could not read that path, and nothing is yielded: a
    file of the same name elsewhere is not the one xschem read. Callers leave
    out a symbol whose definition a sheet embeds, since that definition is
    the symbol whatever its file says. A reference that names no file, such
    as ``tcleval(...)``, a file that cannot be read here, and a generator
    program, whose output is what xschem read, are skipped. Yielded in path
    order, so a report is stable.
    """
    if directories is None:
        return
    located: dict[str, str] = {}
    for reference in references:
        if reference is None:
            continue
        path = symbol_file(os.fsdecode(reference[1:-1]), directories)
        if path is None:
            continue
        located.setdefault(os.path.realpath(path), path)
    for real, path in sorted(located.items()):
        try:
            with open(real, "rb") as handle:
                data = handle.read()
        except OSError:
            continue
        if not data.startswith(b"#!"):
            yield path, data
