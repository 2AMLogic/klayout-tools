"""SPEF (Standard Parasitic Exchange Format) export for ``klt extract --spef``.

Split out of ``extract.py`` (issue #1195) as a self-contained subsystem, and
again (issue #8471) into a clean DAG of three modules: the standard-library
leaf :mod:`~klayout_tools.extract_spef_def` (SPEF identifier spelling and the
DEF ``NETS``-section scanner behind real cell-instance connectivity),
:mod:`~klayout_tools.extract_spef_rc` (the per-``*D_NET`` node planner, the
whole-file coupling/hub plan and the ``*CONN``/``*CAP``/``*RES`` block
formatter), and this module, which keeps the file-level pieces (header,
``*PORTS``, floating-net filter, empty-file guard) and the writer itself
(:func:`_write_spef`), now a short orchestrator over the three. Every symbol
moved out is re-exported below under its original name, so callers and tests
importing from here keep working.

Every function takes its inputs as explicit parameters -- nothing closes over
``extract.py``'s module state -- so this is a pure format translation of an
already-computed ``_inject_parasitics`` summary (issue #948, Epic #700
Phase 3; survey doc: ``docs/design/post-route-sta-survey.md`` sections
3.1/4.1), not a second extraction pass.

The writer and its callers share :class:`~klayout_tools.extract_base.ExtractError`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from .extract_base import ExtractError as ExtractError
from .extract_netlist_target import OutputPathError
from .extract_spef_def import DefName as DefName
from .extract_spef_def import DefNetConnections as DefNetConnections
from .extract_spef_def import _def_net_spellings as _def_net_spellings
from .extract_spef_def import _def_spef as _def_spef
from .extract_spef_def import _net_spef as _net_spef
from .extract_spef_def import _renamed_def_name as _renamed_def_name
from .extract_spef_def import _spef_name as _spef_name
from .extract_spef_def import (
    _unescape_spice_safe_net_name as _unescape_spice_safe_net_name,
)
from .extract_spef_def import def_net_instance_pins as def_net_instance_pins
from .extract_spef_rc import (
    _net_key,
    _plan_coupling_and_hubs,
    _plan_file_nodes,
    _spef_d_net_block,
)

#: Standard Parasitic Exchange Format version this writer declares in its
#: ``*SPEF`` header line (``klt extract --spef``, issue #948, Epic #700
#: Phase 3). IEEE 1481-1999 is the SPEF grammar version this writer's
#: ``*D_NET``/``*CONN``/``*CAP``/``*RES`` block shapes follow -- see "SPEF
#: export (`--spef`)" in docs/cli/extract.md.
SPEF_STANDARD = "IEEE 1481-1999"


#: Fixed value for the SPEF ``*DATE`` header line (issue #1627). ``*DATE``
#: is informational only -- no downstream reader parses it back -- and is
#: optional in the IEEE 1481-1999 header grammar. This used to be
#: ``datetime.now(timezone.utc)``, which made two runs of identical
#: extraction against an unchanged layout byte-different in exactly this
#: one line, defeating content-addressed provenance / CI diff-checking.
#: Fixed rather than omitted (or gated behind a new CLI flag) so every run
#: is reproducible by default, matching the same-class GDS2 timestamp fix
#: in :func:`klayout_tools._layout.write_layout` (#1367/#320) -- that fix
#: is also unconditional, no opt-in flag.
_SPEF_DATE_PLACEHOLDER = "Thu Jan 01 00:00:00 1970"


def _unescaped_report(
    parasitics_report: Mapping[str, Any], port_names: Iterable[str]
) -> tuple[Mapping[str, Any], list[str]]:
    """Reverse ``spice_safe_net_name``'s leading-``$`` backslash escape (issue
    #1162) on every net-name-shaped value the writer reads out of
    ``parasitics_report``/``port_names``, *before* any of the SPEF-specific
    logic runs -- restores the writer's pre-#1162 raw-identity input shape
    unchanged, so :func:`_spef_name`'s own escaping is not handed an
    already-escaped string it would double-escape. See
    :func:`_unescape_spice_safe_net_name`'s docstring."""
    report = {
        **parasitics_report,
        "nets": [
            {
                **entry,
                "net": _unescape_spice_safe_net_name(entry["net"]),
                "hub_net": _unescape_spice_safe_net_name(entry["hub_net"]),
                "terminals": [
                    {
                        **terminal,
                        "leg_net": _unescape_spice_safe_net_name(terminal["leg_net"]),
                    }
                    for terminal in entry.get("terminals", [])
                ],
                "coupled": [
                    {**coupled, "net": _unescape_spice_safe_net_name(coupled["net"])}
                    for coupled in entry.get("coupled", [])
                ],
            }
            for entry in parasitics_report["nets"]
        ],
    }
    return report, [_unescape_spice_safe_net_name(name) for name in port_names]


