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

from ._digest import content_hash_bytes, sha256_file
from ._report_verify import get_path, hash_check
from .equiv_coverage import source_hashes_by_side
from .equiv_fsm_encoding import resolve_fsm_encoding

_AUX_FILE_KEYS = ("liberty", "liberty_fallback", "blackbox_verilog", "blackbox_liberty")
_AUX_HASH_KEY = "aux_content_hash"
_AUX_HASH_FIELD = f"provenance.input.{_AUX_HASH_KEY}"
_AUX_UNRECORDED_REASON = (
    "committed report predates the field (issue #9665); the gold/gate liberty, "
    "fallback and blackbox inputs are unverified -- rerun klt equiv to pin them"
)


def _combined_digest(digests: Sequence[str | None]) -> str | None:
    """One file's digest as its content hash, several as the order-independent
    combined one (:func:`klayout_tools._provenance.combined_content_hash`'s
    recipe, over digests already read); ``None`` if any file was unreadable."""
    known = [digest for digest in digests if digest is not None]
    if len(known) != len(digests):
        return None
    if len(known) == 1:
        return f"sha256:{known[0]}"
    return content_hash_bytes("".join(sorted(known)).encode())


def _sources_hash(by_side: dict[str, Any]) -> str | None:
    """``content_hash`` of the captured per-file ``source_hashes``."""
    entries = by_side["gold"] + by_side["gate"]
    return _combined_digest([entry["sha256"] for entry in entries])


def _equiv_input_hash(gold: dict[str, Any], gate: dict[str, Any]) -> str | None:
    """The ``provenance.input.content_hash`` a fresh run of this request
    would record -- the one recipe :func:`_build_report` writes for both
    engines and :func:`check_equiv_report` re-derives **without invoking
    Yosys**, so a committed report can never drift from its own ``--check``."""
    return _sources_hash(source_hashes_by_side(gold, gate))


def _equiv_aux_files(gold: dict[str, Any], gate: dict[str, Any]) -> list[str]:
    """The aux paths the two sides name, gold's first."""

    candidates: list[Any] = []
    for side in (gold, gate):
        for key in _AUX_FILE_KEYS:
            value = side.get(key)
            candidates.extend(value if isinstance(value, list) else [value])
    return [path for path in candidates if path]


def _equiv_aux_hash(
    gold: dict[str, Any], gate: dict[str, Any], fsm_encoding_digest: str | None = None
) -> str | None:
    """The report's ``provenance.input.aux_content_hash``, or ``None`` when the
    request has no aux input file: one file is its own content hash, several
    the combined digest. The map digest comes from the captured bytes."""
    digests = []
    for path in _equiv_aux_files(gold, gate):
        digest = sha256_file(path)
        if digest is None:
            return None
        digests.append(digest)
    if fsm_encoding_digest is not None:
        digests.append(fsm_encoding_digest.removeprefix("sha256:"))
    return _combined_digest(digests) if digests else None


def _equiv_aux_provenance(
    gold: dict[str, Any], gate: dict[str, Any], fsm_encoding_digest: str | None = None
) -> dict[str, str | None]:
    """What :func:`klayout_tools.equiv_report._build_report` adds to
    ``provenance.input``: the digest when the request has an aux file (``null``
    if one is unreadable), nothing -- not even the key -- when none does."""
    if fsm_encoding_digest is None and not _equiv_aux_files(gold, gate):
        return {}
    return {_AUX_HASH_KEY: _equiv_aux_hash(gold, gate, fsm_encoding_digest)}


def _equiv_input_provenance(
    gold: dict[str, Any], gate: dict[str, Any], fsm_encoding_digest: str | None = None
) -> dict[str, Any]:
    """Every input hash ``provenance.input`` records, read in one go:
    ``content_hash``, its per-file breakdown ``source_hashes`` (issue #11252)
    and the aux digest. A mapped proof captures them before it elaborates, any
    other run when it builds the report. Each source is read once, and
    ``content_hash`` is derived from the digests ``source_hashes`` records."""
    by_side = source_hashes_by_side(gold, gate)
    return {
        "content_hash": _sources_hash(by_side),
        "source_hashes": by_side,
        **_equiv_aux_provenance(gold, gate, fsm_encoding_digest),
    }


def _equiv_aux_check(
    committed: dict[str, Any],
    gold: dict[str, Any],
    gate: dict[str, Any],
    request: tuple[dict[str, Any], str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, str]] | None]:
    """The cheap-mode ``(checks, skipped)`` contribution of the aux digest.

    A report carrying it is compared (``drifted`` once a side's file is gone,
    ``actual: null``; a deleted request-level map is a request error instead).
    One without it, against a request that names a request-level file, is
    ``drifted`` (``expected: null``): every run that read an ``fsm_encoding``
    map recorded the digest, so this one proved without it. One that predates
    it, against a request whose *sides* declare an aux file, gets a ``skipped``
    entry -- partial verification, not drift. With no aux file and no field,
    nothing is contributed. ``request`` is ``(document, directory)``."""
    fsm_encoding_digest = None
    if request is not None:
        request_doc, request_dir = request
        encoding = resolve_fsm_encoding(
            request_doc, request_dir, request_doc.get("engine", "yosys")
        )
        if encoding is not None:
            fsm_encoding_digest = encoding.digest
    committed_input = get_path(committed, ("provenance", "input"))
    if isinstance(committed_input, Mapping) and _AUX_HASH_KEY in committed_input:
        actual = _equiv_aux_hash(gold, gate, fsm_encoding_digest)
        return [
            hash_check(_AUX_HASH_FIELD, committed_input[_AUX_HASH_KEY], actual)
        ], None
    if fsm_encoding_digest is not None:
        actual = _equiv_aux_hash(gold, gate, fsm_encoding_digest)
        return [hash_check(_AUX_HASH_FIELD, None, actual)], None
    if _equiv_aux_files(gold, gate):
        return [], [{"field": _AUX_HASH_FIELD, "reason": _AUX_UNRECORDED_REASON}]
    return [], None
