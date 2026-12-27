"""Clock references, per-corner bounds and derived delays for ``klt sta`` I/O delays.

``constraints.input_delays``/``.output_delays`` entries gain an optional
``clock`` key naming which declared clock the delay is relative to
(``{"<port>": {"clock": "dqs", "min_ns": ..}}``, issue #7399), so a
source-synchronous capture path can be constrained against a secondary strobe
clock (issue #4241's ``constraints.clocks``) instead of only the primary.
Omitted, the primary clock is used and the generated Tcl is byte-identical.

Issue #10952 adds a second form, for ``input_delays`` only:
``{"<in>": {"after_port": "<out>", "delay_ns": n, "clock": c}}`` derives the
input's delay from the output port's own data arrival in each corner's
session (:mod:`.post_route_sta_derived_input_delay`), so it names no literal
bound and the two forms are exclusive.

Issue #11037 adds the optional ``reference_pin`` key -- the literal pin or
top-level port whose propagated clock arrival OpenSTA adds to the delay
(``-reference_pin``). Its spelling is checked here with the other entry
keys; :mod:`klayout_tools._sta_reference_pin` owns what it means: the
``propagated_clock`` requirement, the engine-session check that the pin is
on the entry clock's network and the response echo. The ``sdc_check``
reader compares an SDC ``-reference_pin`` against the entry's
(:mod:`klayout_tools._sta_sdc_check`).

Issue #11280: a ``min_ns``/``max_ns`` bound may instead be a ``{corner: ns}``
map, valid only with ``pdk.corners`` and under the exact-key rule of the
clock period maps (:func:`~._sta_period_maps.check_corner_map`). The map
travels validated into every corner session, where :func:`delays_for_corner`
resolves it to that corner's number before any Tcl is emitted.

Split out of ``post_route_sta.py`` (per-file size ratchet); validation raises
the shared ``PostRouteStaError``.
"""

from __future__ import annotations

from typing import Any

from ._jsonnum import is_finite_number
from ._sta_generated_clocks import _PIN
from ._sta_period_maps import check_corner_map
from .post_route_sta_errors import PostRouteStaError

#: One ``min_ns``/``max_ns`` bound: a number, or -- under ``pdk.corners``
#: (issue #11280) -- a validated ``{corner: number}`` map.
IoBound = float | dict[str, float]
#: One validated ``input_delays``/``.output_delays`` entry: the two optional
#: bounds, (issue #7399) the optional literal declared-clock name, (issue
#: #11037) the optional literal ``reference_pin``, and (issue #10952) the
#: derived ``after_port``/``delay_ns`` pair.
IoDelayEntry = dict[str, IoBound | str]
#: One validated per-port I/O delay map (literal port name -> entry).
IoDelayMap = dict[str, IoDelayEntry]


def entry_clock(entry: IoDelayEntry | None, clock_port: str) -> str:
    """The ``-clock`` reference for one entry's emission: the entry's own
    ``clock`` when given, else the primary clock."""
    value = (entry or {}).get("clock")
    return value if isinstance(value, str) else clock_port


def entry_reference_pin(entry: IoDelayEntry | None) -> str | None:
    """The ``reference_pin`` of one entry (issue #11037), else ``None``."""
    value = (entry or {}).get("reference_pin")
    return value if isinstance(value, str) else None


def entry_after_port(entry: IoDelayEntry | None) -> str | None:
    """The ``after_port`` a derived entry follows (issue #10952), else
    ``None`` for an entry with literal bounds."""
    value = (entry or {}).get("after_port")
    return value if isinstance(value, str) else None


def derived_not_compared(input_delays: IoDelayMap | None) -> list[dict[str, str]]:
    """One ``sdc_check`` ``not_compared`` record per derived entry (issue
    #10952). A derived delay has no literal request value to hold against an
    SDC line -- its applied value is per corner, in ``derived_input_delays``
    -- so :mod:`._sta_sdc_check` names the entry instead of comparing it."""
    return [
        {
            "command": "set_input_delay",
            "subject": port,
            "after_port": after,
            "reason": "derived input delay: applied per corner, never compared",
        }
        for port, entry in (input_delays or {}).items()
        if (after := entry_after_port(entry)) is not None
    ]


