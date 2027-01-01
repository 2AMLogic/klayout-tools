"""The positional value slot of a converted resistor card (issue #12562).

:func:`~klayout_tools.netlist_normalize.convert_reference_netlist` writes a
resistor call as ``R<name> n1 n2 [n3] 0 <class> L= W=``. The ``0`` is a
placeholder for the value KLayout's stock reader requires before the model
name, and ``klt lvs``'s own engine excludes it from the compare.

A PDK runset reads the converted file with its own reader, and not every
reader wants the slot filled. sky130's ``sky130.lvs`` appends ``R=0`` to every
``R`` card before parsing it, so the value is already given and each
positional token before the model is a net. A two-terminal card written with
the placeholder then has a third net named ``0``, and a correct design
compares ``mismatch``.

The slot has to be decided where the card is written. A later pass over the
converted text cannot tell a placeholder from a grounded bulk node: the
native card ``R2 c d 0 <class>`` and a converted two-terminal call are the
same tokens. :func:`resistor_value_omitted` therefore holds the decision in a
:class:`~contextvars.ContextVar` for one conversion, the way
:mod:`~klayout_tools._option_scale` carries the netlist's scale, so no
converter between the caller and the card writer needs a new parameter and
the setting never leaks into a later conversion. Nothing binds it for the
``"klayout"`` engine, whose cards are unchanged.
"""

from __future__ import annotations

import contextvars
from collections.abc import Iterator
from contextlib import contextmanager

_OMITTED: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "klt_resistor_value_slot_omitted", default=False
)


@contextmanager
def resistor_value_omitted(omit: bool = True) -> Iterator[None]:
    """Write converted resistor cards without the ``0`` placeholder for the
    duration of the block; ``omit=False`` keeps the default card shape."""
    token = _OMITTED.set(omit)
    try:
        yield
    finally:
        _OMITTED.reset(token)


def resistor_placeholder() -> str:
    """The placeholder value of a converted resistor card, with the space
    that separates it from the last node: ``" 0"``, or ``""`` inside
    :func:`resistor_value_omitted`."""
    return "" if _OMITTED.get() else " 0"
