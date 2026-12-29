"""Clock domains for ``klt sta``: the ``constraints.clocks`` port-clock
list (issue #4241), port-less (virtual) clocks (issue #10192) and the
asynchronous ``constraints.clock_groups`` over port and virtual clocks
(issue #4241).

``constraints.clocks`` is the multi-clock alternative to the
``clock_port``/``clock_period_ns`` shorthand -- the two are mutually
exclusive -- and its first entry is the primary clock; every entry names a
top-level port, so before #10192 a clock that never enters the block could
not be declared and an input launched by an external asynchronous domain had
no faithful constraint (see ``docs/cli/sta.md``, "Timing exceptions").
``constraints.virtual_clocks`` is the ``create_clock -name <n> -period <p>``
with no source object that SDC uses for that case: an additive request key
that, omitted, emits nothing. The primary port clock stays the default I/O
clock, and a virtual clock cannot be a generated clock's ``source`` (a
generated clock traces its master through a linked pin).

Every clock entry -- port or virtual -- carries a ``period_ns`` and may
carry a ``duty_pct`` (issue #11013), each a scalar or a per-corner ``{corner:
value}`` map that :mod:`klayout_tools._sta_period_maps` validates and
resolves. Every ``create_clock`` this module's declarations feed goes through
:func:`create_clock_options`, which adds ``-waveform {0 <high>}`` when the
clock declared a duty cycle and nothing when it did not.

The name is a bare word in ``create_clock -name`` and ``set_*_delay -clock``
(:func:`klayout_tools._tcl.tcl_literal` quotes it), a member of a braced Tcl
list in ``set_clock_groups -group [get_clocks {...}]``, and a pattern
argument to ``get_clocks`` (``*`` and ``?`` are wildcards), so whitespace,
control characters, braces, backslashes, ``$ ; "`` and the wildcards are
rejected; numeric bus indices such as ``[0]`` are kept, as the
generated-clock pin rule keeps them.

A name that equals a port clock's or a generated clock's is a request error:
OpenSTA does not refuse a second ``create_clock`` under an existing name, it
silently redefines the clock (verified live on ``26Q3-1510-g6cb3f2b704`` --
the port clock lost its source and every register turned unclocked), so
nothing downstream would report the collision.

Split out of ``post_route_sta.py`` (per-file size ratchet); validation raises
the shared ``PostRouteStaError``.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from fractions import Fraction
from typing import Any

from ._sta_period_maps import validate_period, with_duty
from ._tcl import tcl_literal
from .post_route_sta_errors import PostRouteStaError

#: Entry keys of one ``constraints.virtual_clocks`` row, in any order.
_KEYS = {"name", "period_ns", "duty_pct"}
#: Entry keys of one ``constraints.clocks`` row, in any order.
_PORT_KEYS = {"port", "period_ns", "duty_pct"}
#: One clock name: any character but whitespace, controls and the Tcl-list,
#: Tcl-word and glob metacharacters, except a numeric bus index (``[0]``).
_NAME = re.compile(r'(?:[^\s\x00-\x1f\x7f\\{};$"*?\[\]]|\[[0-9]+\])+')
_NAME_RULE = (
    "a non-empty clock name without whitespace, control characters, a "
    'leading dash or any of \\ { } $ ; " * ? [ ] (a numeric bus index '
    "such as [0] is allowed)"
)


#: What a later lookup of a port-clock name would re-interpret: an option
#: dash, a Tcl-list separator or quoting character, or a wildcard. Narrower
#: than :data:`_NAME`, since ``$``, ``;`` and bus-bit brackets are allowed.
#: The engine-side check verifies the resulting port object.
_REINTERPRETED_PORT = re.compile(r'^-|[\s\x00-\x1f\x7f\\{}"*?]')


def _name(entry: Any, where: str) -> str:
    """One entry's validated ``name``; the entry's keys are checked here."""
    if not isinstance(entry, dict):
        raise PostRouteStaError(f"{where} must be a {{name, period_ns}} object")
    unknown = sorted(set(entry) - _KEYS)
    if unknown:
        raise PostRouteStaError(
            f"{where} has unknown key(s): {', '.join(unknown)} "
            "(allowed: name, period_ns, duty_pct)"
        )
    name = entry.get("name")
    if not isinstance(name, str) or name.startswith("-") or not _NAME.fullmatch(name):
        raise PostRouteStaError(f"{where}.name must be {_NAME_RULE}")
    return name


def validate_virtual_clocks(
    constraints: dict[str, Any],
    port_clocks: Collection[object],
    generated: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """``constraints.virtual_clocks`` (issue #10192) as ``[{name, period_ns}]``
    in request order, ``[]`` when omitted or empty.

    ``period_ns`` follows the port-clock rule (:func:`validate_period`): a
    positive number, or a ``{corner: period}`` map that
    :func:`klayout_tools._sta_period_maps.check_period_maps` then checks
    against ``pdk.corners`` like any other clock's. An optional ``duty_pct``
    (issue #11013) is validated the same way and kept on the row only when
    declared. A name repeated in the list is a request error naming the
    entry, and so is a name already taken by the primary clock, a
    ``constraints.clocks`` port (``port_clocks``) or a generated clock
    (``generated``)."""
    raw = constraints.get("virtual_clocks")
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise PostRouteStaError(
            "request.constraints.virtual_clocks must be an array of "
            "{name, period_ns} objects"
        )
    taken = {*port_clocks, *(row["name"] for row in generated)}
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, entry in enumerate(raw):
        where = f"request.constraints.virtual_clocks[{index}]"
        name = _name(entry, where)
        if name in seen:
            raise PostRouteStaError(f"{where}.name '{name}' is listed more than once")
        if name in taken:
            raise PostRouteStaError(
                f"{where}.name '{name}' is already a declared clock"
            )
        seen.add(name)
        rows.append(
            with_duty(
                {
                    "name": name,
                    "period_ns": validate_period(entry.get("period_ns"), where),
                },
                entry,
                where,
            )
        )
    return rows


def validate_clocks_list(constraints: dict[str, Any]) -> list[dict[str, Any]]:
    """``constraints.clocks`` (issue #4241) as ``[{port, period_ns[, duty_pct]}]``,
    empty when omitted/``null``. The multi-clock alternative to the
    ``clock_port``/``clock_period_ns``/``clock_duty_pct`` shorthand -- the two
    are mutually exclusive, and the first entry is the primary clock (it
    keeps every role ``clock_port`` has: the I/O-delay ``-clock``,
    ``report_ports`` / ``false_path_from`` anchors and the input-delay
    exclusion). Mirrors ``synthesize.py``'s ``constraints.clocks`` (issue
    #2883) rules."""
    raw = constraints.get("clocks")
    if raw is None:
        return []
    if constraints.get("clock_port") is not None or (
        constraints.get("clock_period_ns") is not None
    ):
        raise PostRouteStaError(
            "request.constraints.clocks cannot be combined with "
            "clock_port/clock_period_ns -- give either the single-clock "
            "shorthand or the clocks list"
        )
    if constraints.get("clock_duty_pct") is not None:
        raise PostRouteStaError(
            "request.constraints.clocks cannot be combined with "
            "clock_duty_pct -- declare the duty on the clocks entry itself "
            "(duty_pct)"
        )
    if not isinstance(raw, list) or not raw:
        raise PostRouteStaError(
            "request.constraints.clocks must be a non-empty array of "
            "{port, period_ns} objects"
        )
    clocks: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, entry in enumerate(raw):
        where = f"request.constraints.clocks[{index}]"
        clock = _port_clock_entry(entry, where)
        if clock["port"] in seen:
            raise PostRouteStaError(
                f"{where}.port '{clock['port']}' is listed more than once"
            )
        seen.add(clock["port"])
        clocks.append(clock)
    return clocks


def checked_clock_port_fields(constraints: dict[str, Any]) -> dict[str, str]:
    """``{port: request field}`` for every port clock a validated
    ``constraints`` block declares, so a rejected clock port is reported under
    the field that named it (issue #11853).

    A port clock's name is looked up again after the engine-side check, by
    ``get_ports`` (a Tcl list of glob patterns) and, as the clock name, by
    ``get_clocks``. So a name those would read as anything but itself is a
    request error here: a port literally named ``clk*`` would pass the
    exact-name check and then also clock ``clk_aux``."""
    clocks = validate_clocks_list(constraints)
    if not clocks:
        fields = {constraints["clock_port"]: "constraints.clock_port"}
    else:
        fields = {
            clock["port"]: f"constraints.clocks[{index}].port"
            for index, clock in enumerate(clocks)
        }
    rejected = [
        f"{field} {port!r}"
        for port, field in fields.items()
        if _REINTERPRETED_PORT.search(port)
    ]
    if rejected:
        raise PostRouteStaError(
            f"clock port rejected: {'; '.join(rejected)}: a clock port name may "
            "not contain whitespace, control characters, a leading dash or any "
            'of \\ { } " * ? (the name is literal, and the engine would read '
            "these as something else)"
        )
    return fields


def _port_clock_entry(entry: Any, where: str) -> dict[str, Any]:
    """One ``constraints.clocks`` entry as ``{port, period_ns[, duty_pct]}``."""
    if not isinstance(entry, dict):
        raise PostRouteStaError(f"{where} must be a {{port, period_ns}} object")
    unknown = sorted(set(entry) - _PORT_KEYS)
    if unknown:
        raise PostRouteStaError(
            f"{where} has unknown key(s): {', '.join(map(str, unknown))} "
            "(allowed: port, period_ns, duty_pct)"
        )
    port = entry.get("port")
    if not isinstance(port, str) or not port.strip():
        raise PostRouteStaError(f"{where}.port must be a non-empty string")
    period = validate_period(entry.get("period_ns"), where)
    return with_duty({"port": port, "period_ns": period}, entry, where)


def clock_fall_ns(period_ns: float, duty_pct: float, field: str = "duty_pct") -> float:
    """Return the falling edge for a validated period and duty cycle."""
    # Round only the final result. Multiplying floats first can overflow or
    # round up to the period, while dividing the duty first can underflow.
    fall_ns = float(Fraction(period_ns) * Fraction(duty_pct) / 100)
    if not 0 < fall_ns < period_ns:
        raise PostRouteStaError(
            f"{field} must produce a falling edge strictly between 0 and "
            f"the clock period ({period_ns} ns)"
        )
    return fall_ns


def create_clock_options(name: str, period_ns: float, duty_pct: float | None) -> str:
    """``-name <n> -period <p>``, then ``-waveform {0 <high>}`` when the
    clock declared a duty cycle (issue #11013): ``high`` is the declared
    high time, ``period * duty_pct / 100``. A clock without one emits the
    two options alone, so its ``create_clock`` line is unchanged."""
    options = f"-name {tcl_literal(name)} -period {period_ns}"
    if duty_pct is not None:
        options += f" -waveform {{0 {clock_fall_ns(period_ns, duty_pct)}}}"
    return options


def virtual_clock_lines(rows: Collection[dict[str, Any]]) -> list[str]:
    """``create_clock -name <n> -period <p>`` per virtual clock, with no
    ``[get_ports]``: OpenSTA keeps the clock's source list empty and refuses
    to propagate it (``STA-0450 virtual clock <n> can not be propagated``,
    verified live), so ``propagated_clock`` never marks a virtual clock."""
    return [
        "create_clock "
        + create_clock_options(row["name"], row["period_ns"], row.get("duty_pct"))
        for row in rows
    ]


def declared_clock_names(
    clock_port: str, clock_extras: dict[str, Any] | None
) -> set[str]:
    """I/O delays may reference port, virtual and generated clocks by name."""
    extras = clock_extras or {}
    return (
        {clock_port}
        | {clock["port"] for clock in extras.get("clocks", [])}
        | {clock["name"] for clock in extras.get("virtual_clocks", [])}
        | {clock["name"] for clock in extras.get("generated_clocks", [])}
    )


def validate_clock_groups(
    groups_raw: Any, declared: Collection[object]
) -> list[list[str]]:
    """``constraints.clock_groups`` (issue #4241) as de-duplicated name lists,
    each naming only ``declared`` clocks -- the primary clock, the secondary
    ``constraints.clocks`` ports and (issue #10192) the ``virtual_clocks``
    names; at least two groups are required."""
    if not isinstance(groups_raw, list) or not groups_raw:
        raise PostRouteStaError(
            "request.constraints.clock_groups must be a non-empty array "
            "of non-empty clock-name arrays"
        )
    groups: list[list[str]] = []
    for index, group in enumerate(groups_raw):
        where = f"request.constraints.clock_groups[{index}]"
        if not isinstance(group, list) or not group:
            raise PostRouteStaError(f"{where} must be a non-empty array")
        names: list[str] = []
        for name in group:
            if not isinstance(name, str) or not name:
                raise PostRouteStaError(f"{where} entries must be clock names")
            if name not in declared:
                raise PostRouteStaError(
                    f"{where} names '{name}', which is not a declared clock"
                )
            if name not in names:
                names.append(name)
        groups.append(names)
    if len(groups) < 2:
        raise PostRouteStaError(
            "request.constraints.clock_groups needs at least two groups "
            "for an asynchronous relationship"
        )
    return groups
