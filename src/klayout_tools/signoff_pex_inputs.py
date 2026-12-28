"""A ``pex`` citation's schematic-side inputs, their fold into
``input_verified``, and the layout's own verdict beside it (issues #2875,
#11577).

``klt pex`` records a digest per schematic-side input -- each testbench's
request, body and DUT netlist, and the reference netlist.
:func:`fold_pex_schematic_inputs` re-hashes each beside the layout's own
``input_verified`` (issue #2196) and folds the per-role statuses into that
one value: any ``stale`` input makes it ``false``, ``true`` requires the
layout and every input to verify, and anything else is ``null``.

The fold cannot say what the layout alone did: an unverifiable input makes a
*verified* layout read ``null``, and a stale one ``false``. The citation
therefore also carries the layout's own verdict,
``citation.pex_layout_verified`` -- the ``true``/``false``/``null`` the
grader returned before the fold -- so a reader can tell "layout verified,
schematic inputs unverifiable" from "nothing was re-hashed" (issue #11577).
Disclosure only: no grading rule reads it, and the fold is unchanged.

Split out of :mod:`.signoff` for its file-size ratchet; a leaf, so the
grader, the text renderer and the ``--check`` diff all import it.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ._provenance import sha256_file
from .pex_report_check import pex_schematic_inputs as _pex_schematic_inputs
from .signoff_artifact import evidence_file_of, resolve_input_artifact_value

PEX_LAYOUT_VERIFIED = "pex_layout_verified"


def _verify_pex_schematic_inputs(
    envelope: Mapping[str, Any],
    spec: Mapping[str, Any],
    evidence_file: str | None,
    repo_root: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Re-hash each schematic-side input of a ``klt pex`` envelope (issue
    #2875). One ``{role, path, sha256, status}`` per recorded digest, where
    ``status`` is ``"verified"`` (a resolvable candidate re-hashed to the
    recorded digest), ``"stale"`` (candidates were read and none matched) or
    ``"unverifiable"`` (external/redacted path, or nothing readable from the
    grading context). These roles are distinct from the layout's
    ``content_hash`` and never feed layout-consistency comparisons."""
    evidence_dir = (
        os.path.dirname(os.path.abspath(evidence_file)) if evidence_file else None
    )
    results: list[dict[str, Any]] = []
    for role, path_value, recorded in _pex_schematic_inputs(envelope):
        read_any = False
        matched = False
        for candidate in resolve_input_artifact_value(
            path_value, spec, evidence_dir, repo_root
        ):
            digest = sha256_file(candidate)
            if digest is None:
                continue
            read_any = True
            if f"sha256:{digest}" == recorded:
                matched = True
                break
        results.append(
            {
                "role": role,
                "path": path_value.get("path")
                if isinstance(path_value, Mapping)
                else path_value,
                "sha256": recorded,
                "status": "verified"
                if matched
                else ("stale" if read_any else "unverifiable"),
            }
        )
    return results


def fold_pex_schematic_inputs(
    resolution: dict[str, Any], repo_root: str | Path | None
) -> None:
    """Verify a ``pex`` resolution's schematic-side inputs (issue #2875) and
    fold the per-role statuses into its ``input_verified``, in place.

    Sets ``resolution["pex_inputs"]`` -- ``None``, leaving ``input_verified``
    unchanged, when the envelope records no such digest -- and beside a
    reported list ``resolution["pex_layout_verified"]``: the layout's own
    verdict before the fold (issue #11577).
    """
    checked = _verify_pex_schematic_inputs(
        resolution["envelope"],
        resolution["spec"],
        evidence_file_of(resolution),
        repo_root,
    )
    resolution["pex_inputs"] = checked or None
    if not checked:
        return
    layout_verified = resolution["input_verified"]
    statuses = {item["status"] for item in checked}
    if layout_verified is False or "stale" in statuses:
        folded = False
    elif layout_verified is True and statuses == {"verified"}:
        folded = True
    else:
        folded = None
    resolution["input_verified"] = folded
    resolution[PEX_LAYOUT_VERIFIED] = layout_verified


def drop_unrecorded_pex_layout_verified(
    committed: Mapping[str, Any], fresh: dict[str, Any]
) -> dict[str, Any]:
    """``fresh`` without each ``pex_layout_verified`` whose matching
    ``committed`` citation carries none, so a tier report rendered before the
    key existed still reads ``match`` under ``--check`` (issue #11577, as
    :func:`~.signoff_sta_geometry.drop_unrecorded_sta_timing_failed` does for
    ``sta_timing_failed``, issue #10448). A committed key is compared like any
    other field.

    Walked as the diff walks -- mappings key by key, lists index by index --
    since a citation sits under ``citation``, a ``citations_graded[]`` entry,
    an unmet item's ``detail.cited_evidence``, or a fleet roll-up's blocks.
    """
    return _dropped(committed, fresh)


def _dropped(committed: Any, fresh: Any) -> Any:
    if isinstance(fresh, Mapping):
        old = committed if isinstance(committed, Mapping) else {}
        return {
            key: _dropped(old.get(key), value)
            for key, value in fresh.items()
            if key != PEX_LAYOUT_VERIFIED or key in old
        }
    if isinstance(fresh, list):
        prior = committed if isinstance(committed, list) else []
        return [
            _dropped(prior[index] if index < len(prior) else None, item)
            for index, item in enumerate(fresh)
        ]
    return fresh
