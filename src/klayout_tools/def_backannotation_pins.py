"""Resolve wildcard DEF terminals from component and LEF pin declarations."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator, Sequence
from itertools import pairwise
from pathlib import Path

from ._jsongz import open_text
from .extract_spef_def import DefName, def_statements, def_tokens


def _lef_name(tokens: Iterator[str]) -> str:
    name = next(tokens, None)
    if name is None or name == ";":
        raise ValueError("missing name in LEF declaration")
    return name


def _through(tokens: Iterator[str], end: str) -> None:
    if not any(word.upper() == end for word in tokens):
        raise ValueError(f"incomplete LEF declaration: expected {end!r}")


def _skip_named_block(tokens: Iterator[str], name: str) -> None:
    if not any(a.upper() == "END" and b == name for a, b in pairwise(tokens)):
        raise ValueError(f"incomplete LEF block: expected END {name}")


def _macro_block(tokens: Iterator[str], name: str | None, pins: set[str]) -> None:
    """Consume complete clauses. PORT, OBS and DENSITY end with a bare END."""
    for word in tokens:
        keyword = word.upper()
        if keyword == "END":
            if name is not None and next(tokens, None) != name:
                raise ValueError(f"incomplete LEF declaration: expected END {name}")
            return
        if keyword == "PIN":
            pin = _lef_name(tokens)
            _macro_block(tokens, pin, pins)
            pins.add(DefName(pin))
        elif keyword in {"PORT", "OBS", "DENSITY"}:
            _macro_block(tokens, None, pins)
        elif keyword == "TIMING":
            _skip_named_block(tokens, "TIMING")
        elif keyword != ";":
            _through(tokens, ";")
    raise ValueError(f"incomplete LEF block: expected END {name or ''}".rstrip())


def _lef_macros(path: str) -> Iterator[tuple[str, set[str]]]:
    # Both languages use whitespace-delimited words, # comments, quoted
    # property strings and semicolon-terminated statements.
    with open_text(path) as stream:
        tokens = def_tokens(stream.read())
    for word in tokens:
        keyword = word.upper()
        if keyword == "MACRO":
            name = _lef_name(tokens)
            pins: set[str] = set()
            _macro_block(tokens, name, pins)
            yield DefName(name), pins
        elif keyword in {"SITE", "LAYER", "VIA", "VIARULE", "ARRAY", "NONDEFAULTRULE"}:
            _skip_named_block(tokens, _lef_name(tokens))
        elif keyword in {
            "UNITS",
            "PROPERTYDEFINITIONS",
            "SPACING",
            "IRDROP",
            "NOISETABLE",
            "CORRECTIONTABLE",
        }:
            _skip_named_block(tokens, word)
        elif keyword == "BEGINEXT":
            _through(tokens, "ENDEXT")
        elif keyword == "END":
            if _lef_name(tokens).upper() != "LIBRARY":
                raise ValueError(f"unexpected top-level LEF END in {path}")
        elif keyword != ";":
            _through(tokens, ";")


def _components(def_path: Path) -> Iterator[tuple[str, str]]:
    # KLayout can omit unplaced components or rename a FOREIGN or mask-shift
    # master. Use the DEF's declared model when binding to the source GDS.
    statements = def_statements(def_path.read_text(encoding="utf-8"))
    for statement in statements:
        if statement.partition(" ")[0].upper() != "COMPONENTS":
            continue
        declared = int(statement.split()[1])
        count = 0
        for record in statements:
            if record == "END COMPONENTS":
                break
            fields = def_tokens(record)
            if next(fields) != "-":
                raise ValueError("invalid DEF COMPONENTS record")
            yield DefName(next(fields)), DefName(next(fields))
            count += 1
        else:
            raise ValueError("incomplete DEF COMPONENTS")
        if count != declared:
            raise ValueError(f"expected {declared} DEF components, found {count}")


def component_pins(def_path: Path, lefs: Sequence[str]) -> dict[str, list[str]]:
    macros: dict[str, set[str]] = {}
    for path in lefs:
        for name, pins in _lef_macros(path):
            if macros.setdefault(name, pins) != pins:
                raise ValueError(f"ambiguous LEF pin declarations for master {name!r}")
    components: dict[str, list[str]] = defaultdict(list)
    for instance, master in _components(def_path):
        if master not in macros:
            raise ValueError(
                f"missing LEF pin declarations for wildcard component {instance!r} "
                f"(master {master!r})"
            )
        for pin in macros[master]:
            components[pin].append(instance)
    return components
