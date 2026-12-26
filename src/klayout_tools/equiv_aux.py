"""``klt equiv``'s auxiliary-input digest, ``provenance.input.aux_content_hash``
(issue #9665).

A verdict depends on every input *file* a side declares, not only its
``sources``: the ``liberty``, the ``liberty_fallback`` and the
``blackbox_verilog`` / ``blackbox_liberty`` lists, and -- on the request
itself (issue #10176) -- the ``fsm_encoding`` map. ``content_hash`` is not
widened to cover them -- every committed report re-hashes under it -- so
they get a digest of their own, recorded beside it and compared by
cheap-mode ``--check`` (``docs/json-contract.md``).

Split out of ``equiv_report`` to keep that module under the file-size
ceiling. It imports nothing from ``equiv_report``; the report builder and
the ``--check`` body import it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from ._provenance import combined_content_hash, content_hash
from ._report_verify import get_path, hash_check
from .equiv_fsm_encoding import resolve_fsm_encoding

_AUX_FILE_KEYS = ("liberty", "liberty_fallback", "blackbox_verilog", "blackbox_liberty")
_AUX_HASH_KEY = "aux_content_hash"
_AUX_HASH_FIELD = f"provenance.input.{_AUX_HASH_KEY}"
_AUX_UNRECORDED_REASON = (
    "committed report predates the field (issue #9665); the gold/gate liberty, "
    "fallback and blackbox inputs are unverified -- rerun klt equiv to pin them"
)


def _equiv_request_aux(
    request_doc: dict[str, Any], request_dir: str
) -> tuple[str, ...]:
    """The request-level aux files (issue #10176): the resolved
    ``fsm_encoding`` map when the engine reads one, else nothing."""

    path = resolve_fsm_encoding(
        request_doc, request_dir, request_doc.get("engine", "yosys")
    )
    return (path,) if path else ()


def _equiv_aux_files(
    gold: dict[str, Any], gate: dict[str, Any], extra: Sequence[str | None] = ()
) -> list[str]:
    """The paths :data:`_AUX_FILE_KEYS` name on the two sides, gold's first,
    then ``extra`` -- every input file other than ``sources``; empty if the
    request has none."""

    candidates: list[Any] = []
    for side in (gold, gate):
        for key in _AUX_FILE_KEYS:
            value = side.get(key)
            candidates.extend(value if isinstance(value, list) else [value])
    return [path for path in candidates if path] + [path for path in extra if path]


def _equiv_aux_hash(
    gold: dict[str, Any], gate: dict[str, Any], extra: Sequence[str | None] = ()
) -> str | None:
    """The report's ``provenance.input.aux_content_hash``, or ``None`` when the
    request has no aux input file: one file is its own content hash, several
    the combined digest."""
    files = _equiv_aux_files(gold, gate, extra)
    if not files:
        return None
    return content_hash(files[0]) if len(files) == 1 else combined_content_hash(files)


def _equiv_aux_provenance(
    gold: dict[str, Any], gate: dict[str, Any], extra: Sequence[str | None] = ()
) -> dict[str, str | None]:
    """What :func:`klayout_tools.equiv_report._build_report` adds to
    ``provenance.input``: the digest when the request has an aux file (``null``
    if one is unreadable), nothing -- not even the key -- when none does."""
    if not _equiv_aux_files(gold, gate, extra):
        return {}
    return {_AUX_HASH_KEY: _equiv_aux_hash(gold, gate, extra)}


def _equiv_aux_check(
    committed: dict[str, Any],
    gold: dict[str, Any],
    gate: dict[str, Any],
    request: tuple[dict[str, Any], str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, str]] | None]:
    """The cheap-mode ``(checks, skipped)`` contribution of the aux digest.

    A report carrying it is compared (``drifted`` once a file is gone,
    ``actual: null``). One without it, against a request that names a
    request-level file, is ``drifted`` (``expected: null``): every run that
    read an ``fsm_encoding`` map recorded the digest, so this one proved
    without it. One that predates it, against a request whose *sides* declare
    an aux file, gets a ``skipped`` entry -- partial verification, not drift.
    A request with no aux file and a report without the field contributes
    nothing. ``request`` is ``(request document, request directory)``, for the
    request-level files of :func:`_equiv_request_aux`."""
    extra = _equiv_request_aux(*request) if request else ()
    committed_input = get_path(committed, ("provenance", "input"))
    if isinstance(committed_input, Mapping) and _AUX_HASH_KEY in committed_input:
        actual = _equiv_aux_hash(gold, gate, extra)
        return [
            hash_check(_AUX_HASH_FIELD, committed_input[_AUX_HASH_KEY], actual)
        ], None
    if extra:
        actual = _equiv_aux_hash(gold, gate, extra)
        return [hash_check(_AUX_HASH_FIELD, None, actual)], None
    if _equiv_aux_files(gold, gate):
        return [], [{"field": _AUX_HASH_FIELD, "reason": _AUX_UNRECORDED_REASON}]
    return [], None
