"""Grading rules for a ``klt lvs`` report produced by the PDK's own KLayout LVS
runset (``"engine": "klayout-runset"``; issue #2870, building on #2849).

The operator ruling of 2026-10-08 makes such a report accepted evidence for
T1 item 4 (and the LVS half of item 11) for device families the curated
extraction deck does not recognise. Accepting it safely needs three things the
engine's own envelope cannot assert about itself, all decided here:

- **Pin.** The runset must be the PDK's own, at a pinned revision. A block
  can not self-declare that (a field the report carries is a field the block
  author chooses), so the pin is a signoff-side allowlist,
  :data:`PINNED_RUNSETS`, mapping a runset's content hash to the PDK revision
  it was published at. A report whose ``provenance.runset.content_hash`` is not
  in the table is refused with :data:`REASON_RUNSET_NOT_PINNED`.
- **Re-hash.** A readable runset file named by the report must still hash to
  the recorded value, exactly like the layout/reference re-hash a curated-deck
  report gets from ``klt lvs --check``. A drifted file is
  :data:`REASON_RUNSET_HASH_MISMATCH`. If the digest is unavailable, an
  otherwise passing citation discloses that the re-hash was unverifiable.
- **Full device recognition.** The engine reports ``status: "match"`` when
  the devices it *did* recognise agree, so a per-class device count that
  differs between layout and reference must still fail, and so must a
  reference device the runset's reader dropped on both sides -- a card in
  the reference source that survives in neither census reads ``match``
  while proving nothing (issue #6902). :func:`unrecognised_device_gaps`
  measures exactly that: case-folded per-class census equality plus the
  report's own ``device_census.reference_source`` evidence, read by the
  engine from the reference source with the plain SPICE reader. Classes the
  runset declares with zero instances anywhere are **not** graded -- no
  real block instantiates every class a PDK runset declares -- but stay in
  the report as disclosure (``coverage.declared_not_recognized``).

That re-hash outcome is one part of a citation that depends on the grading
*host*: the same manifest renders ``runset_rehash_status:
"unverifiable"`` where the runset is not installed and omits the field
where it is, so a committed record could not be re-graded byte-for-byte
across hosts (issue #10106). A grading run scoped by
:func:`reproducible_rendering` -- ``klt signoff --reproducible`` -- records
:data:`REHASH_NOT_RECORDED` on a met citation either way, and normalises the
citations' ``deck_drift`` the same way (issue #11337). The mode changes
what a record says about the re-hash, never what is checked: a readable
runset is still hashed, and a drifted one still refuses the item.

An entry is only added after someone has fetched the PDK's published runset
at a named commit and recorded its digest here (one entry, one reviewed
commit; the procedure is in ``docs/design-evidence-tiers.md`` item 4). A
runset report whose hash is not in the table is refused as unpinned rather
than trusted. The hash covers the top-level runset file only, not the
``rule_decks/`` files it includes, so the pinned ``commit`` is what ties the
entry to a full tree.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from contextvars import ContextVar
from typing import Any

from ._jsonnum import is_int
from ._provenance import sha256_file
from ._report_verify import resolve_committed_path

RUNSET_ENGINE = "klayout-runset"

REASON_RUNSET_NOT_PINNED = "runset_not_pinned"
REASON_RUNSET_HASH_MISMATCH = "runset_hash_mismatch"
REASON_RUNSET_UNRECOGNISED_DEVICE = "runset_unrecognised_device"
#: Issue #6903: the cited `klayout-runset` LVS report failed with the
#: pinned IHP runset's mirrored-``inductor2`` terminal-order limitation.
REASON_RUNSET_INDUCTOR_TERMINAL_ORDER = "runset_inductor_terminal_order"
#: Issue #10608: the cited report compared a copy of the layout with sub-cell
#: text erased (``layout.label_scope``). The operator ruling on #6914 keeps a
#: modified comparison diagnostic, so it never reaches ``met``.
REASON_RUNSET_LABEL_SCOPED = "runset_label_scoped"

#: ``citation.runset_rehash_status`` when the live re-hash was attempted and
#: no digest could be read (issue #6452).
REHASH_UNVERIFIABLE = "unverifiable"
#: ``citation.runset_rehash_status`` under :func:`reproducible_rendering`
#: (issue #10106): the re-hash outcome is deliberately absent from the record.
REHASH_NOT_RECORDED = "not_recorded"

#: Issue #6903: the ``topology.known_limitation`` token the lvs engine
#: writes for the mirrored-``inductor2`` terminal-order limit
#: (:data:`klayout_tools.lvs_runset_ports.LIMIT_MIRRORED_INDUCTOR2_TERMINAL_ORDER`).
#: Duplicated as a literal contract value here so the signoff group needs
#: no lvs-group import (the report's ``mismatches[]`` is the contract
#: between them); ``tests/test_signoff_runset_inductor.py`` pins the two equal.
LIMIT_MIRRORED_INDUCTOR2_TERMINAL_ORDER = "mirrored-inductor2-terminal-order"

#: The ``mismatches[]`` category that carries the token (issue #4819's
#: in-band known-limitation shape, reused by #6903).
_KNOWN_LIMITATION_CATEGORY = "topology.known_limitation"

_IHP_REPO = "IHP-GmbH/IHP-Open-PDK"
_GF_PV_REPO = "fossi-foundation/globalfoundries-pdk-libs-gf180mcu_fd_pv"
_SKY130_RUNSET_HASH = (
    "sha256:5b4ede4bdb4744b60e42c9b29baa93f40bb24430fb8f3a48a276a712a492ac38"
)
_SKY130_REPO = "efabless/sky130_klayout_pdk"
_REVIEW = (
    "klayout-tools#4309: fetched at the commit and hashed; digest reviewed in that PR"
)
_REVIEW_GF180 = (
    "klayout-tools#4395: fetched at the commit and hashed; digest reviewed in that PR"
)
_REVIEW_SKY130 = (
    "klayout-tools#6902: fetched at the commit and hashed; digest reviewed in that PR"
)

#: ``sha256:<hex>`` of a PDK-published LVS runset file -> ``{"pdk", "revision",
#: "repo", "commit", "path", "reviewed_by"}``. Signoff-side on purpose; see the
#: module docstring. Not pinned (runset not fetchable/runnable at a verifiable
#: commit): none at present. The gf180mcu entry is the ``fd_pv`` repo's
#: ``klayout/lvs/gf180mcu.lvs``; open_pdks installs that file byte-identically
#: into each of the gf180mcuA-D variant trees.
PINNED_RUNSETS: dict[str, dict[str, str]] = {
    "sha256:e01bcb1ec5858e8069bade8f7fd7ec28c1026fc2fd0590e8f611d3398a5bbbd7": {
        "pdk": "ihp-sg13g2",
        "revision": "v0.3.0",
        "repo": _IHP_REPO,
        "commit": "5cccb161f7492697cfa52eb14dc03beb00bdca9e",
        "path": "ihp-sg13g2/libs.tech/klayout/tech/lvs/sg13g2.lvs",
        "reviewed_by": _REVIEW,
    },
    "sha256:0d91cb6e4c4aba974ffb07175614c183faab1cb8c6b7fab483e38d3cfcb5df5c": {
        "pdk": "ihp-sg13cmos5l",
        "revision": "dev@f7bca32",
        "repo": _IHP_REPO,
        "commit": "f7bca32694fe3d58be0cc7d9df4b9f5db7161a14",
        "path": "ihp-sg13cmos5l/libs.tech/klayout/tech/lvs/sg13cmos5l.lvs",
        "reviewed_by": _REVIEW,
    },
    "sha256:09a4f1f1a6fe1fc1e4e193ae5ae1c2b1c49ba190f9e135ffd72d45c14637fde9": {
        "pdk": "gf180mcu",
        "revision": "fd_pv@1a4e4b5",
        "repo": _GF_PV_REPO,
        "commit": "1a4e4b59f5d1ea4dfd7b108a02bc085151609ccb",
        "path": "klayout/lvs/gf180mcu.lvs",
        "reviewed_by": _REVIEW_GF180,
    },
    # Issue #6902. open_pdks installs this file byte-identically (KLAYOUT_URL
    # in its sky130 Makefile) into sky130A/libs.tech/klayout/lvs/sky130.lvs;
    # the digest equals the one the committed 2AMLogic/sky130-usb2-phy
    # reports record, so those reports need no re-run for the pin.
    _SKY130_RUNSET_HASH: {
        "pdk": "sky130",
        "revision": "main@13d2572",
        "repo": _SKY130_REPO,
        "commit": "13d2572144450daba6a9f3508ae4c6e93e852466",
        "path": "tech/sky130/lvs/sky130.lvs",
        "reviewed_by": _REVIEW_SKY130,
    },
}


def is_runset_report(envelope: dict[str, Any]) -> bool:
    return envelope.get("engine") == RUNSET_ENGINE


def mirrored_inductor_limitation(envelope: dict[str, Any]) -> dict[str, Any] | None:
    """The ``topology.known_limitation`` entry naming the pinned IHP
    runset's mirrored-``inductor2`` terminal-order limitation on this
    ``klayout-runset`` report, else ``None`` (including every non-runset
    report). Read from ``mismatches[]``, the contract the lvs engine
    writes; never changes a verdict by itself -- the report's ``status``
    stays whatever the runset reported (issue #6903 part C)."""
    if not is_runset_report(envelope):
        return None
    for entry in envelope.get("mismatches") or []:
        if not isinstance(entry, dict):
            continue
        details = entry.get("details")
        if (
            entry.get("category") == _KNOWN_LIMITATION_CATEGORY
            and isinstance(details, dict)
            and details.get("limitation") == LIMIT_MIRRORED_INDUCTOR2_TERMINAL_ORDER
        ):
            return entry
    return None


def label_scoped(envelope: dict[str, Any]) -> bool:
    """Whether this ``klayout-runset`` report echoes an applied
    ``layout.label_scope`` (issue #10608). Any recorded value counts: a value
    klt never writes is no evidence that the stream was compared as drawn."""
    return is_runset_report(envelope) and envelope.get("label_scope") is not None


def named_runset_limit(envelope: dict[str, Any]) -> str | None:
    """The reason that says more about a refused runset report than
    ``check_failed`` does, or ``None``. A label-scoped report comes first: no
    fix to its findings would make it evidence."""
    if label_scoped(envelope):
        return REASON_RUNSET_LABEL_SCOPED
    if mirrored_inductor_limitation(envelope) is not None:
        return REASON_RUNSET_INDUCTOR_TERMINAL_ORDER
    return None


def runset_block(envelope: dict[str, Any]) -> dict[str, Any]:
    block = (envelope.get("provenance") or {}).get("runset")
    return block if isinstance(block, dict) else {}


def _folded_class_counts(counts: Any) -> dict[str, int] | None:
    """Combine case-insensitive SPICE names when every count is usable."""
    if not isinstance(counts, dict):
        return None
    folded: dict[str, int] = {}
    for name, count in counts.items():
        if not is_int(count) or count < 0:
            return None
        key = str(name).upper()
        folded[key] = folded.get(key, 0) + count
    return folded


def _source_class_gaps(
    envelope: dict[str, Any],
    census: dict[str, Any],
    source: dict[str, int],
    reference: dict[str, int],
) -> list[str]:
    """Count each source class after the pinned reader's X-card rename."""
    expected = source.copy()
    runset = runset_block(envelope)
    variables = runset.get("deck_vars")
    if (
        runset.get("content_hash") == _SKY130_RUNSET_HASH
        and isinstance(variables, dict)
        and variables.get("convert_subckts") == "true"
    ):
        # SubcircuitModelsReader#element in 13d2572 rewrites only X cards.
        # A primitive device with the same model keeps its original identity.
        special = "SKY130_FD_PR__SPECIAL_NFET_01V8"
        normal = "SKY130_FD_PR__NFET_01V8"
        calls = _folded_class_counts(census.get("reference_source_subcircuits", {}))
        if calls is None or any(
            count > source.get(name, 0) for name, count in calls.items()
        ):
            return [
                "device_census.reference_source_subcircuits carries an invalid count"
            ]
        renamed = calls.get(special, 0)
        if renamed:
            expected[special] -= renamed
            expected[normal] = expected.get(normal, 0) + renamed
    return [
        f"source class '{name}' requires {count} converted device cards, "
        f"but the reference accounts for {reference.get(name, 0)}. Devices may have "
        "been dropped on both sides or converted under an unverified class name"
        for name, count in sorted(expected.items())
        if reference.get(name, 0) < count
    ]


def unrecognised_device_gaps(envelope: dict[str, Any]) -> list[str]:
    """Why a runset report does not prove every device was recognised -- an
    empty list when it does. Entries are human-readable and stable enough to
    quote in a check's ``detail``.

    Three measurements, all against the 2026-10-08 ruling's condition (4)
    ("every device in the layout is recognised; an unrecognised or dropped
    device is a failure") as corrected by issue #6902:

    - per-class census equality, case-folded -- a class with instances on
      one side only is an unrecognised device;
    - the report must carry ``device_census.reference_source`` (the engine's
      own evidence, read from the reference source with the plain SPICE
      reader); a report without it cannot prove the runset's reader kept
      every reference device and fails closed -- re-run ``klt lvs`` with a
      klt that emits the field;
    - the converted reference must account for every in-scope source card:
      compare the case-folded counts for each source class. Account for a
      renamed class only with the pinned reader's conversion settings and
      source evidence for the subcircuit cards it actually renames.

    ``coverage.declared_not_recognized`` is disclosure, not graded: a class
    the runset declares with zero instances in the layout, the converted
    reference *and* the reference source is absent from all three counts and
    fails nothing (no real block instantiates every class a PDK runset
    declares)."""
    gaps: list[str] = []
    coverage = envelope.get("coverage")
    census = envelope.get("device_census")
    if not isinstance(coverage, dict) or not isinstance(census, dict):
        return ["report carries no coverage/device_census to prove recognition"]
    layout = _folded_class_counts(census.get("layout"))
    reference = _folded_class_counts(census.get("reference"))
    if layout is None:
        return ["device_census.layout must map device classes to non-negative counts"]
    if reference is None:
        return [
            "device_census.reference must map device classes to non-negative counts"
        ]
    for cls in sorted(set(layout) | set(reference)):
        if layout.get(cls, 0) != reference.get(cls, 0):
            gaps.append(
                f"device class '{cls}': {layout.get(cls, 0)} in layout vs "
                f"{reference.get(cls, 0)} in reference"
            )
    source = census.get("reference_source")
    if not isinstance(source, dict):
        gaps.append(
            "report carries no device_census.reference_source -- it predates "
            "the reference-source device evidence of issue #6902 (or its "
            "reference could not be re-read) and cannot prove the runset's "
            "reader kept every reference device; re-run 'klt lvs' with a klt "
            "that emits the field"
        )
        return gaps
    source_counts = _folded_class_counts(source)
    if source_counts is None:
        gaps.append("device_census.reference_source carries an invalid device count")
        return gaps
    gaps.extend(_source_class_gaps(envelope, census, source_counts, reference))
    return gaps


def check_runset(envelope: dict[str, Any]) -> tuple[str | None, bool]:
    """Return ``(refusal, rehash_unverifiable)`` for a passing LVS report.

    A label-scoped report is refused before its runset is looked at (issue
    #10608). The flag is true only when the recorded hash is pinned and no live
    digest is available. Curated-deck reports need neither check. A
    ``$PDK_ROOT/`` ``deck_file`` token (issue #8493) is placed on this host
    first, like ``klt lvs --check`` does. :func:`reproducible_rendering`
    changes how the outcome is recorded, never whether it is checked.
    """
    if not is_runset_report(envelope):
        return None, False
    if label_scoped(envelope):
        return REASON_RUNSET_LABEL_SCOPED, False
    recorded = runset_block(envelope).get("content_hash")
    if not isinstance(recorded, str) or recorded not in PINNED_RUNSETS:
        return REASON_RUNSET_NOT_PINNED, False
    deck_file = resolve_committed_path(envelope.get("deck_file"))
    try:
        live = sha256_file(deck_file) if isinstance(deck_file, str) else None
    except OSError:
        live = None
    if live is None:
        return None, True
    if f"sha256:{live}" != recorded:
        return REASON_RUNSET_HASH_MISMATCH, False
    return None, False


#: Whether the grading run in scope renders reproducibly (issue #10106).
#: ``False`` everywhere outside :func:`reproducible_rendering`.
_REPRODUCIBLE: ContextVar[bool] = ContextVar(
    "signoff_runset_reproducible", default=False
)


def reproducible_rendering_active() -> bool:
    """Whether a :func:`reproducible_rendering` scope is in effect -- read
    by every disclosure the mode normalises, here and in
    :mod:`klayout_tools.signoff_deck_drift` (issue #11337)."""
    return _REPRODUCIBLE.get()


@contextlib.contextmanager
def reproducible_rendering(enabled: bool = True) -> Iterator[None]:
    """Scope a grading run whose record must not depend on the grading host
    (issue #10106) -- ``klt signoff --reproducible``, for the tier and fleet
    report modes.

    Inside the scope every :func:`runset_disclosure` of a met citation
    records :data:`REHASH_NOT_RECORDED` in place of the live re-hash outcome,
    and every ``deck_drift`` entry
    (:func:`klayout_tools.signoff_deck_drift.deck_drift_disclosure`, issue
    #11337) records ``not_recorded`` with no running hash in place of the
    live deck comparison, so the same manifest and evidence render the same
    bytes whether the cited runset and deck are installed here or not.

    Grading is unchanged. :func:`check_runset` still reads and hashes the
    runset, so a readable file that no longer matches its pin still refuses
    the item with :data:`REASON_RUNSET_HASH_MISMATCH` and an unpinned digest
    still refuses with :data:`REASON_RUNSET_NOT_PINNED`: the mode hides an
    *unavailable* re-hash, never a failed one. A refusal's own ``detail``
    (:func:`runset_refusal_detail`) therefore stays provenance only.

    ``deck_drift`` has no grading half to preserve (report-only, issue
    #9550), so under the scope no deck is hashed at all; the cited hash
    and klt version are echoed as without the flag.

    A nested grading -- a fleet roll-up's blocks, a composed manifest's
    sub-blocks -- inherits the scope, so one report never mixes the two
    renderings.
    """
    token = _REPRODUCIBLE.set(enabled)
    try:
        yield
    finally:
        _REPRODUCIBLE.reset(token)


def _provenance(envelope: dict[str, Any]) -> dict[str, Any]:
    block = runset_block(envelope)
    recorded = block.get("content_hash")
    return {
        "engine": RUNSET_ENGINE,
        "runset_content_hash": recorded,
        "pdk_pin": PINNED_RUNSETS.get(recorded) if isinstance(recorded, str) else None,
    }


def runset_disclosure(
    envelope: dict[str, Any], *, rehash_unverifiable: bool = False
) -> dict[str, Any] | None:
    """Render runset provenance and any unavailable re-hash from grading.

    A met citation states how the live re-hash went:
    :data:`REHASH_UNVERIFIABLE` when no digest was available, no
    ``runset_rehash_status`` at all when the file matched its pin. Under
    :func:`reproducible_rendering` that statement is
    :data:`REHASH_NOT_RECORDED` either way.
    """
    if not is_runset_report(envelope):
        return None
    disclosure = _provenance(envelope)
    if _REPRODUCIBLE.get():
        disclosure["runset_rehash_status"] = REHASH_NOT_RECORDED
    elif rehash_unverifiable:
        disclosure["runset_rehash_status"] = REHASH_UNVERIFIABLE
    return disclosure


def runset_refusal_detail(envelope: dict[str, Any]) -> dict[str, Any]:
    """The ``detail`` of an item :func:`check_runset` refused: the runset's
    provenance, never a re-hash outcome, in every rendering mode.

    A refusal reports what the grader found, and a
    :data:`REASON_RUNSET_HASH_MISMATCH` beside ``"not_recorded"`` would
    contradict itself. A label-scoped report also names its scope.
    """
    detail = _provenance(envelope)
    if label_scoped(envelope):
        detail["label_scope"] = envelope["label_scope"]
    return detail
