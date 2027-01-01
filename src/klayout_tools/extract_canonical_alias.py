"""The counter-free spelling of a ``--safe-spice-names`` alias in an extract report.

``klt extract --safe-spice-names`` (issue #9207) renames an anonymous net
``\\$3`` to ``n_3`` in the deck, so the alias carries the same unstable counter
the name does, and the comparison view of
:mod:`klayout_tools.extract_report_canonicalize` has to rename both. It is also
a value that view exists to check. An alias is therefore renamed only when the
writer's own rule gives it to the net it is filed under; any other alias stays
as written and is compared.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from .spice_safe_names import COLLISION_SUFFIX, safe_spice_name

# What `--safe-spice-names` may append to a sanitized name: nothing, or the
# suffix it takes when another net already holds that spelling.
_COLLISION_SUFFIX_RE = re.compile(rf"(?:{COLLISION_SUFFIX}[1-9][0-9]*)?")


def canonical_alias(name: str, alias: Any, canonical: str) -> str | None:
    """The counter-free spelling of ``alias``, the ``--safe-spice-names``
    spelling a report gives the net ``name`` whose canonical name is
    ``canonical`` -- or ``None`` when the writer's rule
    (:func:`~klayout_tools.spice_safe_names.safe_spice_name`) cannot have
    produced ``alias`` from ``name``. The caller leaves such an alias as
    written, so a wrong one is compared instead of normalized away.

    A collision suffix is kept (``n_2_dup1`` -> ``$anon<...>_dup1``): which
    spelling was free is a fact about the deck, not a counter."""
    base = safe_spice_name(name)
    if not isinstance(alias, str) or not alias.startswith(base):
        return None
    suffix = alias[len(base) :]
    return canonical + suffix if _COLLISION_SUFFIX_RE.fullmatch(suffix) else None


def spice_name_map(
    report: Mapping[str, Any], name_map: Mapping[str, str]
) -> dict[str, str]:
    """The ``{nets[].spice_name: canonical structural name}`` companion of
    ``name_map`` (issue #9207): a ``--safe-spice-names`` report spells an
    anonymous net twice, ``\\$3`` in ``name`` and ``n_3`` in ``spice_name``,
    and both carry the same unstable counter. Empty for an unflagged report,
    which has no ``spice_name``. A pair the writer's rule does not allow is
    left out (:func:`canonical_alias`).

    An ``--omit-nets`` report (issue #12481) has no rows, so the pairs come
    from its ``safe_spice_names.nets`` rename map, which spells every
    anonymous net the same two ways."""
    nets = report.get("nets")
    if not isinstance(nets, list):
        return {}
    pairs: Iterable[tuple[Any, Any]]
    if report.get("nets_omitted") is True:
        block = report.get("safe_spice_names")
        renames = block.get("nets") if isinstance(block, dict) else None
        pairs = renames.items() if isinstance(renames, dict) else ()
    else:
        pairs = (
            (entry.get("name"), entry.get("spice_name"))
            for entry in nets
            if isinstance(entry, dict)
        )
    spice_map: dict[str, str] = {}
    for name, alias in pairs:
        if name not in name_map:
            continue
        canonical = canonical_alias(name, alias, name_map[name])
        if canonical is not None:
            spice_map[alias] = canonical
    return spice_map
