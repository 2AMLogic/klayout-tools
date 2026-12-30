"""Synthesis clocks and exception-aware STA on pre-restructure mapped Verilog."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import macros as macro_spec
from ._jsonnum import is_finite_number
from ._macros_blackbox import validate_blackbox_entry
from ._sta_multicycle import validate_multicycle_paths
from .output_lock import OutputLockError
from .post_route_sta_errors import PostRouteStaError
from .synthesize_abc_stages import SynthesizeError


def _resolve_clocks(constraints: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The validated ``constraints.clocks`` list as ``[{port, period_ns}]``
    (issue #2883), empty when omitted/``null``.

    Each entry must be an object with a non-empty string ``port`` (unique
    across the list) and a positive finite numeric ``period_ns`` that converts
    to a picosecond target inside ABC's range (:func:`_period_to_ps`).
    Unknown entry keys and a non-array / empty list are errors -- a request
    that means to constrain several clocks but expresses it wrongly must not
    be silently downgraded, exactly as for ``clock_period_ns``.
    """
    if not constraints:
        return []
    raw = constraints.get("clocks")
    if raw is None:
        return []
    if not isinstance(raw, list) or not raw:
        raise SynthesizeError(
            "request.constraints.clocks must be a non-empty array of "
            "{port, period_ns} objects or null"
        )
    clocks: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, entry in enumerate(raw):
        where = f"request.constraints.clocks[{index}]"
        clock = _validate_clock_entry(entry, where)
        port = clock["port"]
        if port in seen:
            raise SynthesizeError(f"{where}.port '{port}' is listed more than once")
        seen.add(port)
        clocks.append(clock)
    return clocks


def _validate_clock_entry(entry: Any, where: str) -> dict[str, Any]:
    """One validated ``constraints.clocks`` entry as ``{port, period_ns}``
    (issue #2883).

    Checks the entry in isolation -- object shape, no unknown keys, a
    non-empty string ``port`` and a positive finite numeric ``period_ns``.
    The list-level checks (array type, non-empty, unique ports) stay in
    :func:`_resolve_clocks`. ``where`` prefixes every error message.
    """
    if not isinstance(entry, dict):
        raise SynthesizeError(f"{where} must be a {{port, period_ns}} object")
    unknown = sorted(set(entry) - {"port", "period_ns"})
    if unknown:
        raise SynthesizeError(
            f"{where} has unknown key(s): {', '.join(map(str, unknown))} "
            "(allowed: port, period_ns)"
        )
    port = entry.get("port")
    if not isinstance(port, str) or not port.strip():
        raise SynthesizeError(f"{where}.port must be a non-empty string")
    if not is_finite_number(period := entry.get("period_ns")):
        raise SynthesizeError(
            f"{where}.period_ns must be a positive number (nanoseconds)"
        )
    if period <= 0:
        raise SynthesizeError(f"{where}.period_ns must be greater than zero")
    _period_to_ps(period, f"{where}.period_ns")
    return {"port": port, "period_ns": period}


#: ABC parses ``abc -D`` as a C ``int``, so the integer picosecond delay
#: target must land in this inclusive range. Outside it ABC either fails on
#: a bare usage line or -- past 2**32 ps -- silently wraps to a different
#: target while the response echoes the requested one (issue #10291).
_ABC_DELAY_TARGET_MIN_PS = 1
_ABC_DELAY_TARGET_MAX_PS = 2147483647


def _period_to_ps(period_ns: int | float, field: str) -> int:
    """A nanosecond clock period as the integer picosecond ABC delay target.

    Raises :class:`SynthesizeError` naming ``field`` when the conversion
    leaves the finite-number range: a period that is itself finite can
    multiply past what a float holds (``1e308`` nanoseconds, or the integer
    ``10**308``), which used to escape as an uncaught ``OverflowError`` from
    the verb or hand ``abc -D`` a target hundreds of digits long.

    Raises the same way when the *rounded* target falls outside
    :data:`_ABC_DELAY_TARGET_MIN_PS` to :data:`_ABC_DELAY_TARGET_MAX_PS`,
    the inclusive range ABC parses ``-D`` into as a C ``int`` (issue
    #10291). The bound is applied after rounding, so ``2147483.6474``
    nanoseconds is the maximum target; ``0.0005`` rounds to zero and is
    refused, ``0.001`` is the minimum target.
    """
    period_ps = period_ns * 1000
    if not is_finite_number(period_ps):
        raise SynthesizeError(
            f"{field} ({period_ns!r}) is too large to express in picoseconds"
        )
    target_ps = int(round(period_ps))
    if not _ABC_DELAY_TARGET_MIN_PS <= target_ps <= _ABC_DELAY_TARGET_MAX_PS:
        raise SynthesizeError(
            f"{field} ({period_ns!r}) rounds to {target_ps} ps, outside the "
            f"ABC delay target range ({_ABC_DELAY_TARGET_MIN_PS} to "
            f"{_ABC_DELAY_TARGET_MAX_PS} ps)"
        )
    return target_ps


