"""The start ``request.reset`` gives the ``"yosys-sequential"`` engine's
stage-2 search (issue #11563).

Stage 2 searches from the all-zero register state (``sat -set-init-zero``)
and its replay starts from ``x``. A trace whose divergence only the zero
state shows is therefore never reproduced, and a real change ends
``"inconclusive"``. On a design with a reset that is the usual case: the
zero state is a legal start for the search, so it has no reason to assert
a reset, and the replay, which never sees one either, holds every register
at ``x`` for the whole trace.

The request names the reset to start from instead: an input port and the
level that asserts it. Stage 2 then holds that input active for
:data:`RESET_CYCLES` steps while every clock input is driven ``0, 1, 0`` --
one rising and one falling edge, so a synchronous or asynchronous reset on
either edge has taken effect -- skips those steps' assertions
(``-prove-skip``) and proves the ``induction_depth`` steps after them. The
trace it reports begins with the same cycles, so the replay reaches the
reset state through the design's own reset logic and never by forcing a
register: a divergence is ``"counterexample"`` still only when the replay
reproduces it. A register the reset does not define is ``0`` in the search
and ``x`` in the replay, so a divergence that depends on one is not
reproduced, exactly as before.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from ._jsonnum import is_int
from ._report_verify import get_path
from .equiv_errors import EquivError
from .equiv_fsm_encoding import yosys_signal_name
from .equiv_seq_ports import _parse_module_port_decls

RESET_FIELD = "reset"
RESET_ENGINE = "yosys-sequential"

RESET_CYCLES = 3
_CLOCK_LEVELS = (0, 1, 0)

_INPUT_KEY = "input"
_LEVEL_KEY = "active_level"


def resolve_reset(request_doc: dict[str, Any], engine: str) -> dict[str, Any] | None:
    """``request.reset`` as ``{"input": port, "active_level": 0 | 1}``, or
    ``None`` when it is omitted or, like ``induction_depth``, ignored (no
    effect) for the ``"yosys"`` engine: a combinational proof has no
    register to reset. A malformed value is a request error naming the
    field, whatever the engine."""
    value = request_doc.get(RESET_FIELD)
    if value is None:
        return None
    where = f"request.{RESET_FIELD}"
    if not isinstance(value, dict) or set(value) != {_INPUT_KEY, _LEVEL_KEY}:
        raise EquivError(
            f"{where} must be a JSON object of "
            '{"input": <port name>, "active_level": 0 | 1}'
        )
    name, level = value[_INPUT_KEY], value[_LEVEL_KEY]
    if not isinstance(name, str) or not name:
        raise EquivError(f"{where}.{_INPUT_KEY} must be a non-empty string")
    if not is_int(level) or level not in (0, 1):
        raise EquivError(f"{where}.{_LEVEL_KEY} must be 0 or 1")
    if engine != RESET_ENGINE:
        return None
    return {_INPUT_KEY: name, _LEVEL_KEY: level}


def check_reset_port(decls: dict[str, tuple[str, int]], reset: dict[str, Any]) -> None:
    """Raise :class:`EquivError` naming ``request.reset.input`` unless the
    reset names a one-bit ``input`` port. ``decls`` is the flattened
    netlist's ``gold`` module as ``_parse_module_port_decls`` reads it,
    ``{name: (direction, width)}``: the names stage 2 addresses."""
    name = reset[_INPUT_KEY]
    where = f"request.{RESET_FIELD}.{_INPUT_KEY}"
    declared = decls.get(name)
    if declared is None:
        raise EquivError(
            f"{where}: '{name}' is not a port of the flattened gold module "
            f"(ports: {', '.join(sorted(decls))})"
        )
    direction, width = declared
    if direction != "input":
        raise EquivError(f"{where}: '{name}' is an {direction} port, not an input")
    if width != 1:
        raise EquivError(
            f"{where}: '{name}' is {width} bits wide; name a one-bit input"
        )


def validate_reset_input(netlist_path: str, reset: dict[str, Any] | None) -> None:
    """:func:`check_reset_port` against the flattened netlist at
    ``netlist_path``, when that can be read. A netlist stage 1 did not
    leave behind is reported by the stage that needs it, so the check is
    skipped here rather than raising."""
    if reset is None:
        return
    try:
        decls = _parse_module_port_decls(netlist_path, "gold")
    except EquivError:
        return
    check_reset_port(decls, reset)


def reset_start_options(reset: dict[str, Any], clock_names: Collection[str]) -> str:
    """The ``sat`` options that start stage 2's search from ``reset``'s
    state (see the module docstring): the reset held at its active level
    and every clock input driven through :data:`_CLOCK_LEVELS` over the
    first :data:`RESET_CYCLES` steps, whose assertions ``-prove-skip``
    leaves out. A clock input that is the reset itself is not driven."""
    name = yosys_signal_name(f"\\{reset[_INPUT_KEY]}")
    options = [
        f"-set-at {step} {name} 1'b{reset[_LEVEL_KEY]}"
        for step in range(1, RESET_CYCLES + 1)
    ]
    for port in sorted(set(clock_names) - {reset[_INPUT_KEY]}):
        clock = yosys_signal_name(f"\\{port}")
        options += [
            f"-set-at {step} {clock} 1'b{level}"
            for step, level in enumerate(_CLOCK_LEVELS, start=1)
        ]
    options.append(f"-prove-skip {RESET_CYCLES}")
    return " ".join(options)


def with_reset_echo(
    report: dict[str, Any], reset: dict[str, Any] | None
) -> dict[str, Any]:
    """``report`` with the request's ``request.reset`` echoed after
    ``induction_depth``, or ``report`` itself when the request gave none."""
    if reset is None:
        return report
    items = list(report.items())
    at = [key for key, _ in items].index("induction_depth") + 1
    items.insert(at, ("reset", reset))
    return dict(items)


def with_reset_cycles(counterexample: dict[str, Any]) -> dict[str, Any]:
    """``counterexample`` with ``reset_cycles`` (:data:`RESET_CYCLES`) after
    ``first_diverging_cycle``: how many leading cycles of its ``cycles``
    held the reset, and so how many the request's reset added to the
    ``induction_depth`` the search proves."""
    items = list(counterexample.items())
    at = [key for key, _ in items].index("first_diverging_cycle") + 1
    items.insert(at, ("reset_cycles", RESET_CYCLES))
    return dict(items)


def reset_checks(
    committed: dict[str, Any], request_doc: dict[str, Any]
) -> list[dict[str, Any]]:
    """The cheap-mode ``--check`` entries for ``request.reset``, a request
    value no content hash covers (as ``gold.defines`` is): the report's
    echo against what this request resolves to. Neither the report nor the
    request having one adds no entry, so other reports check as before."""
    reset = resolve_reset(request_doc, request_doc.get("engine", "yosys"))
    recorded = get_path(committed, (RESET_FIELD,))
    if recorded is None and reset is None:
        return []
    return [
        {
            "field": RESET_FIELD,
            "expected": recorded,
            "actual": reset,
            "match": recorded == reset,
        }
    ]
