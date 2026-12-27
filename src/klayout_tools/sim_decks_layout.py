"""Where a deck-list unit's lookups land when it runs.

A unit runs a plain copy of each file in ``<outdir>/<id>/``, so what ngspice
tries there can differ from what it tried where the deck lies.
:mod:`klayout_tools.sim_decks_closure` records each lookup as the unit will
make it. These checks keep other units, files beside the unit directory and
the unit's own location from changing the answer. Their results travel with
the unit to an off-host worker.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, NoReturn

from .sim_errors import SimError
from .sim_include_search import searched_whole

UNSPLIT = "needs_unsplit_location"  # why the unit cannot run in a split location
ABSENT = "needs_absent"  # paths above the unit directory that must hold no file


@dataclass(frozen=True)
class Lookup:
    """One directive of a staged file, as the unit will resolve it."""

    name: str  # the unit-relative file it must load
    earlier: tuple[str, ...]  # what ngspice tries first
    where: str
    target: str


def outside(name: str) -> bool:
    return name.split(os.sep)[0] == os.pardir


def linked_to(path: str, deck_dir: str) -> str:
    """Where ngspice takes a library's directory from: its real path, spelled
    below the deck's directory when it lies there."""
    real = os.path.realpath(path)
    below = os.path.relpath(real, os.path.realpath(deck_dir))
    return real if outside(below) else os.path.join(deck_dir, below)


def unit_name(candidates: list[str], hit: str, deck_dir: str) -> str | None:
    """The candidate under which the unit can load the file ``hit``: its own
    spelling, else another path to it (a linked directory), else ``None``."""
    own = os.path.relpath(hit, deck_dir)
    if own in candidates:
        return own
    real = os.path.realpath(hit)
    return next(
        (
            name
            for name in candidates
            if not outside(name)
            and os.path.realpath(os.path.join(deck_dir, name)) == real
        ),
        None,
    )


def refuse_above(directive: str, target: str, hit: str, *, where: str) -> NoReturn:
    raise SimError(
        f"{where}: {directive} target {target!r} climbs above the deck's "
        f"directory: it resolves to '{hit}', which cannot be staged "
        "without modifying the deck -- keep the file below the deck's "
        "directory, or name it under the PDK root or through an "
        "environment variable (e.g. `$PDK_ROOT/...`)"
    )


def refuse_missing(directive: str, target: str, looked: str, *, where: str) -> NoReturn:
    raise SimError(
        f"{where}: {directive} target {target!r} does not resolve to a "
        f"readable file on this host ({looked}). "
        "A deck-list request ships the deck byte-for-byte, so every "
        "stageable include must exist here -- fix the path, inline the "
        "file, or, if the target is meant to be resolved by the "
        "executing host, name it under the PDK root or through an "
        "environment variable (e.g. `$PDK_ROOT/...`)"
    )


def refuse_unreachable(target: str, hit: str, *, where: str) -> NoReturn:
    raise SimError(
        f"{where}: target {target!r} loads '{hit}' where the deck lies, which a "
        "unit does not search: there every file is a plain copy, and the deck's "
        "directory has another name -- reference the file by a path the unit "
        "searches"
    )


def check_lookups(lookups: Iterable[Lookup], occupied: dict[str, str]) -> list[str]:
    """Refuse a lookup that a declared input or another staged file would win.
    Return what it tries above the unit directory first."""
    above: dict[str, None] = {}
    for lookup in lookups:
        for name in lookup.earlier:
            if name in occupied:
                raise SimError(
                    f"{lookup.where}: target {lookup.target!r} resolves to "
                    f"{lookup.name!r} beside the deck, but the unit would load "
                    f"{name!r} first from {occupied[name]!r}"
                )
            if outside(name):
                above[name] = None
    return list(above)


def refuse_sibling_lookups(units: list[dict[str, Any]]) -> None:
    """A unit that would look inside another unit's directory depends on which
    of the two runs first."""
    ids = {unit["id"] for unit in units}
    for index, unit in enumerate(units):
        refs = (unit["deck"], *unit["inputs"], *unit["includes"])
        own = {ref["name"] for ref in refs}
        for name in unit.get(ABSENT) or ():
            head, _, rest = name.removeprefix(os.pardir + os.sep).partition(os.sep)
            if head in ids and (head != unit["id"] or rest in own):
                raise SimError(
                    f"request.decks[{index}].deck: ngspice would try {name!r} before "
                    "the file it loads where the deck lies, and that is inside the "
                    f"directory of unit {head!r} -- rename that unit or the directory"
                )


def refuse_split_ids(units: list[dict[str, Any]]) -> None:
    """An off-host unit runs in a directory named by its id, so refuse before
    launch an id that ngspice splits where the unit cannot take that."""
    for unit in units:
        if unit.get(UNSPLIT) and not searched_whole(unit["id"]):
            raise SimError(
                f"{unit[UNSPLIT]}, and the unit id {unit['id']!r} names its "
                "directory -- use an id without spaces or `,;&<>'\"{`"
            )


def check_placement(units: list[dict[str, Any]], outdir: str) -> None:
    """Before any unit starts, check the directories they will run in."""
    for unit in units:
        unit_dir = os.path.realpath(os.path.join(outdir, unit["id"]))
        reason = unit.get(UNSPLIT)
        if reason and not searched_whole(unit_dir):
            raise SimError(
                f"{reason}, and the unit would run in {unit_dir!r} -- choose an "
                "output directory without spaces or `,;&<>'\"{\\`"
            )
        for name in unit.get(ABSENT) or ():
            path = os.path.normpath(os.path.join(unit_dir, name))
            if os.path.isfile(path):
                raise SimError(
                    f"deck unit {unit['id']!r}: ngspice would load '{path}' instead "
                    "of the file the deck loads where it lies -- remove it or choose "
                    "another output directory"
                )


def worker_fields(unit: dict[str, Any]) -> dict[str, Any]:
    """The placement requirements of a planned unit, for the worker request."""
    return {key: unit[key] for key in (UNSPLIT, ABSENT) if unit.get(key)}


def parse_worker_fields(entry: dict[str, Any], *, where: str) -> dict[str, Any]:
    reason = entry.get(UNSPLIT)
    if reason is not None and not isinstance(reason, str):
        raise SimError(f"{where}.{UNSPLIT} must be a string")
    absent = entry.get(ABSENT, [])
    if not isinstance(absent, list) or not all(
        isinstance(name, str) and outside(name) for name in absent
    ):
        raise SimError(f"{where}.{ABSENT} must be a list of paths starting with '..'")
    return {UNSPLIT: reason, ABSENT: absent}
