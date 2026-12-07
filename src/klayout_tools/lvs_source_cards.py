"""``reference.source_cards`` for ``klt lvs`` (issue #9183).

A schematic-derived reference SPICE netlist commonly carries independent
source cards -- a bias current source (``I``), a supply voltage source
(``V``) -- and none has a layout counterpart. KLayout's ``NetlistSpiceReader``
rejects each one outright (``Not a known element type``), so such a reference
failed at the read: exit 1, an error envelope on stderr, no report, and no
request option to drop the cards. ``reference.source_cards`` opts in, per
element letter, to one stated LVS treatment (``"open"`` or ``"short"``) that
is applied to the reference *text* before KLayout parses it, so the committed
report binds the unmodified file. The ``klayout-runset`` engine stages the
same filter ahead of its own reference preparation, ``"open"`` only
(:func:`filter_source_cards`, :func:`open_source_card_disclosures`; issue
#9316).

Kept out of :mod:`klayout_tools.lvs`, which is size-ratcheted: this module
imports nothing from it (``LvsError`` comes from
:mod:`klayout_tools.lvs_base`), so the import graph stays acyclic. The
reference-text pre-pass the read goes through (:func:`prepare_reference_text`)
lives here too, and with it the ``.include`` quoting that pre-pass already
did (issue #4605).
"""

from __future__ import annotations

import os
import re
import tempfile
from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

from .lvs_base import LvsError
from .netlist_normalize import quote_spice_includes, tokenize

#: Issue #9183: ``request.reference.source_cards`` removed one independent
#: source card from the reference before it was read (always a warning; one
#: entry per removed card). Defined here, not in ``lvs`` -- the same
#: self-contained-category convention ``lvs_layout_short_nets`` uses -- so
#: this module stays import-cycle-free.
CATEGORY_REFERENCE_SOURCE_CARD_APPLIED = "reference.source_card_applied"

#: The independent source element letters the opt-in covers. Controlled
#: sources (``E``/``G``/``F``/``H``), behavioural sources (``B``) and mutual
#: inductance (``K``) are out of scope (#9183): the reader keeps rejecting
#: them and no policy entry names them.
SOURCE_CARD_LETTERS = ("I", "V")

#: What a selected card does to the connectivity of its two nodes: ``open``
#: leaves them distinct, ``short`` joins them in the circuit owning the card.
SOURCE_CARD_ACTIONS = ("open", "short")

#: The engines that accept ``request.reference.source_cards``: the curated
#: ``klayout`` engine (both treatments) and, for ``"open"`` only, the PDK
#: ``klayout-runset`` engine (issue #9316 -- a ``"short"`` joins nets in the
#: netlist klt itself parses, and on that engine the runset's own reader owns
#: the parse).
SOURCE_CARD_ENGINES = ("klayout", "klayout-runset")

#: KLayout's SPICE reader files elements written outside every ``.subckt``
#: under this circuit name.
_TOP_LEVEL_CIRCUIT = ".TOP"

#: KLayout's own reader diagnostic for an element letter it does not know.
_UNKNOWN_ELEMENT_RE = re.compile(r"Not a known element type: '(.)'")


class SourceCard(NamedTuple):
    """One reference source card the opt-in removed before the read (#9183).

    Every field is read off the original text before any conversion:
    ``element`` is the upper-case element letter, ``instance``/``nodes``/
    ``circuit`` are spelled as the file spells them (``circuit`` is ``None``
    for a card outside every ``.subckt``), ``line`` is the one-based source
    line of the card's first physical line, and ``action`` is the policy's
    ``"open"``/``"short"``.
    """

    element: str
    instance: str
    nodes: tuple[str, str]
    circuit: str | None
    line: int
    action: str