def _drop_floating_duplicate_nets(
    parasitics_report: Mapping[str, Any],
    port_name_set: Iterable[str],
    net_instance_pins_map: Mapping[str, Any],
    name_counts: Mapping[str, int],
) -> tuple[Mapping[str, Any], frozenset[str]]:
    """Gap C (issue #3257): drop duplicate-named nets the DEF knows nothing
    about, and any coupling that pointed at them. Issue #3580 extends this to
    unique-named unlabelled ``$<digits>`` nets, which OpenSTA rejects the same
    way (``STA-1650``). Issue #3662 widens it to every net that is neither a
    declared port nor in the DEF connection map (sub-cell label nets such as
    ``Z``/``ZN``): with a DEF map supplied, the DEF is the authority on which
    nets the design has. Returns the filtered report and the skipped net names."""
    if not net_instance_pins_map:
        return parasitics_report, frozenset()
    skipped = frozenset(
        name
        for name in name_counts
        if name not in port_name_set and name not in net_instance_pins_map
    )
    if not skipped:
        return parasitics_report, skipped
    return {
        **parasitics_report,
        "nets": [
            {
                **entry,
                "coupled": [
                    coupled
                    for coupled in entry.get("coupled", [])
                    if coupled["net"] not in skipped
                ],
            }
            for entry in parasitics_report["nets"]
            if entry["net"] not in skipped
        ],
    }, skipped


def _renamed_ports(
    net_instance_pins: Mapping[str, Sequence[tuple[str, str]]] | None,
    port_name_set: Iterable[str],
) -> dict[str, Sequence[str]]:
    """Gap B (issue #3257): ports whose DEF PIN name differs from their net."""
    port_pin_map: Mapping[str, Sequence[str]] = getattr(
        net_instance_pins, "port_pins", {}
    )
    return {
        net: pins
        for net, pins in port_pin_map.items()
        if net in port_name_set and tuple(map(str, pins)) != (net,)
    }


def _port_conn_lines(
    net: str,
    spef_net: str,
    is_port: bool,
    renamed_ports: Mapping[str, Sequence[str]],
) -> list[str]:
    """Emit ``*P`` for each attached DEF pin (#3257), or for the ordinary port net."""
    if net in renamed_ports:
        return [f"*P {_def_spef(pin)} B" for pin in renamed_ports[net]]
    return [f"*P {spef_net} B"] if is_port else []


def _port_spellings(
    port_name_set: Iterable[str], renamed_ports: Mapping[str, Sequence[str]]
) -> dict[str, str]:
    """Spell ``*PORTS`` with the attached DEF pin names for renamed ports (#3257)."""
    spellings: dict[str, str] = {}
    for name in port_name_set:
        if name in renamed_ports:
            for pin in renamed_ports[name]:
                spellings[str(pin)] = _def_spef(pin)
        else:
            spellings[name] = _spef_name(name)
    return spellings


def _net_name_counts(parasitics_report: Mapping[str, Any]) -> dict[str, int]:
    """Name-occurrence count over the whole file, computed in its own pass
    *before* the hub plan -- issue #961's residual fix needs the *final*
    count for a name (is it unique across the whole file?) to decide whether
    a port qualifies for its bare name, which an incrementally-updated count
    (correct only after the *last* occurrence) cannot answer for a net's
    *first* occurrence."""
    name_counts: dict[str, int] = {}
    for entry in parasitics_report["nets"]:
        name_counts[entry["net"]] = name_counts.get(entry["net"], 0) + 1
    return name_counts


