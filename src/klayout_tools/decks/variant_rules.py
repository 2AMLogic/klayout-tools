"""A deck's variant-dependent rules, and how ``klt drc`` finds them (issue
#10794).

``decks.get_deck`` applies a deck module's ``deck_for_variant`` hook when a
run resolved a PDK variant (issue #10758). To account for those rules in a
report whether or not the run rebound them, the engine also needs their ids
and a statement of what an unbound run left unchecked. A deck module declares
both as ``VARIANT_RULES``, a :class:`VariantRules`, and
:func:`get_variant_rules` returns it.

Kept out of ``decks/__init__.py``, which is at its file-size ceiling
(``file-size-baseline.json``).
"""

from __future__ import annotations

from collections.abc import Callable
from importlib import import_module
from importlib.util import find_spec
from typing import NamedTuple


class VariantRules(NamedTuple):
    """What a deck module declares as ``VARIANT_RULES``: ``ids`` are the rule
    ids its ``deck_for_variant`` hook may rebind, and ``unbound_note`` says
    what a run resolved to a given variant (``None``: no PDK) left unchecked
    by rebinding none of them."""

    ids: frozenset[str]
    unbound_note: Callable[[str | None], str]


def get_variant_rules(name: str) -> VariantRules | None:
    """Return deck ``name``'s :class:`VariantRules`, or ``None`` where the
    deck declares none or has no module of its own (a rule table a caller
    supplies under a deck name of its own)."""
    module_name = f"klayout_tools.decks.{name}"
    if find_spec(module_name) is None:
        return None
    return getattr(import_module(module_name), "VARIANT_RULES", None)