def parse_source_cards(value: Any, form: str, engine: str) -> dict[str, str] | None:
    """Resolve ``request.reference.source_cards`` into the ``{<letter>:
    <action>}`` policy, or ``None`` when the field is absent or ``null``
    (issue #9183).

    Keys are the independent source element letters ``I``/``V`` in any case
    (normalised to upper case, so equivalent spellings echo identically);
    values are ``"open"``/``"short"``. A non-object value, an empty object, an
    unsupported letter, another value, or one letter named twice with
    different actions is a request error -- never a silent no-op. So is an
    explicit value on an engine outside :data:`SOURCE_CARD_ENGINES` (the
    policy is applied to the reference netlist ``klt lvs`` stages itself; the
    netgen engine has no equivalent hook in this scope) or beside
    ``form: "gate-level-verilog"`` (Verilog carries no SPICE source cards).
    On ``"klayout-runset"`` only ``"open"`` is accepted: a ``"short"`` is a
    request error too (issue #9316).
    """
    if value is None:
        return None
    if not isinstance(value, dict):
        raise LvsError(
            "request.reference.source_cards must be a JSON object mapping an "
            'independent source element letter to "open" or "short", e.g. '
            '{"I": "open", "V": "short"}'
        )
    if not value:
        raise LvsError(
            "request.reference.source_cards must declare at least one element "
            'letter (e.g. {"I": "open"})'
        )
    policy: dict[str, str] = {}
    for letter, action in value.items():
        key = letter.upper() if isinstance(letter, str) else ""
        if key not in SOURCE_CARD_LETTERS:
            raise LvsError(
                f"request.reference.source_cards: {letter!r} is not an "
                "independent source element letter (supported: 'I', 'V'; "
                "controlled sources 'E'/'G'/'F'/'H', behavioural sources 'B' "
                "and mutual inductance 'K' are not supported)"
            )
        if action not in SOURCE_CARD_ACTIONS:
            raise LvsError(
                "request.reference.source_cards["
                f'{letter!r}] must be "open" or "short" -- got {action!r}'
            )
        if key in policy and policy[key] != action:
            raise LvsError(
                f"request.reference.source_cards names {key!r} twice with "
                f"different actions ({policy[key]!r} and {action!r})"
            )
        policy[key] = action
    _refuse_unsupported_policy(policy, form, engine)
    return policy


def _refuse_unsupported_policy(
    policy: Mapping[str, str], form: str, engine: str
) -> None:
    """Refuse a resolved ``policy`` that ``form`` or ``engine`` cannot apply."""
    if engine not in SOURCE_CARD_ENGINES:
        raise LvsError(
            "request.reference.source_cards is only supported for engines "
            "'klayout' and 'klayout-runset' -- it filters the reference "
            "netlist before it is read, and the netgen engine has no "
            'equivalent hook in this scope (see docs/cli/lvs.md, "Engine")'
        )
    if form == "gate-level-verilog":
        raise LvsError(
            "request.reference.source_cards has no effect on a "
            '"gate-level-verilog" reference, which is Verilog and carries no '
            "SPICE source cards -- omit it for that reference.form"
        )
    if engine != "klayout" and "short" in policy.values():
        raise LvsError(_short_refusal(policy, engine))


def _short_refusal(policy: Mapping[str, str], engine: str) -> str:
    """Why ``engine`` refuses a ``"short"`` entry of ``policy`` (issue #9316).

    The curated engine applies ``"short"`` by joining the two nets of the
    circuit it parsed itself. On the runset engine the PDK's own reader owns
    that parse, so klt cannot join nets inside it: the treatment is refused
    rather than dropped.
    """
    letters = ", ".join(
        repr(key) for key in SOURCE_CARD_LETTERS if policy.get(key) == "short"
    )
    return (
        'request.reference.source_cards: "short" is not supported for '
        f"{letters} by engine '{engine}' -- the two nets are joined in the "
        "reference netlist klt parses itself, and on this engine the runset's "
        "own reader owns that parse; when the nodes must be joined, have the "
        "schematic flow export an LVS reference that represents that "
        "connectivity, or use engine 'klayout' (see docs/cli/lvs.md, "
        '"klayout-runset")'
    )


def _logical_line(lines: Sequence[str], start: int) -> tuple[int, str]:
    """``(index past the card, card text)`` for the logical line that begins
    at ``lines[start]``: every following ``+`` continuation is folded onto it
    with a single space, the way :func:`fold_spice_continuations` does."""
    end = start + 1
    while end < len(lines) and lines[end].strip().startswith("+"):
        end += 1
    return end, " ".join(
        [lines[start].strip(), *(lines[i].strip()[1:] for i in range(start + 1, end))]
    )


