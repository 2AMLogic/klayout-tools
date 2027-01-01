"""Item 2's layout stream must be the one the physical checks ran on (issue #9884).

``klt signoff --manifest`` grades each T1 item on its own. Envelope-aggregation
mode refuses to combine checks whose ``provenance.input.content_hash`` values
disagree within the ``"layout"`` role (:func:`~.signoff._provenance_consistency`),
but the tier report never carried that pairing across items: an item-2
attestation of ``layout_a.gds`` stayed ``met`` while the item 3, 4 or 11
reports cited beside it hashed ``layout_b.gds``. Both rows then read ``met``
for a layout that was never checked.

:func:`withhold_mismatched_layouts` closes that. Once every T1 row is
graded, and before the counts are taken, each ``met`` item-2 row is compared
with the ``drc``/``lvs``/``erc`` reports resolved for items 3, 4 and 11 **of the
same partition** -- a ``mixed-signal`` block grades two item-2 rows, and a
partition-qualified or bare-key citation is whichever entry that row's own
lookup selected. A report hashing a stream outside the ones item 2 attests
renders the row ``unmet`` with
:data:`~.signoff_unmet_reasons._REASON_LAYOUT_STREAM_MISMATCH`.

**It never resolves a citation itself.** The report loop wraps each row's
grading in :func:`collecting`, and ``_resolve_evidence`` hands
:func:`recorded` the resolution it just made -- the very object the row's
grade was computed from, wherever that citation was resolved (a list member,
a command-backed entry, item 11's ``erc``/``lvs`` parts through its compound
grader). So a command-backed entry is never run a second time and no report
is re-selected from the manifest. A report that resolved and then failed its
own item is still a cited report, and still counts.

**Which digests.** Item 2's side is the stream itself: the single
``provenance.input.content_hash`` of a one-stream attestation, or the
individual member digests of a ``provenance.input.paths`` set -- its
``role: "stream"`` members under an inventory binding (issue #5724), or the
untagged ones under a stream-only multi-stream attestation (issue #4935).
Never the aggregate set digest, a generator input's hash or the manifest's
pin: those serve the provenance checks that already grade them. The physical
side is each report's layout-role ``provenance.input.content_hash``, a missing
``role`` reading as ``"layout"`` the way :func:`~.signoff._check_input_hashes`
reads it. A report with no layout digest to compare -- no citation, no
``provenance.input``, an empty one, or one hashing a netlist -- supplies no
mismatch, and an item 2 that already failed keeps its own reason.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextvars import ContextVar
from typing import Any

from . import signoff_check_members as check_members
from ._provenance import INPUT_ROLE_LAYOUT
from .signoff_base import _citation_label
from .signoff_details import _citation_pointer
from .signoff_evidence_pin import common_input_hash, provenance_input_block
from .signoff_unmet_reasons import _REASON_LAYOUT_STREAM_MISMATCH

#: T1 item 2 ("Layout"), whose credit the check withholds.
LAYOUT_ITEM_ID = 2

#: The physical reports compared against item 2's streams, by checklist item.
PHYSICAL_CHECK_KINDS = {3: ("drc",), 4: ("lvs",), 11: ("erc", "lvs")}

#: The ``role`` of a stream member in an inventory set binding -- the wire
#: value ``signoff_attest_item2_inputs.STREAM_ROLE`` writes, repeated here
#: because that module imports the attester, which imports ``signoff``.
_STREAM_ROLE = "stream"

#: ``detail.hint`` on the refusal.
_HINT = (
    "item 2 attests a layout stream the cited physical reports did not run "
    "on: re-run each named report against the attested stream, or attest the "
    "stream they ran on, so every item describes one layout"
)

_Sinks = dict[tuple[int, str], list[dict[str, Any]]]

#: The ``(sinks, item id, partition)`` of the T1 row being graded, set by
#: :func:`collecting`. ``None`` outside a row's grading, so a resolution made
#: anywhere else records nothing.
_COLLECTING: ContextVar[tuple[_Sinks, int, str] | None] = ContextVar(
    "signoff_layout_stream_row", default=None
)


def resolution_sinks(partitions: Sequence[str]) -> _Sinks:
    """One empty sink per ``(item id, partition)`` this check reads: items 2,
    3, 4 and 11. Every other row's grading finds no sink and records nothing.
    """
    return {
        (item_id, partition): []
        for item_id in (LAYOUT_ITEM_ID, *PHYSICAL_CHECK_KINDS)
        for partition in partitions
    }


@contextlib.contextmanager
def collecting(sinks: _Sinks, item_id: int, partition: str) -> Iterator[None]:
    """Scope the grading of T1 row ``(item id, partition)``, so
    :func:`recorded` files what that row resolves under its own sink."""
    token = _COLLECTING.set((sinks, item_id, partition))
    try:
        with check_members.row(item_id, partition):
            yield
    finally:
        _COLLECTING.reset(token)


def recorded(resolution: dict[str, Any]) -> dict[str, Any]:
    """``resolution`` unchanged, appended to the sink of the row being graded
    when it is one this check reads -- called once, at the end of
    ``_resolve_evidence``, whichever item or citation shape resolved it."""
    check_members.resolved(resolution)  # issue #11186
    active = _COLLECTING.get()
    if active is not None:
        sinks, item_id, partition = active
        sink = sinks.get((item_id, partition))
        if sink is not None:
            sink.append(resolution)
    return resolution


def layout_input_digest(kind: str, envelope: Mapping[str, Any]) -> str | None:
    """The layout-role ``provenance.input.content_hash`` of a resolved
    envelope, or ``None`` when it hashes another role (a missing ``role`` is
    ``"layout"``, as everywhere else), records none, or records an empty one.
    """
    _provenance, block = provenance_input_block(kind, envelope, "resolved citation")
    role = block.get("role")
    if isinstance(role, str) and role != INPUT_ROLE_LAYOUT:
        return None
    digest = common_input_hash(block.get("content_hash"))
    return digest if isinstance(digest, str) and digest else None


def stream_members(paths: list[Any]) -> list[Mapping[str, Any]]:
    """Only a wholly untagged set uses the legacy stream-only binding."""
    members = [member for member in paths if isinstance(member, Mapping)]
    role = _STREAM_ROLE if any("role" in member for member in members) else None
    return [member for member in members if member.get("role") == role]


def attested_stream_digests(kind: str, envelope: Mapping[str, Any]) -> frozenset[str]:
    """The layout streams an item-2 citation attests: every stream member of
    its ``provenance.input.paths`` set, else its single layout-role
    ``provenance.input.content_hash``. Empty when it names none, and then
    nothing is compared against it."""
    _provenance, block = provenance_input_block(kind, envelope, "item 2 citation")
    paths = block.get("paths")
    if isinstance(paths, list):
        return frozenset(
            digest
            for member in stream_members(paths)
            if isinstance(digest := member.get("content_hash"), str) and digest
        )
    single = layout_input_digest(kind, envelope)
    return frozenset({single}) if single else frozenset()


def _conflicts(
    item_id: int, attested: frozenset[str], resolutions: Iterable[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Identify each eligible report that hashed a stream outside ``attested``."""
    conflicts: list[dict[str, Any]] = []
    for resolution in resolutions:
        kind = resolution["kind"]
        if kind not in PHYSICAL_CHECK_KINDS[item_id]:
            continue
        digest = layout_input_digest(kind, resolution["envelope"])
        if digest is not None and digest not in attested:
            spec = resolution["spec"]
            conflict = {
                "item": item_id,
                "kind": kind,
                "citation": _citation_label(spec),
                **_citation_pointer(spec),
                "content_hash": digest,
            }
            if spec.get("cwd") is not None:
                conflict["cwd"] = spec["cwd"]
            conflicts.append(conflict)
    return conflicts


