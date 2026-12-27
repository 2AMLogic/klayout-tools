"""Write rewritten copies of a netlist's include closure that load what the
originals load (issue #10288).

A copy of the netlist elsewhere is searched differently by ngspice: the
netlist's own directory is gone, and a ``.include`` an edit adds brings a new
one. So every target is taken from one walk of the *unedited* files, in
ngspice's search order. :mod:`klayout_tools.sim_subckt_override` and
``sim_mismatch_sensitivity`` (issue #10179) share
:func:`write_closure_copies`.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import replace
from difflib import SequenceMatcher

from ._spice_text import spice_lib_tokens
from .sim_include_env import engine_env
from .sim_netlist_includes import (
    _LIB_DIRECTIVE,
    _NETLIST_INCLUDE_RE,
    IncludeRelocationError,
    _Reference,
    _Source,
)
from .sim_netlist_includes import _read as _read_any
from .sim_pdk_include_search import PdkClosureWalk


class OverrideError(ValueError):
    """Invalid or unresolvable ``netlist_overrides`` request."""


def _read_or_empty(path: str) -> str:
    """``path``'s text. A file without read permission stays where it lies, and
    the precedence check reports it as not scanned."""
    try:
        return _read_any(path)
    except PermissionError:
        return ""


def _walk(path: str, pdk_root: str | None) -> PdkClosureWalk:
    """Every file ngspice reads from ``path``, in its own read order. Raises
    :class:`OverrideError` for a relative include that resolves nowhere, or a
    search that cannot be reproduced: a copy would have to guess the file."""
    walk = PdkClosureWalk(path, pdk_root, engine_env(pdk_root))
    walk.read_file = _read_or_empty
    try:
        walk.resolve_libs(walk.read(path, _read_any(path), strict=True), strict=True)
    except (IncludeRelocationError, OSError) as exc:
        raise OverrideError(str(exc)) from exc
    return walk


def _original_rows(
    original: list[str], edited: list[str], blocks: Sequence[tuple[int, int]]
) -> dict[int, int]:
    """Edited row -> original row for directives whose spelling is ambiguous."""
    if blocks:
        # Replay the exact block splices. An inserted replacement has no original.
        rows: list[int | None] = list(range(len(original)))
        for first, last in blocks:
            rows[first : last + 1] = [None]
        return {new: old for new, old in enumerate(rows) if old is not None}
    # Sensitivity edits keep include cards but can shift them with generated lines.
    return {
        new + offset: old + offset
        for old, new, count in SequenceMatcher(
            None, original, edited
        ).get_matching_blocks()
        for offset in range(count)
    }


def _index_refs(source: _Source) -> dict[tuple[bool, str], _Reference | None]:
    """Each spelling's original target, or None if its meaning changed mid-read."""
    known: dict[tuple[bool, str], _Reference | None] = {}
    for ref in source.refs:
        key = (_LIB_DIRECTIVE.match(source.lines[ref.card_index]) is None, ref.spelling)
        previous = known.get(key, ref)
        known[key] = ref if previous is not None and previous.hit == ref.hit else None
    return known


def _edited(source: _Source, text: str, blocks: Sequence[tuple[int, int]]) -> _Source:
    """Keep the original target of each surviving directive after an edit."""
    lines = text.split("\n")
    known = _index_refs(source)
    originals = (
        _original_rows(source.lines, lines, blocks) if None in known.values() else {}
    )
    by_row = {ref.index: ref for ref in source.refs}
    refs = []
    for index, line in enumerate(lines):
        include = _NETLIST_INCLUDE_RE.match(line)
        row = index
        if include is not None:
            span = include.span("target")
        elif _LIB_DIRECTIVE.match(line):
            tokens = spice_lib_tokens(lines, index)
            if len(tokens) != 2:
                continue  # a section definition names no file
            row, span = tokens[0][0], tokens[0][1].span()
        else:
            continue
        key = (include is not None, lines[row][slice(*span)])
        ref = known.get(key)
        if ref is None and key in known:
            ref = by_row.get(originals.get(row, -1))
            if ref is None:
                raise OverrideError(
                    f"cannot identify original directive in '{source.path}': {line}"
                )
        if ref is not None:
            refs.append(
                replace(
                    ref,
                    index=row,
                    card_index=index,
                    line=lines[row],
                    span=span,
                    # Quoting `m.lib''tt` would turn its empty quotes into a word.
                    quote=ref.quote
                    or ("" if lines[row][span[1] :][:1] in ("'", '"') else '"'),
                )
            )
    return replace(source, lines=lines, refs=refs, edited=True)


def _read_from(walk: PdkClosureWalk, top: str) -> set[str]:
    """Keys of the files the walked netlist still reads once it is edited."""
    found = {top}
    pending = [top]
    while pending:
        hits = {os.path.realpath(ref.hit) for ref in walk.sources[pending.pop()].refs}
        fresh = (hits & walk.sources.keys()) - found
        found |= fresh
        pending.extend(fresh)
    return found


def write_closure_copies(
    netlist_path: str,
    edits: dict[str, str],
    *,
    work_dir: str,
    top_name: str,
    pdk_root: str | None = None,
    added: Sequence[str] = (),
    replaced_blocks: dict[str, list[tuple[int, int]]] | None = None,
) -> dict[str, str]:
    """Write a copy of the netlist, of every file in ``edits`` (path -> new
    text) and of every other file the move would change into ``work_dir``;
    returns ``original -> copy`` for the netlist and the edited files. The
    caller's files are never written. Shared with ``sim_mismatch_sensitivity``
    (issue #10179).

    Each copy loads what its original loads (issue #10288). The targets come
    from one walk of the *unedited* files, because the run of the copy
    searches other directories: the netlist's own is gone, and those of the
    ``added`` files (the replacements the edits ``.include``) are new. A file
    that is not edited is copied too when that would change what it reads.

    Raises :class:`OverrideError`, writing nothing, for an edited file the
    copy would not read: its edit would be silently dropped."""
    netlist = os.path.abspath(netlist_path)
    top = os.path.realpath(netlist)
    walk = _walk(netlist, pdk_root)
    for path, text in edits.items():
        source = walk.sources.get(os.path.realpath(path))
        if source is not None:
            walk.sources[os.path.realpath(path)] = _edited(
                source, text, (replaced_blocks or {}).get(path, ())
            )
    read = _read_from(walk, top)
    for path in edits:
        if os.path.realpath(path) not in read:
            raise OverrideError(
                f"cannot apply the edit of '{path}': the rewritten netlist "
                f"'{netlist_path}' would not read it (ngspice's include search "
                "finds another file of that name first, or the .include naming "
                "it is inside another replaced .subckt)"
            )
    for path in added:
        walk.search.dirs += _walk(path, pdk_root).search.dirs
    copies = walk.write_dependencies(work_dir, top_name)
    with open(copies[top], "wb") as handle:
        handle.write(walk.sources[top].render(copies))
    return {path: copies[os.path.realpath(path)] for path in (netlist_path, *edits)}
