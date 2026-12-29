"""SPEF identifier spelling and the targeted DEF ``NETS`` scanner.

Split out of ``extract_spef.py`` (issue #8471) as a standard-library-only
leaf: nothing here imports ``klayout`` or any other ``klayout_tools`` module,
so the DEF connectivity it reads stays importable by non-SPEF consumers
(``place_and_route_pin_connectivity.py``, the GDS merge, the STA flow)
without loading the extraction orchestrator. ``extract_spef.py`` and
``extract_spef_rc.py`` both import from here and this module imports from
neither, which keeps the three a clean DAG.

Holds the SPEF identifier grammar (:func:`_spef_name`,
:func:`_spef_port_node_name`), the DEF ``NETS``-section scanner that supplies
real cell-instance connectivity (:func:`def_net_instance_pins`), and the
DEF-to-SPEF name-spelling helpers between them. Every function takes its
inputs as explicit parameters; nothing here closes over a caller's state.
"""

from __future__ import annotations

import re
from collections.abc import Container, Iterable, Iterator, Mapping, Sequence

#: Every character SPEF's own identifier grammar (IEEE 1481-1999) does *not*
#: admit bare -- anything outside ``[A-Za-z0-9_]``. Matched one character at a
#: time by :func:`_spef_name`, which backslash-escapes each hit.
_SPEF_ESCAPE_RE = re.compile(r"[^A-Za-z0-9_]")


def _spef_name(name: str) -> str:
    """``name`` rendered as a SPEF identifier: every character outside
    ``[A-Za-z0-9_]`` backslash-escaped, which is exactly what SPEF's own
    (IEEE 1481-1999) identifier grammar requires of a *special character*.

    **Not cosmetic -- verified live, and a hard parse error without it.**
    KLayout's extracted net names routinely contain characters SPEF reserves:
    an unlabelled net is named ``$<n>`` by KLayout itself, a net carrying
    several layout labels is named by joining them with ``|``, and a bussed
    pin label keeps its ``[``/``]``. Feeding those through unescaped makes a
    real OpenSTA ``read_spef`` abort on the *first* ``*D_NET`` line
    (``[ERROR STA-1670] ... syntax error``, reproduced on the routed `gcd`
    corpus fixture against ``openroad/orfs:latest`` while implementing issue
    #948); escaping them makes the identical file parse cleanly.

    The escape is applied to every identifier position the file has -- the
    ``*PORTS`` list, each ``*D_NET`` name, each ``*CONN``/``*P`` entry, and
    every ``*CAP``/``*RES`` node -- so a name and its references always agree
    on spelling. Reading tools strip the backslashes back off, so the name an
    STA session matches against its own netlist is the unescaped one.
    """
    return _SPEF_ESCAPE_RE.sub(lambda m: "\\" + m.group(0), name)


#: Same character class as :data:`_SPEF_ESCAPE_RE` *except* ``[``/``]`` --
#: SPEF's own declared bus-delimiter characters (``*BUS_DELIMITER [ ]``, the
#: writer's own header line). Matched by :func:`_spef_port_node_name`, used
#: only for a *bare* (colon-free) port-pin ``*RES``/``*CAP`` node reference
#: (issue #961's residual-annotation fix) -- see that function's docstring
#: for why a bus-indexed port needs its brackets left *un*-escaped there,
#: unlike every other identifier position the writer emits.
_SPEF_PORT_NODE_ESCAPE_RE = re.compile(r"[^A-Za-z0-9_\[\]]")


