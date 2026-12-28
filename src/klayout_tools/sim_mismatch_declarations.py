"""SPICE logical-line reading and ``.subckt`` parameter-declaration scanning
for ``klt sim``'s per-instance mismatch gate (issue #5487).

:mod:`klayout_tools.sim_mismatch_gate` gates an instance one of two ways. The
instance-parameter mode (ihp-sg13g2's ``mm_ok``) may only write its parameter
onto an instance whose **subcircuit definition declares it** -- ngspice accepts
the assignment silently on a subcircuit declaring some other parameter and
leaves the devices inside it randomised, so klt would otherwise report
``randomised: false`` for an instance that was still randomised. Deciding that
means *reading the definitions*, which is what this module does: the netlist
and its ``.include`` closure, plus the model libraries as the deck's ``.lib
<file> <section>`` cards actually pull them in.

Reading definitions, never a device-name list: a PDK pin bump that renames or
adds a device needs no change here. The ``.subckt``-line and body-``.param``
spellings both count, because ngspice honours an instance-line override of
either (``sg13_lv_nmos`` uses the first, ``cap_cmim`` the second).

The logical-line/token helpers live here too, as the lower layer both this
module and the gate's own instance-line rewriting read netlists with.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Sequence
from typing import Any

from ._spice_logical import LogicalLine as LogicalLine
from ._spice_logical import logical_lines as logical_lines
from ._spice_logical import logical_lines_with_comments
from ._spice_logical import split_eol_comment as split_eol_comment
from ._spice_tokens import split_spice_tokens
from .sim_errors import SimError
from .sim_include_expand import MAX_FILES, Card, DeckExpansion
from .sim_include_reader import ClosureReader

#: What :func:`scan_library_declared_params` hands its ``visit`` callback for
#: each logical line of a region the deck pulls in: ``(path, raw_lines, first,
#: last, code)`` -- the file, its physical lines, the 0-based indexes of the
#: logical line's first and last physical line, and its folded, comment-free code.
Visit = Callable[[str, list[str], int, int, str], None]


def merge_equals(tokens: list[str]) -> list[str]:
    """Fold a *trailing* bare ``=`` into the token before it (``["w", "="]``
    -> ``["w="]``), and re-join any spaced assignment still left unmerged.

    ``tokens`` normally come from :func:`split_spice_tokens`, which already
    joins the ``name = value`` / ``name= value`` / ``name =value`` spellings;
    this is **not** a duplicate of that step. It differs on one input: a bare
    ``=`` with nothing after it is left as its own token by the shared
    tokenizer, but here it joins the preceding name so ``w =`` still counts
    as a (value-less) assignment of ``w`` -- the long-standing reading of a
    declaration and of the instance-parameter path (measured against the
    shared tokenizer, issue #5912). Dropping this would change which
    parameters a ``.subckt`` line is read as declaring. Applied only on the
    instance-parameter path (and when reading parameter *declarations*), so
    the wrapper path's byte-for-byte output is untouched.
    """
    out: list[str] = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token == "=" and out and i + 1 < len(tokens):
            out[-1] = out[-1] + "=" + tokens[i + 1]
            i += 2
        elif (
            token.endswith("=")
            and i + 1 < len(tokens)
            and not tokens[i + 1].startswith("=")
        ):
            out.append(token + tokens[i + 1])
            i += 2
        elif token.startswith("=") and out:
            out[-1] = out[-1] + token
            i += 1
        else:
            out.append(token)
            i += 1
    return out


def _assigned_names(tokens: list[str]) -> set[str]:
    """Lower-cased left-hand sides of the ``name=value`` tokens in ``tokens``."""
    return {
        t.split("=", 1)[0].strip().lower() for t in tokens if "=" in t and t[0] != "="
    }


def scan_declared_params(text: str, acc: dict[str, set[str]]) -> dict[str, set[str]]:
    """Record ``subckt name (lower-cased) -> declared parameter names`` from
    one SPICE file's ``text`` into ``acc``, and return it.

    A subcircuit declares a parameter either on its ``.subckt`` line
    (``.subckt sg13_lv_nmos d g s b`` + ``+ w=0.35u ... mm_ok=1 ...``) or with
    a ``.param`` inside its body (``cap_cmim`` does the latter) -- both count,
    because ngspice honours an instance-line override of either.

    Content inside a ``.lib <section>`` … ``.endl`` *definition* block is
    skipped: a plain ``.include`` of this file does not pull those in. Use
    :func:`scan_library_declared_params` to read a named section.
    """
    lib_depth = 0
    subckt_stack: list[str] = []
    for _first, _last, joined, _comment, _folded in logical_lines_with_comments(text):
        stripped = joined.strip()
        low = stripped.lower()
        if low.startswith(".endl"):
            lib_depth = max(lib_depth - 1, 0)
        elif low.startswith(".lib"):
            lib_depth += len(split_spice_tokens(stripped)) < 3
        elif not lib_depth:
            _record_declaration(stripped, low, acc, subckt_stack)
    return acc


def scan_library_declared_params(
    path: str,
    section: str | None,
    acc: dict[str, set[str]],
    visit: Visit | None = None,
    reader: ClosureReader | None = None,
) -> dict[str, set[str]]:
    """Like :func:`scan_declared_params`, for the model library ``path`` as
    the deck's ``.lib <path> <section>`` card pulls it in: only the named
    section's content (and the ``.include``/``.lib`` closure it reaches) is
    scanned; with no ``section``, ``path`` as a plain include. Unreadable
    files are skipped rather than raised on -- a missing declaration refuses
    the instance downstream, which is the safe direction. Each card names the
    file ngspice loads for it (issue #10657), searched from what ``reader``
    read first.

    ``visit`` (issue #9655), when given, also sees every scanned line as a
    :data:`Visit` tuple, so another reader of the same closure -- one reading
    ``gauss``/``agauss`` calls, not declarations -- walks exactly the regions
    ngspice reads instead of keeping a second walk.
    """
    walk = DeckExpansion(reader or ClosureReader(expand_variables=True))
    cards = walk.netlist(path) if section is None else walk.section(path, section)
    _record_cards(cards, acc, visit)
    return acc


def _record_cards(
    cards: Iterable[Card], acc: dict[str, set[str]], visit: Visit | None
) -> None:
    subckt_stack: list[str] = []
    for card in cards:
        if card.kind == "section" or not card.raw:
            continue
        if visit is not None:
            visit(card.path, card.raw, card.first, card.last, card.code)
        stripped = card.code.strip()
        _record_declaration(stripped, stripped.lower(), acc, subckt_stack)


def deck_regions(
    netlist_path: str | None,
    param_file: str | None,
    sections: Sequence[tuple[str, str]],
) -> Iterator[Iterable[Card]]:
    """One generated deck's regions: the parameter file, the netlist, then
    each ``(library, section)``. All are read on one search in ngspice's
    order (issue #10657): every inline include first, then the ``.lib`` cards
    in deck order -- the parameter file's, the deck's, the netlist's."""
    walk = DeckExpansion(ClosureReader(expand_variables=True), max_files=2 * MAX_FILES)
    param, netlist = walk.deck_reads(param_file, netlist_path)
    param_region = list(walk.body_cards(param or []))
    section_regions = [list(walk.section(path, name)) for path, name in sections]
    netlist_region = list(walk.body_cards(netlist or []))
    if param_file:
        yield param_region
    if netlist_path is not None:
        yield netlist_region
    yield from section_regions


def corner_sections(
    corner_points: list[Any], models_lib: str | None, resolve: Any
) -> list[list[tuple[str, str]]]:
    """The distinct per-corner :func:`library_sections` lists, in order: each
    is one deck, with its own read order."""
    decks: list[list[tuple[str, str]]] = []
    # One resolution per ref however many points there are (#10187): a Monte
    # Carlo matrix repeats each corner once per sample.
    resolved: dict[str, str | None] = {}

    def once(ref: str) -> str | None:
        if ref not in resolved:
            resolved[ref] = resolve(ref)
        return resolved[ref]

    for point in corner_points:
        sections = library_sections([point], models_lib, once)
        if sections not in decks:
            decks.append(sections)
    return decks


def preflight_reads(
    netlist_path: str, corner_points: list[Any], context: tuple[Any, ...]
) -> tuple[Any, ...]:
    """``(netlist, points, param_file, decks)`` for the checks that read the
    netlist's closure as the deck does; ``context`` is :func:`gate_context`'s."""
    _points, models_lib_ref, resolve, param_file_ref = context
    decks = corner_sections(corner_points, resolve(models_lib_ref), resolve)
    return netlist_path, corner_points, resolve(param_file_ref), decks


def _record_declaration(
    stripped: str, low: str, acc: dict[str, set[str]], subckt_stack: list[str]
) -> None:
    """Record one ``.subckt`` header's or body ``.param``'s declared parameter
    names, and keep ``subckt_stack`` tracking which definition we are in."""
    if low.startswith(".subckt"):
        tokens = merge_equals(split_spice_tokens(stripped))
        name = tokens[1].lower() if len(tokens) >= 2 else ""
        subckt_stack.append(name)
        acc.setdefault(name, set()).update(_assigned_names(tokens[2:]))
    elif low.startswith(".ends"):
        if subckt_stack:
            subckt_stack.pop()
    elif low.startswith(".param") and subckt_stack:
        tokens = merge_equals(split_spice_tokens(stripped))
        acc.setdefault(subckt_stack[-1], set()).update(_assigned_names(tokens[1:]))


def collect(
    netlist_path: str,
    instance_param: str | None,
    corner_points: list[Any],
    models_lib_ref: str | None,
    resolve: Any,
    param_file_ref: str | None = None,
) -> dict[str, set[str]]:
    """Every subcircuit parameter declaration this run's decks can see, or
    ``{}`` when no ``instance_param`` mode is in play (the wrapper mode needs
    no definitions, and must keep costing nothing extra).

    Scan the netlist, its ``.include`` closure, and only the ``.lib`` sections
    named by the corner points (:meth:`CornerPoint.section_lib`), as ngspice
    does. ``resolve`` returns an absolute path or ``None`` for an unreadable library.
    An unreadable library contributes no declarations, refusing the affected
    instance downstream without raising a model-resolution error.
    """
    declared: dict[str, set[str]] = {}
    if instance_param is None:
        return declared
    models_lib = resolve(models_lib_ref)
    param_file = resolve(param_file_ref)
    decks: list[dict[str, set[str]]] = []
    for sections in corner_sections(corner_points, models_lib, resolve) or [[]]:
        decks.append({})
        for cards in deck_regions(netlist_path, param_file, sections):
            _record_cards(cards, decks[-1], None)
    # One gated copy serves every deck, so a parameter counts only when each
    # deck's own definition declares it.
    return {
        name: set.intersection(*(deck.get(name, set()) for deck in decks))
        for name in set().union(*decks)
    }


def deck_files(
    corner_points: Sequence[Any] = (),
    models_lib_ref: str | None = None,
    resolve: Any = None,
    param_file_ref: str | None = None,
) -> tuple[str | None, list[list[tuple[str, str]]]]:
    """``(parameter file, decks)``: what the run's decks read besides the
    netlist, each deck its ``(library, section)`` cards; takes
    :func:`gate_context`'s values, or nothing."""
    if resolve is None:
        return None, []
    decks = corner_sections(list(corner_points), resolve(models_lib_ref), resolve)
    return resolve(param_file_ref), decks


def library_sections(
    corner_points: list[Any], models_lib: str | None, resolve: Any
) -> list[tuple[str, str]]:
    """Distinct deck ``(path, section)`` pairs, resolving refs once (#10187)."""
    pairs: list[tuple[str, str]] = []
    resolved_refs: dict[str, str | None] = {}
    for point in corner_points:
        sections = (
            point.process_sections
            if point.process_sections is not None
            else ([point.process] if point.process else [])
        )
        for index, section in enumerate(sections):
            ref = point.section_lib(index, models_lib)
            if not ref or not section:
                continue
            if ref not in resolved_refs:
                resolved_refs[ref] = resolve(ref)
            resolved = resolved_refs[ref]
            if resolved and (resolved, section) not in pairs:
                pairs.append((resolved, section))
    return pairs


def gate_context(
    models: dict[str, Any], request_dir: str, points: list[Any], resolve_lib_ref: Any
) -> tuple[Any, ...]:
    """The trailing :func:`collect` arguments ``sim`` hands the gate (#5487).

    ``resolve_lib_ref`` is ``sim``'s own ``models.lib`` resolution rule,
    injected rather than reimplemented so a library ref resolves here exactly
    as it will when the deck is written. It is wrapped to yield ``None``
    instead of raising: an unresolvable library simply contributes no
    declarations -- which refuses the affected instance, the safe direction --
    rather than turning a gating request into a model-resolution error.

    ``models`` is used as-is: ``sim._model_resolution_models``' staged-ref
    view cannot apply here: this runs on the orchestrating host, before any
    worker request exists (a worker never sees a selection, issue #10175).
    """

    def resolve(ref: str | None) -> str | None:
        try:
            return resolve_lib_ref(ref, models, request_dir) if ref else None
        except SimError:
            return None

    return (points, models.get("lib"), resolve, models.get("param_file"))
