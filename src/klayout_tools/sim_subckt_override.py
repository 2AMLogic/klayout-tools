"""Replace a named ``.subckt`` of a netlist's ``.include`` closure (issue #3919).

ngspice keeps the **first** of two same-named ``.subckt`` definitions, so a
caller who wants a reduced model of a hierarchical block (a large array, say)
cannot simply add a second definition. ``request.netlist_overrides.subckt``
names the subcircuit and the file holding its replacement; this module

1. resolves the netlist's ``.include``/``.inc`` closure with the same resolver
   the off-host backends stage with (:func:`sim_staging.stage_netlist`),
2. finds the one file defining ``.subckt <name>`` (case-insensitive),
3. writes a copy of it into a per-run directory with only that
   ``.subckt`` ... ``.ends`` block removed and ``.include <replacement>`` in
   its place, everything else byte-identical, and
4. re-points the ``.include`` chain from the netlist down to that file at the
   copies, so that every file loads what it loads in the run without the
   override (:func:`write_closure_copies`, issue #10288).

The caller's own files are never edited. Matching is lexical (``.subckt`` /
``.ends`` with nesting depth), not a SPICE parse. Includes left to the
executing host (``$VAR`` targets, PDK-root files) are not scanned.
"""

from __future__ import annotations

import atexit
import os
import re
import shutil
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from typing import Any

from . import sim_staging
from ._provenance import sha256_file
from ._spice_text import spice_lib_tokens
from .sim_echo_checks import OFFHOST_BACKENDS
from .sim_errors import SimError
from .sim_include_env import engine_env
from .sim_netlist_includes import (
    _LIB_DIRECTIVE,
    _NETLIST_INCLUDE_RE,
    _Reference,
    _Source,
)
from .sim_netlist_includes import _read as _read_any
from .sim_pdk_include_search import PdkClosureWalk

_SUBCKT_RE = re.compile(r"^\s*\.subckt\s+(?P<name>\S+)", re.IGNORECASE)
_ENDS_RE = re.compile(r"^\s*\.ends\b", re.IGNORECASE)


class OverrideError(ValueError):
    """Invalid or unresolvable ``netlist_overrides`` request."""


@dataclass(frozen=True)
class SubcktOverride:
    name: str
    replacement: str  # absolute path


def parse_spec(spec: Any, request_dir: str) -> list[SubcktOverride]:
    """Validate ``request.netlist_overrides`` into overrides, resolving each
    ``replacement`` against ``request_dir``."""
    if not isinstance(spec, dict):
        raise OverrideError("request.netlist_overrides must be an object")
    unknown = sorted(set(spec) - {"subckt"})
    if unknown:
        raise OverrideError(
            f"request.netlist_overrides has unsupported key(s) {unknown}; "
            "only 'subckt' is supported"
        )
    entries = spec.get("subckt")
    if not isinstance(entries, list) or not entries:
        raise OverrideError(
            "request.netlist_overrides.subckt must be a non-empty list of "
            '{"name": ..., "replacement": ...} objects'
        )
    out: list[SubcktOverride] = []
    seen: set[str] = set()
    for index, entry in enumerate(entries):
        where = f"request.netlist_overrides.subckt[{index}]"
        if not isinstance(entry, dict) or set(entry) != {"name", "replacement"}:
            raise OverrideError(
                f'{where} must be an object with exactly "name" and "replacement"'
            )
        name, replacement = entry["name"], entry["replacement"]
        if not isinstance(name, str) or not name.strip() or len(name.split()) != 1:
            raise OverrideError(f"{where}.name must be a single subcircuit name")
        if not isinstance(replacement, str) or not replacement:
            raise OverrideError(f"{where}.replacement must be a file path string")
        if name.lower() in seen:
            raise OverrideError(f"{where}: subcircuit {name!r} is overridden twice")
        seen.add(name.lower())
        path = os.path.abspath(_resolve(replacement, request_dir))
        if not os.path.isfile(path):
            raise OverrideError(f"{where}.replacement not found: {path}")
        out.append(SubcktOverride(name=name, replacement=path))
    return out