def _spef_port_node_name(name: str) -> str:
    """``name`` (a *declared-port* net's own name) rendered as a bare,
    colon-free SPEF ``*RES``/``*CAP`` node identifier -- every character
    :func:`_spef_name` would escape *except* ``[``/``]``, which are left as
    literal, un-escaped bus-delimiter characters.

    **Root cause, live-verified against a real OpenSTA session (issue #961's
    residual, following PR #984's topology rework):** PR #984 gave every
    net -- port or not -- an internal, colon-scoped primary node
    (``<net>:1``, never the bare net/port name) after finding that a bare
    identifier is never a valid two-node ``*RES``/``*CAP`` endpoint. That
    finding was correct for *non-port* nets but incomplete for *port* nets:
    OpenSTA's own SPEF reader (``SpefReader::findParasiticNode``, the
    ``The-OpenROAD-Project/OpenSTA`` fork) resolves a colon-free ``*RES``/
    ``*CAP`` node through ``findPortPinRelative`` -- ``Network::findPin`` on
    the *design's own top-level pin*, not through any bare-net-name lookup.
    A bare, un-escaped **non-bus** port name (``clk``, ``done``, ``start``)
    resolves there cleanly (confirmed directly against OpenSTA's own shipped
    ``examples/gcd_sky130hd.spef`` test fixture, whose ``*RES 1 clk *198:13
    ...`` line is exactly this shape, and by giving this repo's own routed
    `gcd`'s ``done``/``clk`` nets an un-escaped bare-name primary node and
    confirming zero warnings and zero unannotated loads). A **bus-indexed**
    port name (``a_in[0]``, ``result[13]``) only resolves the *same* way
    when its brackets are left **un-escaped** -- the writer's own
    :func:`_spef_name` (used everywhere else in the file) backslash-escapes
    them, which tells the reader "this is a literal ``[``/``]`` character,
    not a bus index" per ``*BUS_DELIMITER``'s own declared meaning, so
    ``findPin`` looks for a pin literally named ``a_in\\[0\\]`` -- which does
    not exist, only the real, bus-expanded ``a_in[0]`` pin does -- and warns
    ``pin a_in\\[0\\] not found``, live-reproduced isolating this exact
    mechanism on `gcd`'s own routed SPEF. Every *other* identifier the writer
    emits (the ``*D_NET``/``*PORTS``/``*P`` net-name text, ``*I
    <inst>:<pin>`` device-pin references, and every non-port
    ``<net>:<N>``-numbered internal node) is unaffected: those resolve
    through :func:`findNet`/instance-pin lookup, which issue #951 already
    live-verified tolerates (and correctly un-escapes) backslash-escaped
    brackets -- only the specific ``findPortPinRelative`` bare-token path
    this helper feeds does not.

    **Measured live on the routed `gcd` corpus fixture (2026-08-14,
    `openroad/orfs:latest`):** using this helper for every uniquely-named
    port net's primary node dropped ``report_parasitic_annotation``'s
    "partially unannotated drivers" count from 52 (PR #984's own residual)
    to **0**, with zero new parse warnings (the pre-existing, unrelated
    ``$``-prefixed intermediate-net-name warning count -- a `write_verilog`
    round-trip artifact of this reproduction's own harness, not this
    writer -- stayed exactly at its own baseline count).

    Callers must restrict this to net names the writer already knows are
    unambiguous (``name_counts[net] == 1``) -- same guard as
    ``net_instance_pins``' own duplicate-name skip, for the same reason: a
    layout label shared by several un-strapped islands (e.g. `gcd`'s 105
    separate ``VGND`` islands) has one real design pin object per name, so
    collapsing every island onto that single shared node would assert
    electrical continuity none of them individually has.
    """
    return _SPEF_PORT_NODE_ESCAPE_RE.sub(lambda m: "\\" + m.group(0), name)


def _unescape_spice_safe_net_name(name: str) -> str:
    """Reverse :func:`spice_safe_net_name`'s leading-``$`` backslash escape
    (issue #1162) for a net-name string already read out of a *built*
    JSON-shaped report (``parasitics_report``, the same dict ``klt
    extract``'s own JSON response returns).

    The writer reads straight from ``parasitics_report``, which already
    carries :func:`spice_safe_net_name`'s escaped ``\\$N`` spelling for an
    anonymous net. SPEF's *own* grammar (:func:`_spef_name`) independently
    escapes every character outside ``[A-Za-z0-9_]`` -- including a literal
    backslash -- so feeding it an already-escaped ``\\$N`` string
    double-escapes it into ``\\\\\\$N`` (confirmed directly against a live
    ``_spef_name`` call). Reversing this one, narrow, unambiguous transform
    first -- no ordinary net name otherwise starts with a literal backslash
    -- restores the raw KLayout identity spelling SPEF's own escaping
    expects, exactly as it worked before issue #1162 introduced the
    JSON-level escape. A no-op for every net name that is not itself an
    escaped anonymous net.
    """
    if name.startswith("\\$"):
        return name[1:]
    return name


