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
   copies.

A netlist's ``.lib`` sections are not searched for the definition to replace,
but an override that one of them, or a corner's own model cards, would defeat
is refused (issues #10626, #10631).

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
from dataclasses import dataclass
from typing import Any

from . import sim_staging, sim_subckt_precedence
from ._provenance import sha256_file
from .sim_echo_checks import OFFHOST_BACKENDS
from .sim_errors import SimError

_SUBCKT_RE = re.compile(r"^\s*\.subckt\s+(?P<name>\S+)", re.IGNORECASE)
_ENDS_RE = re.compile(r"^\s*\.ends\b", re.IGNORECASE)
_INCLUDE_RE = re.compile(
    r"^(?P<lead>\s*\.inc(?:lude)?\s+)(?P<target>\"[^\"]*\"|'[^']*'|\S+)(?P<tail>.*)$",
    re.IGNORECASE,
)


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


def _include_targets(
    text: str, origin: str, roots: tuple[str, ...]
) -> list[tuple[int, str]]:
    """``(line_index, absolute_path)`` for each include this host resolves."""
    found: list[tuple[int, str]] = []
    for index, line in enumerate(text.splitlines()):
        match = _INCLUDE_RE.match(line)
        if match is None:
            continue
        raw = match.group("target")
        target = raw[1:-1] if raw[0] in "\"'" else raw
        resolved = sim_staging.resolve_include_target(
            target, origin=origin, roots=roots
        )
        if resolved is not None and os.path.isfile(resolved):
            found.append((index, resolved))
    return found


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
) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """path -> new text (each override edits the possibly already edited file),
    plus the report entries (``stripped_sha256`` filled in later)."""
    from . import env_provenance

    current = dict(texts)
    edited: set[str] = set()
    report: list[dict[str, Any]] = []
    for item in overrides:
        path, block = _locate(item, files, current)
        current[path] = _strip(
            current[path], block, f".include {_quote(item.replacement)}"
        )
        edited.add(path)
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
    return {path: current[path] for path in edited}, report


def _changed_closure(
    files: list[str],
    texts: dict[str, str],
    edits: dict[str, str],
    roots: tuple[str, ...],
) -> set[str]:
    """Edited files plus every ancestor in the include graph (to re-point)."""
    graph = {path: _include_targets(texts[path], path, roots) for path in files}
    changed = set(edits)
    grew = True
    while grew:
        grew = False
        for path, targets in graph.items():
            if path not in changed and any(t in changed for _, t in targets):
                changed.add(path)
                grew = True
    return changed


def _repoint(
    text: str, origin: str, copy_of: dict[str, str], roots: tuple[str, ...]
) -> str:
    """Absolutize each resolvable include in ``text``; edited children point at
    their copies. Positions are taken from the edited text (a block removal
    shifts lines)."""
    lines = text.splitlines(keepends=True)
    for index, line in enumerate(lines):
        body = line.rstrip("\r\n")
        match = _INCLUDE_RE.match(body)
        if match is None:
            continue
        raw = match.group("target")
        target = raw[1:-1] if raw[0] in "\"'" else raw
        resolved = sim_staging.resolve_include_target(
            target, origin=origin, roots=roots
        )
        if resolved is None or not os.path.isfile(resolved):
            continue
        resolved = copy_of.get(resolved, resolved)
        lines[index] = (
            f"{match.group('lead')}{_quote(resolved)}{match.group('tail')}"
            + line[len(body) :]
        )
    return "".join(lines)


def apply_overrides(
    netlist_path: str,
    overrides: list[SubcktOverride],
    *,
    work_dir: str,
    roots: tuple[str, ...] = (),
    repo_root: str | None = None,
    pdk_root: str | None = None,
    leading: Sequence[tuple[str, str | None]] = (),
) -> tuple[str, list[dict[str, Any]]]:
    """Return ``(netlist_to_dispatch, report_entries)``; raises
    :class:`OverrideError` before anything is written for an unknown or
    ambiguous name or a replacement that does not define the subcircuit, and
    after writing the copies for a replacement ngspice would not use, whether
    the netlist or the ``leading`` deck cards hold the earlier definition."""
    files, texts = read_closure(netlist_path, roots)
    edits, report = _collect_edits(files, texts, overrides, repo_root=repo_root)
    copy_of = write_closure_copies(
        netlist_path,
        (files, texts),
        edits,
        work_dir=work_dir,
        roots=roots,
        top_name="netlist.subckt-override.cir",
    )
    for entry in report:
        entry["stripped_sha256"] = sha256_file(copy_of[entry.pop("_path")])
    top = os.path.abspath(netlist_path)
    dispatched = copy_of.get(top, top)
    _check_in_effect(dispatched, overrides, report, pdk_root, leading)
    return dispatched, report


