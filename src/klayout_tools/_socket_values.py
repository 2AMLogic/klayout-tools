"""Value-level guards for socket descriptor validation (issue #8636).

``klt socket-check`` turns every unusable descriptor value into a
``SocketCheckError`` -- the JSON error envelope, exit 1. Two value classes used
to escape that contract as a raw traceback:

* a JSON array or object for ``pins[].direction`` / ``pins[].use``. It is
  unhashable, so ``value in <frozenset>`` itself raised ``TypeError``;
  :func:`is_one_of` tests for a string first.
* a JSON integer too large for ``float()``. ``is_number`` accepts any ``int``,
  so the later conversion raised ``OverflowError``; :func:`to_float` refuses it
  with the field's own diagnostic instead.

The numeric diagnostics live here as well, so the ``is_number`` check and the
later conversion of one field report the identical message, and an
out-of-range integer reads exactly like any other non-number. Callers pass
their own exception class and keep the JSON-contract wording, as in
:mod:`._jsonnum` and :mod:`._paths`.
"""

from __future__ import annotations

from typing import Any, TypeVar

_E = TypeVar("_E", bound=Exception)

#: ``power_ports.edge_band_um``'s diagnostic.
EDGE_BAND_MESSAGE = (
    "socket descriptor 'power_ports.edge_band_um' must be a non-negative number"
)


def to_float(value: int | float, error_cls: type[_E], message: str) -> float:
    """``float(value)`` for a descriptor number that already passed its
    field's ``is_number`` check, raising ``error_cls(message)`` for an integer
    beyond float range rather than leaking the raw ``OverflowError``.

    Callers convert at the point they always did -- after every other field
    check -- so a multi-fault descriptor keeps reporting its first
    non-conversion fault."""
    try:
        return float(value)
    except OverflowError:
        raise error_cls(message) from None


def is_one_of(value: Any, choices: frozenset[str]) -> bool:
    """``value in choices`` for a JSON value of any type: a non-string
    (including an unhashable list/object) is simply not one of the choices."""
    return isinstance(value, str) and value in choices


def outline_number_message(key: str) -> str:
    return f"socket descriptor 'outline.{key}' is required and must be a number"


def pin_coord_message(index: int, key: str) -> str:
    return f"socket descriptor 'pins[{index}].{key}' is required and must be a number"


def pin_tolerance_message(index: int) -> str:
    return (
        f"socket descriptor 'pins[{index}].tolerance_um' must be a non-negative number"
    )


def budget_value_message(index: int) -> str:
    return (
        f"socket descriptor 'budgets[{index}].value' is required and must be a number"
    )