def mapped_sta_constraints(constraints: dict[str, Any] | None) -> dict[str, Any] | None:
    """Validate before synthesis. Only named clocks convey a port to OpenSTA."""
    if constraints is None:
        return None
    try:
        entries = validate_multicycle_paths(constraints)
    except PostRouteStaError as exc:
        raise SynthesizeError(str(exc)) from exc
    if entries is None:
        return None
    clocks = _resolve_clocks(constraints)
    if not clocks:
        raise SynthesizeError(
            "constraints.multicycle_paths[0] needs a clock port: "
            "supply constraints.clocks with port and period_ns"
        )
    # run_sta accepts the request spelling, not the validator's indexed records.
    return {"clocks": clocks, "multicycle_paths": constraints["multicycle_paths"]}


def mapped_sta_macros(
    constraints: dict[str, Any] | None, macros: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Prepare validated Verilog-mode STA macro records before synthesis."""
    if constraints is None:
        return []
    declarations = list(macros)
    for index, macro in enumerate(macros):
        if macro["lef"] is None:
            if macro["lib"] is not None:
                raise SynthesizeError(
                    f"request.macros[{index}].lef is required to use a macro liberty "
                    "in mapped-netlist STA for constraints.multicycle_paths"
                )
            # Synthesis consumed the Verilog declaration. STA links the
            # mapped instance using its cell-only, untimed black-box form.
            declarations[index] = validate_blackbox_entry(
                {"cell": macro["cell"]},
                label=f"request.macros[{index}]",
                error_cls=SynthesizeError,
            )
    return declarations


def _sta_macro_path(path: str | None) -> str | None:
    """Serialize a resolved filename containing dollars as a literal file URI."""
    return Path(path).as_uri() if path is not None and "$" in path else path


def constrained_timing_fields(
    constraints: dict[str, Any] | None,
    *,
    netlist_path: str,
    hdl_toplevel: str,
    cell_library: str,
    corner: str,
    sta_macros: list[dict[str, Any]],
    pdk_variant: str | None,
    pdk_root: str | None,
) -> dict[str, Any]:
    if constraints is None:
        return {}
    from .post_route_sta import run_sta

    netlist = Path(netlist_path)
    request_path = netlist.with_name("constrained_sta_request.json")
    request = {
        "verilog": netlist.name,
        "hdl_toplevel": hdl_toplevel,
        "pdk": {"cell_library": cell_library, "corner": corner},
        "constraints": constraints,
        "macros": [
            macro if macro["lef"] is not None else {"cell": macro["cell"]}
            for macro in macro_spec.macros_response(
                sta_macros, normalize_path=_sta_macro_path
            )
        ],
    }
    try:
        request_path.write_text(json.dumps(request, indent=2) + "\n", encoding="utf-8")
        report = run_sta(
            str(request_path),
            pdk_variant=pdk_variant,
            pdk_root=pdk_root,
        )
    except (OSError, PostRouteStaError, OutputLockError) as exc:
        count = len(constraints["multicycle_paths"])
        scope = "constraints.multicycle_paths[0]"
        if count > 1:
            scope += f" through constraints.multicycle_paths[{count - 1}]"
        raise SynthesizeError(f"mapped-netlist STA for {scope}: {exc}") from exc
    timing = {
        "basis": "klt sta Verilog mode on the mapped netlist",
        "geometry_source": report["geometry_source"],
        "worst_slack_ns": report["worst_slack_ns"],
        "worst_hold_slack_ns": report["worst_hold_slack_ns"],
        "timing_status": report["timing_status"],
        "multicycle_paths": report["multicycle_paths"],
    }
    # Issue #11854: OpenSTA cannot read `#(...)`; say what it did not see.
    if copy := report.get("engine_netlist"):
        timing["removed_parameter_overrides"] = copy["removed_parameter_overrides"]
    return {"constrained_timing": timing}
