"""Clock constraints shared by the P&R stages and post-route timing sessions:
root clocks, asynchronous clock groups, generated clocks and per-port I/O
delays."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from . import _sta_generated_clocks as _generated
from ._jsonnum import is_finite_number
from ._openroad_io_delay import io_delay_lines
from ._sta_io_delay_clock import IoDelayMap
from ._sta_request_diag import extract_block as _extract_block
from ._tcl import tcl_literal as _tcl_literal
from .place_and_route_base import PlaceAndRouteError
from .place_and_route_feedback import parse_feedback_paths
from .place_and_route_io_delays import (
    VIRTUAL_CLOCK_NAME,
    port_delay_lines,
    validate_io_delays,
)
from .post_route_sta_errors import PostRouteStaError

#: The ``request.constraints`` keys :func:`validate_clock_constraints` reads.
CLOCK_CONSTRAINT_KEYS = frozenset(
    {
        "clock_port",
        "clock_period_ns",
        "clocks",
        "clock_groups",
        "generated_clocks",
        "input_delays",
        "output_delays",
    }
)

#: Issue #10034: bracket the target check every session's generated-clock
#: block resolves first -- one ``generated_clock\t<index>.<field>\t<problem>``
#: row per source or pin that did not name exactly one linked object, an
#: empty block meaning every ``constraints.generated_clocks`` entry resolved.
#: ``klt sta``'s own check uses its own markers; a separate pair keeps the two
#: verbs' sessions distinguishable in a retained log.
_GENERATED_CLOCK_CHECK_BEGIN = "===KLT_PNR_GENERATED_CLOCK_CHECK_BEGIN==="
_GENERATED_CLOCK_CHECK_END = "===KLT_PNR_GENERATED_CLOCK_CHECK_END==="
#: Exit status that check stops the session with, before any stage work, so
#: :func:`~klayout_tools.place_and_route_stage_output._check_request_errors`
#: names the request entry instead of the generic engine failure.
_GENERATED_CLOCK_CHECK_EXIT_CODE = 3

#: Issue #10681: the ``cts`` stage's own measurement of whether its clocks
#: ended up propagated. ``clock_tree_synthesis`` marks every clock propagated
#: once it builds a tree and leaves them ideal when it skips every net, so the
#: mode is read off the session, never inferred from the stage or the sinks.
_PROPAGATED_METRIC = "clock__propagated"
CLOCK_MODE_LINE = (
    f"utl::metric_integer {_PROPAGATED_METRIC} "
    "[get_property [lindex [all_clocks] 0] is_propagated]"
)


def _pattern(port: str) -> str:
    # OpenSTA consumes a Tcl list of patterns even for a single port.
    return (
        f"[list {_tcl_literal(port)}]"
        if any(c.isspace() or c in '{}\\"' for c in port)
        else _tcl_literal(port)
    )


@dataclass(frozen=True)
class ClockConstraints:
    port: str | None = None
    period_ns: float | None = None
    secondary: tuple[tuple[str, float], ...] = ()
    groups: tuple[tuple[str, ...], ...] = ()
    #: Validated ``constraints.generated_clocks`` (issue #10034) in request
    #: order, in ``klt sta``'s shape: ``{index, name, source, pin,
    #: divide_by | edges}``.
    generated: tuple[dict[str, Any], ...] = ()
    #: Issue #10681: whether :meth:`declaration_lines` also marks the clocks
    #: propagated, set by :meth:`timed_after` once ``cts`` built a tree.
    propagated: bool = False
    #: Validated ``constraints.input_delays``/``output_delays`` (issue
    #: #10678) in ``klt sta``'s shape, ``None`` when omitted or empty.
    input_delays: IoDelayMap | None = None
    output_delays: IoDelayMap | None = None

    @property
    def clock_mode(self) -> str:
        """The mode a session declaring these clocks times them in, in ``klt
        sta``'s own ``clock_mode`` values."""
        return "propagated" if self.propagated else "ideal"

    def timed_after(self, stages: list[dict[str, Any]]) -> ClockConstraints:
        """These clocks in the mode the last completed stage left them in, for
        the next session to declare (issue #10681). ``read_db`` restores no
        SDC, so ``cts``'s switch to propagated clocks is lost unless every
        later session states it again. Reads the stage *entry*, so a
        ``--resume``d ``cts`` carries its mode like one that just ran."""
        propagated = bool(stages) and stages[-1]["clock_mode"] == "propagated"
        return replace(self, propagated=propagated)

    def stage_clock_mode(self, stage: str, metrics: dict[str, Any]) -> str:
        """``stages[].clock_mode``: what ``cts`` measured, and the declared
        mode at every other stage. A constrained ``cts`` without the metric is
        an error, since a guess would silently mistime every later session."""
        if stage != "cts" or self.period_ns is None:
            return self.clock_mode
        if (measured := metrics.get(_PROPAGATED_METRIC)) is None:
            raise PlaceAndRouteError(
                "OpenROAD did not report whether the 'cts' stage's clocks are "
                f"propagated (metric {_PROPAGATED_METRIC!r})"
            )
        return replace(self, propagated=bool(measured)).clock_mode

    @property
    def ports(self) -> tuple[str, ...]:
        if self.port is None:
            return ()
        return (self.port, *(port for port, _ in self.secondary))

    def declaration_lines(self) -> list[str]:
        if self.port is None:
            return virtual_clock_lines(self.period_ns, _UNIT_PIN_LINE)
        lines = [_UNIT_PIN_LINE]
        for port, period in ((self.port, self.period_ns), *self.secondary):
            name = _tcl_literal(port)
            lines += [
                f"set klt_root [get_ports -quiet {_pattern(port)}]",
                "if {[llength $klt_root] != 1 || "
                f"![string equal [get_full_name $klt_root] {name}]}} {{",
                f"    error [format {{cannot resolve clock port '%s'}} {name}]",
                "}",
                f"create_clock -name {name} -period {period} $klt_root",
            ]
        lines += _generated.constraint_lines(
            list(self.generated),
            _GENERATED_CLOCK_CHECK_BEGIN,
            _GENERATED_CLOCK_CHECK_END,
            _GENERATED_CLOCK_CHECK_EXIT_CODE,
        )
        groups = []
        for group in self.groups:
            derived = [row["name"] for row in self.generated if row["source"] in group]
            names = " ".join(map(_tcl_literal, (*group, *derived)))
            groups.append(f"-group [get_clocks [list {names}]]")
        if groups:
            lines.append("set_clock_groups -asynchronous " + " ".join(groups))
        if self.propagated:
            lines.append("set_propagated_clock [all_clocks]")
        return lines

    def delay_lines(
        self, input_delay_ns: float | None, output_delay_ns: float | None
    ) -> list[str]:
        if self.input_delays is not None or self.output_delays is not None:
            return port_delay_lines(self, input_delay_ns, output_delay_ns)
        return _io_delay_lines(
            self.port, input_delay_ns, output_delay_ns, self.secondary
        )

    def inventory_lines(self) -> list[str]:
        if self.port is None:
            return []
        # Use exact engine names as dictionary keys. A missing clock aborts the
        # stage. Hex keeps arbitrary HDL identifiers out of JSON metric keys.
        ports = " ".join(map(_tcl_literal, self.ports))
        return [
            "set klt_roots [dict create]",
            "foreach clk [all_clocks] {dict set klt_roots [get_name $clk] $clk}",
            f"foreach port [list {ports}] {{",
            "    set clk [dict get $klt_roots $port]",
            "    set key [binary encode hex [encoding convertto utf-8 $port]]",
            "    utl::metric_float clock__period_ns__$key [get_property $clk period]",
            "    utl::metric_integer clock__registers__$key "
            "[llength [all_registers -clock $clk]]",
            "}",
        ]

    def coverage_lines(self) -> list[str]:
        """Metrics for what the in-flow clocks reach (issue #10034): each
        generated clock's period and register count, under the same
        ``clock__*__<hex name>`` keys the root inventory uses, then
        ``timing__unclocked__registers`` -- the registers no declared clock
        reaches, i.e. the ones ``repair_timing`` and the corner sweep never
        see. Without clocks every linked register is unclocked.
        Callers emit this after the slack reports: OpenSTA
        computes a generated clock's period on the first timing update, and
        reads it as ``0`` before then."""
        if self.period_ns is None:
            return [
                "utl::metric_integer timing__unclocked__registers "
                "[llength [all_registers]]"
            ]
        lines = []
        for row in self.generated:
            key = row["name"].encode("utf-8").hex()
            lines += [
                f"set klt_gen_clk [get_clocks {_tcl_literal(row['name'])}]",
                "utl::metric_float clock__period_ns__"
                f"{key} [get_property $klt_gen_clk period]",
                "utl::metric_integer clock__registers__"
                f"{key} [llength [all_registers -clock $klt_gen_clk]]",
            ]
        lines.append(
            "utl::metric_integer timing__unclocked__registers "
            "[expr {[llength [all_registers]] - "
            "[llength [all_registers -clock [all_clocks]]]}]"
        )
        return lines

    def timing_inventory_lines(self) -> list[str]:
        """Every line a stage script emits for the response's clock inventory:
        :meth:`inventory_lines` followed by :meth:`coverage_lines`."""
        return [*self.inventory_lines(), *self.coverage_lines()]

    def inventory(self, metrics: dict[str, Any]) -> list[dict[str, Any]]:
        roots = []
        for port in self.ports:
            key = port.encode("utf-8").hex()
            try:
                period = metrics[f"clock__period_ns__{key}"]
                registers = metrics[f"clock__registers__{key}"]
            except KeyError as exc:
                raise PlaceAndRouteError(
                    f"OpenROAD did not report the inventory for clock port {port!r}"
                ) from exc
            roots.append(
                {"port": port, "period_ns": period, "clocked_registers": registers}
            )
        return roots

    def coverage(self, metrics: dict[str, Any]) -> dict[str, Any]:
        """:meth:`coverage_lines` read back from a stage's ``-metrics`` dump:
        the ``generated_clocks`` inventory and the ``unclocked_registers``
        count. A missing count stays unknown for any clock configuration."""
        rows = []
        for row in self.generated:
            key = row["name"].encode("utf-8").hex()
            try:
                period = metrics[f"clock__period_ns__{key}"]
                registers = metrics[f"clock__registers__{key}"]
            except KeyError as exc:
                raise PlaceAndRouteError(
                    "OpenROAD did not report the inventory for generated clock "
                    f"{row['name']!r} (request.constraints.generated_clocks"
                    f"[{row['index']}])"
                ) from exc
            rows.append({**row, "period_ns": period, "clocked_registers": registers})
        return {
            "generated_clocks": rows,
            "unclocked_registers": metrics.get("timing__unclocked__registers"),
        }

    def stage_inventory(
        self, metrics: dict[str, Any], stdout: str = ""
    ) -> dict[str, Any]:
        """The clock fields of one ``stages[]`` entry: ``clock_roots`` plus
        :meth:`coverage`, and -- read off the stage's own stdout block, which
        only ``cts`` emits (issue #10098) -- the generated clocks'
        ``feedback_paths``."""
        return {
            "clock_roots": self.inventory(metrics),
            **self.coverage(metrics),
            **parse_feedback_paths(stdout),
        }

    def io_delay_response(self) -> dict[str, IoDelayMap]:
        """The applied per-port maps, echoed only when the request gave
        them (issue #10678)."""
        maps = {
            "input_delays": self.input_delays,
            "output_delays": self.output_delays,
        }
        return {name: value for name, value in maps.items() if value is not None}

    def response_inventory(self, stage: dict[str, Any]) -> dict[str, Any]:
        """The top-level clock fields, read off the last completed stage's own
        entry: ``clock_mode``, ``clock_roots``, ``generated_clocks`` and
        ``timing_coverage``.
        The boolean states that the post-route sweep excludes the unclocked
        registers whenever there are any (issue #10034)."""
        unclocked = stage.get("unclocked_registers")
        return {
            "clock_mode": stage["clock_mode"],
            "clock_roots": stage["clock_roots"],
            "generated_clocks": stage.get("generated_clocks", []),
            "timing_coverage": {
                "unclocked_registers": unclocked,
                "corner_sweep_excludes_unclocked_registers": (
                    None if unclocked is None else unclocked > 0
                ),
            },
            **self.io_delay_response(),
        }