# Keep quoted values and escaped characters together. Only a bare semicolon
# terminates a statement and only an unescaped # outside a string starts a comment.
_DEF_TOKEN_RE = re.compile(r'#[^\n]*|"(?:[^"\\]|\\.)*"|;|(?:\\.|[^\s\\#";])+')
_DEF_NET_START_RE = re.compile(r"^-\s+(\S+)")
#: Matches one ``( <ref> <pin> )`` connection tuple inside a net record's
#: body -- ``<ref>`` is either an instance name or the literal ``PIN`` (a
#: top-level design port connection, DEF's own convention, already covered
#: by ``place_and_route.py``'s ``_def_pin_net_names``/``declared_pins`` and
#: excluded by :func:`def_net_instance_pins` below). The DEF grammar lets a
#: connection carry a ``+ SYNTHESIZED`` annotation *inside* its parentheses
#: (``( u1 B + SYNTHESIZED )``, LEF/DEF 5.8 ``NETS`` and ``SPECIALNETS``);
#: the annotation is dropped and the terminal is kept.
_DEF_NET_CONN_RE = re.compile(
    r"\(\s*(\S+)\s+(\S+)(?:\s+\+\s+SYNTHESIZED)?\s*\)", re.IGNORECASE
)

#: A DEF ``NETS`` record spells a Verilog-*escaped* identifier (what a
#: ``generate`` block produces) using the same per-character backslash
#: convention SPEF's own grammar does -- a ``\`` before every character
#: outside ``[A-Za-z0-9_]`` (compare :data:`_SPEF_ESCAPE_RE` above; issue
#: #1623's own reproduction: ``g_slice\[0\].u_slice\/_08_``). This is the
#: exact inverse of that escaping -- the same regex ``post_route_sta.py``'s
#: ``_unescape_spef_name`` uses to recover a SPEF ``*D_NET`` name's real,
#: design-side spelling (issue #1422) -- duplicated here rather than
#: imported since this leaf has no dependency on ``post_route_sta.py``.
_DEF_ESCAPED_CHAR_RE = re.compile(r"\\(.)")


def _unescape_def_name(name: str) -> str:
    """Strip a DEF identifier's per-character backslash escaping (see
    :data:`_DEF_ESCAPED_CHAR_RE`) back to its real spelling, e.g.
    ``g_slice\\[0\\].u_slice\\/_08_`` -> ``g_slice[0].u_slice/_08_``. A
    no-op for a DEF identifier with no escaped characters.

    Required so :func:`def_net_instance_pins`'s returned net-name keys (and
    instance/pin refs) compare equal against ``parasitics_report``'s own
    layout-label-derived, already-*unescaped* net names -- without this, an
    escaped DEF identifier and its unescaped extraction-side counterpart
    never match, so the SPEF writer silently emits no ``*CONN`` block for
    that net at all (issue #1623)."""
    return _DEF_ESCAPED_CHAR_RE.sub(r"\1", name)


class DefName(str):
    """A DEF identifier's real (unescaped) spelling -- equal to, and hashing
    as, the plain ``str`` every existing consumer compares against -- that
    also remembers its SPEF spelling in :attr:`spef` (issue #2969).

    Unescaping (:func:`_unescape_def_name`) collapses DEF's literal-slash
    ``sub\\/_001_`` and hierarchy-divider ``sub/_001_`` onto the same string,
    but SPEF (``*DIVIDER /``) keeps them distinct: the escaped form is a flat
    name, the bare one a hierarchical path. The SPEF writer reads
    :attr:`spef` so it can re-emit the divider the DEF actually used."""

    spef: str

    def __new__(cls, raw: str) -> DefName:
        obj = super().__new__(cls, _unescape_def_name(raw))
        obj.spef = _def_name_to_spef(raw)
        return obj

    def __reduce__(self):
        # The default rebuilds a copy or an unpickled name through `__new__`,
        # which would unescape the real spelling a second time (the pin audit
        # sends its names out of a child process, issue #11743).
        return _spelled_def_name, (str(self), self.spef)


def _spelled_def_name(name: str, spef: str) -> DefName:
    """A :class:`DefName` from its two spellings, unescaping neither."""
    obj = str.__new__(DefName, name)
    obj.spef = spef
    return obj


def _renamed_def_name(name: str, original: str) -> str:
    """``name`` as a :class:`DefName` that keeps ``original``'s SPEF spelling
    (issue #3900). The extractor's dotted-net rename changes the net's
    SPICE/JSON name, but the SPEF a linked design reads must still spell the
    net the way the DEF does. A plain-``str`` ``original`` has no DEF spelling
    to carry, so ``name`` is returned unchanged."""
    if not isinstance(original, DefName):
        return name
    return _spelled_def_name(name, original.spef)


def _def_name_to_spef(raw: str) -> str:
    """Keep the DEF's hierarchy and bus delimiters in SPEF. An escaped slash
    or bracket is literal, while a bare slash or bracket is structural.
    For example, a DEF memory word can have a literal index followed by a
    bus bit. OpenSTA needs both spellings preserved in the same name."""
    out: list[str] = []
    i = 0
    while i < len(raw):
        char = raw[i]
        if char == "\\" and i + 1 < len(raw):
            out.append(_spef_name(raw[i + 1]))
            i += 2
            continue
        out.append(char if char in "/[]" else _spef_name(char))
        i += 1
    return "".join(out)


