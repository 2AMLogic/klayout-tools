"""A side's ``flatten_separator`` (issue #11118).

Yosys ``flatten`` joins hierarchy levels with ``.``; OpenROAD's flat netlists
join them with ``/``. ``equiv_make`` pairs wires by name, so proving a
hierarchical netlist against such a flat one pairs no register below the top
unless the sides flatten with ``/``. Leaf module of the ``equiv`` group.
"""

from __future__ import annotations

from typing import Any

from .equiv_errors import EquivError

_SEPARATORS = (".", "/")


def flatten_option(spec: dict[str, Any], label: str) -> dict[str, Any]:
    """``{"flatten_separator": ...}`` when ``request.<label>`` gave one, else
    ``{}``, so a request without it resolves and reports exactly as before.

    Only the two real hierarchy dividers are accepted: the value is written
    into the engine's script.
    """
    value = spec.get("flatten_separator")
    if value is None:
        return {}
    if value not in _SEPARATORS:
        raise EquivError(
            f"request.{label}.flatten_separator must be '.' or '/' when given"
        )
    return {"flatten_separator": value}


def flatten_command(side: dict[str, Any]) -> str:
    """The ``flatten`` script line for one resolved side."""
    separator = side.get("flatten_separator")
    return f"flatten -separator {separator}" if separator else "flatten"
