"""One alter-validation call's reading of its netlist (issue #8618).

``analysis_steps[].alter`` and ``analysis.passes[].alter`` are checked before
dispatch against the same netlist for four things: a DC target declared with an
explicit transient waveform, a DC target that only names a ``.param``, an AC
target that names no element, and -- behind the last two -- the
``.include``/``.lib`` closure that decides whether an element is really absent.
Each check used to reopen the root file and re-walk the closure on its own.

:class:`AlterNetlistScan` reads the root once and computes each scan (and the
closure) at most once, lazily, so a call whose root already settles the question
never opens an include. It is built per validator call and never cached across
requests: an edited netlist is always read afresh. The shortcuts, the
unresolved-include deferral and the diagnostics are exactly the ones the
separate reads had. Every card is followed to the file ngspice loads for it,
through the shared include search (issue #10657).
"""

from __future__ import annotations

import functools
import os
import re
from collections.abc import Sequence
from typing import NamedTuple

from ._spice_text import circuit_lines, logical_lines
from .sim_errors import SimError
from .sim_include_expand import MAX_FILES, Card, DeckExpansion
from .sim_include_reader import ClosureReader

_WAVEFORM_KEYWORDS = frozenset(
    {"pwl", "pulse", "sin", "exp", "sffm", "am", "trnoise", "trrandom", "external"}
)


def _top_level_waveform_sources(netlist_text: str) -> dict[str, str]:
    """Map lower-cased top-level independent voltage-source names to the
    explicit waveform keyword (``pwl``/``pulse``/``sin``/...) they declare.
    Sources declared inside ``.subckt`` bodies are ignored; sources with no
    waveform (bare value or ``dc``) are absent from the result."""
    found: dict[str, str] = {}
    depth = 0
    for line in logical_lines(netlist_text):
        lowered = line.lower()
        if lowered.startswith("."):
            word = lowered.split(None, 1)[0]
            if word == ".subckt":
                depth += 1
            elif word == ".ends":
                depth = max(0, depth - 1)
            continue
        if depth or lowered[0] != "v":
            continue
        # Name, two nodes, then value/DC/waveform specification. Spaces
        # between a keyword and its "(" are tolerated.
        tokens = lowered.replace("(", " ( ").split()
        if len(tokens) < 4:
            continue
        spec = " ".join(tokens[3:]).replace(" ( ", "(")
        for token in spec.split():
            if token in _WAVEFORM_KEYWORDS or any(
                token.startswith(k + "(") for k in _WAVEFORM_KEYWORDS
            ):
                found[tokens[0]] = re.match(r"[a-z]+", token).group(0)  # type: ignore[union-attr]
                break
    return found


#: ``.param`` assignment names: ``name=`` (not ``==``), once ``{...}`` and
#: quoted expressions have been blanked out of the line.
_PARAM_DECL_NAME_RE = re.compile(r"(?:^|[\s,])([a-z_][a-z0-9_]*)\s*=(?!=)")
_PARAM_DECL_EXPR_RE = re.compile(r"\{[^{}]*\}|'[^']*'|\"[^\"]*\"")

#: Bound on the ``.include``/``.lib`` files followed while looking for an
#: element a ``.param``-only target might really name. Past it the
#: declaration counts as unresolved (never rejected).
_MAX_DECLARATION_FILES = 256


class _NetlistDeclarations(NamedTuple):
    """Lexical top-level declarations of one netlist file (#2867)."""

    #: Lower-cased names assigned by a top-level ``.param`` card.
    params: set[str]
    #: Lower-cased names of top-level elements (first token of a card).
    elements: set[str]
    #: Top-level ``V`` source name -> its value/waveform specification.
    voltage_specs: dict[str, str]
    #: Raw file references of ``.include``/``.inc``/``.lib <file> <sect>``.
    includes: list[str]


def _netlist_declarations(netlist_text: str) -> _NetlistDeclarations:
    """Scan a netlist's top level for ``.param`` names, element names and
    include references. ``.subckt`` bodies and ``.control`` blocks are
    skipped; ``.lib`` *section* bodies (``.lib tt`` ... ``.endl``) count as
    top level, since a loaded section is."""
    decl = _NetlistDeclarations(set(), set(), {}, [])
    depth = 0
    for line in circuit_lines(logical_lines(netlist_text)):
        word = line.split(None, 1)[0].lower()
        if word == ".subckt":
            depth += 1
        elif word == ".ends":
            depth = max(0, depth - 1)
        elif not depth:
            _record_declaration(decl, line)
    return decl


