"""The per-cell Liberty attributes ``area`` and ``cell_footprint`` of a ``klt
characterize`` request (issue #11723).

Both are written onto the ``cell()`` group as the request gives them, and
neither used to be looked at before that: a string ``area`` reached
``format_number`` as a bare ``TypeError`` and NaN as a ``LibertyWriteError``
-- both *after* every simulation had been paid for -- while ``-1`` and
``true`` were written as ``area : -1;`` and ``area : 1;`` without complaint.
Synthesis reads ``cell.area`` to map against, so a wrong or missing number
there is mapped area-blind. :func:`resolve` refuses the values the request
cannot carry when the cell is resolved -- before any deck is built -- naming
the request field it came from; like ``_paths.load_request_json`` it raises
the caller's own error type, so ``characterize`` keeps its contract wording.

``area`` is a plain number in square micrometres. That is the unit
``klt liberty check --check-area`` compares a LEF ``MACRO``'s ``SIZE``
(width x height) against; no header area-unit attribute is written, since
none is established as part of Liberty here.
"""

from __future__ import annotations

from typing import Any, TypeVar

from ._jsonnum import is_finite_number

_E = TypeVar("_E", bound=Exception)


def resolve(
    spec: dict[str, Any], where: str, error_cls: type[_E]
) -> tuple[float | None, str | None]:
    """``(area, footprint)`` of the cell spec at ``where`` (``request.cell``
    or ``request.cells[i]``), each ``None`` when the request omits it.

    ``area`` must be a finite, non-negative JSON number and ``footprint`` a
    printable string with non-blank content; anything else raises ``error_cls`` naming
    the field.
    """
    area = spec.get("area")
    if "area" in spec and (not is_finite_number(area) or area < 0):
        raise error_cls(
            f"{where}.area must be a finite, non-negative number (got {area!r}); "
            "it is written as the cell's Liberty `area`, in square micrometres"
        )
    footprint = spec.get("footprint")
    if "footprint" in spec and (
        not isinstance(footprint, str)
        or not footprint.strip()
        or not footprint.isprintable()
    ):
        raise error_cls(
            f"{where}.footprint must be a non-empty string of printable characters "
            f"(got {footprint!r}); "
            "it is written as the cell's Liberty `cell_footprint`"
        )
    return (None if area is None else float(area)), footprint
