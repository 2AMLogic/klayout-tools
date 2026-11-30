"""Pre-flight bound on an XSPICE bridge card's node-vector width (issue #8279).

``klt sim`` accepts a deck whose XSPICE bridge A-card (``dac_bridge`` /
``adc_bridge``) carries an arbitrarily wide node vector, and submits it. Above
a certain width ngspice does not refuse the card -- it corrupts its own heap
(``realloc: can't allocate 18446744071562067968 bytes`` from 150 nodes on
ngspice-47, ``SIGSEGV`` from 400+), so the failure surfaces only as a remote
``engine_killed`` after the submit, the queue wait and the run, naming neither
the card nor its width. The outcome depends on the allocation layout rather
than on a clean limit (129 and 144 nodes ran), so no width reliably starts the
failure and no runtime probe can discover a bound per build.

This module is the local half of the remedy: a lexical scan that refuses an
over-wide bridge card at request validation -- before any local engine launch,
SSH push or S3 upload -- naming the file, the card, its bridge model and the
observed width. :data:`MAX_XSPICE_BRIDGE_WIDTH` is a deliberately conservative
constant, established against ngspice-47 (the first observed failure was 150
nodes), and the remedy it names is purely mechanical once the bound is known:
split one card into several of at most that many nodes.

Lexical, not a SPICE parser. A two-pass scan over the logical circuit lines of
the netlist/deck and its locally readable include closure first collects every
``.model <name> dac_bridge|adc_bridge``, then reads every A-card whose last
token names one, so declaration order never matters. An unreadable or
host-resolved (``$VAR``/PDK-root) include target is skipped rather than
guessed at: an inconclusive scan never raises, the same rule the other lexical
validators in ``sim.py`` follow. ``engine: "xyce"`` skips the check -- the
bound is an ngspice measurement, not a language limit.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from typing import Any, NamedTuple

from ._spice_text import circuit_lines, logical_lines, strip_spice_inline_comment
from .sim_errors import SimError

#: Widest node vector an XSPICE bridge card may carry. Established against
#: ngspice-47, where the first observed failure was a 150-node vector; the
#: margin below it is deliberate, because the failure is allocation-layout
#: dependent rather than a clean limit.
MAX_XSPICE_BRIDGE_WIDTH = 128

#: The engine the bound was established against.
XSPICE_BRIDGE_WIDTH_ENGINE = "ngspice-47"

#: ``SimError.code`` (the JSON envelope's ``error.code``) of the refusal.
XSPICE_BRIDGE_WIDTH_CODE = "xspice_bridge_width_exceeded"

#: The XSPICE bridge code models the bound applies to.
BRIDGE_MODEL_KINDS = ("dac_bridge", "adc_bridge")

#: Cap on the include closure the corner path follows, matching ``sim.py``'s
#: ``_MAX_DECLARATION_FILES``: past it the scan stops, never raises.
_MAX_CLOSURE_FILES = 256

#: Offending cards listed by name before the message falls back to a count.
_MAX_LISTED = 10

_MODEL_RE = re.compile(r"^\.model\s+(\S+)\s+(\w+)", re.IGNORECASE)
_VECTOR_RE = re.compile(r"\[(.*?)\]", re.DOTALL)
_PORT_SPLIT_RE = re.compile(r"[\s,]+")


class BridgeViolation(NamedTuple):
    """One over-wide bridge card: the file label it was read under, the
    A-card's instance name, the bridge model it names, that model's kind
    (``dac_bridge``/``adc_bridge``) and its widest node vector."""

    file: str
    card: str
    model: str
    kind: str
    width: int
    unit: str | None = None


def bridge_models(cards: Iterable[str]) -> dict[str, str]:
    """``{model name: kind}`` of every ``dac_bridge``/``adc_bridge``
    ``.model`` card, both lower-cased. The model type is read up to its
    parameter list, so ``dac_bridge(...)``, ``dac_bridge (...)`` and a bare
    ``dac_bridge`` all match."""
    models: dict[str, str] = {}
    for card in cards:
        match = _MODEL_RE.match(card)
        if match and match.group(2).lower() in BRIDGE_MODEL_KINDS:
            models[match.group(1).lower()] = match.group(2).lower()
    return models


def bridge_width(card: str) -> int:
    """The widest bracketed node vector on one A-card. Tokens inside the
    brackets are counted; a ``%``-prefixed port-type modifier (``%v``,
    ``%d``, ...) is not a node and is left out. ``0`` when the card has no
    bracketed vector."""
    widths = []
    for group in _VECTOR_RE.findall(card):
        nodes = [
            token
            for token in _PORT_SPLIT_RE.split(group)
            if token and not token.startswith("%")
        ]
        widths.append(len(nodes))
    return max(widths, default=0)


def scan_texts(texts: Iterable[tuple[str, str]]) -> list[BridgeViolation]:
    """Over-wide bridge cards across ``(label, text)`` sources, in source
    order then card order. Pure text-in/findings-out, no I/O. An ordinary
    analog netlist pays no more than one case-insensitive search per source:
    the line scan runs only when some source mentions a bridge model."""
    sources = list(texts)
    if not any(_mentions_bridge(text) for _, text in sources):
        return []
    cards = [
        (label, card)
        for label, text in sources
        for card in circuit_lines(logical_lines(text))
    ]
    models = bridge_models(card for _, card in cards)
    violations: list[BridgeViolation] = []
    for label, card in cards:
        violation = _card_violation(label, card, models)
        if violation is not None:
            violations.append(violation)
    return violations


def _card_violation(
    label: str, card: str, models: dict[str, str]
) -> BridgeViolation | None:
    """The violation one logical card contributes, or ``None``: only an
    A-card (first token starts with ``a``) whose *last* token names a
    collected bridge model -- the shape a bridge instance card has, the
    model following its node vectors -- is read, and only when its widest
    vector exceeds the bound."""
    tokens = card.split()
    if not tokens or tokens[0][0].lower() != "a":
        return None
    kind = models.get(tokens[-1].lower())
    if kind is None:
        return None
    width = bridge_width(card)
    if width > MAX_XSPICE_BRIDGE_WIDTH:
        return BridgeViolation(label, tokens[0], tokens[-1], kind, width)
    return None


def netlist_closure(netlist_path: str) -> list[tuple[str, str]]:
    """``(path, text)`` of a corner request's netlist and every locally
    readable file its ``.include``/``.inc``/``.lib <file> <section>``
    directives reach, recursively, each file once (by real path), in include
    order, at most :data:`_MAX_CLOSURE_FILES` in total. A target that does not
    resolve to a readable file here -- ``$VAR``, a PDK root, a missing file --
    is skipped without being read."""
    texts: list[tuple[str, str]] = []
    seen: set[str] = set()
    queue = [netlist_path]
    index = 0
    while index < len(queue) and len(seen) < _MAX_CLOSURE_FILES:
        path = queue[index]
        index += 1
        real = os.path.realpath(path)
        if real in seen:
            continue
        seen.add(real)
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError:
            continue
        texts.append((path, text))
        base_dir = os.path.dirname(os.path.abspath(path))
        queue.extend(
            target
            for target in (
                _resolve_include(ref, base_dir) for ref in _include_references(text)
            )
            if target is not None
        )
    return texts


def deck_unit_closure(unit: dict[str, Any]) -> list[tuple[str, str]]:
    """``(name, text)`` of one planned deck unit's deck and its staged text
    includes, labelled by their unit-relative names, each file once. The
    closure itself was already resolved by ``sim_decks._scan_deck_closure``,
    so only host-resolved targets are absent here. A ``.osdi`` binary library
    is staged but holds no cards and is not read."""
    files = [(unit["deck"]["name"], unit["deck"]["staged"])]
    files.extend(
        (item["name"], item["staged"])
        for item in unit["includes"]
        if not item["name"].lower().endswith(".osdi")
    )
    texts: list[tuple[str, str]] = []
    seen: set[str] = set()
    for name, path in files:
        real = os.path.realpath(path)
        if real in seen:
            continue
        seen.add(real)
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError:
            continue
        texts.append((name, text))
    return texts


def validate_netlist(netlist_path: str, *, engine: str) -> None:
    """Refuse an over-wide XSPICE bridge card anywhere in a corner request's
    netlist closure; a no-op for every engine but ngspice."""
    if engine != "ngspice":
        return
    _refuse(scan_texts(netlist_closure(netlist_path)))


def validate_deck_units(units: Iterable[dict[str, Any]]) -> None:
    """Refuse an over-wide XSPICE bridge card in any planned deck-list unit,
    naming the unit's ``id`` alongside the file and card."""
    violations: list[BridgeViolation] = []
    for unit in units:
        violations.extend(
            violation._replace(unit=unit["id"])
            for violation in scan_texts(deck_unit_closure(unit))
        )
    _refuse(violations)