def _check_in_effect(
    dispatched: str,
    overrides: list[SubcktOverride],
    report: list[dict[str, Any]],
    pdk_root: str | None,
    leading: Sequence[tuple[str, str | None]],
) -> None:
    """Refuse a replacement that is not the definition ngspice uses, whether
    the netlist reads the earlier one (#10626) or the deck's ``leading`` cards
    do (#10631). A file that could hold an earlier one but cannot be read here
    is listed in the report entry's ``not_scanned``."""
    cards, deck = sim_subckt_precedence.read_definitions(
        dispatched, pdk_root, leading=leading
    )
    for item, entry in zip(overrides, report, strict=True):
        used = min(  # the outermost, should the file also nest one of that name
            (
                card
                for card in cards
                if isinstance(card, sim_subckt_precedence.Definition)
                and card.name == item.name.lower()
                and os.path.realpath(card.path) == os.path.realpath(item.replacement)
            ),
            key=lambda card: len(card.scope),
            default=None,
        )
        if used is None:
            raise OverrideError(
                f"replacement '{item.replacement}' for .subckt {item.name} is not "
                "read by the rewritten netlist (the definition it replaces is "
                "inside another replaced .subckt, or ngspice's include search "
                "finds another file first)"
            )
        winner = sim_subckt_precedence.shadowing(cards, used)
        if winner is not None:
            raise OverrideError(_shadowed(item, winner, deck=winner in deck))
        not_scanned = sim_subckt_precedence.unread_before(cards, used)
        if not_scanned:
            entry["not_scanned"] = not_scanned


def _shadowed(
    item: SubcktOverride, winner: sim_subckt_precedence.Definition, *, deck: bool
) -> str:
    """The refusal for a definition ngspice keeps ahead of ``item``'s
    replacement: one the netlist reads itself, or one among the cards ``klt
    sim`` writes ahead of the netlist, which no line of it can precede."""
    section = f" (.lib section {winner.section})" if winner.section else ""
    refused = (
        f".subckt {item.name} is ambiguous: ngspice keeps the first "
        f"definition it reads, and .subckt {winner.name} in "
        f"'{winner.path}' line {winner.line}{section} comes before the "
        f"replacement '{item.replacement}', which would have no effect. "
    )
    if deck:
        return refused + (
            "klt sim reads that file ahead of the netlist (models.param_file, "
            "models.lib or corners.process[].sections[].lib), so nothing in the "
            f"netlist can come first: remove .subckt {winner.name} from that "
            "file, or select a section that does not define it"
        )
    return refused + (
        "Move that .lib or .include below the definition being replaced, "
        "or remove one of the two definitions"
    )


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
    closure: tuple[list[str], dict[str, str]],
    edits: dict[str, str],
    *,
    work_dir: str,
    roots: tuple[str, ...],
    top_name: str,
) -> dict[str, str]:
    """Write a copy of every file in ``edits`` (path -> new text) and of every
    ancestor that includes one into ``work_dir``, each include re-pointed at
    the copies and otherwise made absolute; returns ``original -> copy``.
    The caller's files are never written. Shared with
    ``sim_mismatch_sensitivity`` (issue #10179)."""
    files, texts = closure
    changed = _changed_closure(files, texts, edits, roots)
    copy_of = {
        path: os.path.join(work_dir, f"{index}_{os.path.basename(path)}")
        for index, path in enumerate(sorted(changed))
    }
    # The top-level netlist keeps a stable name for ngspice's diagnostics.
    top = os.path.abspath(netlist_path)
    if top in copy_of:
        copy_of[top] = os.path.join(work_dir, top_name)
    for path in sorted(changed):
        text = _repoint(edits.get(path, texts[path]), path, copy_of, roots)
        with open(copy_of[path], "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
    return copy_of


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
    library_context: tuple[Any, ...],
) -> tuple[str, dict[str, Any] | None]:
    """Apply ``request.netlist_overrides`` (issue #3919): returns
    ``(netlist_to_dispatch, environment_entry)``; unchanged and ``None`` when
    absent. ``pdk_root`` is what the corners expand a body ``$PDK_ROOT``
    include with, ``library_context`` what the deck reads ahead of it
    (:func:`sim_subckt_precedence.deck_cards`, issue #10631). Raises
    :class:`SimError` before any corner is dispatched."""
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
            leading=sim_subckt_precedence.deck_cards(
                request.get("models") or {}, library_context
            ),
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