def _resolve(path: str, base_dir: str) -> str:
    expanded = os.path.expanduser(os.path.expandvars(path))
    return expanded if os.path.isabs(expanded) else os.path.join(base_dir, expanded)


def _read(path: str) -> str:
    try:
        with open(path, "rb") as fh:
            return fh.read().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise OverrideError(
            f"cannot read netlist file '{path}' as UTF-8: {exc}"
        ) from exc


def find_blocks(text: str, name: str) -> list[tuple[int, int]]:
    """``(first, last)`` line indices (inclusive) of each ``.subckt <name>``
    ... matching ``.ends`` block in ``text``. Nested ``.subckt`` definitions
    are tracked by depth; an unterminated block is an error."""
    lines = text.splitlines()
    blocks: list[tuple[int, int]] = []
    start: int | None = None
    depth = 0
    for index, line in enumerate(lines):
        opened = _SUBCKT_RE.match(line)
        if opened:
            if start is None and opened.group("name").lower() == name.lower():
                start, depth = index, 0
            if start is not None:
                depth += 1
        elif start is not None and _ENDS_RE.match(line):
            depth -= 1
            if depth == 0:
                blocks.append((start, index))
                start = None
    if start is not None:
        raise OverrideError(
            f".subckt {name} starting at line {start + 1} has no matching .ends"
        )
    return blocks


def _strip(text: str, block: tuple[int, int], replacement_line: str) -> str:
    lines = text.splitlines(keepends=True)
    first, last = block
    ending = "\n"
    if lines[first].endswith("\r\n"):
        ending = "\r\n"
    return "".join(lines[:first] + [replacement_line + ending] + lines[last + 1 :])


def _quote(path: str) -> str:
    return f'"{path}"'


def _locate(
    item: SubcktOverride, files: list[str], current: dict[str, str]
) -> tuple[str, tuple[int, int]]:
    """The one ``(file, block)`` defining ``item.name``; raises for none/many or
    a replacement that does not define it."""
    hits = [
        (path, blocks)
        for path in files
        if (blocks := find_blocks(current[path], item.name))
    ]
    count = sum(len(blocks) for _, blocks in hits)
    if count == 0:
        raise OverrideError(
            f".subckt {item.name} is not defined in the netlist or its "
            "resolved .include closure (includes under $VAR or the PDK "
            "root are left to the executing host and are not searched)"
        )
    if count > 1:
        where = ", ".join(path for path, _ in hits)
        raise OverrideError(
            f".subckt {item.name} is ambiguous: {count} definitions in {where}"
        )
    if not find_blocks(_read(item.replacement), item.name):
        raise OverrideError(
            f"replacement '{item.replacement}' does not define .subckt {item.name}"
        )
    return hits[0][0], hits[0][1][0]


def _collect_edits(
    files: list[str],
    texts: dict[str, str],
    overrides: list[SubcktOverride],
    *,
    repo_root: str | None,
) -> tuple[dict[str, str], dict[str, list[tuple[int, int]]], list[dict[str, Any]]]:
    """path -> new text (each override edits the possibly already edited file),
    plus the report entries (``stripped_sha256`` filled in later)."""
    from . import env_provenance

    current = dict(texts)
    blocks: dict[str, list[tuple[int, int]]] = {}
    report: list[dict[str, Any]] = []
    for item in overrides:
        path, block = _locate(item, files, current)
        current[path] = _strip(
            current[path], block, f".include {_quote(item.replacement)}"
        )
        blocks.setdefault(path, []).append(block)
        report.append(
            {
                "name": item.name,
                "source": env_provenance.repo_relative_path(path, repo_root=repo_root),
                "replacement": env_provenance.repo_relative_path(
                    item.replacement, repo_root=repo_root
                ),
                "original_sha256": sha256_file(path),
                "stripped_sha256": None,  # filled once the copy is written
                "replacement_sha256": sha256_file(item.replacement),
                "_path": path,
            }
        )
    return {path: current[path] for path in blocks}, blocks, report


def _walk(path: str, pdk_root: str | None) -> PdkClosureWalk:
    """Every file ngspice reads from ``path``, in its own read order. A target
    that resolves nowhere is left for the engine to report."""
    walk = PdkClosureWalk(path, pdk_root, engine_env(pdk_root))
    walk.resolve_libs(walk.read(path, _read_any(path), strict=False), strict=False)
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
                    quote=ref.quote or '"',
                )
            )
    return _Source(source.path, lines, refs, edited=True)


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