def generated_clock_link_error(stdout: str) -> str | None:
    """The request error for a session a generated-clock target check stopped
    (issue #10034), or ``None`` when its block is absent or empty. The rows
    are ``klt sta``'s own ``<side>\\t<index>.<field>\\t<problem>`` shape, so
    :func:`klayout_tools._sta_generated_clocks.link_error` names the entry."""
    block = _extract_block(
        stdout, _GENERATED_CLOCK_CHECK_BEGIN, _GENERATED_CLOCK_CHECK_END
    )
    if block is None:
        return None
    rows: list[tuple[str, str, str]] = []
    for line in block.splitlines():
        parts = line.split("\t")
        if len(parts) == 3:
            rows.append((parts[0], parts[1], parts[2]))
    return _generated.link_error(rows) if rows else None


def _period(value: Any, field: str) -> float:
    if not is_finite_number(value) or value <= 0:
        raise PlaceAndRouteError(
            f"{field} must be a positive number (finite nanoseconds)"
        )
    return float(value)


def _root(entry: Any, where: str) -> tuple[str, float]:
    if not isinstance(entry, dict):
        raise PlaceAndRouteError(f"{where} must be a {{port, period_ns}} object")
    if unknown := entry.keys() - {"port", "period_ns"}:
        raise PlaceAndRouteError(
            f"{where} has unknown field(s): {', '.join(sorted(unknown))}"
        )
    port = entry.get("port")
    if not isinstance(port, str) or not port.strip():
        raise PlaceAndRouteError(f"{where}.port must be a non-empty string")
    return port, _period(entry.get("period_ns"), f"{where}.period_ns")