def entry_bound(entry: IoDelayEntry, side: str) -> IoBound | None:
    """The entry's ``min_ns``/``max_ns`` bound: a number, a per-corner map
    (issue #11280), or ``None`` when omitted."""
    value = entry.get(f"{side}_ns")
    return value if isinstance(value, (float, dict)) else None


def validate_port_delay_maps(
    constraints: dict[str, Any],
    clock_port: str,
    declared_clocks: set[str] | None = None,
    corners: list[str] | None = None,
    *,
    derived_inputs: bool = False,
) -> tuple[IoDelayMap | None, IoDelayMap | None]:
    """``constraints.input_delays``/``.output_delays`` (issue #2740):
    optional per-port, per-bound I/O delay maps. Returns ``(input_delays,
    output_delays)``, each ``None`` when the field is omitted *or* empty
    (an empty map constrains nothing, so it reproduces the scalar-only
    generated Tcl byte-for-byte).

    Each map is ``{"<literal port name>": {"min_ns": n, "max_ns": n}}``
    with both bounds independently optional but at least one required. A
    supplied bound is never copied to the other side: an entry with only
    ``min_ns`` constrains only the min (hold-side) arrival of that port, and
    its max side stays unconstrained -- the scalar default does **not** fill
    it in, because an explicit entry replaces the scalar default for that
    port entirely.

    Unlike the legacy scalars (non-negative), per-port bounds may be
    negative (a boundary reference point can legitimately sit after the
    launching edge); they must still be finite, non-boolean numbers, and
    ``min_ns <= max_ns`` when both are given.

    Keys are literal port (or single bus-bit) names -- never Tcl, never a
    wildcard pattern. Existence and direction can only be checked against
    the loaded design, so they are verified inside the engine session
    (:func:`post_route_sta._port_check_lines`); the clock port is rejected
    here, since ``constraints.clock_port`` already names it.

    Issue #7399: each entry may additionally carry ``clock`` -- a non-empty
    string naming a clock declared in the same request (the primary or any
    ``constraints.clocks`` entry; ``declared_clocks``, defaulting to just
    the primary). The entry's ``set_input_delay``/``set_output_delay`` lines
    are then emitted ``-clock`` that clock instead of the primary. ``clock``
    alone (no bound) is an error: it constrains nothing.

    Issue #11037: ``reference_pin`` -- a literal top-level port or
    ``instance/PIN`` name under the generated-clock target rule (no globs, no
    Tcl), spelled on the entry next to its bounds and optional ``clock``.

    Issue #11280: ``corners`` is ``request.pdk.corners``. Given, a bound may
    be a ``{corner: ns}`` map with exactly those keys; without it a map is a
    request error, so ``klt place-and-route`` (no ``pdk.corners``) still
    accepts numbers only.

    Issue #10952: with ``derived_inputs`` an ``input_delays`` entry may
    instead derive its delay from an output port -- ``{"after_port": "<out>",
    "delay_ns": n}`` with no bound; :func:`_derived_entry` owns that form's
    rules. Opt-in, for a caller that emits the derivation: anywhere else such
    an entry would take its port out of the scalar default and constrain
    nothing, so without it (and always for ``output_delays``) the two keys are
    unknown ones.
    """
    declared = {clock_port} if declared_clocks is None else declared_clocks
    return (
        validate_port_delay_map(
            constraints,
            "input",
            clock_port,
            declared,
            corners,
            allow_after_port=derived_inputs,
        ),
        validate_port_delay_map(constraints, "output", clock_port, declared, corners),
    )


