"""Library scan behind ``monte_carlo.mismatch_scale`` (issues #5486, #7671).

Reads the mismatch-sigma ``.param <name>_mm = <number>`` cards out of the
``.lib <section>`` blocks one deck selects, following each block's
``.include`` / nested ``.lib <file> <section>`` closure and skipping
``.subckt`` bodies. What the parameter file and the netlist assign around
those sections is read too, since the last assignment wins. Split out of
:mod:`sim_mismatch_scale` so that module stays under the per-file size
ratchet; it resolves nothing itself -- the policy (which sections, what to
emit) stays there. The cards, and the order they apply in,
are :mod:`klayout_tools.sim_include_expand`'s (issue #10657).
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable, Sequence
from typing import Any

from ._spice_number import parse as _spice_literal
from .sim_errors import SimError
from .sim_include_expand import Card, DeckExpansion
from .sim_include_reader import ClosureReader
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
    *,
    param_file: str | None = None,
    netlist_path: str | None = None,
) -> dict[str, float]:
    """The nominal of every ``<name>_mm`` sigma the mismatch sections of one
    deck define, as that deck ends up with it.

    ``deck`` is each ``(library, section, is a mismatch section)`` the deck's
    ``.lib`` cards select, in deck order, a repeated card included. The deck
    reads ``param_file`` before those cards and ``netlist_path`` after them,
    and the last assignment in any of them wins. Each card names the file
    ngspice loads for it (issue #10657): searched from the directories the
    deck read first, then beside the library. A card naming a file this host
    did not read, or a search it cannot reproduce, refuses the scan.
    """
    scaled, assigned = _deck_assignments(
        field, deck, search, param_file=param_file, netlist_path=netlist_path
    )
    return {
        name: _literal(field, assigned[key][1], name, assigned[key][0])
        for key, name in scaled.items()
    }


def _deck_assignments(
    field: str,
    deck: Sequence[tuple[str, str, bool]],
    search: IncludeSearchPath | None = None,
    *,
    param_file: str | None = None,
    netlist_path: str | None = None,
) -> tuple[dict[str, str], dict[str, tuple[str, str]]]:
    """``(scaled, assigned)`` of one deck (:func:`_deck_sigma_params`), both
    keyed by lower-cased name: the name as written of each sigma a mismatch
    section defines, and the ``(value, file)`` of every ``_mm`` assignment the
    deck ends up with."""
    walk = DeckExpansion(
        ClosureReader(SimError, strict=True, expand_variables=True, search=search)
    )
    # ngspice reads every inline include before it expands any `.lib` card.
    read = walk.deck_reads(param_file, netlist_path)
    for path, found in zip((param_file, netlist_path), read, strict=True):
        if path is not None and found is None:
            raise SimError(f"{field} cannot read {path!r}, which the deck includes")
    param_cards, netlist_cards = read[0] or [], read[1] or []
    # (the mismatch section being read, or None; its cards), in deck order.
    steps: list[tuple[str | None, Iterable[Card]]] = []
    steps.append((None, walk.in_place(param_cards)))
    steps += [
        (section if mismatch else None, walk.section(path, section))
        for path, section, mismatch in deck
    ]
    steps.append((None, walk.in_place(netlist_cards)))
    scaled: dict[str, str] = {}  # lower-cased name -> name as written
    assigned: dict[str, tuple[str, str]] = {}  # ... -> (value, file)
    for mismatch_section, cards in steps:
        depth = 0
        for card in cards:
            _refuse_card(field, card, mismatch_section)
            if _SUBCKT_RE.match(card.code):
                depth += 1
            elif _SUBCKT_END_RE.match(card.code):
                depth = max(depth - 1, 0)
            elif not depth and not card.kind:
                for name, value in _sigma_assignments(card.code):
                    if mismatch_section is not None:
                        _literal(field, card.path, name, value)
                        scaled.setdefault(name.lower(), name)
                    assigned[name.lower()] = (value, card.path)
    return scaled, assigned


def _refuse_card(field: str, card: Card, section: str | None) -> None:
    """Refuse a card whose meaning is in doubt, rather than scaling only the
    sigmas found so far. ``section`` is the mismatch section being read, or
    ``None`` for any other part of the deck."""
    if card.kind == "section" and section is not None:
        # SPICE sections do not nest, so a one-argument `.lib` inside an open
        # section can only be an include form (issue #7671).
        raise SimError(
            f"{field} cannot scale mismatch-sigma parameters across "
            f"{card.code.strip()!r} in {card.path}: a one-argument .lib inside "
            f"the selected {section!r} section is ambiguous (a section name or "
            "an include) -- refusing rather than scaling only the parameters "
            "before it"
        )
    if card.kind != "unresolved":
        return
    if section is not None:
        raise SimError(
            f"{field} cannot read model library {card.target!r}, which "
            f"'{card.path}' names in the selected mismatch section, on this host"
        )
    raise SimError(
        f"{field} cannot read {card.target!r}, which '{card.path}' names, on "
        "this host: it may reassign a mismatch sigma -- refusing rather than "
        "scaling a value the deck may not end with"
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
    nominals: dict[str, tuple[str, float]] = {}  # SPICE names ignore case
    unscaled: dict[str, str] = {}  # assigned by a deck that does not scale it
    for deck in decks:
        scaled, assigned = _deck_values(
            prefix, field, deck, models, request_dir, resolve_lib_ref, netlist_path
        )
        unscaled.update(
            (key, value) for key, (value, _) in assigned.items() if key not in scaled
        )
        for key, name in scaled.items():
            nominal = _literal(field, assigned[key][1], name, assigned[key][0])
            first = nominals.setdefault(key, (name, nominal))[1]
            if first != nominal:
                raise SimError(
                    f"{field} cannot scale {name!r}: the selected corners give "
                    f"it different nominals ({first!r} and "
                    f"{nominal!r}), and one request writes one value for every "
                    "corner -- run those corners in separate requests"
                )
    for key in sorted(nominals.keys() & unscaled.keys()):
        raise SimError(
            f"{field} cannot scale {nominals[key][0]!r}: one selected corner "
            f"scales it, another uses it as {unscaled[key]} outside any "
            "mismatch section, and one request writes one value for every "
            "corner -- run those corners in separate requests"
        )
    if not nominals:
        read = ", ".join(sorted(set(wanted)))
        raise SimError(
            f"{field} found no '.param <name>{SIGMA_SUFFIX} = <number>' "
            f"mismatch-sigma parameter in the libraries the selected section(s) "
            f"{read} pull in -- refusing rather than running an unscaled sweep"
        )
    return dict(nominals.values())


def _deck_values(
    prefix: str,
    field: str,
    deck: tuple[tuple[str, str | None], ...],
    models: dict[str, Any],
    request_dir: str,
    resolve_lib_ref: Callable[[str, dict[str, Any], str], str] | None,
    netlist_path: str | None,
) -> tuple[dict[str, str], dict[str, tuple[str, str]]]:
    """One deck's :func:`_deck_assignments`. A section of another family is
    read for what it opens and redefines; one this host cannot resolve is left
    to the model resolution to refuse."""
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
    return _deck_assignments(
        field,
        steps,
        param_file=_param_file(models, request_dir, resolve_lib_ref),
        netlist_path=netlist_path,
    )


def _param_file(
    models: dict[str, Any],
    request_dir: str,
    resolve_lib_ref: Callable[[str, dict[str, Any], str], str] | None,
) -> str | None:
    """``models.param_file`` as the deck includes it, or ``None`` when the
    request declares none (its own errors are reported where it is read)."""
    ref = models.get("param_file")
    if not ref or resolve_lib_ref is None:
        return None
    try:
        path = resolve_lib_ref(ref, models, request_dir)
    except SimError:
        return None
    return path if os.path.isfile(path) else None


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
