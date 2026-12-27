"""Per-entry clock references and derived delays for ``klt sta`` I/O delays.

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

Split out of ``post_route_sta.py`` (per-file size ratchet); validation raises
the shared ``PostRouteStaError``.
"""

from __future__ import annotations

from typing import Any

from ._jsonnum import is_finite_number
from ._sta_generated_clocks import _PIN
from .post_route_sta_errors import PostRouteStaError

#: One validated ``input_delays``/``.output_delays`` entry: the two optional
#: bounds, (issue #7399) the optional literal declared-clock name, (issue
#: #11037) the optional literal ``reference_pin``, and (issue #10952) the
#: derived ``after_port``/``delay_ns`` pair.
IoDelayEntry = dict[str, float | str]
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


def entry_bound(entry: IoDelayEntry, side: str) -> float | None:
    """The entry's ``min_ns``/``max_ns`` bound (``None`` when omitted)."""
    value = entry.get(f"{side}_ns")
    return value if isinstance(value, float) else None


def validate_port_delay_maps(
    constraints: dict[str, Any],
    clock_port: str,
    declared_clocks: set[str] | None = None,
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
            constraints, "input", clock_port, declared, allow_after_port=derived_inputs
        ),
        validate_port_delay_map(constraints, "output", clock_port, declared),
    )


def validate_sta_port_delay_maps(
    constraints: dict[str, Any],
    clock_port: str,
    declared_clocks: set[str] | None = None,
) -> tuple[IoDelayMap | None, IoDelayMap | None]:
    """``klt sta``'s form of :func:`validate_port_delay_maps`: it emits the
    derivation, so it opts into ``after_port`` (issue #10952)."""
    return validate_port_delay_maps(
        constraints, clock_port, declared_clocks, derived_inputs=True
    )


def validate_port_delay_map(
    constraints: dict[str, Any],
    which: str,
    clock_port: str,
    declared_clocks: set[str],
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
            field, port, entry, declared_clocks, allow_after_port=allow_after_port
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
    values: dict[str, float] = {}
    for bound in ("min_ns", "max_ns"):
        if bound not in entry:
            continue
        bound_value = entry[bound]
        if not is_finite_number(bound_value):
            raise PostRouteStaError(
                f"{field}[{port!r}].{bound} must be a finite number "
                f"(got {bound_value!r})"
            )
        values[bound] = float(bound_value)
    clock = _declared_entry_clock(field, port, entry, declared_clocks)
    reference_pin = _entry_reference_pin(field, port, entry)
    if not values:
        raise PostRouteStaError(
            f"{field}[{port!r}] has no bound -- 'clock' or 'reference_pin' "
            "alone constrains nothing; give 'min_ns', 'max_ns', or both"
        )
    if (
        "min_ns" in values
        and "max_ns" in values
        and values["min_ns"] > values["max_ns"]
    ):
        raise PostRouteStaError(
            f"{field}[{port!r}].min_ns ({values['min_ns']}) must not "
            f"exceed max_ns ({values['max_ns']})"
        )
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