def validate_sta_port_delay_maps(
    constraints: dict[str, Any],
    clock_port: str,
    declared_clocks: set[str] | None = None,
    corners: list[str] | None = None,
) -> tuple[IoDelayMap | None, IoDelayMap | None]:
    """``klt sta``'s form of :func:`validate_port_delay_maps`: it emits the
    derivation, so it opts into ``after_port`` (issue #10952)."""
    return validate_port_delay_maps(
        constraints, clock_port, declared_clocks, corners, derived_inputs=True
    )


def validate_port_delay_map(
    constraints: dict[str, Any],
    which: str,
    clock_port: str,
    declared_clocks: set[str],
    corners: list[str] | None = None,
    *,
    allow_after_port: bool = False,
) -> IoDelayMap | None:
    """Validate one of ``constraints.{input,output}_delays`` (see
    :func:`validate_port_delay_maps`)."""
    field = f"request.constraints.{which}_delays"
    value = constraints.get(f"{which}_delays")
    if value is None:
        return None
    if not isinstance(value, dict):
        raise PostRouteStaError(
            f"{field} must be a JSON object mapping port names to "
            '{"min_ns": ..., "max_ns": ...} entries'
        )
    parsed: IoDelayMap = {}
    for port, entry in value.items():
        check_port_delay_key(field, which, port, clock_port)
        parsed[port] = parse_port_delay_entry(
            field,
            port,
            entry,
            declared_clocks,
            corners,
            allow_after_port=allow_after_port,
        )
    return parsed or None


def check_port_delay_key(field: str, which: str, port: str, clock_port: str) -> None:
    """Reject a malformed port-name key of an I/O delay map."""
    if not port or port != port.strip():
        raise PostRouteStaError(
            f"{field} keys must be non-empty port names without "
            f"leading/trailing whitespace (got {port!r})"
        )
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in port):
        raise PostRouteStaError(f"{field} key {port!r} contains a control character")
    if which == "input" and port == clock_port:
        raise PostRouteStaError(
            f"{field} must not name the clock port {port!r} -- "
            "clock inputs are excluded from input delays"
        )


def _entry_reference_pin(field: str, port: str, entry: dict[str, Any]) -> str | None:
    """Read the optional ``reference_pin`` (issue #11037): a single literal
    top-level port or ``instance/PIN`` name, under the rule a generated
    clock's target follows. Everything about the design it names is checked
    in the engine session."""
    if "reference_pin" not in entry:
        return None
    given = entry["reference_pin"]
    if not isinstance(given, str) or given.startswith("-") or not _PIN.fullmatch(given):
        raise PostRouteStaError(
            f"{field}[{port!r}].reference_pin must name a single literal "
            "top-level port or instance pin (no whitespace, control "
            "characters, wildcards, braces, backslashes, quotes, semicolons, "
            "dollar signs or leading dash; a numeric bus index such as [0] "
            f"is allowed) (got {given!r})"
        )
    return given


def _declared_entry_clock(
    field: str, port: str, entry: dict[str, Any], declared_clocks: set[str]
) -> str | None:
    """Read the optional per-port clock and check its declaration."""
    if "clock" not in entry:
        return None
    given = entry["clock"]
    if not isinstance(given, str) or not given:
        raise PostRouteStaError(
            f"{field}[{port!r}].clock must be a non-empty string naming "
            "a declared clock"
        )
    if given not in declared_clocks:
        raise PostRouteStaError(
            f"{field}[{port!r}].clock names '{given}', which is not a "
            "declared clock (declared: " + ", ".join(sorted(declared_clocks)) + ")"
        )
    return given


def _bound_number(where: str, value: Any) -> float:
    """One number of a bound or of its corner map: finite, non-boolean,
    negative allowed."""
    if not is_finite_number(value):
        raise PostRouteStaError(f"{where} must be a finite number (got {value!r})")
    return float(value)


def _bound_value(where: str, value: Any, corners: list[str] | None) -> IoBound:
    """One ``min_ns``/``max_ns`` bound: a number, or a ``{corner: number}``
    map (issue #11280) under the shared exact-key rule."""
    if not isinstance(value, dict):
        return _bound_number(where, value)
    if not value:
        raise PostRouteStaError(f"{where} corner map must name at least one corner")
    check_corner_map(where, value, corners)
    return {
        corner: _bound_number(f"{where}['{corner}']", number)
        for corner, number in value.items()
    }


