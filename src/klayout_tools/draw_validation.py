"""Shared request validation for primitive drawing and base-layout edits."""

from __future__ import annotations

from typing import Any, TypeGuard

from ._c_stdout import output_dbu_problem
from ._jsonnum import is_int

#: Prefix reserved for caller annotations. JSON has no comment syntax, so a
#: request file checked into a repository (the motivating case: a known-bad DRC
#: fixture whose dimensions must stay "wrong") has nowhere to record *why* it is
#: shaped the way it is. Any key beginning with this prefix -- ``_purpose``,
#: ``_expected_rules``, a per-shape ``_rule`` note -- is accepted and ignored
#: everywhere in the request, at every nesting level, and is guaranteed never to
#: be given meaning by a future version. Every *other* unrecognised key is an
#: application error (issue #950), so a typo in a real key (``rect_nm`` for
#: ``rect_um``) is caught instead of silently dropped. Same posture as
#: ``klt gen-compose``'s ``request.pdk`` (``gen_compose._ALLOWED_PDK_KEYS``).
ANNOTATION_KEY_PREFIX = "_"

#: Inclusive ceiling on ``nx * ny`` for one ``shapes[].array``. ``draw`` inserts
#: one shape per placement, so the product bounds its time and memory whatever
#: area the array covers: a zero pitch stacks every placement on one spot.
#: Sized to leave the documented 71 x 71 via farm far inside it (issue #10412).
MAX_ARRAY_PLACEMENTS = 1_000_000


class DrawError(Exception):
    """A ``klt draw`` request could not be satisfied.

    Raised for a malformed request (bad shape/label description, empty
    ``shapes``, an unwritable output path, ...). The CLI layer turns it into
    the documented error envelope; it is importable so callers embedding the
    library can ``except DrawError``.
    """


def _is_annotation_key(key: Any) -> bool:
    """True for a reserved caller-annotation key (see :data:`ANNOTATION_KEY_PREFIX`)."""
    return isinstance(key, str) and key.startswith(ANNOTATION_KEY_PREFIX)


def _reject_unknown_keys(
    mapping: dict[Any, Any], allowed: frozenset[str], context: str
) -> None:
    """Raise :class:`DrawError` if ``mapping`` carries an unrecognised key.

    Keys beginning with :data:`ANNOTATION_KEY_PREFIX` are the documented escape
    hatch and are always accepted. Everything else must be in ``allowed``.
    """
    unknown = [k for k in mapping if k not in allowed and not _is_annotation_key(k)]
    if not unknown:
        return
    raise DrawError(
        f"{context} has unknown key(s): {', '.join(sorted(str(k) for k in unknown))}"
        f" -- allowed: {', '.join(sorted(allowed))}"
        f" (keys beginning with '{ANNOTATION_KEY_PREFIX}' are reserved for "
        "caller annotations and ignored)"
    )


def _is_array_count(count: Any) -> TypeGuard[list[int]]:
    """True for a well-formed ``array.count``: ``[nx, ny]`` of positive integers."""
    return (
        isinstance(count, list)
        and len(count) == 2
        and all(is_int(v) and v > 0 for v in count)
    )


def _require_array_counts_within_limit(shapes: list[Any]) -> None:
    """Refuse an ``array.count`` above :data:`MAX_ARRAY_PLACEMENTS`.

    Runs over every shape before any layout exists, so an oversized array is
    refused without expanding the valid shapes ahead of it. An absent or
    malformed ``array`` is skipped: the per-shape validation reports it, in
    request order. The message carries the limit but not the product, which a
    caller can make too large to print.
    """
    for index, shape in enumerate(shapes):
        array = shape.get("array") if isinstance(shape, dict) else None
        count = array.get("count") if isinstance(array, dict) else None
        if _is_array_count(count) and count[0] * count[1] > MAX_ARRAY_PLACEMENTS:
            raise DrawError(
                f"shape[{index}].array.count must satisfy nx * ny <= "
                f"{MAX_ARRAY_PLACEMENTS} (the per-array placement limit)"
            )


def _require_writable_dbu(
    params: dict[str, Any], dbu_um: float, output_path: str
) -> None:
    """Refuse an explicit ``params.dbu_um`` the output's stream format cannot
    carry: one the GDS2 ``UNITS`` record cannot encode (issue #10312), or one
    OASIS output could not be read back with (issue #10325).

    The limits are :func:`klayout_tools._stream_dbu.stream_dbu_problem`'s,
    for the format selected from the output name exactly as the write
    selects it. Checking here, at field validation, names ``params.dbu_um``
    before anything is built. An omitted ``dbu_um`` (the default, or a base
    layout's unit) is left to the shared writer, which checks the unit it
    is about to write.
    """
    if params.get("dbu_um") is None:
        return
    problem = output_dbu_problem(output_path, dbu_um)
    if problem:
        raise DrawError(f"params.dbu_um ({dbu_um!r}) {problem}")