def _record_declaration(decl: _NetlistDeclarations, line: str) -> None:
    """Record one top-level card (outside any ``.subckt``) into ``decl``."""
    lowered = line.lower()
    parts = line.split()
    word = parts[0].lower()
    if word in (".include", ".inc") and len(parts) >= 2:
        decl.includes.append(line.split(None, 1)[1].strip())
    elif word == ".lib" and len(parts) >= 3:
        decl.includes.append(" ".join(parts[1:-1]))
    elif word == ".param" and len(parts) > 1:
        body = _PARAM_DECL_EXPR_RE.sub(" 0 ", lowered.split(None, 1)[1])
        decl.params.update(_PARAM_DECL_NAME_RE.findall(body))
    elif not word.startswith("."):
        decl.elements.add(word)
        if word.startswith("v") and len(parts) >= 4:
            decl.voltage_specs[word] = " ".join(lowered.split()[3:])


#: Each corner deck's ``(library, section)`` cards, in deck order.
Decks = Sequence[Sequence[tuple[str, str]]]


def _included_elements(
    netlist_path: str,
    text: str | None = None,
    param_file: str | None = None,
    decks: Decks = (),
) -> set[str] | None:
    """Element names declared at the top level of every file the netlist
    pulls in through ``.include``/``.lib`` (recursively), or ``None`` when
    any reference cannot be resolved and read -- an unresolved declaration
    is never assumed absent. ``text`` is the netlist's own, already read."""
    closure = _walk_included_declarations(netlist_path, text, param_file, decks)
    return None if not closure[2] else closure[0]


def _included_declarations(
    netlist_path: str,
    text: str | None = None,
    param_file: str | None = None,
    decks: Decks = (),
) -> tuple[set[str], set[str]] | None:
    """``(elements, params)`` declared at the top level of every file in the
    ``.include``/``.lib`` closure (see :func:`_included_elements`; the same
    walk also collects the ``.param`` names, issue #3035)."""
    elements, params, complete = _walk_included_declarations(
        netlist_path, text, param_file, decks
    )
    return (elements, params) if complete else None


def _walk_included_declarations(
    netlist_path: str,
    text: str | None = None,
    param_file: str | None = None,
    decks: Decks = (),
) -> tuple[set[str], set[str], bool]:
    """``(elements, params, complete)`` of what the deck reads through
    ``param_file`` and the netlist (``text`` when the caller has read it).

    The cards are the ones the deck ends up with (issue #10657): the parameter
    file is read first, each card names the file ngspice loads for it, a
    ``.lib`` card pulls in only its own section, and a file included inside a
    ``.subckt`` declares nothing global. ``decks`` are the corners' own
    library sections, which expand before the netlist's ``.lib`` cards and so
    join its search; a name counts only when every corner's deck has it.
    ``complete`` is ``False`` when a card the deck follows could not be
    resolved and read, or the file bound was passed. The walk still reads
    every other reference, so the two sets hold all the declarations this host
    *could* read (issue #9463's near-miss warning reads them; an inconclusive
    closure still never proves an element absent)."""
    found = [_deck_declarations(netlist_path, text, param_file, ())]
    if decks and found[0][3]:
        found = [
            _deck_declarations(netlist_path, text, param_file, deck) for deck in decks
        ]
    elements = set.intersection(*(deck[0] for deck in found))
    params = set.intersection(*(deck[1] for deck in found))
    return elements, params, all(deck[2] for deck in found)


def _deck_declarations(
    netlist_path: str,
    text: str | None,
    param_file: str | None,
    sections: Sequence[tuple[str, str]],
) -> tuple[set[str], set[str], bool, bool]:
    """One deck's :func:`_walk_included_declarations`, and whether a ``.lib``
    card of the parameter file or netlist names a library."""
    walk = DeckExpansion(
        ClosureReader(expand_variables=True), max_files=_MAX_DECLARATION_FILES
    )
    if text is not None:
        walk.preload(netlist_path, text)
    read = walk.deck_reads(param_file, netlist_path)
    complete = all(
        cards is not None or path is None
        for path, cards in zip((param_file, netlist_path), read, strict=True)
    )
    param_cards, netlist_cards = (cards or [] for cards in read)
    has_library = any(card.kind == "lib" for card in (*param_cards, *netlist_cards))
    deck = list(walk.in_place(param_cards))
    libraries: list[Card] = []
    for path, section in sections:
        walk.max_files += MAX_FILES  # not counted against the netlist's bound
        libraries += walk.section(path, section)
    deck += walk.in_place(netlist_cards)
    complete = complete and all(card.kind != "unresolved" for card in deck)
    own = os.path.realpath(netlist_path)  # its elements are the caller's
    lines = [
        card.code
        for card in (*libraries, *deck)
        if card.kind != "unresolved"
        and (card.path != own or card.code.lstrip().startswith("."))
    ]
    decl = _netlist_declarations("\n".join(lines))
    return decl.elements, decl.params, complete, has_library