def _track_scope(scope: list[str], card: str) -> None:
    """Keep ``scope`` holding the enclosing ``.subckt`` names, as written."""
    keyword = card.split(None, 1)[0].lower()
    if keyword == ".subckt":
        names = tokenize(card)
        scope.append(names[1] if len(names) > 1 else "")
    elif keyword.startswith(".ends") and scope:
        scope.pop()


def _take_source_card(
    card: str,
    policy: Mapping[str, str],
    scope: list[str],
    line: int,
    path: str,
    records: list[SourceCard],
) -> bool:
    """Record ``card`` in ``records`` when its element letter is selected."""
    tokens = tokenize(card)
    letter = tokens[0][0].upper()
    if letter not in policy:
        return False
    if len(tokens) < 3:
        raise LvsError(
            f"request.reference.source_cards: card {tokens[0]!r} at "
            f"{path}, line {line} names fewer than two nodes"
        )
    records.append(
        SourceCard(
            letter,
            tokens[0],
            (tokens[1], tokens[2]),
            scope[-1] if scope else None,
            line,
            policy[letter],
        )
    )
    return True


def strip_source_cards(
    text: str, policy: Mapping[str, str], path: str
) -> tuple[str, list[SourceCard]]:
    """Remove every selected source card from SPICE ``text``, returning the
    rewritten text and one :class:`SourceCard` per removed card in file order
    (issue #9183).

    Lexical, like the other reference pre-passes: a non-comment, non-directive
    line is an element card named by its first letter (KLayout's own reading
    -- it reports ``e`` for a line whose ``.ends`` lost its dot), a ``+`` line
    continues the card above it, and ``.subckt``/``.ends`` track the circuit
    that owns each card. A removed card's every physical line becomes an
    empty line, so each surviving card keeps the line number the reader
    reports for it. Only this text is filtered: a selected card inside a file
    an ``.include`` pulls in is not seen here.
    """
    lines = text.split("\n")
    records: list[SourceCard] = []
    scope: list[str] = []
    start = 0
    while start < len(lines):
        end, card = _logical_line(lines, start)
        first = card[:1]
        if first == ".":
            _track_scope(scope, card)
        elif first not in ("", "*", "+") and _take_source_card(
            card, policy, scope, start + 1, path, records
        ):
            lines[start:end] = [""] * (end - start)
        start = end
    return "\n".join(lines), records


class SourceCardFilter(NamedTuple):
    """What :func:`filter_source_cards` did to one reference text (issue
    #9316): the text with the selected cards blanked out (the same object
    when nothing was removed), the normalised ``{letter: action}`` policy
    (``None`` without one) and one :class:`SourceCard` per removed card, in
    file order."""

    text: str
    policy: dict[str, str] | None
    removed: list[SourceCard]


def filter_source_cards(
    text: str, reference_spec: Mapping[str, Any], path: str, engine: str
) -> SourceCardFilter:
    """Resolve ``reference_spec["source_cards"]`` for ``engine`` and remove
    the selected cards from the reference ``text`` (issue #9316).

    The ``klayout-runset`` engine's staging step: the policy is validated
    here like anywhere else (a malformed one, or a ``"short"`` that engine
    cannot apply, is a request error), and the cards leave the text exactly
    as :func:`strip_source_cards` blanks them -- ahead of every other
    preparation, so each record keeps the line numbers of the caller's own
    file.
    """
    form = reference_spec.get("form", "plain-element")
    policy = parse_source_cards(reference_spec.get("source_cards"), form, engine)
    if policy is None:
        return SourceCardFilter(text, None, [])
    stripped, removed = strip_source_cards(text, policy, path)
    return SourceCardFilter(stripped, policy, removed)


def _spice_copy(text: str) -> str:
    """A temp ``.spice`` file holding ``text``; the caller removes it."""
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".spice", delete=False, encoding="utf-8"
    ) as tmp:
        tmp.write(text)
    return tmp.name


