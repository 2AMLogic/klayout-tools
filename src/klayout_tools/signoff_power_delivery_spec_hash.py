"""Item 11's freshness check on the `klt erc` spec document it re-reads
(issues #2496 and #12244), split out of
:mod:`klayout_tools.signoff_power_delivery`.
"""

from __future__ import annotations

from typing import Any

from ._provenance import content_hash
from .erc_spec_digest import canonical_spec_hash
from .signoff_unmet_reasons import (
    _REASON_STALE_EVIDENCE,
    _REASON_UNVERIFIABLE_PROVENANCE,
)


def _erc_supply_spec_hash_reason(
    envelope: dict[str, Any], resolved_path: str, document: dict[str, Any]
) -> str | None:
    """Verify the spec document :func:`_erc_supply_spec` just read against
    the envelope's own ``provenance.spec.content_hash`` (issue #2049) --
    ``None`` when they agree (or there is nothing to check against), else
    the ``_REASON_*`` :func:`_erc_supply_spec` should fail with (issue
    #2496).

    `klt erc`'s envelope pins the spec document's content at the time it
    ran, the same ``sha256:``-prefixed way ``provenance.input.content_hash``
    pins the layout (``erc.py``, issue #2036). :func:`_erc_supply_spec`
    re-reads that document off disk to recover the declarations the
    envelope itself does not echo -- so, without this check, editing the
    spec *after* the run (adding a supply net, flipping a ``kind``, editing
    a ``ties[]`` entry) silently changes what item 11 is graded on while
    the cited ``erc_findings``/``erc_coverage`` still describe the old
    declarations. This re-hashes the document at ``resolved_path`` --
    exactly the file `klt erc` hashed to produce
    ``provenance.spec.content_hash`` in the first place -- and compares.

    **A comment-only edit is not stale** (issue #12244). When the bytes
    disagree, ``document`` -- the parsed spec about to be graded -- is
    compared with the envelope's
    ``provenance.spec.canonical_content_hash``, which ignores ``_comment``
    annotations (:func:`~klayout_tools.erc_spec_digest.canonical_spec_hash`,
    the function `klt erc` recorded it with). An envelope without that key
    is compared on the bytes alone.

    Returns :data:`~klayout_tools.signoff._REASON_STALE_EVIDENCE` when the
    document *can* be
    hashed but disagrees with the recorded pin -- the same reason a
    manifest-pinned ``content_hash`` mismatch on any other item renders,
    since both describe "this evidence no longer matches the revision it
    was recorded against". Returns
    :data:`~klayout_tools.signoff._REASON_UNVERIFIABLE_PROVENANCE`
    when there is nothing to compare against: no ``provenance.spec`` block
    at all (every `klt erc` envelope produced before #2049), or the
    document could no longer be hashed at all (it existed a moment ago, for
    :func:`_erc_supply_spec`'s own read, but this second read failed --
    treated the same "nothing to compare against" way rather than as a
    confirmed mismatch, since no comparison was actually made). Returns
    ``None`` -- proceed -- only when a recorded hash is present and matches.
    """
    provenance = envelope.get("provenance")
    spec_provenance = provenance.get("spec") if isinstance(provenance, dict) else None
    if not isinstance(spec_provenance, dict):
        spec_provenance = {}
    recorded_hash = spec_provenance.get("content_hash")
    if not isinstance(recorded_hash, str) or not recorded_hash:
        return _REASON_UNVERIFIABLE_PROVENANCE
    actual_hash = content_hash(resolved_path)
    if actual_hash is None:
        return _REASON_UNVERIFIABLE_PROVENANCE
    if actual_hash == recorded_hash:
        return None
    canonical = spec_provenance.get("canonical_content_hash")
    if isinstance(canonical, str) and canonical == canonical_spec_hash(document):
        return None
    return _REASON_STALE_EVIDENCE