class DefNetConnections(dict):
    """:func:`def_net_instance_pins`'s ``{net: ((inst, pin), ...)}`` mapping
    (a plain ``dict`` for every existing consumer) that also carries
    :attr:`port_pins` -- the top-level design-port names the DEF ``NETS``
    section attaches to each net via a ``( PIN <name> )`` reference (issue
    #3257 gap B). A port's name differs from its net's whenever the DEF's
    ``PINS`` record says ``- PortA + NET netA``."""

    port_pins: dict[str, tuple[str, ...]]
    routed_signals: set[str]
    wired_signal_count: int
    complete: bool

    def __init__(
        self,
        connections: Mapping[str, tuple[tuple[str, str], ...]] | None = None,
        port_pins: Mapping[str, tuple[str, ...]] | None = None,
    ) -> None:
        super().__init__(connections or {})
        self.port_pins = dict(port_pins or {})
        self.routed_signals = set()
        self.wired_signal_count = 0
        self.complete = False

    def record_wire(self, name: str, record: str, terminal_count: int) -> None:
        """Track routed signal and clock nets and the OpenDB SIGNAL subset."""
        use = re.search(r"\s\+\s+USE\s+(\w+)", record)
        net_type = use[1] if use else "SIGNAL"
        if net_type in {"SIGNAL", "CLOCK"} and re.search(
            r"\s\+\s+(?:ROUTED|FIXED|COVER)\s", record
        ):
            self.routed_signals.add(name)
            if net_type == "SIGNAL" and terminal_count >= 2:
                self.wired_signal_count += 1


def _record_def_net_refs(
    connections: dict[str, list[tuple[str, str]]],
    port_pins: dict[str, list[str]],
    net: str,
    found: Iterable[tuple[str, str]],
) -> None:
    """File a DEF net record's ``( ref pin )`` pairs under ``net``: instance
    connections into ``connections``, top-level ``( PIN <name> )`` port
    references into ``port_pins``."""
    found = list(found)
    pairs = [(DefName(ref), DefName(pin)) for ref, pin in found if ref != "PIN"]
    ports = [DefName(pin) for ref, pin in found if ref == "PIN"]
    if pairs:
        connections.setdefault(net, []).extend(pairs)
    if ports:
        port_pins.setdefault(net, []).extend(ports)


def def_tokens(text: str) -> Iterator[str]:
    """Yield DEF tokens with quoted strings and escapes intact, omitting comments."""
    return (m[0] for m in _DEF_TOKEN_RE.finditer(text) if not m[0].startswith("#"))


def def_statements(text: str) -> Iterator[str]:
    """Yield DEF statements, including END directives which have no semicolon."""
    tokens = def_tokens(text)
    for first in tokens:
        keyword = first.upper()
        if keyword == "END":
            yield f"END {next(tokens, '').upper()}"
        elif keyword == "BEGINEXT":
            # Extension data is opaque and ends without a semicolon.
            next((t for t in tokens if t.upper() == "ENDEXT"), None)
        elif keyword in {"PROPERTYDEFINITIONS", ";"}:
            yield first
        else:
            parts = [first]
            for token in tokens:
                parts.append(token)
                if token == ";":
                    break
            yield " ".join(parts)


def _def_net_connection_prefix(body: str) -> str:
    """Return the connection list ahead of a net record's first ``+`` clause.

    The DEF grammar puts every ``( <ref> <pin> )`` connection *before* the
    record's first net-level clause (``+ ROUTED``, ``+ USE SIGNAL``,
    ``+ NONDEFAULTRULE ...``, LEF/DEF 5.8 section 6.9), so what follows is
    routing/attribute syntax. Stopping there keeps ``+ ROUTED metal1
    ( 27300 60900 ) ( * 63500 )``'s coordinate and via tuples -- identical in
    shape to a connection -- from being read as fake ``(instance, pin)``
    pairs. A ``+`` token inside parentheses is not a clause: it is a
    connection's own ``+ SYNTHESIZED`` annotation, so only a ``+`` at
    parenthesis depth zero ends the list. Quoted strings and escaped
    characters (``\\+foo``, ``\\(``) never count.

    A record whose parentheses never balance cannot be trusted past its first
    ``+``; it is cut there (the pre-annotation behavior) so no later
    coordinate is read as a terminal, and the caller reports it malformed.
    """
    depth = 0
    first_inside: int | None = None
    for token in _DEF_TOKEN_RE.finditer(body):
        text = token[0]
        if text == "+":
            if depth <= 0:
                return body[: token.start()]
            if first_inside is None:
                first_inside = token.start()
        elif not text.startswith('"'):
            bare = _DEF_ESCAPED_CHAR_RE.sub("", text)
            depth += bare.count("(") - bare.count(")")
    if depth > 0 and first_inside is not None:
        return body[:first_inside]
    return body