def quote_includes_for_read(
    text: str, path: str, form: str
) -> tuple[str, str, str | None]:
    """Issue #4605: KLayout's SPICE reader truncates an unquoted `.include`
    path at a `-`; quote (and absolutize) it, via a temp copy so the caller's
    file is never modified. Returns ``(text, read_path, tmp_path)``.

    Moved here from :mod:`klayout_tools.lvs` (size-ratcheted) unchanged:
    :func:`prepare_reference_text` runs it after the source-card removal.

    A ``"subckt-call"`` reference's quoted *relative* `.include`/`.inc` paths
    are absolutized too (issue #9313): its converter consumes ``text`` and the
    converted netlist is read from a scratch file in the temp directory, from
    which KLayout would resolve them against the wrong directory.

    That scratch-file read is also the only one whose base is the file the
    reference *resolves to* (``realpath``): KLayout reads a relative
    ``.include`` of a reference it opens in place from there, whether the
    reference itself or a directory above it is a symlink, so any other base
    would load a different library. Every other form keeps the directory of
    the path as given (``abspath``), as before the issue: the layout-plan port
    recovery reads such a reference's unquoted includes from there
    (``test_symlinked_root_uses_reader_include_for_ports``).
    """
    if form == "gate-level-verilog":
        return text, path, None
    subckt_call = form == "subckt-call"
    resolved = os.path.realpath(path) if subckt_call else os.path.abspath(path)
    quoted = quote_spice_includes(
        text, os.path.dirname(resolved), resolve_quoted=subckt_call
    )
    if quoted is text:
        return text, path, None
    if form == "subckt-call":
        return quoted, path, None
    copy = _spice_copy(quoted)
    return quoted, copy, copy


def prepare_reference_text(
    text: str,
    path: str,
    form: str,
    policy: Mapping[str, str] | None,
    records: list[SourceCard] | None,
) -> tuple[str, str, str | None]:
    """The reference-text pre-pass before KLayout reads anything (issue
    #9183): drop ``policy``'s source cards, then quote ``.include`` paths as
    before (:func:`quote_includes_for_read`). Returns ``(text, read_path,
    tmp_path)``; ``path`` itself is never rewritten, so the report's
    ``reference_sha256`` still hashes the file the schematic flow produced.

    Each removed card is collected into ``records`` for the disclosure
    :func:`apply_source_cards` builds. A ``subckt-call`` reference needs no
    file of its own here (its converter consumes ``text`` and writes one);
    a plain-element one whose text changed gets a temp copy, as the
    ``.include`` quoting already does. With no policy -- or a Verilog
    reference, which carries no SPICE cards -- this is the ``.include``
    quoting alone, exactly as before the issue.
    """
    removed: list[SourceCard] = []
    if policy and form != "gate-level-verilog":
        text, removed = strip_source_cards(text, policy, path)
        if records is not None:
            records.extend(removed)
    text, read_path, tmp_path = quote_includes_for_read(text, path, form)
    if removed and tmp_path is None and form != "subckt-call":
        tmp_path = read_path = _spice_copy(text)
    return text, read_path, tmp_path


#: What an ``open`` card leaves behind: its two nodes stay two nets unless
#: something else joins them.
_OPEN_OUTCOME = "the two nets stay distinct unless something else joins them"


def _join_short(record: SourceCard, netlist: Any) -> tuple[bool, str]:
    """Join the two nodes of a ``short`` record in the circuit that owns the
    card; ``(joined, outcome)``. A node nothing else connects is not a net
    once the card is gone, so a pair that is not two distinct nets is left
    alone and said so -- never an error, never a silent claim."""
    if record.action != "short":
        return False, _OPEN_OUTCOME
    circuit = netlist.circuit_by_name(record.circuit or _TOP_LEVEL_CIRCUIT)
    nets = (
        [circuit.net_by_name(name) for name in record.nodes]
        if circuit
        else [None, None]
    )
    missing = [
        name for name, net in zip(record.nodes, nets, strict=True) if net is None
    ]
    if missing:
        return False, (
            "no nets were joined: node(s) "
            + ", ".join(repr(name) for name in missing)
            + " have no other connection in that circuit"
        )
    if nets[0] is nets[1]:
        return False, "no nets were joined: the two nodes are already one net"
    circuit.join_nets(nets[0], nets[1])
    return True, (
        f"nets {record.nodes[0]!r} and {record.nodes[1]!r} are joined in that circuit"
    )


