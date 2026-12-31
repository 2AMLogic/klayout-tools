"""An ``lvs`` citation's ``reference_drift`` (issue #9684).

``klt signoff --manifest`` verifies a cited ``lvs`` report's *layout* against
``provenance.input.content_hash`` (issue #2196, ``input_verified``), but the
compare it cites ran against a second input, the **reference** netlist, which
the envelope pins under ``environment.reference_sha256`` and ``klt lvs
--check`` re-hashes. Grading never did. So a reference regenerated in the same
checkout -- layout untouched -- left the item ``met`` with ``input_verified:
true`` while ``klt lvs --check`` on the same report exited ``3``, and the
verdict no longer described the netlist in the tree.

:func:`reference_drift_entry` closes that. It is **not** report-only, unlike
``deck_drift`` (issue #9550): a drifted deck leaves the verdict standing and
only the evidence stale, whereas the compare proved an equivalence between the
layout and a netlist that is no longer there. ``stale`` therefore refuses
``met`` (:func:`refusal`, ``stale_evidence``), and ``current`` and
``unverifiable`` leave the grade untouched.

The reference is placed with the resolver the layout side of the same citation
goes through (:func:`~.signoff_artifact.resolve_input_artifact_value`), so both
sides of one report are found the same way: from the cited report's own
location, never from the grader's working directory alone (issue #2595's
``--check`` limitation does not apply). Its hash is the bare-hex
``sha256_file`` form ``klt lvs`` records, so ``"stale"`` here is the
``environment.reference_sha256`` row ``DRIFTED`` with both hashes in hand.
``"unverifiable"`` is absence of evidence, never drift -- the report records no
reference hash, or no readable reference can be placed from this grading
context (not found, ``scope: "external"``, not tracked by the git index
(issue #5857), an unavailable artifact URI) -- and leaves the grade as it was.

Split out of :mod:`.signoff`, which is at its file-size ratchet ceiling, like
``signoff_deck_drift``. The grading hooks reuse existing seams rather than add
branches to the functions that are at their complexity ceiling: the entry is
computed once in ``_resolve_evidence`` (:func:`with_entry`), disclosed by
``_citation`` (:func:`disclosure`), refused for item 4 by
``_bind_anchored_citation`` (:func:`refusal`) and for item 11's ``lvs`` part by
the late part-refusal step (:func:`power_delivery_part_refusal`). A refusal's
``detail.artifact_binding.members`` names the reference, which the text report
already prints for every ``unmet`` item.

That same late step is where item 11 refuses a drifted *layout* (issue
#10181 for its ``erc`` part, #10212 for its ``lvs`` part too): the
per-citation verdict items 2-4's single citations get from
:func:`~.signoff_evidence_pin.layout_stream_refusal`, reached through this
seam because the compound grader is at its complexity ceiling too.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from ._digest import sha256_file
from ._report_verify import LIST_ITEM
from .signoff_artifact import ArtifactUnavailable, resolve_input_artifact_value
from .signoff_check_members import observes_parts
from .signoff_evidence_pin import layout_stream_refusal
from .signoff_malformed_coverage import (
    power_delivery_part_refusal as malformed_coverage_part_refusal,
)
from .signoff_unmet_reasons import _REASON_STALE_EVIDENCE

#: ``reference_drift.state`` values -- the vocabulary ``deck_drift`` (issue
#: #9550) and ``build_drift`` (issue #4223) use.
REFERENCE_DRIFT_CURRENT = "current"
REFERENCE_DRIFT_STALE = "stale"
REFERENCE_DRIFT_UNVERIFIABLE = "unverifiable"

#: ``detail.hint`` on the ``stale_evidence`` refusal.
_STALE_HINT = (
    "environment.reference_sha256 no longer matches the reference netlist now "
    "in the tree (`klt lvs --check` on the same report exits 3): the compare "
    "proved the layout equivalent to a netlist that is no longer there. "
    "Re-run `klt lvs` against the current reference and cite the new report"
)

#: ``detail.artifact_binding.members[].reason`` of the drifted reference.
_MEMBER_REASON = "reference_drifted"

#: The tier-report paths ``--check`` drops from **both** diffs (issue #9684):
#: every place a citation embeds the ``reference_drift`` disclosure --
#: ``citation`` (a ``met`` item), ``citations[]`` (a list-form item),
#: ``citation.parts[]`` (item 11's compound citation) and
#: ``detail.cited_evidence`` (an ``unmet`` item's echo). Same reason as
#: ``DECK_DRIFT_REPORT_PATHS``: a report committed before the field existed
#: must keep verifying on its graded content instead of reading ``drifted`` on
#: the fresh side's added key alone. Nothing is hidden: a reference that moved
#: after the record was committed flips the item to ``unmet``/``stale_evidence``,
#: and ``status``/``reason`` stay compared. ``detail.reference_drift`` (the
#: refusal's own explanation) stays compared too.
REFERENCE_DRIFT_REPORT_PATHS: frozenset[tuple[str, ...]] = frozenset(
    {
        ("items", LIST_ITEM, "citation", "reference_drift"),
        ("items", LIST_ITEM, "citations", LIST_ITEM, "reference_drift"),
        ("items", LIST_ITEM, "citation", "parts", LIST_ITEM, "reference_drift"),
        ("items", LIST_ITEM, "detail", "cited_evidence", "reference_drift"),
    }
)


def _cited_reference_digest(envelope: Mapping[str, Any]) -> str | None:
    """The report's own ``environment.reference_sha256``, or ``None`` when it
    is absent, empty or not a string -- a malformed value is never echoed."""
    environment = envelope.get("environment")
    value = (
        environment.get("reference_sha256")
        if isinstance(environment, Mapping)
        else None
    )
    return value if isinstance(value, str) and value else None


def _reference_label(reference: Any) -> str | None:
    """The reference path as the report recorded it (``{path, scope}`` or a
    bare string), or ``None`` when it names none."""
    if isinstance(reference, Mapping):
        reference = reference.get("path")
    return reference if isinstance(reference, str) and reference else None


def _placed_digests(
    reference: Any,
    spec: Mapping[str, Any],
    evidence_file: str | None,
    repo_root: str | Path | None,
) -> list[str]:
    """The sha256 of every readable file ``reference`` could mean from this
    grading context, in resolution order. Never raises: a disclosure must not
    turn a graded item into an error, and an unavailable artifact URI is
    "cannot place", not a refusal the layout side did not already make."""
    evidence_dir = (
        os.path.dirname(os.path.abspath(evidence_file)) if evidence_file else None
    )
    try:
        candidates = resolve_input_artifact_value(
            reference, spec, evidence_dir, repo_root
        )
    except ArtifactUnavailable:
        return []
    digests: list[str] = []
    for candidate in candidates:
        try:
            digest = sha256_file(candidate)
        except OSError:
            continue
        if digest is not None:
            digests.append(digest)
    return digests


def reference_drift_entry(
    kind: str,
    envelope: Mapping[str, Any],
    spec: Mapping[str, Any],
    evidence_file: str | None,
    repo_root: str | Path | None = None,
) -> dict[str, Any] | None:
    """``{"state", "reference", "cited_reference_sha256",
    "current_reference_sha256"}`` for an ``lvs`` citation, ``None`` for every
    other kind -- so a non-``lvs`` citation is byte-for-byte unchanged.

    - ``cited_reference_sha256`` -- the report's ``environment.reference_sha256``
      (``None`` when it records none);
    - ``current_reference_sha256`` -- the hash of the reference now in the
      tree (the matching candidate for ``current``, the first readable one for
      ``stale``, ``None`` for ``unverifiable``);
    - ``reference`` -- the path the report recorded, for the reader;
    - ``state`` -- ``current`` when a placed reference hashes to the cited
      digest, ``stale`` when reference files were read and none did,
      ``unverifiable`` when no hash was recorded or none could be read.

    As on the layout side, a candidate that **matches** wins over one that does
    not, so a coincidentally same-named file beside the report can never turn a
    fresh citation stale. Nothing is read unless the report recorded a hash.
    """
    if kind != "lvs":
        return None
    cited = _cited_reference_digest(envelope)
    reference = envelope.get("reference")
    digests = (
        _placed_digests(reference, spec, evidence_file, repo_root) if cited else []
    )
    if cited is None or not digests:
        state, current = REFERENCE_DRIFT_UNVERIFIABLE, None
    elif cited in digests:
        state, current = REFERENCE_DRIFT_CURRENT, cited
    else:
        state, current = REFERENCE_DRIFT_STALE, digests[0]
    return {
        "state": state,
        "reference": _reference_label(reference),
        "cited_reference_sha256": cited,
        "current_reference_sha256": current,
    }


def with_entry(
    resolution: dict[str, Any], repo_root: str | Path | None = None
) -> dict[str, Any]:
    """``resolution`` with its ``reference_drift`` entry (``None`` for every
    kind but ``lvs``) -- called once, at the end of ``_resolve_evidence``,
    where the grading ``repo_root`` is in hand."""
    entry = reference_drift_entry(
        resolution["kind"],
        resolution["envelope"],
        resolution["spec"],
        resolution.get("local_file"),
        repo_root,
    )
    return {**resolution, "reference_drift": entry}


def disclosure(resolution: Mapping[str, Any]) -> dict[str, Any]:
    """``{"reference_drift": {...}}`` for a resolved ``lvs`` citation, ``{}``
    for every other kind (and for a resolution built without the entry)."""
    entry = resolution.get("reference_drift")
    return {"reference_drift": entry} if entry else {}


def _refusal(resolution: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """``(reason, detail)`` refusing ``met`` for a citation whose reference
    drifted, else ``None``. ``current`` and ``unverifiable`` never refuse.

    ``detail.reference_drift`` carries the entry and ``detail.hint`` the
    remedy; ``detail.artifact_binding.members`` names the reference in the
    shape (``path``/``content_hash``/``status``/``reason``) every ``unmet``
    item's text report already prints, so the drift reads in text as well as
    in JSON."""
    entry = resolution.get("reference_drift")
    if not entry or entry["state"] != REFERENCE_DRIFT_STALE:
        return None
    member = {
        "path": entry["reference"],
        "content_hash": entry["cited_reference_sha256"],
        "status": "stale",
        "reason": _MEMBER_REASON,
    }
    return _REASON_STALE_EVIDENCE, {
        "reference_drift": entry,
        "artifact_binding": {"members": [member]},
        "hint": _STALE_HINT,
    }


def refusal(resolution: Mapping[str, Any], detail: dict[str, Any] | None) -> str | None:
    """The ``stale_evidence`` reason for an ``lvs`` citation whose reference
    drifted -- filling ``detail`` as :func:`_refusal` describes -- else
    ``None``. The one hook item 4's grading calls."""
    drifted = _refusal(resolution)
    if drifted is None:
        return None
    if detail is not None:
        detail.update(drifted[1])
    return drifted[0]


@observes_parts
def power_delivery_part_refusal(
    by_kind: Mapping[str, dict[str, Any]],
    citation_of: Callable[[dict[str, Any]], dict[str, Any]],
) -> tuple[str, dict[str, Any]] | None:
    """Item 11's late refusal over its resolved parts: a malformed coverage
    block on any part first (issue #5643), else its ``lvs`` part's drifted
    reference (issue #9684) -- the same verdict item 4 gives that report --
    else a drifted layout on its ``lvs``, ``erc`` or ``drc`` part (issues
    #10181, #10212, #11758), the verdict items 2-4 give a report whose layout no
    longer re-hashes. These layout-stream kinds are accepted here by
    construction, so none needs a kind gate. Like the reference refusal it comes
    last,
    so an electrical failure keeps its own reason."""
    malformed = malformed_coverage_part_refusal(by_kind, citation_of)
    if malformed is not None:
        return malformed
    lvs = by_kind.get("lvs")
    reference = None if lvs is None else _refusal(lvs)
    if reference is not None:
        return reference
    for part in (lvs, by_kind.get("erc"), by_kind.get("drc")):
        if part is not None and layout_stream_refusal(part):
            return _REASON_STALE_EVIDENCE, {}
    return None
