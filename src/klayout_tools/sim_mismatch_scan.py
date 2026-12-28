"""Library scan behind ``monte_carlo.mismatch_scale`` (issues #5486, #7671).

Reads the mismatch-sigma ``.param <name>_mm = <number>`` cards out of the
``.lib <section>`` blocks one deck selects, following each block's
``.include`` / nested ``.lib <file> <section>`` closure and skipping
``.subckt`` bodies. Split out of :mod:`sim_mismatch_scale` so that module stays
under the per-file size ratchet; it resolves nothing itself -- the policy (which
sections, what to emit) stays there. The cards, and the order they apply in,
are :mod:`klayout_tools.sim_include_expand`'s (issue #10657).
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Sequence
from typing import Any

from ._spice_number import parse as _spice_literal
from .sim_errors import SimError
from .sim_include_expand import Card, DeckExpansion
from .sim_include_reader import ClosureReader, deck_search
from .sim_include_search import IncludeSearchPath

#: Suffix that marks a mismatch-sigma ``.param`` in a scanned library.
SIGMA_SUFFIX = "_mm"

_PARAM_RE = re.compile(r"^\s*\.param\s+(.*)$", re.IGNORECASE)
_SUBCKT_RE = re.compile(r"^\s*\.subckt\b", re.IGNORECASE)
_SUBCKT_END_RE = re.compile(r"^\s*\.ends\b", re.IGNORECASE)
#: One ``<name> = <value>`` assignment of a ``.param`` card; a quoted or
#: braced right-hand side is consumed as one unit, so an ``agauss(...)``
#: expression that *mentions* a sigma is never rescanned as an assignment.
_ASSIGN_RE = re.compile(
    r"([A-Za-z_][A-Za-z0-9_]*)\s*=\s*('[^']*'|\"[^\"]*\"|\{[^}]*\}|[^\s=]+)"
)
_COMMENT_RE = re.compile(r"'[^']*'|\"[^\"]*\"|\{[^}]*\}|([$;])")


def _section_sigma_params(
    field: str, path: str, section: str, search: IncludeSearchPath | None = None
) -> dict[str, float]:
    """:func:`_deck_sigma_params` for a deck selecting the one mismatch
    section ``section`` of ``path``."""
    return _deck_sigma_params(field, [(path, section, True)], search)


def _deck_sigma_params(
    field: str,
    deck: Sequence[tuple[str, str, bool]],
    search: IncludeSearchPath | None = None,
) -> dict[str, float]:
    """The nominal of every ``<name>_mm`` sigma the mismatch sections of one
    deck define, as that deck ends up with it.

    ``deck`` is each ``(library, section, is a mismatch section)`` the deck's
    ``.lib`` cards select, in deck order: the other sections are read too,
    since what they open joins the search, and a later assignment in any of
    them wins. Each card names the file ngspice loads for it (issue #10657):
    searched from the directories the deck read first -- ``search``,
    :func:`sim_include_reader.deck_search`, which a caller supplies since
    nothing here sees the netlist -- then beside the library. A search this
    host cannot reproduce refuses the scan, rather than scaling a sigma
    another file defines.
    """
    walk = DeckExpansion(
        ClosureReader(SimError, strict=True, expand_variables=True, search=search)
    )
    scaled: dict[str, str] = {}  # lower-cased name -> name as written
    assigned: dict[str, tuple[str, str]] = {}  # ... -> (value, file)
    for path, section, mismatch in deck:
        depth = 0
        for card in walk.section(path, section):
            if mismatch:
                _refuse_card(field, card, section)
            if _SUBCKT_RE.match(card.code):
                depth += 1
            elif _SUBCKT_END_RE.match(card.code):
                depth = max(depth - 1, 0)
            elif not depth and not card.kind:
                for name, value in _sigma_assignments(card.code):
                    if mismatch:
                        _literal(field, card.path, name, value)
                        scaled.setdefault(name.lower(), name)
                    assigned[name.lower()] = (value, card.path)
    return {
        name: _literal(field, assigned[key][1], name, assigned[key][0])
        for key, name in scaled.items()
    }


def _refuse_card(field: str, card: Card, section: str) -> None:
    """Refuse a card of a selected mismatch section whose meaning is in
    doubt, rather than scaling only the sigmas found so far."""
    if card.kind == "section":
        # SPICE sections do not nest, so a one-argument `.lib` inside an open
        # section can only be an include form (issue #7671).
        raise SimError(
            f"{field} cannot scale mismatch-sigma parameters across "
            f"{card.code.strip()!r} in {card.path}: a one-argument .lib inside "
            f"the selected {section!r} section is ambiguous (a section name or "
            "an include) -- refusing rather than scaling only the parameters "
            "before it"
        )
    if card.kind == "unresolved":
        raise SimError(
            f"{field} cannot read model library {card.target!r}, which "
            f"'{card.path}' names in the selected mismatch section, on this host"
        )


def _strip_comment(body: str) -> str:
    """``body`` up to its first ngspice ``$``/``;`` comment outside a quoted
    or braced term, so a commented-out sigma is neither scaled nor refused."""
    for match in _COMMENT_RE.finditer(body):
        if match.group(1):
            return body[: match.start(1)]
    return body


def _sigma_assignments(line: str) -> list[tuple[str, str]]:
    """The ``<name>_mm = <value>`` assignments of one ``.param`` card."""
    match = _PARAM_RE.match(line)
    if match is None:
        return []
    return [
        (name, value)
        for name, value in _ASSIGN_RE.findall(_strip_comment(match.group(1)))
        if name.lower().endswith(SIGMA_SUFFIX)
    ]


def _literal(field: str, path: str, name: str, value: str) -> float:
    """``value`` as a number. A sigma whose value is **not** a plain numeric
    literal raises rather than being skipped (issue #5486): skipping it would
    scale its siblings and leave it at nominal -- a partially scaled run that
    ``mismatch_scale: 0`` no longer makes a sigma=0 control, and that nothing
    downstream flags, ``mismatch_params`` listing only what was written.
    """
    number = _spice_literal(value)
    if number is None:
        raise SimError(
            f"{field} cannot scale mismatch-sigma parameter {name!r}, "
            f"defined as {value.strip()} (not a plain numeric literal) in "
            f"{path} -- refusing rather than scaling only its siblings"
        )
    return number


def scan_nominals(
    prefix: str,
    family: str,
    field: str,
    decks: list[tuple[tuple[str, str | None], ...]],
    models: dict[str, Any],
    request_dir: str,
    resolve_lib_ref: Callable[[str, dict[str, Any], str], str] | None,
    netlist_path: str | None,
) -> dict[str, float]:
    """The sigma ``.param`` name -> nominal map of every selected
    ``<prefix>_*_mismatch`` section, or a :class:`SimError` naming what was
    missing. ``decks`` is each distinct deck's sections, in deck order; decks
    that disagree on a nominal are refused, since one override per sigma is
    written into all of them."""
    sections = list(dict.fromkeys(pair for deck in decks for pair in deck))
    wanted = [name for name, _ in sections if _is_scanned(name, prefix)]
    if not wanted:
        selected = ", ".join(name for name, _ in sections) or "(none)"
        raise SimError(
            f"{field} on PDK family {family!r} scales the mismatch-sigma "
            f".params of a {prefix}_*_mismatch process section, and none is "
            f"selected (selected: {selected}); select one via corners.process "
            "(e.g. mos_tt_mismatch) or drop the field"
        )
    nominals: dict[str, float] = {}
    for deck in decks:
        if not any(_is_scanned(name, prefix) for name, _ in deck):
            continue
        for name, nominal in _deck_nominals(
            prefix, field, deck, models, request_dir, resolve_lib_ref, netlist_path
        ).items():
            if nominals.setdefault(name, nominal) != nominal:
                raise SimError(
                    f"{field} cannot scale {name!r}: the selected corners give "
                    f"it different nominals ({nominals[name]!r} and "
                    f"{nominal!r}), and one request writes one value for every "
                    "corner -- run those corners in separate requests"
                )
    if not nominals:
        read = ", ".join(sorted(set(wanted)))
        raise SimError(
            f"{field} found no '.param <name>{SIGMA_SUFFIX} = <number>' "
            f"mismatch-sigma parameter in the libraries the selected section(s) "
            f"{read} pull in -- refusing rather than running an unscaled sweep"
        )
    return nominals


def _deck_nominals(
    prefix: str,
    field: str,
    deck: tuple[tuple[str, str | None], ...],
    models: dict[str, Any],
    request_dir: str,
    resolve_lib_ref: Callable[[str, dict[str, Any], str], str] | None,
    netlist_path: str | None,
) -> dict[str, float]:
    """One deck's nominals. A section of another family is read for what it
    opens and redefines; one this host cannot resolve is left to the model
    resolution to refuse."""
    steps: list[tuple[str, str, bool]] = []
    for name, ref in deck:
        mismatch = _is_scanned(name, prefix)
        try:
            path = _resolve_section_lib(
                field, name, ref, models, request_dir, resolve_lib_ref
            )
        except SimError:
            if mismatch:
                raise
            continue
        steps.append((path, name, mismatch))
    # The deck reads the parameter file, then the netlist, before its `.lib`
    # cards expand.
    search = deck_search(
        netlist_path,
        leading=_param_file(models, request_dir, resolve_lib_ref),
        error=SimError,
    )
    return _deck_sigma_params(field, steps, search)


def _param_file(
    models: dict[str, Any],
    request_dir: str,
    resolve_lib_ref: Callable[[str, dict[str, Any], str], str] | None,
) -> list[str]:
    """``models.param_file`` as the deck includes it, or nothing when the
    request declares none (its own errors are reported where it is read)."""
    ref = models.get("param_file")
    if not ref or resolve_lib_ref is None:
        return []
    try:
        return [resolve_lib_ref(ref, models, request_dir)]
    except SimError:
        return []


def _is_scanned(section: str, prefix: str) -> bool:
    low = section.lower()
    return low.startswith(f"{prefix}_") and low.endswith("_mismatch")


def _resolve_section_lib(
    field: str,
    section: str,
    ref: str | None,
    models: dict[str, Any],
    request_dir: str,
    resolve_lib_ref: Callable[[str, dict[str, Any], str], str] | None,
) -> str:
    if ref is None or resolve_lib_ref is None:
        raise SimError(
            f"{field} needs the model library that defines process section "
            f"{section!r} to read its mismatch-sigma parameters, and the "
            "request resolves none (set models.lib, or the section's own lib)"
        )
    path = resolve_lib_ref(ref, models, request_dir)
    if not os.path.isfile(path):
        raise SimError(
            f"{field} cannot read the model library for process section "
            f"{section!r}: {path} is not a readable file on this host"
        )
    return path
