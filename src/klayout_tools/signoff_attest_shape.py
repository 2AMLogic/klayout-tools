"""The cross-release ``provenance.input`` shape check behind
``klt signoff --attest --check``'s additive ``shape_mismatch`` field
(issue #5829).

Item 1 moved from a single ``provenance.input.path`` binding (0.8.0) to the
``paths`` input-set binding (0.9.x, #4764) under an unchanged envelope
``schema_version``, so ``--attest N --check`` across the two releases reports
a ``drifted`` a consumer cannot tell apart from real evidence drift: the
field pointers differ (``provenance.input.path`` vs ``provenance.input.paths``)
but nothing says "your tool version changed the envelope shape -- regenerate".

This module supplies the additive top-level ``shape_mismatch`` object that
says exactly that: it compares the **key presence** of ``provenance.input``
on both sides and, when the key sets differ, names them and explains how to
check with the recorded producer or regenerate. The comparison still reports
``drifted`` with every entry in ``drift``. Matching shapes omit the diagnostic.

Split out of ``signoff_attest`` for the per-file size ratchet
(``scripts/check_file_size_baseline.py``), the same reason
``signoff_attest_drift`` is a separate module. It deliberately imports
nothing from ``signoff_attest`` -- it reads only the envelopes it is handed.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def input_keys(envelope: Mapping[str, Any]) -> list[str] | None:
    """The sorted key names of ``envelope``'s ``provenance.input``, or
    ``None`` when the envelope carries no mapping there (a malformed or
    absent ``provenance`` block is diffed by the ordinary drift machinery,
    not named as a shape mismatch)."""
    provenance = envelope.get("provenance")
    if not isinstance(provenance, Mapping):
        return None
    binding = provenance.get("input")
    if not isinstance(binding, Mapping):
        return None
    return sorted(binding)


def shape_mismatch(
    committed: Mapping[str, Any], fresh: Mapping[str, Any]
) -> dict[str, Any] | None:
    """The additive ``shape_mismatch`` response field, or ``None``.

    Present only when checking item 1 and the committed and fresh envelopes bind
    ``provenance.input`` with **different key sets** -- the 0.8.0
    ``{path, content_hash}`` binding against the 0.9.x ``{paths,
    content_hash}`` one, in either direction. The value names both key sets
    (``keys_committed``/``keys_fresh``, the same sorted order
    :func:`input_keys` returns) and states the remediation, and carries the
    ``field`` it is about -- the same ``"provenance.input"`` spelling a
    ``drift[]`` entry's ``field`` uses for the block."""
    # Item 2 uses both binding shapes in the same build, depending on stream count.
    if fresh.get("t1_item") != 1:
        return None
    committed_keys = input_keys(committed)
    fresh_keys = input_keys(fresh)
    if committed_keys is None or fresh_keys is None or committed_keys == fresh_keys:
        return None
    attested = committed["provenance"].get("klt_version")
    if not isinstance(attested, str) or not attested.strip():
        attested = None
    checking = fresh["provenance"].get("klt_version")
    checker = (
        f"Checked with klt {checking}." if checking else "Checker version unknown."
    )
    pin = (
        f"To check with the recorded producer, pin klt to {attested}."
        if attested
        else "The producer version was not recorded."
    )
    return {
        "field": "provenance.input",
        "keys_committed": committed_keys,
        "keys_fresh": fresh_keys,
        "attested_klt_version": attested,
        "checking_klt_version": checking,
        "note": (
            "Item 1 changed from 'path' to 'paths' in klt 0.9.0 (#4764). "
            f"{checker} {pin} Regenerate the envelope with "
            "'klt signoff --attest 1 --inventory INVENTORY -o PATH' to migrate, "
            "then re-commit it and update the manifest content_hash."
        ),
    }
