"""``INTERCONNECT`` entries across bit-selected *internal* nets, which Icarus
cannot annotate: the pre-build refusal of the non-zero ones (issue #11977,
:func:`_reject_sdf_internal_bus_delays`) and issue #6075's
drop of the zero-delay ones: the shared gate-level module lookup
(:func:`_find_gate_level_module`, from ``functional_verification_sdf_instance``),
the netlist-side pin map
(:func:`_collect_sdf_internal_bus_net_pins`), the per-entry predicate
(:func:`_sdf_interconnect_is_zero_delay_internal_bus_net`), the SDF-text
drop pass (:func:`_drop_sdf_zero_delay_internal_bus_net_interconnects`),
the pipeline step (:func:`_apply_sdf_internal_bus_net_drop`), and the
``environment.sdf.dropped`` class they count under
(:data:`SDF_INTERNAL_BUS_NET_DROPPED_CLASS`, whose reason is carried in
:data:`SDF_INTERNAL_BUS_NET_REASONS` and merged into
``functional_verification.SDF_BENIGN_DIAGNOSTIC_REASONS`` the same way
``functional_verification_sdf_steps`` merges its own).

Its own module because the per-file size ratchet
(``scripts/check_file_size_baseline.py``) lets
``functional_verification.py`` and ``functional_verification_sdf.py``
only shrink -- the same constraint ``functional_verification_sdf_steps``
(issue #5296) was split out under. The shared SDF-text helpers are
imported from ``functional_verification_sdf``; nothing here is imported
back by it, so the dependency stays one-directional.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

from ._verilog_netlist_parse import raw_module_wiring
from ._verilog_text import VERILOG_OPAQUE_PATTERN, split_verilog_modules
from .functional_verification_base import FunctionalVerificationError
from .functional_verification_sdf import (
    _drop_sdf_interconnect_entries,
    _read_sdf_text,
    _read_verilog_source_texts,
    _resolve_sdf_scope_module,
    _split_sdf_scope,
)
from .functional_verification_sdf_instance import _find_gate_level_module
from .functional_verification_sdf_rename import _sdf_divider, _split_sdf_path
from .functional_verification_sdf_steps import _write_sdf_drop_step
from .sdf_syntax import (
    child_clauses,
    delay_is_zero,
    file_clauses,
    mask_comments,
    mask_syntax,
)

# --------------------------------------------------------------------------- #
# Issue #6075: the one-modpath-per-bit-selected-net cap recorded for #1619
# shape (b) is NOT confined to top-level port nets. Measured live on raw
# iverilog/vvp 13.0 (2026-11-17, this repo's own fixture -- spike §3.7's
# dated addendum carries the full matrix): when the connecting net is a
# bit-select of an INTERNAL wire, *every* `INTERCONNECT` entry on that net
# fails -- `VPI error: Could not insert intermodpath!` per entry, then
# `SDF ERROR: ... Could not find intermodpath!` -- at fanout 1 as much as
# fanout 4, at non-zero delay as much as zero (0-of-N for every N and every
# delay population; a scalar internal net at the same fanout annotates
# cleanly, and a top-level port bit keeps #5705's last-declared-survivor
# N-1-of-N rule). The escape does not matter: a plain-name internal bus
# (`wire [3:0] nb; ... .Y(nb[2])`) fails identically to an escaped one
# (`wire [3:0] \soc_bus ; ... .Y(\soc_bus [3])`).
#
# The entries' SDF text carries no trace of this: an entry between two
# instance pins (`u_src.Y u_l1.A`) is byte-identical whether the connecting
# net is a bit-select (fails) or a scalar (annotates cleanly) -- so unlike
# every sibling class, the decision cannot be made from the SDF text
# alone. It is made structurally, from the same gate-level parse the run
# already compiles (the
# ``klayout_tools.verilog_netlist.parse_gate_level_verilog`` lookup
# :func:`functional_verification_sdf._find_gate_level_instances` performs):
# an entry is eligible only when BOTH endpoints are single-level
# `<instance><divider><pin>` pairs whose parsed connections resolve to the
# *same* bit-select expression of a wire that is not a top-level port.
# Every ambiguity (a bare port endpoint, a deeper hierarchical path,
# endpoints the parse cannot resolve, endpoints resolving to different
# nets) resolves toward *not* dropping -- the entry stays in place and
# fails loudly.
#
# The exemption carries the same zero-delay bound verbatim as #2285, #2363
# and #2984: an entry is dropped only when *every* delay member it carries
# is zero, so dropping it cannot change any simulated timing at any corner.
# A NON-zero entry on the identical net is never dropped, keeping the #5769
# boundary. Issue #11977 refuses it before the build instead of leaving the
# failure to the post-run gate. A refusal, unlike a drop, must not fire on a
# run that would annotate, so it reads the narrower
# :func:`_collect_sdf_internal_vector_bit_pins`: measured on Icarus 13.0, a
# scalar net literally named ``\\nb[2]`` and the bit of a one-bit vector both
# annotate, though the pin map above holds both.
# --------------------------------------------------------------------------- #

#: ``INTERCONNECT`` entries removed before annotation because both of their
#: endpoints are instance pins whose parsed netlist connections resolve to
#: the same bit-select of an *internal* wire (a wire that is not a
#: top-level port) and carry zero delay at every corner. Measured live on
#: Icarus 13.0 (issue #6075; spike §3.7's dated addendum): Icarus fails to
#: insert an intermodpath for *every* entry on such a net -- 0-of-N at any
#: fanout and any delay population, unlike a top-level port bit's
#: last-declared-survivor rule (#5705) -- and the SDF text cannot tell the
#: failing entries from clean ones (``inst.pin`` endpoints are identical),
#: so the decision is made from the same gate-level parse the run already
#: compiles. An all-zero entry models no delay, so dropping it cannot
#: change simulated timing; a non-zero entry on the identical net is never
#: dropped (the #5769 boundary; refused before the build, issue #11977).
#: Pre-dropped from the SDF text, not derived from a diagnostic substring.
SDF_INTERNAL_BUS_NET_DROPPED_CLASS = "zero_delay_internal_bus_net_interconnect"

#: ``SDF_BENIGN_DIAGNOSTIC_REASONS`` entry for the class above, merged into
#: that dict by ``functional_verification``.
SDF_INTERNAL_BUS_NET_REASONS: dict[str, str] = {
    SDF_INTERNAL_BUS_NET_DROPPED_CLASS: (
        "Icarus Verilog fails to insert an intermodpath for EVERY "
        "INTERCONNECT entry that runs across a bit-select of an internal "
        "wire -- both endpoints are ordinary instance pins, and the entry's "
        "text is byte-identical to an entry on a scalar net that annotates "
        "cleanly, so the decision is made from the netlist the run already "
        "compiles (measured live on Icarus 13.0, issue #6075: 0-of-N "
        "entries applied at any fanout, unlike a top-level port bit's "
        "last-declared-survivor rule). Entries whose every min:typ:max "
        "delay value is zero model no delay at any corner, so they are "
        "removed before annotation and counted here instead of failing the "
        "run -- a non-zero-delay entry on the same net is never dropped, and "
        "the run is refused"
    ),
}

#: A connection value that is a single-bit select of a declared net --
#: ``soc_bus[3]`` -- the shape :func:`klayout_tools.verilog_netlist.
#: parse_gate_level_verilog` emits for an instance pin connected to one bit
#: of a bus (``.Y(\\soc_bus [3])`` and ``.Y(soc_bus[3])`` both resolve to
#: this spelling; the escaped-identifier whitespace is the parser's own
#: normalization).
_SDF_BIT_SELECT_CONN_RE = re.compile(r"^(.+)\[(\d+)\]$")

#: An ``INTERCONNECT`` head in any spelling Icarus reads: any keyword case,
#: space after the paren. Match it against a comment-masked entry.
_SDF_ARC_HEAD_RE = re.compile(
    r"\(\s*INTERCONNECT\s+((?:\\.|[^\s()\\])+)\s+((?:\\.|[^\s()\\])+)",
    re.IGNORECASE,
)
_SDF_CELL_CLAUSE_RE = re.compile(r"\(\s*CELL\b", re.IGNORECASE)
_SDF_ROOT_INSTANCE_RE = re.compile(r"\(\s*INSTANCE\s*\)", re.IGNORECASE)
_SDF_DELAY_CLAUSE_RE = re.compile(r"\(\s*DELAY\b", re.IGNORECASE)

#: A ``module <name>`` header. Escaped identifiers and strings are consumed
#: whole, so a ``module`` inside one is not read as a header.
_VERILOG_HEADER_RE = re.compile(
    VERILOG_OPAQUE_PATTERN + r"|(?<![\w$`])module\s+(?P<name>\\\S+|[\w$]+)", re.S
)
_VERILOG_CONDITIONAL_RE = re.compile(r"`(?:ifdef|ifndef|elsif|else|endif)\b")


def _collect_sdf_internal_bus_net_pins(
    source_paths: list[str], hdl_toplevel: str
) -> dict[str, str]:
    """Map every ``<instance>.<port>`` pin of ``hdl_toplevel``'s own
    instances whose parsed connection is a bit-select of an *internal* wire
    (a wire whose base name is not one of ``hdl_toplevel``'s ports) to that
    bit-select expression -- ``{"u_src.Y": "soc_bus[3]", ...}`` (issue
    #6075).

    This is the netlist-side half of
    :func:`_drop_sdf_zero_delay_internal_bus_net_interconnects`'s decision:
    an ``INTERCONNECT`` entry between two such pins that resolve to the
    *same* expression runs across exactly the net fragment Icarus cannot
    insert an intermodpath for. The SDF text cannot carry this -- its
    ``inst.pin`` endpoints are byte-identical for a bit-selected and a
    scalar connecting net -- so the decision is structural, from the same
    non-ANSI gate-level parse
    :func:`functional_verification_sdf._collect_sdf_physical_only_instances`
    already reuses (:func:`_find_gate_level_module`).

    Returns an empty map -- never raises -- whenever the module description
    cannot be derived (see :func:`_find_gate_level_module`), which makes
    the drop pass a no-op: a *normalization* pass must never be worse than
    not having tried. A scalar connection, a whole-bus (list) connection,
    and a bit-select whose base name IS a port are all excluded -- the
    measured failing shape is a single bit of an internal wire, and every
    other shape either annotates cleanly (scalar) or is another class's
    territory (a port bit is #2984's source shape, #2285's destination
    shape).
    """
    from .verilog_netlist import parse_gate_level_verilog

    module = _find_gate_level_module(
        _read_verilog_source_texts(source_paths),
        hdl_toplevel,
        parse_module=parse_gate_level_verilog,
    )
    if module is None:
        return {}
    port_names = {re.sub(r"\[\d+\]$", "", str(name)) for name in module["ports"]}
    pins: dict[str, str] = {}
    for instance in module["instances"]:
        inst = str(instance["name"])
        for port, conn in instance["connections"].items():
            if not isinstance(conn, str):
                continue
            bit_match = _SDF_BIT_SELECT_CONN_RE.match(conn)
            if bit_match is None or bit_match.group(1) in port_names:
                continue
            pins[f"{inst}.{port}"] = conn
    return pins


def _conditional_depth_change(text: str) -> int:
    return len(re.findall(r"`ifn?def\b", text)) - len(re.findall(r"`endif\b", text))


def _unambiguous_module_definition(source_texts: list[str], name: str) -> str | None:
    """The only definition of module ``name`` (the exact identifier) in
    ``source_texts``, from its ``module`` keyword, comments stripped and
    without ``endmodule``. ``None`` when there is none or more than one, or
    when a preprocessor conditional surrounds or sits inside it: which text
    is compiled is then not known here."""
    found: list[str | None] = []
    for text in source_texts:
        depth = 0
        for chunk in split_verilog_modules(text)[:-1]:
            start = next(
                (
                    header.start()
                    for header in _VERILOG_HEADER_RE.finditer(chunk)
                    if header["name"] and header["name"].removeprefix("\\") == name
                ),
                None,
            )
            if start is not None:
                depth_here = depth + _conditional_depth_change(chunk[:start])
                body = chunk[start:]
                conditional = depth_here or _VERILOG_CONDITIONAL_RE.search(body)
                found.append(None if conditional else body)
            depth += _conditional_depth_change(chunk)
    return found[0] if len(found) == 1 else None


def _sdf_refusal_module(
    source_texts: list[str], hdl_toplevel: str, scope: str | None
) -> tuple[str, str] | None:
    """``(name, definition)`` of the module at ``scope`` under
    ``hdl_toplevel``, or ``None`` when it, or any module on the way to it,
    has no unambiguous definition. A refusal must not read a look-alike
    module's wiring."""
    name = hdl_toplevel
    for part in _split_sdf_scope(scope) if scope else []:
        parent = _unambiguous_module_definition(source_texts, name)
        if parent is None:
            return None
        child = _resolve_sdf_scope_module([f"{parent}\nendmodule"], name, part)
        if child is None:
            return None
        name = child
    definition = _unambiguous_module_definition(source_texts, name)
    return None if definition is None else (name, definition)


def _collect_sdf_internal_vector_bit_pins(definition: str) -> dict[str, str]:
    """``<instance>.<port>`` -> net, for the pins of the module ``definition``
    whose net (``assign`` aliases resolved) is one bit of an internal vector
    wider than one bit -- the nets across which Icarus 13.0 applies no
    ``INTERCONNECT`` delay (issue #11977).

    Unlike :func:`_collect_sdf_internal_bus_net_pins`, this reads the raw
    wiring, never the flattened SPICE-style names: nets keep the escaping of
    literal brackets, so a scalar named ``\\nb[2]`` is neither taken for a
    bit of ``nb`` nor a name clash with one. A pin written as a port bit is
    left out. Returns an empty map, never raises, when the module is outside
    the gate-level grammar: the post-run diagnostic gate still applies.
    """
    try:
        module = raw_module_wiring(definition)
    except Exception:
        return {}
    ports = set(module.ports)
    bits = {
        bit
        for declared in module.net_widths.values()
        if len(declared) > 1
        for bit in declared
    } - ports
    return {
        f"{instance.name}.{port}": net
        for instance in module.instances
        for port, conn in instance.connections.items()
        if isinstance(conn, str)
        and conn not in ports
        and (net := module.resolve(conn)) in bits
    }


def _sdf_internal_bus_net_arc(
    entry_text: str, internal_bus_net_pins: dict[str, str], divider: str
) -> tuple[str, str, str, bool] | None:
    """``(source, destination, net, delayed)`` when ``entry_text`` is an
    ``INTERCONNECT`` entry whose endpoints are both single-level
    ``<instance><divider><pin>`` pairs that ``internal_bus_net_pins``
    resolves to the *same* net; ``None`` otherwise. The endpoints are the
    SDF's own spelling; ``delayed`` is ``True`` when any delay member is
    non-zero. Comments and keyword case do not matter.

    Split endpoints on unescaped occurrences of the SDF file's declared
    ``divider``, decode backslash escapes in each component (for example
    OpenSTA's ``blk\\/driver.Y`` under ``(DIVIDER .)``), require exactly
    two nonempty components, and look up the netlist pin map's
    ``instance.pin`` keys (issue #9888). A bare top-level-port endpoint
    (no unescaped divider), a deeper hierarchical path, or endpoints
    outside the map (or mapping to different nets) is not such an entry,
    whatever its delays.
    """
    entry = mask_comments(entry_text)
    head = _SDF_ARC_HEAD_RE.match(entry)
    if head is None:
        return None
    nets = []
    for token in (head.group(1), head.group(2)):
        parts = _split_sdf_path(token, divider, unescape=True)
        if len(parts) != 2 or not all(parts):
            return None
        net = internal_bus_net_pins.get(".".join(parts))
        if net is None:
            return None
        nets.append(net)
    if nets[0] != nets[1]:
        return None
    return head.group(1), head.group(2), nets[0], not delay_is_zero(entry[head.end() :])


def _sdf_interconnect_is_zero_delay_internal_bus_net(
    entry_text: str, internal_bus_net_pins: dict[str, str], divider: str
) -> bool:
    """``True`` when ``entry_text`` crosses one internal bus net
    (:func:`_sdf_internal_bus_net_arc`) and every delay member is zero --
    the condition
    :func:`_drop_sdf_zero_delay_internal_bus_net_interconnects` removes an
    entry on (issue #6075).
    """
    arc = _sdf_internal_bus_net_arc(entry_text, internal_bus_net_pins, divider)
    return arc is not None and not arc[3]


def _sdf_root_interconnect_entries(text: str) -> Iterator[str]:
    """Each ``INTERCONNECT`` entry of the root cell (empty ``(INSTANCE)``),
    found structurally, so that spacing, comments and keyword case cannot
    hide one."""
    syntax = mask_syntax(text)
    for cell, _ in file_clauses(syntax):
        if not _SDF_CELL_CLAUSE_RE.match(syntax, cell):
            continue
        fields = [start for start, _ in child_clauses(syntax, cell + 1)]
        if not any(_SDF_ROOT_INSTANCE_RE.match(syntax, start) for start in fields):
            continue
        for delay in fields:
            if not _SDF_DELAY_CLAUSE_RE.match(syntax, delay):
                continue
            for group, _ in child_clauses(syntax, delay + 1):
                for start, end in child_clauses(syntax, group + 1):
                    yield text[start:end]


def _reject_sdf_internal_bus_delays(
    sdf_path: str, source_paths: list[str], hdl_toplevel: str, scope: str | None
) -> None:
    """Refuse, before the build, a root-cell ``INTERCONNECT`` entry that
    carries a non-zero delay (in any member, whatever the corner) between
    two instance pins on one bit of an internal bus (issue #11977).

    Icarus would compile and run the whole test, then report every such
    entry as ``Could not find intermodpath!``, which the diagnostic gate
    refuses. The delay is real, so there is nothing to drop. The raised
    error's ``details`` count the zero-delay entries #6075 would have
    dropped from the same SDF, so that accounting is not lost.
    """
    found = _sdf_refusal_module(
        _read_verilog_source_texts(source_paths), hdl_toplevel, scope
    )
    if found is None:
        return
    module, definition = found
    pins = _collect_sdf_internal_vector_bit_pins(definition)
    text = _read_sdf_text(sdf_path) if pins else None
    if text is None:
        return
    divider = _sdf_divider(text)
    rejected: list[str] = []
    for entry in _sdf_root_interconnect_entries(text):
        arc = _sdf_internal_bus_net_arc(entry, pins, divider)
        if arc is not None and arc[3]:
            bit = re.sub(r"\\(.)", r"\1", arc[2])
            rejected.append(f"{arc[0]} → {arc[1]} (shared bit '{bit}')")
    if not rejected:
        return
    more = f" (+{len(rejected) - 5} more)" if len(rejected) > 5 else ""
    error = FunctionalVerificationError(
        f"options.sdf: {len(rejected)} INTERCONNECT arc(s) with a non-zero "
        "delay run between instance pins on one bit of an internal bus: "
        f"{', '.join(rejected[:5])}{more}. Icarus Verilog cannot annotate "
        "such an arc ('Could not find intermodpath!'), and klt does not drop "
        "a real delay, so the run is refused before the build. Workaround: in "
        "the simulated netlist, connect every pin on that bit to a scalar "
        "wire. For a vector input fed by a concatenation, move all operands "
        "from that bus (and any other bus bit) in it to scalar wires together "
        "and connect the port to them directly. Do not also read those wires "
        "with an 'assign' or a second concatenated port: Icarus then misapplies "
        "the delay with no diagnostic. Drive a still-needed old bus through a "
        "buffer cell ('assign <bus>[<bit>] = <wire>;' is safe for scalar pins "
        "only). The SDF names pins, so it needs no change (issues #11977, "
        "#12252)",
        carried=tuple(rejected[:5]),
    )
    zero_pins = _collect_sdf_internal_bus_net_pins(source_paths, module)
    zero_count = sum(
        _sdf_interconnect_is_zero_delay_internal_bus_net(entry, zero_pins, divider)
        for entry in _sdf_root_interconnect_entries(text)
    )
    if zero_count:
        klass = SDF_INTERNAL_BUS_NET_DROPPED_CLASS
        report = {"count": zero_count, "reason": SDF_INTERNAL_BUS_NET_REASONS[klass]}
        error.details = {"sdf": {"dropped": {klass: report}}}
    raise error


def _drop_sdf_zero_delay_internal_bus_net_interconnects(
    sdf_path: str, internal_bus_net_pins: dict[str, str]
) -> tuple[str, int] | None:
    """Remove every zero-delay ``INTERCONNECT`` entry in the root cell whose
    source and destination pins :func:`_collect_sdf_internal_bus_net_pins`
    resolve to the same bit-select of an internal wire, returning ``(text
    with those entries removed, how many were removed)`` -- or ``None``
    when there is nothing to remove, in which case the caller keeps handing
    ``sdf_path`` itself to ``$sdf_annotate`` unchanged.

    Meant to run *after* the #2363 and #2984 passes, whose predicates key on
    a bit-selected top-level *port* source and can never claim an entry
    between two instance pins -- the classes stay attributable by
    construction, and no entry is counted twice.

    An empty map makes this a no-op that returns ``None`` without reading
    the file -- the overwhelmingly common case (no internal bus net in the
    netlist), and a real post-route SDF can be large enough that this
    pass's whole cost should be paid only when it can possibly matter.
    """
    if not internal_bus_net_pins:
        return None
    text = _read_sdf_text(sdf_path)
    if text is None:
        return None
    divider = _sdf_divider(text)

    return _drop_sdf_interconnect_entries(
        text,
        lambda entry_text: _sdf_interconnect_is_zero_delay_internal_bus_net(
            entry_text, internal_bus_net_pins, divider
        ),
        top_only=True,
    )


def _apply_sdf_internal_bus_net_drop(
    annotate_source_path: str,
    output_dir: str,
    sources: list[str],
    hdl_toplevel: str,
    sdf_pre_dropped_counts: dict[str, int],
) -> str:
    """Issue #6075's zero-delay internal-bit-select-net SDF-text drop,
    applied as one step of
    :func:`functional_verification.run_functional_verification`'s
    SDF-normalization pipeline (the sibling of the #2984 and #2363 steps).
    Runs after the physical-only and bus-port-source passes -- neither of
    whose predicates can ever claim an entry between two instance pins --
    so every entry is counted under exactly one class. Counts under
    :data:`SDF_INTERNAL_BUS_NET_DROPPED_CLASS`.

    The decision is structural (:func:`_collect_sdf_internal_bus_net_pins`,
    over the same ``sources``/``hdl_toplevel`` parse the physical-only pass
    already reads): Icarus fails to insert an intermodpath for *every*
    ``INTERCONNECT`` entry crossing a bit-select of an internal wire --
    measured 0-of-N at any fanout and any delay population -- and the SDF
    text alone cannot tell those entries from clean ones.

    Returns ``annotate_source_path`` unchanged when nothing was dropped, or
    a new normalized-copy path otherwise.
    """
    return _write_sdf_drop_step(
        _drop_sdf_zero_delay_internal_bus_net_interconnects(
            annotate_source_path,
            _collect_sdf_internal_bus_net_pins(sources, hdl_toplevel),
        ),
        annotate_source_path,
        output_dir,
        "klt_sdf_internal_bus_net_dropped.sdf",
        SDF_INTERNAL_BUS_NET_DROPPED_CLASS,
        sdf_pre_dropped_counts,
    )