def _bound_at(bound: IoBound, corner: str) -> float:
    """A bound's number at ``corner``: the map's entry, or the scalar."""
    return bound[corner] if isinstance(bound, dict) else bound


def _bound_pairs(low: IoBound, high: IoBound) -> list[tuple[str | None, float, float]]:
    """``(corner, min_ns, max_ns)`` for every corner the two bounds share:
    one unnamed pair for two scalars, else one per key of the map(s) -- both
    maps carry the same keys, and a scalar bound is every corner's other
    side (issue #11280)."""
    if isinstance(low, dict):
        keys = list(low)
    elif isinstance(high, dict):
        keys = list(high)
    else:
        return [(None, low, high)]
    return [(c, _bound_at(low, c), _bound_at(high, c)) for c in keys]


def _check_bound_order(field: str, port: str, values: dict[str, IoBound]) -> None:
    """``min_ns <= max_ns`` for every corner the two bounds share; the error
    is the scalar wording, then the corner a map was resolved at."""
    low, high = values.get("min_ns"), values.get("max_ns")
    if low is None or high is None:
        return
    for corner, lo, hi in _bound_pairs(low, high):
        if lo > hi:
            at_corner = "" if corner is None else f" at corner {corner!r}"
            raise PostRouteStaError(
                f"{field}[{port!r}].min_ns ({lo}) must not exceed max_ns ({hi})"
                f"{at_corner}"
            )


def _checked_entry(
    field: str, port: str, entry: Any, allow_after_port: bool
) -> dict[str, Any]:
    """The entry as a non-empty object over the keys this caller accepts."""
    if not isinstance(entry, dict):
        raise PostRouteStaError(
            f"{field}[{port!r}] must be a JSON object with 'min_ns' and/or "
            "'max_ns' (optionally 'clock' and 'reference_pin')"
            + (", or 'after_port' with 'delay_ns'" if allow_after_port else "")
        )
    known = ["min_ns", "max_ns", "clock", "reference_pin"]
    if allow_after_port:
        known += ["after_port", "delay_ns"]
    unknown = sorted(set(entry) - set(known))
    if unknown:
        raise PostRouteStaError(
            f"{field}[{port!r}] has unknown key(s) "
            + ", ".join(repr(k) for k in unknown)
            + " -- only "
            + ", ".join(repr(k) for k in known[:-1])
            + f" and {known[-1]!r} are accepted"
        )
    if not entry:
        raise PostRouteStaError(
            f"{field}[{port!r}] is empty -- give 'min_ns', 'max_ns', or both"
        )
    return entry


def parse_port_delay_entry(
    field: str,
    port: str,
    entry: Any,
    declared_clocks: set[str],
    corners: list[str] | None = None,
    *,
    allow_after_port: bool = False,
) -> IoDelayEntry:
    """Validate one ``{"min_ns": n, "max_ns": n, "clock": c}`` entry of an
    I/O delay map (issue #7399 added the optional ``clock``), or -- only with
    ``allow_after_port`` -- the derived form ``{"after_port": p,
    "delay_ns": n, "clock": c}`` (issue #10952): either ``after_port`` with a
    required finite ``delay_ns``, or at least one literal bound, never both."""
    entry = _checked_entry(field, port, entry, allow_after_port)
    if set(entry) & {"after_port", "delay_ns"}:
        clock = _declared_entry_clock(field, port, entry, declared_clocks)
        return _derived_entry(field, port, entry, clock)
    values: dict[str, IoBound] = {}
    for bound in ("min_ns", "max_ns"):
        if bound not in entry:
            continue
        values[bound] = _bound_value(
            f"{field}[{port!r}].{bound}", entry[bound], corners
        )
    clock = _declared_entry_clock(field, port, entry, declared_clocks)
    reference_pin = _entry_reference_pin(field, port, entry)
    if not values:
        raise PostRouteStaError(
            f"{field}[{port!r}] has no bound -- 'clock' or 'reference_pin' "
            "alone constrains nothing; give 'min_ns', 'max_ns', or both"
        )
    _check_bound_order(field, port, values)
    bounds: IoDelayEntry = dict(values)
    bounds.update(
        (key, named)
        for key, named in (("clock", clock), ("reference_pin", reference_pin))
        if named is not None
    )
    return bounds