def _require_d_net_blocks(
    parasitics_report: Mapping[str, Any],
    design_name: str,
    name_counts: Mapping[str, int],
    skipped_nets: frozenset[str],
) -> None:
    """Issue #4705: a SPEF with no ``*D_NET`` block is a header-only file that
    OpenSTA's ``read_spef`` rejects with an unrelated-looking syntax error
    (STA-1670). Fail here, naming the counts, rather than write it."""
    if parasitics_report["nets"]:
        return
    raise ExtractError(
        f"--spef: no *D_NET blocks to write for '{design_name}' "
        f"({len(name_counts)} net(s) extracted, "
        f"{len(skipped_nets)} omitted"
        + (f": {', '.join(sorted(skipped_nets)[:5])}" if skipped_nets else "")
        + "); a header-only SPEF is rejected by OpenSTA read_spef "
        "(STA-1670). Check that the layout's routed shapes use the "
        "deck's layers (e.g. the PDK ships a LEF/DEF layer map)."
    )


def _spef_header(design_name: str, klt_version: str | None) -> list[str]:
    """The ``*SPEF`` header through the unit declarations. Units are declared,
    not converted: ``*C_UNIT 1 FF``/``*R_UNIT 1 OHM`` match the report's own
    units exactly, so every numeric value written after this is copied
    through unchanged."""
    return [
        f'*SPEF "{SPEF_STANDARD}"',
        f'*DESIGN "{design_name}"',
        f'*DATE "{_SPEF_DATE_PLACEHOLDER}"',
        '*VENDOR "2AM Logic"',
        '*PROGRAM "klt extract"',
        f'*VERSION "{klt_version or "unknown"}"',
        '*DESIGN_FLOW "NAME_SCOPE LOCAL" "PIN_CAP NONE"',
        "*DIVIDER /",
        "*DELIMITER :",
        "*BUS_DELIMITER [ ]",
        "*T_UNIT 1 PS",
        "*C_UNIT 1 FF",
        "*R_UNIT 1 OHM",
        "*L_UNIT 1 HENRY",
    ]


def _ports_block(port_spellings: Mapping[str, str]) -> list[str]:
    """The ``*PORTS`` section (nothing when there are no ports). Direction is
    unknown from layout-derived extraction alone (a GDS text label carries no
    I/O-direction metadata) -- declared ``B`` (bidirectional/unspecified, a
    real SPEF direction token), never guessed as ``I``/``O``."""
    if not port_spellings:
        return []
    return ["", "*PORTS"] + [
        f"{port_spellings[name]} B" for name in sorted(port_spellings)
    ]


