"""Shared request validation for primitive drawing and base-layout edits."""

from __future__ import annotations

from typing import Any

from ._c_stdout import stream_format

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


#: What KLayout's GDS2 writer can encode for a positive real
#: (``GDS2Writer::write_double``): it writes anything below ``1e-77`` as a
#: silent zero, and the base-16 exponent it reads off ``ceil(log(d) / log(16))``
#: must fit the format's 7-bit excess-64 field, which ``16**63`` and above
#: overflow. That quotient also rounds up to a whole number for a sliver just
#: under ``16**63``, so the ceiling keeps a relative margin below it
#: (issue #10312).
GDS2_REAL_MIN = 1e-77
GDS2_REAL_MAX = 16.0**63 * (1.0 - 1e-6)


def _require_gds2_encodable_dbu(
    params: dict[str, Any], dbu_um: float, output_path: str, kdb: Any
) -> None:
    """Refuse an explicit ``params.dbu_um`` that GDS2 output could not carry
    (issue #10312).

    The ``UNITS`` record stores the database unit twice -- ``dbu`` in user
    units (micrometres) and ``dbu * 1e-6`` in metres -- and both reals must be
    encodable: the metre value binds from below, the micrometre value from
    above. Only GDS2 output is checked, since only its writer has the limit,
    and the format is selected from the output name exactly as the write
    selects it. An omitted ``dbu_um`` (the default, or a base layout's unit)
    is left alone.
    """
    if params.get("dbu_um") is None:
        return
    options = kdb.SaveLayoutOptions()
    if stream_format(output_path, options) != "GDS2":
        return
    if all(GDS2_REAL_MIN <= value < GDS2_REAL_MAX for value in (dbu_um, dbu_um * 1e-6)):
        return
    raise DrawError(
        f"params.dbu_um ({dbu_um!r}) is outside the range a GDS2 UNITS record "
        f"can encode -- use a value from {GDS2_REAL_MIN * 1e6:g} up to "
        f"{GDS2_REAL_MAX:.3g}"
    )
