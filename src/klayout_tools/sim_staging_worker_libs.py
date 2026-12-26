"""Check library dependencies against the flat upload the batch worker reads.

The original staging order and rewrites identify jobs already submitted. Read
the staged lines to check reuse without changing that identity or opening
submitter-side files a second time (#10632).
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from functools import cache

from ._spice_text import spice_lib_section, spice_lib_tokens
from .sim_netlist_includes import _NETLIST_INCLUDE_RE, _split_include_target

# Ngspice matches the .lib prefix, including .library.
_LIBRARY = re.compile(r"^\ufeff?\s*\.lib", re.IGNORECASE)
_END = re.compile(r"^\ufeff?\s*\.endl", re.IGNORECASE)
_Call = tuple[str, str]


class _IncompleteScan(Exception):
    """An inline include cycle or expansion beyond the staging budget."""


def _inline_lines(
    top: str, files: dict[str, list[str]], sizes: dict[str, int], limit: int
) -> Iterator[str]:
    """Ngspice inlines includes *before* joining a library's continuations.
    A card may start inside an included file and end in its parent, or vice versa.
    """
    visiting: set[str] = set()

    def read(name: str) -> Iterator[str]:
        nonlocal limit
        visiting.add(name)
        for line in files[name]:
            match = _NETLIST_INCLUDE_RE.match(line)
            target = _split_include_target(match)[1] if match else None
            if target is not None and target in files:
                limit -= sizes[target]
                if limit < 0 or target in visiting:
                    raise _IncompleteScan(target)
                yield from read(target)
            else:
                yield line
        visiting.remove(name)

    yield from read(top)


def _library_calls(lines: list[str], *, library: bool) -> dict[str | None, list[_Call]]:
    """Index file calls by section after expanding inline includes."""
    scope: str | None = None
    calls: dict[str | None, list[_Call]] = {None: []}
    for index, line in enumerate(lines):
        if _LIBRARY.match(line):
            args = spice_lib_tokens(lines, index, library=library)
            if len(args) == 1 and library:
                scope = spice_lib_section(args[0][1].group())
                calls.setdefault(scope, [])
            elif len(args) >= 2:
                target, section = args[0][1].group(), args[1][1].group()
                calls[scope].append(
                    (target.strip("\"' \t"), spice_lib_section(section))
                )
        elif _END.match(line):
            scope = None
    return calls


def unverified_libraries(
    top: str, files: dict[str, list[str]], include_limit: int
) -> tuple[str, ...]:
    """Name unshipped dependencies or a library whose selection is unverifiable.

    Only the optional proof for reuse is bounded. Repeated includes can
    expand a small staged graph exponentially. The original stage (including
    the top deck) has already succeeded and can be submitted or collected.
    """
    if not any(_LIBRARY.match(line) for lines in files.values() for line in lines):
        return ()
    sizes = {name: sum(map(len, lines)) for name, lines in files.items()}

    @cache
    def calls(name: str, library: bool) -> dict[str | None, list[_Call]]:
        lines = list(_inline_lines(name, files, sizes, include_limit))
        return _library_calls(lines, library=library)

    pending: list[tuple[str, str | None]] = [(top, None)]
    visited: set[tuple[str, str | None]] = set()
    unverified: dict[str, None] = {}
    while pending:
        call = pending.pop()
        if call in visited:
            continue
        visited.add(call)
        name, section = call
        if name not in files:
            unverified[name] = None
            continue
        try:
            sections = calls(name, section is not None)
        except _IncompleteScan as exc:
            unverified[f"{name} (cannot expand include {str(exc)!r})"] = None
            continue
        if section not in sections:
            unverified[f"{name} (cannot verify section {section!r})"] = None
            continue
        pending.extend(reversed(sections[section]))
    return tuple(unverified)