def apply_overrides(
    netlist_path: str,
    overrides: list[SubcktOverride],
    *,
    work_dir: str,
    roots: tuple[str, ...] = (),
    repo_root: str | None = None,
    pdk_root: str | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Return ``(netlist_to_dispatch, report_entries)``; raises
    :class:`OverrideError` before anything is written for an unknown or
    ambiguous name, a replacement that does not define the subcircuit, or a
    definition in a file the rewritten netlist would not read."""
    files, texts = read_closure(netlist_path, roots)
    edits, blocks, report = _collect_edits(files, texts, overrides, repo_root=repo_root)
    copy_of = write_closure_copies(
        netlist_path,
        edits,
        work_dir=work_dir,
        top_name="netlist.subckt-override.cir",
        pdk_root=pdk_root,
        added=[item.replacement for item in overrides],
        replaced_blocks=blocks,
    )
    for entry in report:
        entry["stripped_sha256"] = sha256_file(copy_of[entry.pop("_path")])
    return copy_of[netlist_path], report


def read_closure(
    netlist_path: str, roots: tuple[str, ...]
) -> tuple[list[str], dict[str, str]]:
    """The netlist and every ``.include`` this host resolves -- netlist first,
    absolute paths -- with each file's text. Raises :class:`OverrideError`
    for an include that resolves nowhere or a file that is not UTF-8."""
    try:
        staged = sim_staging.stage_netlist(
            netlist_path,
            design_only=True,
            netlist_staged_name="netlist.cir",
            roots=roots,
        )
    except sim_staging.IncludeStagingError as exc:
        raise OverrideError(str(exc)) from exc
    files = [os.path.abspath(f.source_path or f.local_path or "") for f in staged.files]
    return files, {path: _read(path) for path in files}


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


def scratch_dir() -> str:
    """A fresh scratch directory for a rewritten closure, removed at exit."""
    path = tempfile.mkdtemp(prefix="klt-sim-")
    atexit.register(shutil.rmtree, path, ignore_errors=True)
    return path


def maybe_apply(
    request: dict[str, Any],
    netlist_path: str,
    *,
    request_dir: str,
    backend: str,
    explicit_points: bool,
    repo_root: str | None,
    pdk_root: str | None = None,
) -> tuple[str, dict[str, Any] | None]:
    """Apply ``request.netlist_overrides`` (issue #3919): returns
    ``(netlist_to_dispatch, environment_entry)``; unchanged and ``None`` when
    absent. ``pdk_root`` is what the corners expand a body ``$PDK_ROOT``
    include with. Raises :class:`SimError` before any corner is dispatched."""
    if "netlist_overrides" not in request:
        return netlist_path, None
    if backend in OFFHOST_BACKENDS or explicit_points:
        raise SimError(
            "request.netlist_overrides is only supported on local backends "
            f"(got backend {backend!r}); the rewritten include closure is not "
            "forwarded to remote/batch workers"
        )
    try:
        overrides = parse_spec(request["netlist_overrides"], request_dir)
        new_path, entries = apply_overrides(
            netlist_path,
            overrides,
            work_dir=scratch_dir(),
            roots=sim_staging.host_resolved_roots(request),
            repo_root=repo_root,
            pdk_root=pdk_root or sim_staging.client_pdk_root(),
        )
    except OverrideError as exc:
        raise SimError(str(exc)) from exc
    return new_path, {"subckt": entries}


def resolve_host_default(
    report: Any, backend: str, from_host_default: bool, n_points: int
) -> str:
    """Keep the rewritten include closure on this host before any batch recovery."""
    if report is None or not from_host_default or backend not in OFFHOST_BACKENDS:
        return backend
    if n_points > 1:
        raise SimError(
            "request.netlist_overrides cannot run on the host-default "
            f"{backend!r} backend (the rewritten include closure is not "
            "forwarded to remote/batch workers) and this request has "
            f"{n_points} corners; run a single corner, or pass "
            "--backend local explicitly"
        )
    return "local"