def _groups(raw: Any, ports: set[str]) -> tuple[tuple[str, ...], ...]:
    if not isinstance(raw, list) or len(raw) < 2:
        raise PlaceAndRouteError(
            "request.constraints.clock_groups needs at least two groups"
        )
    groups = []
    for i, group in enumerate(raw):
        field = f"request.constraints.clock_groups[{i}]"
        if not isinstance(group, list) or not group:
            raise PlaceAndRouteError(f"{field} must be a non-empty array")
        for port in group:
            if not isinstance(port, str) or port not in ports:
                raise PlaceAndRouteError(f"{field} names an undeclared clock: {port!r}")
        groups.append(tuple(dict.fromkeys(group)))
    return tuple(groups)


def _validate_root_list(constraints: dict[str, Any]) -> ClockConstraints:
    if mixed := constraints.keys() & {"clock_port", "clock_period_ns"}:
        raise PlaceAndRouteError(
            "request.constraints.clocks cannot be combined with "
            + ", ".join(sorted(mixed))
        )
    raw = constraints["clocks"]
    if not isinstance(raw, list) or not raw:
        raise PlaceAndRouteError("request.constraints.clocks must be a non-empty array")
    roots = {}
    for i, entry in enumerate(raw):
        field = f"request.constraints.clocks[{i}]"
        port, period = _root(entry, field)
        if port in roots:
            raise PlaceAndRouteError(f"{field}.port {port!r} is listed more than once")
        roots[port] = period
    (port, period), *secondary = roots.items()
    groups = (
        _groups(constraints["clock_groups"], set(roots))
        if "clock_groups" in constraints
        else ()
    )
    return ClockConstraints(port, period, tuple(secondary), groups)