def _supply_near_misses(name: str, elements: set[str]) -> list[str]:
    """Voltage-source names a ``corners.supply_v`` key plausibly meant
    (issue #9463), the key-without-its-type-letter match first.

    The key is the source's full element name, type letter included, so a
    source ``Vclkhi`` is keyed ``vclkhi``. Two misspellings of such a key are
    read against ``elements``: without its type letter (``clkhi``) and with a
    different one (``iclkhi``). A hierarchical name is never a near miss, and
    an element the key names exactly is not one either."""
    name = name.strip().lower()
    if not name or "." in name:
        return []
    candidates = dict.fromkeys(("v" + name, "v" + name[1:]))
    return [c for c in candidates if c != name and c in elements]


def _classify_declared_targets(
    decl: _NetlistDeclarations, included: set[str] | None, targets: list[str]
) -> tuple[dict[str, list[str]], list[str]]:
    """Return parameter-only targets with source hints, and unknown supply names.

    ``included`` is the element names of the include closure, ``None`` when it
    could not be resolved. An incomplete include closure cannot establish that
    an element is absent. Hierarchical names can address elements outside the
    top-level scan.
    """
    if included is None:
        return {}, []
    elements = decl.elements | included
    param_only: dict[str, list[str]] = {}
    unknown: list[str] = []
    for target in targets:
        name = target.strip().lower()
        if name in elements:
            continue
        if name in decl.params:
            pattern = re.compile(rf"(?<![a-z0-9_]){re.escape(name)}(?![a-z0-9_])")
            param_only[target] = sorted(
                source
                for source, spec in decl.voltage_specs.items()
                if pattern.search(spec)
            )
        elif "." not in name:
            unknown.append(target)
    return param_only, unknown


def has_ac_value(target: str) -> bool:
    """True when the element ``target`` names has an AC value to ``alter``: an
    independent source (V/I) or a resistor. ngspice's capacitors and inductors
    have no ``ac`` parameter (``alter`` logs an error and solves on at the old
    value), so they are refused before launch."""
    return target[:1].lower() in ("v", "i", "r")


class AlterNetlistScan:
    """The root netlist text and what the alter checks derive from it.

    A root that cannot be read as UTF-8 gives no verdict from any check: no
    waveform is known, no ``.param`` is reported and no AC source is rejected.
    """

    def __init__(
        self, netlist_path: str, param_file: str | None = None, decks: Decks = ()
    ) -> None:
        self.netlist_path = netlist_path
        self.param_file = param_file  # ``models.param_file``, read first
        self.decks = decks
        try:
            with open(netlist_path, encoding="utf-8") as handle:
                self._text: str | None = handle.read()
        except (OSError, UnicodeDecodeError):
            self._text = None

    @functools.cached_property
    def waveforms(self) -> dict[str, str]:
        """Map lower-cased top-level source names to explicit waveform keywords."""
        return {} if self._text is None else _top_level_waveform_sources(self._text)

    @functools.cached_property
    def _declarations(self) -> _NetlistDeclarations | None:
        return None if self._text is None else _netlist_declarations(self._text)

    @functools.cached_property
    def _included(self) -> set[str] | None:
        """Element names the include closure declares, or ``None`` when any
        reference cannot be resolved and read (an unresolved declaration is
        never assumed absent). Walked once per scan."""
        decl = self._declarations
        if decl is None:
            return None
        return _included_elements(
            self.netlist_path, self._text, self.param_file, self.decks
        )

    def param_only_targets(self, targets: list[str]) -> dict[str, list[str]]:
        """The ``alter`` targets that name a top-level ``.param`` and no
        element (#2867), each mapped to the top-level voltage sources whose
        value references that parameter (a hint for the error message).

        ngspice evaluates ``.param`` expressions when it parses the deck, and
        ``alter <param>=<value>`` addresses no device: ngspice logs ``no such
        device or model name`` and simulates the nominal value, so a sweep over
        such a key reports N identical ``pass`` corners. A target is only
        reported when the lexical scan is conclusive: a name declared as an
        element anywhere the scan can see is not a ``.param``-only name, and
        when an ``.include``/``.lib`` reference cannot be resolved nothing is
        reported. Hierarchical names never match (a ``.param`` name has no
        dot). The include closure is only walked when a target names a
        ``.param`` the root does not also declare as an element."""
        decl = self._declarations
        if decl is None:
            return {}
        if (decl.params - decl.elements).isdisjoint(t.strip().lower() for t in targets):
            return {}
        return _classify_declared_targets(decl, self._included, targets)[0]

    def check_ac_targets_exist(self, targets: list[tuple[str, str]]) -> None:
        """Reject a missing AC target (a source or a resistor) only when the
        whole include tree was readable. Each pair gives the element name and
        its request location for diagnostics."""
        if not targets:
            return
        decl = self._declarations
        included = self._included
        if decl is None or included is None:
            return
        known = decl.elements | included
        for source, location in targets:
            if source.strip().lower() not in known:
                raise SimError(
                    f"{location} names no element in "
                    "the netlist -- ngspice would ignore it and solve at the "
                    "nominal AC value"
                )