def _disclosure(record: SourceCard, joined: bool, outcome: str) -> dict[str, Any]:
    from .lvs_mismatch import _mismatch

    owner = (
        f"reference circuit {record.circuit!r}"
        if record.circuit
        else "the reference's top level"
    )
    return _mismatch(
        CATEGORY_REFERENCE_SOURCE_CARD_APPLIED,
        "warning",
        "request.reference.source_cards removed source card "
        f"{record.instance!r} ({record.element}) on nodes {record.nodes[0]!r} "
        f"and {record.nodes[1]!r} of {owner} (line {record.line}) before the "
        "reference was read and applied the requested treatment "
        f'"{record.action}" to its nodes: {outcome} -- this treatment was '
        "asserted by the request, not read from the reference netlist, so the "
        "source's own connection was not compared (see docs/cli/lvs.md, "
        "'reference.source_card_applied')",
        "reference",
        details={
            "element": record.element,
            "instance": record.instance,
            "nodes": list(record.nodes),
            "circuit": record.circuit,
            "line": record.line,
            "action": record.action,
            "joined": joined,
        },
    )


def apply_source_cards(
    records: Sequence[SourceCard], netlist: Any
) -> list[dict[str, Any]]:
    """Apply each removed card's connectivity treatment to the reference
    ``netlist`` and return one
    :data:`CATEGORY_REFERENCE_SOURCE_CARD_APPLIED` disclosure per card
    (issue #9183).

    ``records`` is what the read collected (``[]`` for every request that
    does not opt in, a clean no-op). A ``short`` joins its two nets in the
    circuit that owns the card -- and nowhere else, so a same-named node of a
    sibling circuit stays its own net; an ``open`` changes nothing. Must run
    before anything else reads the reference topology (flatten, combine, the
    comparer). The entries never change ``status``: they disclose what the
    compare did not see.
    """
    return [_disclosure(record, *_join_short(record, netlist)) for record in records]


def open_source_card_disclosures(
    records: Sequence[SourceCard],
) -> list[dict[str, Any]]:
    """One :data:`CATEGORY_REFERENCE_SOURCE_CARD_APPLIED` warning per removed
    card for the ``klayout-runset`` engine (issue #9316), which applies
    ``"open"`` only: the cards are gone from the staged copy handed to the
    runset, nothing joins their nodes, and the same disclosure format says
    so. The entries never touch ``status`` or coverage.
    """
    return [_disclosure(record, False, _OPEN_OUTCOME) for record in records]


def source_card_hint(error: str, policy: Mapping[str, str] | None) -> str:
    """The remedy to append to a "could not parse reference netlist" message
    when KLayout rejected a card for its element letter (issue #9183).

    With no policy entry for that letter the hint names the opt-in; with one
    it says why the card survived the filter (it is not in the top-level
    reference file's own text). Any other diagnostic gets ``""``, so an
    unrelated parser error keeps its own message.
    """
    match = _UNKNOWN_ELEMENT_RE.search(error)
    if match is None:
        return ""
    letter = match.group(1).upper()
    if policy and letter in policy:
        return (
            f" (note: request.reference.source_cards already selects "
            f"{letter!r}, but this card is not in the top-level reference "
            "file's own text: reference.source_cards filters that file only, "
            "not the files its .include/.lib lines pull in)"
        )
    if letter in SOURCE_CARD_LETTERS:
        return (
            " (hint: an independent source card has no layout counterpart "
            "and KLayout's SPICE reader rejects it; opt in with "
            'request.reference.source_cards, e.g. "source_cards": '
            f'{{"{letter}": "open"}} -- "open" leaves its two nets distinct, '
            '"short" joins them, and each removed card is disclosed in the '
            'report (see docs/cli/lvs.md, "reference.source_cards"))'
        )
    return ""
