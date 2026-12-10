"""``hints.short_nets.nets`` on the ``klayout-runset`` engine (issue #9731).

A device body terminal that a schematic reference places on a net of its own
while the layout draws it on a labelled rail could not be tied on this
engine: ``deck_vars.implicit_nets`` joins same-named *layout* nets, the
runset's own reader rejects a ``V`` short card, and ``reference.source_cards``
takes ``"open"`` only. What remained was a hand-derived copy of the reference,
whose report then bound the copy -- its path and
``environment.reference_sha256`` -- with no record of the source or the edit.

``hints.short_nets.nets`` now joins the reference *text* where
``source_cards: "open"`` already acts, before top handling and ``subckt-call``
conversion, so the report keeps binding the schematic flow's own file. Each
group is ``[canonical, m2, m3, ...]``: in every ``.subckt`` (and at top level)
a node token naming ``m2..mN`` is rewritten to ``canonical``, spelled as the
request gives it. The canonical need not exist in that scope -- it connects
to a same-named port there or becomes a local node -- and a scope naming no
replaced member is left alone.

The join is lexical, like the package's other SPICE pre-passes: only the
top-level file's own text is read, never what its ``.include`` lines pull in,
and only node positions of element cards change -- never parameters (but for
the ``SUB=`` value that is a poly resistor's substrate), model names,
``.subckt`` headers or directives. Two rules keep a typo or a wrong
group order visible rather than silent: a member naming no node of the
reference, and a replaced member that a ``.subckt`` declares as a port (the
port of a renamed interface net would be left dangling), are request errors.

Kept out of :mod:`klayout_tools.lvs_runset_reference`, which sits at its
file-size ceiling. Imports nothing from it or from :mod:`klayout_tools.lvs`.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from typing import Any, NamedTuple

from ._spice_text import strip_spice_inline_comment
from .lvs_base import LvsError
from .lvs_runset_sg13g2_cards import PASSIVE_CARD_SHAPES, sg13g2_model_name
from .lvs_runset_top import promoted_wrapper_name
from .netlist_block_wrapper import uncomment_xschem_wrapper
from .netlist_normalize import split_params

#: One token of a card: its text and its ``[start, end)`` in the card's own
#: text, so a node is replaced in place and every other byte -- spacing,
#: comments, the line breaks of a continuation -- is kept.
Span = tuple[str, int, int]

#: A ``.subckt`` name as the reference spells it, or ``None`` at top level.
Scope = str | None

#: The CDL pin/model separators, which are not terminals of the card.
_SEPARATORS = frozenset({"/", "\\"})

#: A poly resistor's substrate riding a parameter, as IHP's CDL writes it.
_SUB_PARAM = re.compile(r"\$?SUB=", re.IGNORECASE)


class NetTies(NamedTuple):
    """A joined reference: the ``text`` the runset reads (the same object when
    nothing was renamed), the request's ``groups`` as given (``[]`` without a
    hint), and the ``renames`` applied -- one ``{"scope", "from", "to"}`` row
    per group, scope and replaced member, in that order."""

    text: str
    groups: list[list[str]]
    renames: list[dict[str, Any]]

    @property
    def echo(self) -> dict[str, Any]:
        """The report's top-level ``hints`` echo: the request's own groups,
        replayed by ``--check --rerun``; nothing without a hint."""
        if not self.groups:
            return {}
        return {"hints": {"short_nets": {"nets": [list(g) for g in self.groups]}}}


def klayout_only(field: str, engine: str) -> str:
    """The refusal a request field earns on ``engine`` when only the
    ``klayout`` engine applies it."""
    return (
        f"request.{field} is only supported for engine 'klayout' -- the {engine} "
        "engine delegates the whole compare to the PDK's own runset"
    )


def _nets_only(engine: str) -> str:
    return (
        'request.hints.short_nets must declare "nets" as a non-empty list of net '
        f'groups on engine \'{engine}\' (e.g. {{"nets": [["RAIL", "body"]]}}) '
        "-- \"devices\" is only supported for engine 'klayout'"
    )


def _refuse(field: str, engine: str) -> LvsError:
    """The engine's existing ``klayout``-only refusal for ``request.<field>``,
    pointing at the one ``hints`` shape the runset engine does take."""
    return LvsError(
        klayout_only(field, engine)
        + "; only hints.short_nets.nets is accepted here, as a text-level join "
        "of the reference before the runset reads it (see docs/cli/lvs.md, "
        '"klayout-runset")'
    )


def parse_runset_short_nets(hints: Any, engine: str) -> list[list[str]]:
    """The ``hints.short_nets.nets`` groups a ``klayout-runset`` request may
    carry, or ``[]`` without a hint (issue #9731).

    ``hints`` may hold only ``short_nets``, holding only ``nets``: the other
    entries need the ``klayout`` engine's netlist objects, which the runset
    path never builds, and stay refused with the engine's existing message.
    ``nets`` is a list of groups, each two or more distinct non-empty net
    names (SPICE names are case-insensitive), and no net may sit in two
    groups -- a second group naming it would make the join depend on group
    order. Every other shape is a request error naming the field or group.
    """
    if hints is None:
        return []
    if not isinstance(hints, dict):
        raise _refuse("hints", engine)
    for key in sorted(str(key) for key in hints if key != "short_nets"):
        raise _refuse(f"hints.{key}", engine)
    spec = hints.get("short_nets")
    if not isinstance(spec, dict):
        raise LvsError(_nets_only(engine))
    for key in sorted(str(key) for key in spec if key != "nets"):
        raise _refuse(f"hints.short_nets.{key}", engine)
    nets = spec.get("nets")
    if not isinstance(nets, list) or not nets:
        raise LvsError(_nets_only(engine))
    return validated_groups(nets)


def refuse_unsupported_fields(request: Mapping[str, Any], engine: str) -> None:
    """Refuse the request fields only the ``klayout`` engine applies, with the
    engine's own message -- or accept ``hints.short_nets.nets`` (issue #9731).

    ``parameter_tolerance`` and every other ``hints`` entry need the netlist
    objects the runset path never builds. The net groups are joined in the
    reference text instead, so they pass here and are checked against that
    text when the reference is staged.
    """
    parse_runset_short_nets(request.get("hints"), engine)
    if request.get("parameter_tolerance") is not None:
        raise LvsError(klayout_only("parameter_tolerance", engine))


def validated_groups(nets: Sequence[Any]) -> list[list[str]]:
    """``nets`` as plain lists, or :class:`LvsError` naming the bad group.

    The shape messages are the ``klayout`` engine's own
    (:func:`klayout_tools.lvs_short_nets._short_nets_merge_nets`), so one
    malformed group reads the same on either engine.
    """
    groups: list[list[str]] = []
    for group in nets:
        if (
            not isinstance(group, list)
            or len(group) < 2
            or not all(isinstance(name, str) and name for name in group)
        ):
            raise LvsError(
                "hints.short_nets.nets entries must be a list of two or "
                "more reference net names to merge into one net -- got "
                f"{group!r}"
            )
        if len({name.lower() for name in group}) < 2:
            raise LvsError(
                "hints.short_nets.nets entries must name two or more distinct "
                f"nets (SPICE names are case-insensitive) -- got {group!r}"
            )
        groups.append(list(group))
    return _disjoint(groups)


def _disjoint(groups: list[list[str]]) -> list[list[str]]:
    """``groups`` again, or :class:`LvsError` when two of them name one net."""
    first_group: dict[str, int] = {}
    for index, group in enumerate(groups):
        for name in group:
            earlier = first_group.setdefault(name.lower(), index)
            if earlier != index:
                raise LvsError(
                    f"hints.short_nets.nets: reference net {name!r} is named by "
                    f"two groups, {groups[earlier]!r} and {group!r} -- name "
                    "each net once (every member after the first is rewritten "
                    "to the first)"
                )
    return groups


def request_net_ties(text: str, request: Mapping[str, Any], path: str) -> NetTies:
    """:func:`tie_reference_nets` for a ``klt lvs`` request document.

    The ``hints`` are validated for the runset engine here too, so an
    unsupported shape is a request error even for a caller that reaches the
    staging step without ``refuse_unsupported``.
    """
    from .lvs_runset import RUNSET_ENGINE

    return tie_reference_nets(
        text,
        parse_runset_short_nets(request.get("hints"), RUNSET_ENGINE),
        path,
        layout_top=(request.get("layout") or {}).get("top"),
        ref_top=(request.get("reference") or {}).get("top"),
    )


def tie_reference_nets(
    text: str,
    groups: Sequence[Sequence[str]],
    path: str,
    *,
    layout_top: str | None = None,
    ref_top: str | None = None,
) -> NetTies:
    """Join ``groups`` in the reference ``text`` (issue #9731).

    Returns the rewritten text, the groups as given, and one ``{"scope",
    "from", "to"}`` row per scope in which a replaced member occurred, in
    request order. ``path`` is only named in errors. ``layout_top``/
    ``ref_top`` are the request's two top selectors: the ports of the xschem
    ``**.subckt`` wrapper count as declared ports exactly when top handling
    will promote it for them.

    Raises :class:`LvsError`, never a silent no-op, when a replaced member is
    a port of some ``.subckt`` (naming net, group and subckt) or when a
    member names no node of the text -- neither on a card's node position,
    nor as a ``.subckt`` port or a ``.global``.
    """
    if not groups:
        return NetTies(text, [], [])
    checked = validated_groups(groups)
    members = {name.lower(): name for group in checked for name in group}
    replaced = {name.lower(): group[0] for group in checked for name in group[1:]}
    ports = _port_owners(text, layout_top, ref_top)
    for group in checked:
        for name in group[1:]:
            subckt = ports.get(name.lower())
            if subckt is not None:
                raise LvsError(
                    f"hints.short_nets.nets: reference net {name!r} in group "
                    f"{list(group)!r} is a port of subckt {subckt!r} -- renaming "
                    "an interface net would leave that cell's port dangling; "
                    "name the port first in its group instead (every other "
                    "member is rewritten to the first)"
                )
    lines, seen, applied, order = _rewrite(text, members, replaced, set(ports))
    for group in checked:
        for name in group:
            if name.lower() not in seen:
                raise LvsError(
                    f"hints.short_nets.nets: reference net {name!r} in group "
                    f"{list(group)!r} names no node of the reference text "
                    f"{path!r} (only the top-level reference file is read, not "
                    "the files its .include lines pull in)"
                )
    renames = [
        {"scope": scope, "from": name, "to": group[0]}
        for group in checked
        for scope in order
        for name in group[1:]
        if (scope, name) in applied
    ]
    # Nothing renamed: the caller's text, as the same object.
    return NetTies("\n".join(lines) if applied else text, checked, renames)


def _port_owners(
    text: str, layout_top: str | None, ref_top: str | None
) -> dict[str, str]:
    """Lower-cased port name -> the first ``.subckt`` (as written) declaring
    it a port.

    A ``.subckt`` header declares a node even where no card uses it, so a
    member naming only a port is not "unknown"; a replaced member that is a
    port is refused whatever its scope. Scanned on the text with the xschem
    wrapper promoted when top handling will promote it, so the top sheet's
    ports count exactly when they will be an interface.
    """
    if promoted_wrapper_name(text, layout_top=layout_top, ref_top=ref_top):
        text = uncomment_xschem_wrapper(text, require_complete=True)[0]
    owners: dict[str, str] = {}
    for _, raw in _cards(text.split("\n")):
        tokens = [token for token, _, _ in _token_spans(raw)]
        if len(tokens) < 2 or tokens[0].lower() != ".subckt":
            continue
        positional, _ = split_params(tokens[2:])
        for port in positional:
            for name in port.split(","):
                owners.setdefault(name.lower(), tokens[1])
    return owners


def _rewrite(
    text: str,
    members: Mapping[str, str],
    replaced: Mapping[str, str],
    seen: set[str],
) -> tuple[list[str], set[str], set[tuple[Scope, str]], list[Scope]]:
    """Replace every node token of a replaced member in place.

    Returns the rewritten lines, the member names seen (added to the ``seen``
    passed in, which already holds the declared ports), the ``(scope, member)``
    pairs renamed, and the scopes by first appearance, top level first. A
    card naming no member at all is not tokenized.
    """
    lines = text.split("\n")
    applied: set[tuple[Scope, str]] = set()
    order: list[Scope] = [None]
    scope: list[str] = []
    for start, raw in _cards(lines):
        first = raw.lstrip()[0]
        if first == ".":
            _track(scope, order, seen, raw)
        elif any(name in raw.lower() for name in members):
            raw, renamed = _join_card(raw, members, replaced, seen)
            if renamed:
                applied.update(
                    (scope[-1] if scope else None, members[key]) for key in renamed
                )
                lines[start : start + raw.count("\n") + 1] = raw.split("\n")
    return lines, seen, applied, order


def _join_card(
    raw: str,
    members: Mapping[str, str],
    replaced: Mapping[str, str],
    seen: set[str],
) -> tuple[str, list[str]]:
    """``raw`` with each node token of a replaced member rewritten in place to
    its canonical, and the lower-cased names renamed; records what was seen."""
    edits: list[tuple[int, int, str]] = []
    renamed: list[str] = []
    for token, begin, end in _node_spans(_token_spans(raw)):
        key = token.lower()
        if key not in members:
            continue
        seen.add(key)
        if key in replaced:
            edits.append((begin, end, replaced[key]))
            renamed.append(key)
    for begin, end, target in reversed(edits):
        raw = raw[:begin] + target + raw[end:]
    return raw, renamed


def _track(scope: list[str], order: list[Scope], seen: set[str], raw: str) -> None:
    """Follow one directive: ``.subckt``/``.ends`` move the scope a card
    belongs to, ``.global`` declares nodes."""
    tokens = [token for token, _, _ in _token_spans(raw)]
    keyword = tokens[0].lower()
    if keyword == ".subckt":
        name = tokens[1] if len(tokens) > 1 else ""
        scope.append(name)
        if name not in order:
            order.append(name)
    elif keyword.startswith(".ends") and scope:
        scope.pop()
    elif keyword == ".global":
        seen.update(token.lower() for token in tokens[1:])


def _cards(lines: Sequence[str]) -> Iterator[tuple[int, str]]:
    """``(first line index, text)`` of each logical card of ``lines``: a line
    that is not blank, a comment or an orphan continuation, with every
    following ``+`` line joined by a newline so a position in ``text`` maps
    back to its own line. A comment is a ``*`` line or one the package's
    shared inline-comment rule leaves empty (a line that opens with ``$`` or
    ``;``), so every card yielded has at least one token."""
    start = 0
    while start < len(lines):
        end = start + 1
        line = lines[start]
        if line.lstrip()[:1] in ("*", "+") or not strip_spice_inline_comment(line):
            start = end
            continue
        while end < len(lines) and lines[end].lstrip().startswith("+"):
            end += 1
        yield start, "\n".join(lines[start:end])
        start = end


def _token_spans(raw: str) -> list[Span]:
    """``(token, start, end)`` for each whitespace-separated token of a card's
    ``raw`` text, one physical line of it at a time.

    Whitespace-delimited, which is all node positions ever need: a node name
    carries no space. The package's shared inline-comment rule ends a line's
    tokens (a standalone ``$`` is a comment, a ``$`` glued to its neighbours
    is a name such as ``$1``), and the ``+`` opening a continuation line is
    not one of them.
    """
    tokens: list[Span] = []
    offset = 0
    for index, line in enumerate(raw.split("\n")):
        kept = strip_spice_inline_comment(line)
        words = kept.split()
        cursor = 0
        if index and words:
            # A continuation line: its leading `+` opens it and is no token,
            # glued to the first word or standing alone.
            cursor = len(kept) - len(kept.lstrip()) + 1
            words = ([words[0][1:]] if words[0][1:] else []) + words[1:]
        for word in words:
            begin = line.index(word, cursor)
            tokens.append((word, offset + begin, offset + begin + len(word)))
            cursor = begin + len(word)
        offset += len(line) + 1
    return tokens


def _node_count(letter: str, positional: Sequence[str]) -> int:
    """How many leading ``positional`` tokens of an element card are node names.

    ``X``: every token between the name and the subcircuit name. ``D``/``V``/
    ``I``: two. ``M``/``Q``: three or four, ``J``/``Z``: three, the model name
    being the last positional token. ``R``/``C``/``L`` are
    :func:`_passive_nodes`. A letter this does not know has no node rewritten
    rather than a guess.
    """
    if letter == "X":
        return max(len(positional) - 1, 0)
    if letter in "DVI":
        return 2
    if letter in "MQJZ":
        return min(4 if letter in "MQ" else 3, max(len(positional) - 1, 0))
    return 0


def _passive_nodes(spans: list[Span], letter: str) -> list[Span]:
    """The nodes of an ``R``/``C``/``L`` card: two, or -- where one of IHP's
    native models is named -- that model's own count, taken from the front of
    the tokens before it (a two-terminal card may carry its value there).
    Every native ``R`` model is a poly resistor, and a poly resistor whose
    card carries a value takes its substrate from a ``SUB=`` parameter instead:
    that parameter's value is its third node, as IHP's ``CustomReader`` reads
    it (``rewrite_poly_with_sub_param``).
    """
    body = [span for span in spans[1:] if span[0] not in _SEPARATORS]
    plain = [span for span in body if "=" not in span[0]]
    for index, (token, _, _) in enumerate(plain):
        shape = PASSIVE_CARD_SHAPES.get(sg13g2_model_name(token, letter))
        if shape is None or shape[0] != letter:
            continue
        substrate = next((s for s in body if _SUB_PARAM.match(s[0])), None)
        if letter == "R" and substrate is not None:
            return [*plain[:2], _value(substrate)]
        return plain[: min(index, shape[1])]
    return plain[:2]


def _value(span: Span) -> Span:
    """The part of a ``KEY=value`` token after the ``=``."""
    token, begin, end = span
    cut = token.index("=") + 1
    return token[cut:], begin + cut, end


def _node_spans(spans: list[Span]) -> list[Span]:
    """The node-name tokens of the element card ``spans`` describes."""
    letter = spans[0][0][0].upper()
    if letter in "RCL":
        return _passive_nodes(spans, letter)
    positional = [span for span in spans[1:] if span[0] not in _SEPARATORS]
    names, _ = split_params([token for token, _, _ in positional])
    return positional[: _node_count(letter, names)]