def _file_def_net_record(
    result: DefNetConnections,
    connections: dict[str, list[tuple[str, str]]],
    port_pins: dict[str, list[str]],
    record: str,
) -> bool:
    """Collect terminals before the first net-level + clause, which can contain
    coordinates. A ``+ SYNTHESIZED`` inside a connection is part of it."""
    start = _DEF_NET_START_RE.match(record)
    if start is None or start[1] == ";" or not record.endswith(" ;"):
        return False
    net = DefName(start[1])
    prefix = _def_net_connection_prefix(record[start.end() : -1])
    well_formed = not _DEF_NET_CONN_RE.sub("", prefix).strip()
    terminals = _DEF_NET_CONN_RE.findall(prefix)
    result.record_wire(net, record, len(terminals))
    _record_def_net_refs(connections, port_pins, net, terminals)
    return well_formed


def _read_def_net_section(
    statements: Iterator[str],
    section: str,
    expected: int,
    result: DefNetConnections,
    connections: dict[str, list[tuple[str, str]]],
    port_pins: dict[str, list[str]],
) -> bool:
    records = 0
    complete = True
    for record in statements:
        if record == f"END {section}":
            return complete and records == expected
        records += 1
        complete &= _file_def_net_record(result, connections, port_pins, record)
    return False


def def_net_instance_pins(
    def_path: str, *, include_special: bool = False
) -> DefNetConnections:
    """Read intended terminals from DEF NETS, preserving instance and port names.

    Only the prefix before the first net-level + clause contains terminals;
    a ``+ SYNTHESIZED`` inside a connection's parentheses stays with that
    terminal. Subsequent coordinate tuples have the same shape. Routed signal
    and clock membership and completed section coverage are recorded for the
    physical route audit.
    With include_special, also read explicit SPECIALNETS terminals.
    A missing or unreadable DEF returns an empty, incomplete mapping.
    """
    try:
        with open(def_path, encoding="utf-8-sig", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return DefNetConnections()

    connections: dict[str, list[tuple[str, str]]] = {}
    port_pins: dict[str, list[str]] = {}
    result = DefNetConnections()
    wanted = {"NETS", "SPECIALNETS"} if include_special else {"NETS"}
    seen: set[str] = set()
    complete = True
    statements = def_statements(text)
    for statement in statements:
        section, _, count = statement.partition(" ")
        section = section.upper()
        if section == "END" and count in wanted:
            complete = False  # Closing directive without a recognized header.
        if section in wanted:
            declared = re.fullmatch(r"([0-9]+) ;", count)
            if declared is None:
                complete = False
                continue
            complete &= section not in seen
            seen.add(section)
            complete &= _read_def_net_section(
                statements, section, int(declared[1]), result, connections, port_pins
            )
    result.complete = bool(seen) and complete
    result.update({name: tuple(pairs) for name, pairs in connections.items()})
    result.port_pins = {name: tuple(pins) for name, pins in port_pins.items()}
    return result


def _def_spef(name: str) -> str:
    """``name``'s SPEF spelling: a :class:`DefName` keeps the spelling its DEF
    used; anything without DEF origin falls back to :func:`_spef_name`."""
    return name.spef if isinstance(name, DefName) else _spef_name(name)


def _def_net_spellings(
    net_instance_pins: Mapping[str, Sequence[tuple[str, str]]] | None,
    port_name_set: frozenset[str],
    renamed_ports: Container[str] = (),
) -> dict[str, str]:
    """Preserve DEF spelling for internal nets (#2969) and remapped dotted
    nets with distinct port pins (#7694). Other ports keep their writer spelling."""
    return {
        str(name): name.spef
        for name in (net_instance_pins or {})
        if isinstance(name, DefName)
        and (
            name not in port_name_set
            or (name in renamed_ports and "." not in name and "." in name.spef)
        )
    }


def _net_spef(def_net_spellings: Mapping[str, str], name: str) -> str:
    return def_net_spellings.get(name) or _spef_name(name)