def _refuse(violations: list[BridgeViolation]) -> None:
    if not violations:
        return
    raise SimError(_message(violations), code=XSPICE_BRIDGE_WIDTH_CODE)


def _message(violations: list[BridgeViolation]) -> str:
    bound = MAX_XSPICE_BRIDGE_WIDTH
    lines = [
        f"XSPICE bridge node vector exceeds the {XSPICE_BRIDGE_WIDTH_ENGINE} "
        f"bound of {bound} nodes -- refused before dispatch:"
    ]
    for violation in violations[:_MAX_LISTED]:
        where = f"deck unit {violation.unit!r}, " if violation.unit else ""
        lines.append(
            f"  {where}{violation.file}: A-card {violation.card!r} uses "
            f"{violation.kind} model {violation.model!r} with a "
            f"{violation.width}-node vector"
        )
    if len(violations) > _MAX_LISTED:
        lines.append(f"  ... and {len(violations) - _MAX_LISTED} more")
    kinds = "/".join(sorted({violation.kind for violation in violations}))
    lines.append(
        f"ngspice does not refuse a wider bridge card: {XSPICE_BRIDGE_WIDTH_ENGINE} "
        "corrupts its own heap (a realloc failure from 150 nodes, SIGSEGV from "
        "400+) and an off-host run then reports only `engine_killed`, naming "
        f"neither the card nor its width. Split each offending card into "
        f"several {kinds} cards of at most {bound} nodes each"
    )
    return "\n".join(lines)


