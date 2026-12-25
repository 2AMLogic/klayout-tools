"""The ``wrong_kind`` gate's predicate: which T1 items accept a citation of a
given kind (issue #10212).

:func:`~klayout_tools.signoff._build_tier_item` downgrades a ``met`` grading
to ``wrong_kind`` when the item does not accept the citation's kind, and
:func:`~klayout_tools.signoff_evidence_pin.layout_stream_refusal` has to stay
behind that gate: a citation the item is about to reject keeps ``wrong_kind``
whatever its layout now hashes to. Both ask this one function, so the gate
and the refusal can never disagree about which citations refuse.

Split out of :mod:`.signoff`, which is at its file-size ratchet ceiling. The
tables it reads stay there and are imported inside the function: at module
import the two modules would import each other.
"""

from __future__ import annotations


def item_accepts_kind(
    item_id: int | None, check_kind: str, allowed_kinds: set[str] | None
) -> bool:
    """Whether T1 ``item_id`` accepts a ``check_kind`` citation at all: an
    opt-in kind only on the items that name it
    (:data:`~klayout_tools.signoff._OPT_IN_KIND_ITEMS`), every other kind as
    :func:`~klayout_tools.signoff._kind_is_accepted` decides -- an
    unrestricted item (``allowed_kinds`` ``None``) accepts it, a restricted
    one only when it is a member."""
    from .signoff import _OPT_IN_KIND_ITEMS, _kind_is_accepted

    opt_in_items = _OPT_IN_KIND_ITEMS.get(check_kind)
    if opt_in_items is not None and item_id not in opt_in_items:
        return False
    return _kind_is_accepted(check_kind, allowed_kinds)
