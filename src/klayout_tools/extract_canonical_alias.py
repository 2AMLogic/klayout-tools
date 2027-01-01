"""The counter-free spelling of a net's deck alias in an extract report.

``klt extract --safe-spice-names`` (issue #9207) renames an anonymous net
``\\$3`` to ``n_3`` in the deck, so the alias carries the same unstable counter
the name does, and the comparison view of
:mod:`klayout_tools.extract_report_canonicalize` has to rename both. It is also
a value that view exists to check. An alias is therefore only ever judged
against the net it is filed under, never looked up by its text: a cell may be
called ``n_3`` too. It is renamed when the writer's own rule gives it to that
net; any other alias stays as written and is compared.
"""

from __future__ import annotations

import re
from typing import Any

from .spice_safe_names import COLLISION_SUFFIX, safe_spice_name

# What `--safe-spice-names` appends to a sanitized name when another net
# already holds that spelling.
_COLLISION_SUFFIX_RE = re.compile(rf"{COLLISION_SUFFIX}[1-9][0-9]*")
# A structural name as the view spells it, or one `as_written` has escaped.
_STRUCTURAL_NAME_RE = re.compile(r"\$+anon<")


def as_written(value: str) -> str:
    """``value``, text the report itself carries, spelled so that it cannot
    equal a structural name the view made from a counter: text that already
    reads ``$anon<...>`` gains one more leading ``$``. An edit that writes the
    structural name into a report is then still a difference."""
    return f"${value}" if _STRUCTURAL_NAME_RE.match(value) else value


def canonical_alias(name: str, alias: Any, canonical: str, *, safe_names: bool) -> Any:
    """``alias``, the deck spelling a report gives the net ``name``, as the
    view compares it, where ``canonical`` is that net's canonical name.

    Without ``--safe-spice-names`` (``safe_names`` off) the deck spells an
    anonymous net as the report does. With it the spelling is
    :func:`~klayout_tools.spice_safe_names.safe_spice_name`'s, plus a collision
    suffix, which is kept (``n_2_dup1`` -> ``$anon<...>_dup1``): which spelling
    was free is a fact about the deck, not a counter. An alias the writer
    cannot have produced from ``name`` is returned :func:`as_written`."""
    if not isinstance(alias, str):
        return alias
    base = safe_spice_name(name) if safe_names else name
    if alias == base:
        return canonical
    if safe_names and alias.startswith(base):
        suffix = alias[len(base) :]
        if _COLLISION_SUFFIX_RE.fullmatch(suffix):
            return canonical + suffix
    return as_written(alias)
