"""Names an ngspice ``.control`` block can address, for a written deck (issue #9207).

``klt extract`` writes an anonymous net as ``\\$6``, a merged-label net as
``A|B`` and a device instance as ``M$1``. ngspice parses all three, but its
control language cannot *name* any of them: ``v(\\$6)`` is "no such
variable", ``v(A|B)`` is a syntax error and ``@m.x$1.m0[id]`` does not
resolve, so a hand-written testbench can measure only nets that carry one
plain label. Issues #312, #1162 and #2145 each removed a parse hazard; none
made the names addressable.

``klt extract --safe-spice-names`` opts in to a final text pass over the
written deck that renames every node and instance token to
``[A-Za-z0-9_]+``:

- a leading ``\\$`` or ``$`` becomes ``n_`` (``\\$6`` -> ``n_6``);
- every other character outside ``[A-Za-z0-9_]`` becomes ``_`` (``A|B`` ->
  ``A_B``, ``M$1`` -> ``M_1`` -- a card's instance token starts with its class
  letter, so its ``$`` is never the leading character);
- a rename that lands on a spelling another name already holds gets the
  ``_dup<n>`` suffix ``extract_parasitics.py`` uses for its own instance
  names (issue #765).

The module is pure text processing -- it never imports ``klayout.db`` -- so
the renamer is unit-testable without KLayout. :func:`build_name_map` derives
the renames from the names a report already knows; :func:`apply_name_map`
rewrites only the *name positions* of a deck: the ports of a ``.SUBCKT``
header, the nets of a ``.GLOBAL`` card, and the instance and node tokens of
element cards. Model names, parameters, subcircuit names and ``*`` comment
lines are never touched -- the deck is never regex-substituted as a whole.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

#: The one character set a renamed token may contain.
_SAFE_NAME_RE = re.compile(r"[A-Za-z0-9_]+\Z")
_UNSAFE_CHAR_RE = re.compile(r"[^A-Za-z0-9_]")

#: ``NetlistSpiceWriter``'s escapes for a node-name character it will not
#: write raw: ``\xHH`` for ``|``, ``-``, ``=``, a space and every non-ASCII
#: byte, with a further backslash in front when such an escape opens the
#: name (``-EN`` is written ``\\x2dEN``); and a backslash before a leading
#: ``!``, ``[``, ``]``, ``/``, ``#``, ``$``, ``+``, ``.`` or ``\``.
_WRITER_HEX_ESCAPE_RE = re.compile(r"\\x([0-9a-fA-F]{2})")
_WRITER_DIRECT_ESCAPE_RE = re.compile(r"\\(.)")
_WRITER_BACKSLASH_PAIR_RE = re.compile(r"\\\\")
_TOKEN_RE = re.compile(r"\S+")

#: The writer's own provenance comment, emitted directly above every device
#: and subcircuit card and naming the instance by its expanded name -- the
#: exact split of a card's instance token into class letter and name.
_INSTANCE_COMMENT_RE = re.compile(r"\* (device|cell) instance (\S+) ", re.IGNORECASE)

ANONYMOUS_PREFIX = "n_"
COLLISION_SUFFIX = "_dup"

_COMMENT = "comment"
_OTHER = "other"
_SUBCKT = "subckt"
_GLOBAL = "global"
_ELEMENT = "element"
_CONTINUATION = "continuation"


def is_safe_spice_name(name: str) -> bool:
    """``True`` when ``name`` already matches ``[A-Za-z0-9_]+``."""
    return _SAFE_NAME_RE.match(name) is not None


def safe_spice_name(name: str) -> str:
    """The rule, before any collision suffix: a leading ``\\$`` or ``$``
    becomes ``n_``, every other character outside ``[A-Za-z0-9_]`` becomes
    ``_``. A name that is already safe is returned unchanged."""
    body = name
    prefix = ""
    if name.startswith("\\$"):
        body, prefix = name[2:], ANONYMOUS_PREFIX
    elif name.startswith("$"):
        body, prefix = name[1:], ANONYMOUS_PREFIX
    return prefix + _UNSAFE_CHAR_RE.sub("_", body)


@dataclass
class _Namespace:
    """One collision namespace: the safe spellings already taken and the
    renames assigned into it so far."""

    taken: set[str]
    renames: dict[str, str] = field(default_factory=dict)
    suffixed: set[str] = field(default_factory=set)

    def assign(self, name: str) -> str:
        base = safe_spice_name(name)
        candidate = base
        count = 0
        while candidate in self.taken:
            count += 1
            candidate = f"{base}{COLLISION_SUFFIX}{count}"
        self.taken.add(candidate)
        self.renames[name] = candidate
        if count:
            self.suffixed.add(name)
        return candidate


def build_name_map(
    names: Iterable[str], *, reserved: Iterable[str] = ()
) -> dict[str, str]:
    """``{name: safe spelling}`` for every unsafe name in ``names``, assigned
    in sorted order so the result never depends on iteration order.

    A name that is already safe keeps its spelling and is absent from the
    result, but it *reserves* that spelling: an unsafe name that sanitizes
    onto it takes ``_dup<n>`` instead (``A|B`` beside an existing ``A_B`` ->
    ``A_B_dup1``), as does the second of two names that sanitize alike.
    ``reserved`` holds spellings that must stay free without being names to
    rename themselves."""
    ordered = sorted(set(names))
    space = _Namespace(
        taken={name for name in ordered if is_safe_spice_name(name)} | set(reserved)
    )
    for name in ordered:
        if not is_safe_spice_name(name):
            space.assign(name)
    return space.renames


@dataclass(frozen=True)
class SafeSpiceRenames:
    """What :func:`apply_name_map` did to one deck.

    ``nets`` is the complete node map in force for the deck -- every unsafe
    net name the caller supplied and every port renamed on the spot, each
    from its report spelling to what the deck now carries; ``instances``
    maps each renamed card instance token as it stood on the card (``M$1``)
    to what replaced it (``M_1``); ``devices`` maps the bare
    ``devices[].name`` of every renamed device to the ``spice_name`` its card
    now carries after the class letter (``$1`` -> ``_1``); ``suffixed``
    lists, sorted, the names in both namespaces that needed a ``_dup<n>``
    suffix."""

    nets: dict[str, str]
    instances: dict[str, str]
    devices: dict[str, str]
    suffixed: tuple[str, ...]
    # Pre-sanitization deck aliases for same-labelled nets in the report circuit.
    top_net_aliases: dict[tuple[int, str], str] = field(default_factory=dict)

    def report_block(self) -> dict[str, Any]:
        """The report's additive ``safe_spice_names`` block: every rename by
        kind, keys sorted, plus the names that needed a collision suffix."""
        return {
            "nets": dict(sorted(self.nets.items())),
            "devices": dict(sorted(self.devices.items())),
            "instances": dict(sorted(self.instances.items())),
            "collisions": list(self.suffixed),
        }


def _decode_hex_escapes(token: str) -> str:
    raw = bytearray()
    pos = 0
    for match in _WRITER_HEX_ESCAPE_RE.finditer(token):
        raw += token[pos : match.start()].encode("utf-8")
        raw.append(int(match.group(1), 16))
        pos = match.end()
    raw += token[pos:].encode("utf-8")
    return raw.decode("utf-8", errors="replace")


def _decode_escapes(token: str) -> str:
    """Every ``\\xHH`` as its byte, then every remaining ``\\c`` as ``c``."""
    return _WRITER_DIRECT_ESCAPE_RE.sub(r"\1", _decode_hex_escapes(token))


def report_spellings_of_deck_token(token: str) -> tuple[str, ...]:
    """The report spellings a node token may stand for as
    ``NetlistSpiceWriter`` wrote it, in the order to try them: the writer's
    escapes decoded and a dot joined to ``_`` (the rewrites
    :func:`klayout_tools.extract_base.spice_safe_net_name` applies to
    ``Net.expanded_name()``). Every backslash is read as an escape first
    (``\\!EN`` -> ``!EN``, ``a\\x2db`` -> ``a-b``, ``\\\\x2dEN`` -> ``-EN``);
    then a ``\\\\`` pair as the leading backslash of a label that carries one
    (``\\x2dEN``). The first spelling the map holds wins; a token with
    neither a backslash nor a dot is its own only spelling."""
    if "\\" not in token and "." not in token:
        return (token,)
    pairs = _WRITER_BACKSLASH_PAIR_RE.split(token)
    readings = (_decode_escapes(token), "\\".join(map(_decode_escapes, pairs)))
    return tuple(dict.fromkeys(reading.replace(".", "_") for reading in readings))


def apply_name_map(
    spice_text: str,
    net_map: Mapping[str, str],
    *,
    circuit_names: Iterable[str] = (),
) -> tuple[str, SafeSpiceRenames]:
    """Rewrite the node and instance tokens of ``spice_text`` per ``net_map``
    (from :func:`build_name_map`) and return ``(text, renames)``.

    Only name positions are examined: the ports after a ``.SUBCKT`` name (on
    the header and its ``+`` continuation lines), every net of a ``.GLOBAL``
    card, and on an element card its leading instance token plus every
    following token that a header, a ``.GLOBAL`` card or ``net_map`` knows as
    a node. A token the writer escaped is looked up by each report spelling
    it may stand for (:func:`report_spellings_of_deck_token`). Everything
    else -- comments, the other dot-cards, a model name, a parameter, a
    subcircuit name -- is left byte-for-byte, and so is any line with nothing
    to rename.

    Instance tokens are renamed as a whole in their own namespace, so a
    device's ``spice_name`` is its card token less the class letter the
    ``* device instance`` comment above the card discloses. The last token of
    an ``X`` card that names a circuit in ``circuit_names`` is a subcircuit
    call target, never a node, even when an unsafe net shares its spelling.

    An unsafe port on a ``.SUBCKT`` or ``.GLOBAL`` line that ``net_map`` does
    not know (a declared pin ``--tie-declared-pins`` appends) is renamed on
    the spot and recorded, and the cards that name it later follow; an
    unknown unsafe token on an element card is never guessed at.
    """
    lines = spice_text.split("\n")
    tokenized = [_TOKEN_RE.findall(line) for line in lines]
    kinds = [_line_kind(tokens) for tokens in tokenized]
    owners = _owner_kinds(kinds)

    lookup = dict(net_map)
    fallback = _Namespace(taken=set(net_map.values()))
    survey = _survey_deck(tokenized, kinds, owners, fallback)
    instances = _Namespace(
        taken={token for token in survey.instance_tokens if is_safe_spice_name(token)}
    )
    for token in sorted(survey.instance_tokens - instances.taken):
        instances.assign(token)

    circuits = set(circuit_names)
    devices: dict[str, str] = {}
    out: list[str] = []
    card_head = ""
    for line, tokens, kind, owner in zip(lines, tokenized, kinds, owners, strict=True):
        if kind in (_COMMENT, _OTHER) or not tokens:
            out.append(line)
            continue
        continuation = kind == _CONTINUATION
        if owner in (_SUBCKT, _GLOBAL):
            changes = _header_changes(tokens, owner, continuation, lookup, fallback)
        else:
            card_head = tokens[0] if kind == _ELEMENT else card_head
            changes = _element_changes(
                tokens,
                card_head,
                continuation,
                lookup,
                instances,
                survey.anchors,
                circuits,
                devices,
            )
        out.append(_splice(line, changes) if changes else line)

    net_suffixed = {
        name for name, safe in net_map.items() if safe != safe_spice_name(name)
    }
    return "\n".join(out), SafeSpiceRenames(
        nets=dict(lookup),
        instances=instances.renames,
        devices=devices,
        suffixed=tuple(sorted(net_suffixed | fallback.suffixed | instances.suffixed)),
    )


@dataclass
class _Survey:
    """What one read-only walk over the deck collects before any rewrite."""

    instance_tokens: set[str] = field(default_factory=set)
    anchors: dict[str, tuple[str, bool]] = field(default_factory=dict)


def _survey_deck(
    tokenized: list[list[str]],
    kinds: list[str],
    owners: list[str],
    fallback: _Namespace,
) -> _Survey:
    """Every element card's instance token, each card token's
    ``* device instance``/``* cell instance`` anchor, and the safe node
    spellings a header already uses (which an on-the-spot port rename must
    not land on)."""
    survey = _Survey()
    pending: tuple[str, bool] | None = None
    for tokens, kind, owner in zip(tokenized, kinds, owners, strict=True):
        if kind == _COMMENT:
            pending = _comment_anchor(tokens)
        elif kind == _CONTINUATION:
            continue
        else:
            anchor, pending = pending, None
            if kind == _ELEMENT:
                survey.instance_tokens.add(tokens[0])
                if anchor is not None and _anchored(tokens[0], anchor[0]):
                    survey.anchors[tokens[0]] = anchor
            elif owner in (_SUBCKT, _GLOBAL):
                fallback.taken.update(_safe_node_tokens(tokens, owner))
    return survey


def _comment_anchor(tokens: list[str]) -> tuple[str, bool] | None:
    """``(expanded name, is a device)`` from the writer's own provenance
    comment, or ``None`` for any other comment line."""
    match = _INSTANCE_COMMENT_RE.match(" ".join(tokens))
    if match is None:
        return None
    return match.group(2), match.group(1).lower() == "device"


def _safe_node_tokens(tokens: list[str], owner: str) -> set[str]:
    return {
        token
        for _, _, token in _node_tokens(tokens, owner, False)
        if is_safe_spice_name(token)
    }


def _header_changes(
    tokens: list[str],
    owner: str,
    continuation: bool,
    lookup: dict[str, str],
    fallback: _Namespace,
) -> dict[int, str]:
    """A ``.SUBCKT`` or ``.GLOBAL`` line: every node position, renamed on the
    spot when ``lookup`` does not know it -- nothing but a node can appear
    there."""
    changes: dict[int, str] = {}
    for index, keep, token in _node_tokens(tokens, owner, continuation):
        renamed = _rename_or_mint(token, lookup, fallback)
        if renamed is not None:
            changes[index] = keep + renamed
    return changes


def _element_changes(
    tokens: list[str],
    card_head: str,
    continuation: bool,
    lookup: dict[str, str],
    instances: _Namespace,
    anchors: Mapping[str, tuple[str, bool]],
    circuits: set[str],
    devices: dict[str, str],
) -> dict[int, str]:
    """One line of an element card: the instance token (first line only)
    and the node tokens ``lookup`` knows. An unknown token is never guessed
    at here -- without arity the pass cannot tell a node from a parameter."""
    changes: dict[int, str] = {}
    if not continuation:
        _rename_instance(tokens[0], instances, anchors, devices, changes)
    for index, keep, token in _node_tokens(tokens, _ELEMENT, continuation):
        if _is_call_target(index, tokens, card_head, circuits):
            continue
        renamed = _rename_node(token, lookup, exact_allowed="=" not in token)
        if renamed is not None:
            changes[index] = keep + renamed
    return changes


def _rename_instance(
    head: str,
    instances: _Namespace,
    anchors: Mapping[str, tuple[str, bool]],
    devices: dict[str, str],
    changes: dict[int, str],
) -> None:
    """Rename the card's instance token and, for a device the writer's
    comment anchored, record the ``spice_name`` left after the class letter."""
    if is_safe_spice_name(head):
        return
    changes[0] = instances.renames[head]
    anchor = anchors.get(head)
    if anchor is not None and anchor[1]:
        devices[anchor[0]] = changes[0][len(head) - len(anchor[0]) :]


def _is_call_target(
    index: int, tokens: list[str], card_head: str, circuits: set[str]
) -> bool:
    """The last token of an ``X`` card when it names a known circuit: a
    subcircuit call target, never a node."""
    return (
        index == len(tokens) - 1
        and card_head[:1] in ("X", "x")
        and tokens[index] in circuits
    )


def _line_kind(tokens: list[str]) -> str:
    if not tokens or tokens[0].startswith("*"):
        return _COMMENT
    head = tokens[0]
    if head.startswith("+"):
        return _CONTINUATION
    if head.startswith("."):
        upper = head.upper()
        if upper == ".SUBCKT":
            return _SUBCKT
        return _GLOBAL if upper == ".GLOBAL" else _OTHER
    return _ELEMENT


def _owner_kinds(kinds: list[str]) -> list[str]:
    """Per line, the kind of card it belongs to: a ``+`` line's owner is the
    card line before it, whatever that was."""
    owners: list[str] = []
    current = _OTHER
    for kind in kinds:
        owners.append(current if kind == _CONTINUATION else kind)
        if kind != _CONTINUATION:
            current = kind
    return owners


def _node_tokens(
    tokens: list[str], owner: str, continuation: bool
) -> list[tuple[int, str, str]]:
    """``(index, keep, token)`` for every node position of one line of an
    element, ``.SUBCKT`` or ``.GLOBAL`` card: ``token`` is what a rename
    replaces and ``keep`` the text before it inside the same whitespace
    token that must stay -- a ``+`` glued to a continuation line's first
    node, which the writer never emits but ngspice accepts."""
    if not continuation:
        start = 2 if owner == _SUBCKT else 1
        return [(index, "", token) for index, token in enumerate(tokens[start:], start)]
    if tokens == ["+"]:
        return []
    if tokens[0] == "+":
        return [(index, "", token) for index, token in enumerate(tokens[1:], 1)]
    return [(0, "+", tokens[0][1:]), *((i, "", t) for i, t in enumerate(tokens[1:], 1))]


def _anchored(card_token: str, name: str) -> bool:
    return len(card_token) > len(name) and card_token.endswith(name)


def _rename_node(
    token: str, lookup: Mapping[str, str], *, exact_allowed: bool = True
) -> str | None:
    """The deck spelling ``lookup`` gives ``token``, or ``None`` to leave it.
    A token the writer escaped is looked up by each report spelling it may
    stand for; with ``exact_allowed`` off (a parameter on an element card)
    only that path runs, so ``L=1U`` the parameter is never taken for a net
    that is *reported* as ``L=1U`` and written ``L\x3d1U``."""
    if is_safe_spice_name(token):
        return None
    if exact_allowed and token in lookup:
        return lookup[token]
    for spelling in report_spellings_of_deck_token(token):
        if spelling != token and spelling in lookup:
            return lookup[spelling]
    return None


def renamed_node_spelling(token: str, name_map: Mapping[str, str]) -> str:
    """The spelling :func:`apply_name_map` leaves a node ``token`` of the
    written deck with: the mapped one, or ``token`` itself when it is already
    safe or ``name_map`` does not know it."""
    renamed = _rename_node(token, name_map)
    return token if renamed is None else renamed


def _rename_or_mint(
    token: str, lookup: dict[str, str], fallback: _Namespace
) -> str | None:
    """``_rename_node`` for a header or ``.GLOBAL`` position, where an unsafe
    token nobody knows is still a node: it is renamed on the spot, recorded,
    and from here on the cards that name it resolve it too."""
    renamed = _rename_node(token, lookup)
    if renamed is None and not is_safe_spice_name(token):
        renamed = fallback.assign(token)
        lookup[token] = renamed
    return renamed


def _splice(line: str, changes: Mapping[int, str]) -> str:
    matches = list(_TOKEN_RE.finditer(line))
    parts: list[str] = []
    last = 0
    for index in sorted(changes):
        match = matches[index]
        parts.append(line[last : match.start()])
        parts.append(changes[index])
        last = match.end()
    parts.append(line[last:])
    return "".join(parts)
