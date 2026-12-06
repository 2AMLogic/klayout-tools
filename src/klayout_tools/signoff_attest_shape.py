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
check with the recorded producer or regenerate. It is **absent** when the
shapes agree, so a content-only drift reports no field.

The field carries no verdict of its own -- a shape mismatch is still drift,
the committed envelope does not reproduce -- but one shape change reaches
``status`` through no ``drift[]`` entry: a committed binding that carries
every fresh key plus a *scalar* one. The #5866 carve-out files that
committed-only scalar under ``not_compared``, so the response said
``shape_mismatch`` with ``status: "match"`` (issue #6627).
:func:`promote_committed_only_input_scalars` closes that: it moves the
entries the binding's own key set accounts for into ``drift[]``, which is
what makes "``shape_mismatch`` present implies ``status: "drifted"``"
true by construction.

Split out of ``signoff_attest`` for the per-file size ratchet
(``scripts/check_file_size_baseline.py``), the same reason
``signoff_attest_drift`` is a separate module. It deliberately imports
nothing from ``signoff_attest`` -- it reads only the envelopes it is handed.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any


def _input_binding(envelope: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """``envelope``'s ``provenance.input`` when that is a mapping, else
    ``None`` (a malformed or absent ``provenance`` block is diffed by the
    ordinary drift machinery, not read as a binding)."""
    provenance = envelope.get("provenance")
    if not isinstance(provenance, Mapping):
        return None
    binding = provenance.get("input")
    return binding if isinstance(binding, Mapping) else None


def input_keys(envelope: Mapping[str, Any]) -> list[str] | None:
    """The sorted key names of ``envelope``'s ``provenance.input``, or
    ``None`` when the envelope carries no mapping there."""
    binding = _input_binding(envelope)
    return None if binding is None else sorted(binding)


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


def promote_committed_only_input_scalars(
    result: dict[str, Any], committed: Mapping[str, Any], fresh: Mapping[str, Any]
) -> None:
    """Make a ``shape_mismatch`` verdict-bearing, in place (issue #6627).

    Call it only when :func:`shape_mismatch` is set on the pair. A scalar
    key the committed ``provenance.input`` carries and the fresh one lacks
    -- a committed superset -- is what the #5866 carve-out files under
    ``not_compared``, so the response said ``shape_mismatch`` with
    ``status: "match"`` and exit ``0``. Each such key's entry is **moved**
    into ``drift`` as ``{field, committed, fresh: None}``; ``status`` is
    recomputed from ``drift``, and ``not_compared`` is dropped if it
    emptied.

    The keys are read from the two ``provenance.input`` mappings, never
    from an entry's rendered ``field``: that pointer is ``".".join(path)``,
    so a scalar at ``provenance["input.old"]`` renders the same
    ``provenance.input.old`` as ``provenance["input"]["old"]``. Only an
    entry with the same field and serialized JSON value is moved, at most
    one per key, so the unrelated dotted sibling stays in ``not_compared``
    even when Python considers the two values equal (e.g. ``True == 1``).
    A key with no such entry adds nothing: a committed ``dict`` or ``list``
    is one the carve-out never takes, so it is already a ``drift`` entry
    and is never reported twice.

    Without a mapping on either side this does nothing. The caller's
    ``shape_mismatch`` already established both, so that is the standalone
    contract only.
    """
    committed_binding = _input_binding(committed)
    fresh_binding = _input_binding(fresh)
    not_compared = result.get("not_compared")
    if committed_binding is None or fresh_binding is None or not not_compared:
        return
    for key in sorted(committed_binding.keys() - fresh_binding.keys()):
        field = f"provenance.input.{key}"
        for index, entry in enumerate(not_compared):
            if entry["field"] != field:
                continue
            if json.dumps(entry["committed"]) == json.dumps(committed_binding[key]):
                result["drift"].append({**not_compared.pop(index), "fresh": None})
                break
    if not not_compared:
        del result["not_compared"]
    result["status"] = "drifted" if result["drift"] else "match"