def _validate_scalar_clock(constraints: dict[str, Any]) -> ClockConstraints:
    port = constraints.get("clock_port")
    period = constraints.get("clock_period_ns")
    if port is None and period is None:
        return ClockConstraints()
    if port is not None and not (isinstance(port, str) and port.strip()):
        raise PlaceAndRouteError(
            "request.constraints.clock_port must be a non-empty string"
        )
    return ClockConstraints(
        port, _period(period, "request.constraints.clock_period_ns")
    )


def _generated_clocks(
    constraints: dict[str, Any], ports: tuple[str, ...]
) -> tuple[dict[str, Any], ...]:
    """``klt sta``'s own validation and shape (:mod:`_sta_generated_clocks`),
    surfaced as this verb's request error. A ``port`` target is ``klt
    sta``'s alone (issue #10193): here a generated clock is a CTS root at a
    linked pin."""
    try:
        return tuple(_generated.validate(constraints, ports, port_targets=False))
    except PostRouteStaError as exc:
        raise PlaceAndRouteError(str(exc)) from exc


def validate_clock_constraints(constraints: dict[str, Any]) -> ClockConstraints:
    if "clock_groups" in constraints and "clocks" not in constraints:
        raise PlaceAndRouteError(
            "request.constraints.clock_groups requires constraints.clocks"
        )
    clocks = (
        _validate_root_list(constraints)
        if "clocks" in constraints
        else _validate_scalar_clock(constraints)
    )
    generated = _generated_clocks(constraints, clocks.ports)
    clocks = replace(clocks, generated=generated) if generated else clocks
    input_delays, output_delays = validate_io_delays(constraints, clocks)
    return replace(clocks, input_delays=input_delays, output_delays=output_delays)


