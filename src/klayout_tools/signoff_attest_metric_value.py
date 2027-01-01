"""One item 8 metric binding read from its cited envelope: the value, and the
corner label of the list element it came from (issue #12507).

A digit segment in a binding's ``field`` (``result.1.fmax_mhz``) selects a
list element by **position**. klt's own multi-corner reports label each
element with the corner it describes -- ``corner`` on ``klt sta``
``corners[]`` and ``klt place-and-route`` ``corner_runs[]``, ``corner_id`` on
``klt sim`` ``corners[]`` -- and nothing used to compare that label with the
corner the binding is filed under, so an off-by-one index attested one
corner's value as another's and passed.

:func:`metric_value` therefore returns the label beside the value, read in
the same walk of the same parse, and :func:`other_declared_corner` says when
it convicts the binding. The rule is deliberately narrow; see that function.

Split from :mod:`signoff_attest_item8`, which sits near the per-file size
limit; it imports this module, so this one imports nothing from it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from itertools import pairwise
from typing import Any

from ._jsonnum import is_finite_number, is_number
from .signoff_attest_pins import json_nodes

#: The keys that label an object with its corner, in precedence order: a
#: non-empty string ``corner``, else a non-empty string ``corner_id``.
LABEL_KEYS = ("corner", "corner_id")


def _own_label(node: Any) -> str | None:
    """The corner label ``node`` itself carries, or ``None``: not an object,
    neither key present, or neither one a non-empty string (an empty string
    names no corner, so it is no label and hides no other one)."""
    if isinstance(node, Mapping):
        for key in LABEL_KEYS:
            label = node.get(key)
            if isinstance(label, str) and label:
                return label
    return None


def element_corner(nodes: Sequence[Any]) -> str | None:
    """The corner label of the list element a field walk selected, or
    ``None`` when it has none.

    ``nodes`` is the walk :func:`~.signoff_attest_pins.json_nodes` returns.
    The label is looked for from the first selected list element down to the
    leaf, and the innermost object carrying one wins -- a ``klt sta``
    ``corners.1.power_breakdown_mw.total`` binding is labelled by
    ``corners.1``, two levels above its leaf. Nothing above the first list
    element is read: a walk through no list has no label, whatever the
    objects on it carry."""
    label: str | None = None
    in_element = False
    for parent, node in pairwise(nodes):
        in_element = in_element or isinstance(parent, list)
        if in_element:
            label = _own_label(node) or label
    return label


def other_declared_corner(
    label: str | None, corner: str, corners: Sequence[str]
) -> str | None:
    """``label`` when it names a declared corner other than ``corner`` (the
    one the binding is filed under), else ``None``.

    Only a *declared* other corner convicts a binding. Inventory corner names
    are free-form, so an inventory that files the ``tt_025C_1v80`` element
    under ``tt`` is correct, and a label matching no declared corner cannot
    be judged either way -- it is left alone. Names compare exactly, as
    ``corners``, ``metrics`` and ``unmeasured_metrics`` already do."""
    if label is not None and label != corner and label in corners:
        return label
    return None


def metric_value(root: str, binding: Mapping[str, Any]) -> tuple[Any, Any, str | None]:
    """``(value, raw, label)`` for one metric binding: the finite number at
    the binding's dotted ``field`` of the JSON envelope at ``envelope``, or
    ``None`` when unreadable/absent/non-numeric. With a ``transform`` the
    value is ``scale / raw`` (issue #6939) and ``raw`` is the untransformed
    node -- a zero, non-numeric or overflowing raw yields a ``None`` value
    (a failed metric check), never an exception. ``label`` is
    :func:`element_corner` of the same walk, whatever the value turned out
    to be."""
    nodes = json_nodes(root, binding["envelope"], binding["field"])
    if nodes is None:
        return None, None, None
    raw, label = nodes[-1], element_corner(nodes)
    if "transform" not in binding:
        return (raw if is_number(raw) else None), None, label
    if not is_finite_number(raw):
        return None, raw, label
    try:
        value = binding["scale"] / raw
    except (ZeroDivisionError, OverflowError):
        return None, raw, label
    return (value if is_finite_number(value) else None), raw, label
