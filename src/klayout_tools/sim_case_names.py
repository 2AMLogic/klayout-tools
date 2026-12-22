"""Guards on ``measurements`` specs for ``klt sim`` (issues #5373, #6245, #6289,
#6590) and on command-list unit ids that differ only by letter case (issue
#10401)."""

from __future__ import annotations

from typing import Any

from .sim_errors import SimError

# Forms whose own validators already reject duplicate names (any case) with a
# more specific message; the generic check defers to them.
_SELF_CHECKING_FORMS = ("snm", "slope_band", "transfer", "tian", "search")


def validate_measurement_shapes(
    measurements: Any, *, error_cls: type[Exception] = SimError
) -> list[dict[str, Any]]:
    """``request.measurements`` must be an array of objects (issue #6245).

    A present-but-malformed container (null, a scalar, or an array holding
    a non-object entry) is invalid input, not an alias for an absent key;
    the message names the offending path and its Python type. Returns the
    list so callers can fold the guard into their iteration.

    ``error_cls`` is the exception type raised, so a loader with its own
    error type (``klt sim --op-lint``'s ``OpSanityError``, issue #6590)
    reuses these diagnostics verbatim instead of translating ``SimError``.
    """
    if not isinstance(measurements, list):
        raise error_cls(
            "request.measurements must be an array of objects "
            f"(got {type(measurements).__name__})"
        )
    for index, spec in enumerate(measurements):
        if not isinstance(spec, dict):
            raise error_cls(
                f"measurements[{index}] must be an object (got {type(spec).__name__})"
            )
    return measurements


def validate_request_measurements(
    request: dict[str, Any], *, error_cls: type[Exception] = SimError
) -> None:
    """Shape-check a request's *optional* top-level ``measurements`` (issue #6590).

    For loaders that do not require ``analysis`` (``klt sim --op-lint`` reads
    the measurements only for node references): an absent key is valid, but a
    supplied one must pass :func:`validate_measurement_shapes` -- ``null`` is
    malformed input, not "none declared".
    """
    if "measurements" in request:
        validate_measurement_shapes(request["measurements"], error_cls=error_cls)


def validate_case_variant_names(measurements_spec: list[dict[str, Any]]) -> None:
    """No two entries may share a ``name``.

    ngspice lower-cases ``.meas`` names, so ``ta`` and ``tA`` are one
    measurement to it: the later card shadows the earlier and both response
    entries report the same value. Byte-identical duplicates are refused too
    (issue #6289): they shadow exactly the same way, and before that issue
    such a request escaped the JSON error envelope as an unhandled
    ``ValueError`` from coverage's work-identity check instead of failing
    here with a ``SimError``.
    """
    if any(f in spec for spec in measurements_spec for f in _SELF_CHECKING_FORMS):
        return
    spellings: dict[str, str] = {}
    seen: set[str] = set()
    for spec in measurements_spec:
        name = spec.get("name")
        if not isinstance(name, str):
            continue
        if name in seen:
            raise SimError(
                f"measurement '{name}' is declared more than once: the "
                "later declaration would shadow the earlier and both "
                "response entries would report the same value -- give "
                "each measurement a unique name"
            )
        seen.add(name)
        first = spellings.setdefault(name.lower(), name)
        if first != name:
            raise SimError(
                f"measurements '{first}' and '{name}' differ only by letter "
                "case: measurement names are compared case-insensitively "
                "(ngspice lower-cases them), so the later one would shadow "
                "the earlier and both would report the same value -- give "
                "each measurement a distinct name"
            )


def claim_unit_id(seen: dict[str, tuple[str, str]], unit_id: str, where: str) -> None:
    """Record the command-list unit id declared at ``where``, refusing one an
    earlier unit already took -- exactly, or by letter case alone (issue
    #10401).

    A unit's id is its directory name under the output directory. On a
    case-insensitive filesystem (the macOS default; Windows and SMB shares)
    ``A`` and ``a`` are one directory: the later unit's fresh-directory step
    removed the earlier unit's outputs, and the report still listed both units
    as passed. The pair is refused on every filesystem, so whether a request
    is valid does not depend on the host it is submitted from.

    ``seen`` maps each claimed id's ``casefold()`` to the ``(where, id)`` that
    claimed it; the caller keeps one per request.
    """
    earlier = seen.get(unit_id.casefold())
    if earlier is None:
        seen[unit_id.casefold()] = (where, unit_id)
        return
    earlier_where, earlier_id = earlier
    if earlier_id == unit_id:
        raise SimError(f"{where}.id ({unit_id!r}) duplicates an earlier unit id")
    raise SimError(
        f"{where}.id ({unit_id!r}) differs only by letter case from "
        f"{earlier_where}.id ({earlier_id!r}): a unit id names the unit's "
        "directory under the output directory, and on a case-insensitive "
        "filesystem the two would be one directory -- give each unit a "
        "distinct id"
    )