def _derived_entry(
    field: str, port: str, entry: dict[str, Any], clock: str | None
) -> IoDelayEntry:
    """The ``after_port`` form of an ``input_delays`` entry (issue #10952):
    ``{"after_port": p, "delay_ns": n}`` plus the optional ``clock``, with no
    literal bound and no ``reference_pin``. Existence and direction of ``p``
    are checked in the engine session; everything else is refused here, naming
    the entry."""
    if "after_port" not in entry:
        raise PostRouteStaError(
            f"{field}[{port!r}].delay_ns is only valid together with 'after_port'"
        )
    mixed = sorted(set(entry) & {"min_ns", "max_ns"})
    if mixed:
        raise PostRouteStaError(
            f"{field}[{port!r}] with 'after_port' must not also give "
            + " or ".join(repr(key) for key in mixed)
            + " -- a derived delay has no literal bound"
        )
    if "reference_pin" in entry:
        raise PostRouteStaError(
            f"{field}[{port!r}] with 'after_port' must not also give "
            "'reference_pin' -- the measured arrival already carries the "
            "clock latency"
        )
    after = _literal_port_name(f"{field}[{port!r}].after_port", entry["after_port"])
    if "delay_ns" not in entry:
        raise PostRouteStaError(
            f"{field}[{port!r}].delay_ns is required with 'after_port'"
        )
    if not is_finite_number(entry["delay_ns"]):
        raise PostRouteStaError(
            f"{field}[{port!r}].delay_ns must be a finite number "
            f"(got {entry['delay_ns']!r})"
        )
    derived: IoDelayEntry = {"after_port": after, "delay_ns": float(entry["delay_ns"])}
    if clock is not None:
        derived["clock"] = clock
    return derived


def _literal_port_name(field: str, value: Any) -> str:
    """A port named by a request value: a non-empty string with no surrounding
    whitespace or control character -- :func:`check_port_delay_key`'s name
    rules, for ``after_port`` rather than for a map key."""
    if not isinstance(value, str) or not value or value != value.strip():
        raise PostRouteStaError(
            f"{field} must be a non-empty port name without leading/trailing "
            f"whitespace (got {value!r})"
        )
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise PostRouteStaError(f"{field} {value!r} contains a control character")
    return value


def _entry_at_corner(entry: IoDelayEntry, corner: str) -> IoDelayEntry:
    """One entry with its ``{corner: ns}`` bounds (issue #11280) resolved."""
    return {
        key: bound[corner] if isinstance(bound, dict) else bound
        for key, bound in entry.items()
    }


def _map_at_corner(mapping: IoDelayMap | None, corner: str | None) -> IoDelayMap | None:
    """The map with every ``{corner: ns}`` bound resolved to ``corner``'s
    number -- the same object when no bound is a map."""
    if not any(
        isinstance(bound, dict)
        for entry in (mapping or {}).values()
        for bound in entry.values()
    ):
        return mapping
    assert mapping is not None and corner is not None  # a map needs pdk.corners
    return {port: _entry_at_corner(entry, corner) for port, entry in mapping.items()}


def delays_for_corner(
    input_delays: IoDelayMap | None,
    output_delays: IoDelayMap | None,
    corner: str | None,
) -> tuple[IoDelayMap | None, IoDelayMap | None]:
    """Both validated maps as one corner's session emits them (issue
    #11280): each ``{corner: ns}`` bound replaced by that corner's number.
    A request with scalar bounds only gets its maps back unchanged."""
    return _map_at_corner(input_delays, corner), _map_at_corner(output_delays, corner)