# Pins command units to ns / pF so the unit-less constraint numbers below and
# the metric procs read back are Liberty-``time_unit``-independent (#4089).
_UNIT_PIN_LINE = "set_cmd_units -time ns -capacitance pF"


def _clock_lines(clock_port: str | None, clock_period_ns: float | None) -> list[str]:
    """Create a clock after link_design/read_db resolves [get_ports] (#425)."""
    return ClockConstraints(clock_port, clock_period_ns).declaration_lines()


def _io_delay_lines(
    clock_port: str | None,
    input_delay_ns: float | None,
    output_delay_ns: float | None,
    secondary: tuple[tuple[str, float], ...] = (),
) -> list[str]:
    """``set_input_delay``/``set_output_delay`` against the primary clock, or
    against the virtual clock when there is no port (issue #4913).

    The commands come from the shared ``_openroad_io_delay.io_delay_lines``
    (issue #10055, in place of this verb's own copy); what stays here is this
    verb's clock lookup (:func:`_pattern`) and the secondary clocks, which are
    subtracted from the input set after the primary."""
    if clock_port is None:
        return virtual_io_delay_lines(input_delay_ns, output_delay_ns)
    return io_delay_lines(
        clock_port,
        _pattern(clock_port),
        input_delay_ns,
        output_delay_ns,
        (_pattern(port) for port, _ in secondary),
    )


def virtual_clock_lines(clock_period_ns: float | None, unit_line: str) -> list[str]:
    """``create_clock`` for a port-less clock (``[]`` without a period)."""
    if clock_period_ns is None:
        return []
    return [
        unit_line,
        f"create_clock -name {VIRTUAL_CLOCK_NAME} -period {clock_period_ns}",
    ]


def virtual_io_delay_lines(
    input_delay_ns: float | None,
    output_delay_ns: float | None,
) -> list[str]:
    """``set_input_delay``/``set_output_delay`` against the virtual clock.

    No port to exclude, so the input delay applies to every input. Request
    validation guarantees a period whenever a delay is set.
    """
    lines = []
    if input_delay_ns is not None:
        lines.append(
            f"set_input_delay {input_delay_ns} -clock {VIRTUAL_CLOCK_NAME} [all_inputs]"
        )
    if output_delay_ns is not None:
        lines.append(
            f"set_output_delay {output_delay_ns} "
            f"-clock {VIRTUAL_CLOCK_NAME} [all_outputs]"
        )
    return lines