def _write_spef(
    path: str,
    *,
    design_name: str,
    klt_version: str | None,
    parasitics_report: Mapping[str, Any],
    port_names: Iterable[str],
    net_instance_pins: Mapping[str, Sequence[tuple[str, str]]] | None = None,
) -> list[str]:
    """Write ``parasitics_report`` (an already-computed :func:`_inject_parasitics`
    summary -- see ``run_extract``'s ``spef_output``/``klt extract --spef``
    flag) as a Standard Parasitic Exchange Format file (SPEF,
    :data:`SPEF_STANDARD`), for ``read_spef``-style STA consumption (issue
    #948, Epic #700 Phase 3; survey doc: ``docs/design/
    post-route-sta-survey.md`` sections 3.1/4.1).

    **A format translation of already-computed data, not a new extraction
    pass** (the survey's own §4.1 scoping): every R/C value written here
    comes straight from ``parasitics_report["nets"]`` -- never re-derived or
    re-measured -- though a lumped net's star legs are not translated at
    all (see "Internal (non-port) nodes" below, issue #11265); a distributed
    ladder is the exact model ``docs/cli/extract.md``'s "Parasitic (RC)
    extraction" section documents for the written SPICE ``R``/``C`` device
    cards, re-expressed as SPEF's ``*D_NET``/``*CAP``/``*RES`` block syntax.

    **Every two-terminal ``*RES``/``*CAP`` endpoint is a colon-scoped,
    ``*CONN``-declared instance-pin identifier, a properly-scoped internal
    node, or (for an unambiguously-named port net) the port's own bare name
    -- never a bare *non-port* net name (issue #961's root-cause fix and its
    own residual, both live-verified against a real OpenSTA session).** See
    :func:`~klayout_tools.extract_spef_rc._spef_net_topology_nodes`'s and
    :func:`~klayout_tools.extract_spef_def._spef_port_node_name`'s own
    docstrings for the exact node-planning rule and the live reproductions
    that pinned it down: a bare (single-token, no ``:``) *non-port* net name
    is never a valid two-node endpoint, but a bare *port* name is -- through
    a different OpenSTA resolution path (pin lookup, not net lookup) that
    PR #984 did not originally distinguish from the non-port case, and that
    additionally requires a bus-indexed port's own brackets to stay
    un-escaped (``a_in[0]``, not ``a_in\\[0\\]``) to resolve, unlike every
    other identifier this function writes.

    **Net-name correlation, plus optional device-terminal ``*CONN``
    correlation (issue #948/#961 scope).** Each ``*D_NET`` block is keyed by
    ``entry["net"]`` -- the same layout-label-derived name ``docs/design/
    post-route-sta-survey.md`` §2.1 flags as the one identifier an STA tool
    reading this file needs to resolve against its own (Verilog-derived)
    flat net list; ``docs/cli/place-and-route.md``'s ``read_spef`` wiring
    checks exactly that correlation (an explicit "N of M nets annotated"
    count) after loading this file. ``*CONN`` entries always name this
    net's own **port** membership (``*P <name> B``, when ``port_names``
    marks it a top-level pin) -- a block-level "this net is also a port"
    association per the SPEF grammar, needing no separate resistor tying the
    bare port name into the internal RC network (live-verified: attempting
    such a tie is itself what produces a ``pin <port> not found`` warning).
    When ``net_instance_pins`` is given (issue #961's
    :func:`def_net_instance_pins`, sourced from the routed DEF's own
    ``NETS`` section rather than this repo's own layout-driven ``Device``
    naming, which has no asserted correlation to any digital-flow instance
    name -- the survey's own §4.1 "Risk" paragraph), it additionally emits
    one ``*I <inst>:<pin> B`` entry per real cell-instance connection **and**
    wires each into the RC network with a zero-ohm ``*RES`` leg from the
    net's own primary node (``net_node``, see
    :func:`~klayout_tools.extract_spef_rc._spef_net_topology_nodes`)
    -- the same node the Gamma-shunt fallback resistor originates from and
    the net's ``*CAP`` sits on. This does not distribute resistance
    *between* DEF-level pins (this model has no notion of which pin drives
    and which loads, nor of the physical wire path between them); it makes
    every real design pin on the net a genuine, resolvable node in the RC
    network at the net's own lumped potential, which is what lets OpenSTA
    actually attach this net's total capacitance to a real driver/load pin
    instead of discarding the whole ``*D_NET`` block as unconnected.
    ``net_instance_pins`` omitted (or a net absent from it) falls back to the
    pre-#961 port-only ``*CONN`` behavior. ``*CONN`` is optional per the SPEF
    grammar (IEEE 1481-1999), so a net with neither a port nor any
    instance-pin correlation is still a syntactically valid ``*D_NET`` block
    with no ``*CONN`` section at all.

    **Duplicate net names are a known, inherited limitation -- and
    ``net_instance_pins`` correlation is skipped entirely for them.** A
    layout label shared by several distinct, un-strapped net islands (e.g.
    the `gcd` corpus's 105 separate ``VGND`` islands, see
    docs/cli/extract.md's "Coverage" section) emits one independent
    ``*D_NET`` block per island under the identical name -- SPEF's own
    net-name-keyed grammar has no per-island qualifier to disambiguate them
    the way this response's own ``net_id`` field does, so a reader that
    folds same-named ``*D_NET`` blocks together (rather than accumulating
    them) will not see every island's own contribution. Single-node lumped
    islands still get distinct ``<net>:<N>`` nodes, so a capacitor between
    islands with the same label has two distinct endpoints. The DEF's own
    ``NETS`` section, by contrast, declares each logical net name **once**
    (with every one of its real connections), so blindly attaching that
    full connection list to *every* same-named ``*D_NET`` island would
    assert connectivity no single island actually has. This function
    therefore only emits ``*I`` entries for a net name that appears exactly
    once in ``parasitics_report["nets"]`` -- a duplicated name keeps its
    pre-#961 port-only (or empty) ``*CONN`` section, the same known
    limitation as before this feature existed. Immaterial for genuine
    signal nets (which are not un-strapped, so never collide this way in
    practice).

    **Internal (non-port) nodes are numbered ``<net>:<N>``, scoped to their
    own ``*D_NET`` block (issue #961's root-cause fix), not named after the
    model's own internal net names.**
    :func:`~klayout_tools.extract_spef_rc._spef_net_topology_nodes` plans
    each block's ``net_node`` (where the DEF-instance-pin legs and the
    Gamma-shunt resistor originate) and ``hub_node`` (where self- and
    coupling-capacitance attach -- a separate node only for the
    no-device-terminal Gamma-shunt fallback, otherwise ``net_node``). The
    lumped model's per-device-terminal star legs are **not** written (issue
    #11265): no ``*CONN`` entry anywhere declares the model's own ``leg_net``
    names (KLayout-internal, e.g. ``_031___t0``), so each such ``*RES``
    card ended at an internal node nothing else referenced and claimed wire
    resistance that no current crossed. The lumped SPEF is therefore the
    capacitance on the pins' node, plus the Gamma-shunt resistor for a net
    with no device terminal -- the resistance-free reading ``docs/cli/sta.md``
    gives it; the star itself stays in ``parasitics.nets[].terminals[]`` and
    the SPICE netlist. Distributed nets instead reuse ``net_node`` for the
    middle terminal, number the other ladder nodes, and emit the reported
    ``segments[]`` and per-terminal ground capacitances. Coupling still
    attaches to the middle node.

    **Coupling ``*CAP`` entries reference the coupled net's own ``hub_node``
    (issue #961 defect 2), which is the coupled port's own bare name when it
    qualifies for :func:`~klayout_tools.extract_spef_def._spef_port_node_name`
    (issue #961's residual fix) --
    never a bare *non-port* net name.** A Gamma-shunt-fallback net's
    ``hub_node`` differs from its own ``net_node``; referencing the bare
    ``net`` name (or even the bare ``hub_net`` name) of a *non-port* net from
    a *different* ``*D_NET`` block's coupling ``*CAP`` line would both name
    an undeclared two-node endpoint (defect 2) and repeat the general
    bare-name-as-two-node-endpoint defect PR #984 fixed. A ``net_id ->
    hub_node`` lookup built from every entry's own planned topology (issue
    #9516: each net *object* has its own entry, so a same-labelled island's
    couplings are planned per island; a report without ``net_id``s keeps the
    first-occurrence-wins tolerance this function's other duplicate-name
    handling applies, the same reason a duplicated *port* name never gets
    :func:`~klayout_tools.extract_spef_def._spef_port_node_name`'s bare
    form) resolves each coupling partner to its real, SPEF-legal hub node
    before it is written -- live-verified this resolves correctly even when
    the coupling partner's own ``*D_NET`` block has not been written yet
    (SPEF pin/net lookups resolve against the already-fully-loaded design,
    not file position).

    Every identifier written -- ``*PORTS`` entries, ``*D_NET``/``*P`` names,
    ``*I <inst>:<pin>`` device-pin references, and every non-port
    ``*CAP``/``*RES`` node -- is rendered through :func:`_spef_name`, which
    backslash-escapes the characters SPEF's own grammar reserves. This is
    load-bearing, not cosmetic: KLayout's extracted names carry
    ``$``/``|``/``[``/``]`` routinely, and a real OpenSTA ``read_spef``
    aborts on the first such line unescaped. The one exception is a
    unique-named port net's own bare-name ``*RES``/``*CAP`` node (this
    function's ``net_node``/``hub_node`` when
    :func:`~klayout_tools.extract_spef_def._spef_port_node_name`
    applies), which is rendered through *that* function instead -- it
    escapes the same reserved characters *except* ``[``/``]``, see its own
    docstring for why a bus-indexed port specifically needs its brackets
    left un-escaped there.

    Units are declared, not converted: ``*C_UNIT 1 FF``/``*R_UNIT 1 OHM``
    match ``parasitics_report``'s own units exactly, so every numeric value
    below is copied through unchanged -- no femtofarad/ohm rescaling, and
    therefore no unit-conversion error to introduce.

    **A port whose PIN name differs from its net (#3257 gap B, #7694).**
    DEF connects `( PIN PortA )` to netA. Emit PortA in `*PORTS` and `*P`,
    use the net spelling in `*D_NET`, and tie each pin to the net hub through
    a zero-ohm resistor. A remapped dotted net keeps its DEF spelling here.
    Matching pin and net names retain their usual port representation.

    **Floating duplicate-named nets are skipped (issue #3257 gap C).** With
    ``net_instance_pins`` given, a non-port net name that appears on several
    islands and has no DEF ``NETS`` record (a floating cell output, e.g. a CTS
    dummy load's pin label) would be written as several same-named ``*D_NET``
    blocks, which OpenSTA rejects (``STA-1650``) and which can attach to
    nothing. Those blocks, and any coupling ``*CAP`` that referenced them,
    are omitted; the sorted skipped net names are returned so the caller can
    report them.

    Returns the skipped net names (empty unless gap C applied).

    Raises :class:`ExtractError` if ``path`` cannot be written.
    """
    # See `_unescaped_report` (issue #1162) -- must precede all SPEF logic.
    parasitics_report, port_names = _unescaped_report(parasitics_report, port_names)

    port_name_set = frozenset(port_names)
    renamed_ports = _renamed_ports(net_instance_pins, port_name_set)
    def_net_spellings = _def_net_spellings(
        net_instance_pins, port_name_set, renamed_ports
    )

    net_instance_pins_map: Mapping[str, Sequence[tuple[str, str]]] = (
        net_instance_pins or {}
    )
    name_counts = _net_name_counts(parasitics_report)

    # Gaps B and C (issue #3257).
    parasitics_report, skipped_nets = _drop_floating_duplicate_nets(
        parasitics_report, port_name_set, net_instance_pins_map, name_counts
    )
    _require_d_net_blocks(parasitics_report, design_name, name_counts, skipped_nets)

    entries = parasitics_report["nets"]
    node_plans = _plan_file_nodes(
        entries,
        def_net_spellings=def_net_spellings,
        port_name_set=port_name_set,
        name_counts=name_counts,
        renamed_ports=renamed_ports,
    )
    coupling_by_net, hub_by_net_key = _plan_coupling_and_hubs(entries, node_plans)

    lines = _spef_header(design_name, klt_version)
    lines += _ports_block(_port_spellings(port_name_set, renamed_ports))

    for entry, (spef_net, nodes) in zip(entries, node_plans, strict=True):
        net = entry["net"]
        # DEF instance-pin correlation, only for an unambiguous net name
        # (see "Duplicate net names" above).
        instance_pins = (
            net_instance_pins_map.get(net, ()) if name_counts.get(net, 0) == 1 else ()
        )
        lines += _spef_d_net_block(
            entry,
            spef_net=spef_net,
            nodes=nodes,
            conn_lines=_port_conn_lines(
                net, spef_net, net in port_name_set, renamed_ports
            ),
            instance_pins=instance_pins,
            own_coupling=coupling_by_net.get(_net_key(entry), []),
            hub_by_net_key=hub_by_net_key,
            def_net_spellings=def_net_spellings,
        )
    lines.append("")

    try:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    except OSError as exc:
        raise OutputPathError(f"could not write SPEF '{path}': {exc}", path) from exc
    return sorted(skipped_nets)