def _mentions_bridge(text: str) -> bool:
    lowered = text.lower()
    return any(kind in lowered for kind in BRIDGE_MODEL_KINDS)


def _include_references(text: str) -> list[str]:
    """Raw file references of the ``.include``/``.inc``/``.lib <file> <sect>``
    cards of one text, in order. A one-token ``.lib <section>`` definition
    names no file; an inline comment is dropped by the shared rule first."""
    lowered = text.lower()
    if ".inc" not in lowered and ".lib" not in lowered:
        return []
    references: list[str] = []
    for raw in text.splitlines():
        stripped = raw.lstrip()
        if not stripped.startswith("."):
            continue
        line = strip_spice_inline_comment(stripped).strip()
        parts = line.split()
        word = parts[0].lower()
        if word in (".include", ".inc") and len(parts) >= 2:
            references.append(line.split(None, 1)[1])
        elif word == ".lib" and len(parts) >= 3:
            references.append(" ".join(parts[1:-1]))
    return references


def _resolve_include(reference: str, base_dir: str) -> str | None:
    """The local path an include reference names, or ``None`` when it names
    nothing readable here (a ``$VAR``/PDK-root target is the executing
    host's to resolve, never expanded on this one)."""
    path = os.path.expanduser(reference.strip().strip("\"'"))
    if not os.path.isabs(path):
        path = os.path.join(base_dir, path)
    return path if os.path.isfile(path) else None