def _withhold(item: dict[str, Any], sinks: _Sinks, kind: str) -> int:
    """Make one ``met`` item-2 row ``unmet`` when a same-partition physical
    report hashed a stream it does not attest; ``1`` when it did."""
    # A single-kind block renders its one partition as ``None``.
    partition = item["partition"] or kind
    attested: frozenset[str] = frozenset().union(
        *(
            attested_stream_digests(resolution["kind"], resolution["envelope"])
            for resolution in sinks[(LAYOUT_ITEM_ID, partition)]
        )
    )
    if not attested:
        return 0
    conflicts: list[dict[str, Any]] = []
    for cited_id in PHYSICAL_CHECK_KINDS:
        conflicts += _conflicts(cited_id, attested, sinks[(cited_id, partition)])
    if not conflicts:
        return 0
    item["status"] = "unmet"
    item["reason"] = _REASON_LAYOUT_STREAM_MISMATCH
    item["citation"] = None
    item["detail"] = {
        _REASON_LAYOUT_STREAM_MISMATCH: {
            "attested": sorted(attested),
            "conflicts": conflicts,
        },
        "hint": _HINT,
    }
    return 1


def withhold_mismatched_layouts(
    items: list[dict[str, Any]], sinks: _Sinks, kind: str
) -> int:
    """Make every ``met`` item-2 row whose partition cites a physical report
    on a stream it does not attest ``unmet`` (see the module docstring), and
    return how many rows changed -- the ``t1_met_count`` adjustment the
    caller makes. ``items`` are the graded T1 rows and ``sinks`` what
    :func:`resolution_sinks` collected while they were graded.
    """
    withheld = 0
    for item in items:
        if (
            item["tier"] == "T1"
            and item["id"] == LAYOUT_ITEM_ID
            and item["status"] == "met"
        ):
            withheld += _withhold(item, sinks, kind)
    return withheld
