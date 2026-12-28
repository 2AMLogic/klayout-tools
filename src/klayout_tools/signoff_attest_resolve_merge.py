"""The three-way reconciliation behind ``--resolve`` (issue #5946): the
shared merge and the judgment side.

Both branches' artifacts and their merge base are merged by key -- records
lines by member, judgment checks by ``id`` -- and the result is held against
the pair re-derived from the merged tree. Identical entries stand once; a
change on one side stands; a change on both sides is a member the user must
accept (its merged bytes match neither attested pin) or a judgment the user
must settle (:mod:`.signoff_attest_resolve_members` is the member side).
A judgment a branch made that the resolved inventory no longer
produces, or produces with other fields, is refused too: a resolution must
not drop or reword an audit unawares. Every
refusal is a :class:`Refusal`, raised before anything is written.

Git facts come from :mod:`.signoff_attest_resolve_git`; the entry point,
which turns a refusal into the CLI's error envelope, is
:mod:`.signoff_attest_resolve`.
"""

from __future__ import annotations

import functools
import json
import operator
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from .signoff_attest_resolve_git import (
    _NOTHING,
    MergeSides,
    blob,
    paths_mentioning,
    renamed_from,
)
from .signoff_base import RECORDS_ENVELOPE_KIND
from .signoff_input_set import _uncovered
from .signoff_records import _unique_key, declared_records, parse_records, records_owner

MemberLines = dict[tuple[Any, ...], dict[str, Any]]


@dataclass(frozen=True)
class ParentEvidence:
    """The members and judgments from one commit's validated pair."""

    members: MemberLines
    judgments: dict[str, dict[str, Any]]


@dataclass
class Refusal(Exception):
    """Why ``--resolve`` writes nothing: the text line, the additive
    ``error.resolve`` object, and the caller's strings the line interpolates
    (paths and ids read out of committed files, so a text render fits them)."""

    message: str
    resolve: dict[str, Any]
    carried: list[str] = field(default_factory=list)

    def __str__(self) -> str:
        return self.message


def three_way(
    base: Mapping[Any, Any],
    ours: Mapping[Any, Any],
    theirs: Mapping[Any, Any],
    same: Callable[[Any, Any], bool] = operator.eq,
) -> tuple[dict[Any, Any], list[Any]]:
    """``(merged, clashes)`` over every key either side has: the entry that
    stands -- ``None`` where both branches dropped it -- and the keys whose
    two changes disagree (neither side kept the base entry). ``same`` says
    when two entries (``None`` for none) agree."""
    merged: dict[Any, Any] = {}
    clashes: list[Any] = []
    for key in sorted(base.keys() | ours.keys() | theirs.keys()):
        b, o, t = base.get(key), ours.get(key), theirs.get(key)
        if same(o, t):
            merged[key] = o
        elif same(o, b):
            merged[key] = t
        elif same(t, b):
            merged[key] = o
        else:
            clashes.append(key)
            merged[key] = None
    return merged, clashes


def inventory_names(root: str, sides: MergeSides, inventory: str) -> set[str]:
    """``inventory`` and any name a branch knew it by before renaming it."""
    names = {inventory}
    for rev in (sides.ours, sides.theirs):
        names |= renamed_from(root, sides.base, rev, inventory)
    return names


def contribution(
    root: str,
    rev: str | None,
    rel: str,
    needle: str,
    owns: Callable[[bytes], bool],
    side: str,
    block: dict,
) -> tuple[str, bytes] | None:
    """The path and bytes one side contributes: the file at ``rel``, else -- that
    branch having moved it, or not yet -- the one file at ``rev`` that
    ``owns`` recognizes as this audit's. ``None`` when there is neither;
    several refuse, for none can be said to be the one."""
    content = blob(root, rev, rel)
    if content is not None:
        return rel, content
    if rev is None:
        return None
    found: dict[str, bytes] = {}
    for path in paths_mentioning(root, rev, needle):
        data = blob(root, rev, path)
        if data is not None and owns(data):
            found[path] = data
    if len(found) > 1:
        shown = ", ".join(f"'{path}'" for path in sorted(found))
        raise Refusal(
            f"'{rel}' is not at {side} ({rev}), and {shown} there each belong "
            "to this audit -- --resolve cannot tell which one that branch "
            "contributes; write the pair with the ordinary --records write. "
            f"{_NOTHING}",
            block,
            [rel, *sorted(found)],
        )
    return next(iter(found.items()), None)


def _record_format_envelope(blob: bytes) -> dict[str, Any] | None:
    """``blob`` parsed, when it is a record-format envelope of keyed checks."""
    try:
        doc = json.loads(blob.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    attestation = doc.get("attestation") if isinstance(doc, dict) else None
    checks = attestation.get("checks") if isinstance(attestation, dict) else None
    if (
        isinstance(doc, dict)
        and doc.get("kind") == RECORDS_ENVELOPE_KIND
        and isinstance(checks, list)
        and all(
            isinstance(check, dict) and isinstance(check.get("id"), str)
            for check in checks
        )
    ):
        return doc
    return None


def _side_envelope(
    data: bytes,
    side: str,
    rev: str | None,
    rel: str,
    audit: tuple[str, str | None],
    block: dict,
) -> tuple[dict[str, Any], str]:
    """Validate the envelope against the inventory and records path of its commit."""
    doc = _record_format_envelope(data)
    if doc is None:
        raise Refusal(
            f"the envelope '{rel}' at {side} ({rev}) is not a record-format "
            "envelope -- --resolve reconciles keyed judgments; write the pair "
            f"with the ordinary --records write. {_NOTHING}",
            block,
            [rel],
        )
    bound = _bound_audit(doc)
    inventory, records = audit
    if bound is None or bound[0] != inventory or records not in (None, bound[1]):
        theirs = (
            "names no usable inventory and records file"
            if bound is None
            else f"records the audit of '{bound[0]}' with records '{bound[1]}'"
        )
        raise Refusal(
            f"the envelope '{rel}' at {side} ({rev}) {theirs}, not of "
            f"'{audit[0]}' with records '{audit[1]}' -- conflicting audit "
            "ownership; write the pair with the ordinary --records write. "
            f"{_NOTHING}",
            block,
            [rel, *(bound or ()), inventory, *([records] if records else [])],
        )
    return doc, bound[1]


def _bound_audit(envelope: Mapping[str, Any]) -> tuple[str, str] | None:
    """The ``(inventory, records)`` paths a record-format ``envelope`` binds,
    ``None`` when its declarations do not hold together."""
    try:
        records = declared_records(envelope)
    except ValueError:
        return None
    inventory = envelope.get("source")
    if records is None or not isinstance(inventory, str):
        return None
    pinned = envelope["provenance"]["input"].get("path")
    if pinned != {"path": inventory, "scope": "repo"}:
        return None
    return inventory, records


def _side_lines(
    data: bytes, side: str, rev: str | None, rel: str, inventory: str, block: dict
) -> list[dict[str, Any]]:
    """Read a commit's records and verify they belong to this inventory."""
    text = data.decode("utf-8", "surrogateescape")
    lines = parse_records(text)
    if lines is None:
        raise Refusal(
            f"the records file '{rel}' at {side} ({rev}) is not a records "
            "file -- --resolve reads both branches' pins; write the pair "
            f"with the ordinary --records write. {_NOTHING}",
            block,
            [rel],
        )
    owner = records_owner(text)
    if owner != inventory:
        raise Refusal(
            f"the records file '{rel}' at {side} ({rev}) holds the pins of "
            f"the audit of '{owner}', not of '{inventory}' -- conflicting "
            "audit ownership; delete the stale records file, then write the "
            f"pair with the ordinary --records write. {_NOTHING}",
            block,
            [rel, str(owner), inventory],
        )
    return lines


def _side_evidence(
    side: str,
    rev: str | None,
    records: tuple[str, bytes] | None,
    envelope: tuple[str, bytes] | None,
    inventory: str,
    item: int,
    block: dict,
) -> ParentEvidence:
    if envelope is None:
        if records is None:
            return ParentEvidence({}, {})
        raise Refusal(
            f"the records file '{records[0]}' at {side} ({rev}) has no matching "
            f"envelope for '{inventory}'. {_NOTHING}",
            block,
            [records[0], inventory],
        )
    envelope_path, data = envelope
    doc, declared = _side_envelope(
        data,
        side,
        rev,
        envelope_path,
        (inventory, records[0] if records else None),
        block,
    )
    if doc.get("t1_item") != item:
        raise Refusal(
            f"the envelope '{envelope_path}' at {side} ({rev}) is for a different "
            f"signoff item than item {item}. {_NOTHING}",
            block,
            [envelope_path],
        )
    if records is None:
        raise Refusal(
            f"the envelope '{envelope_path}' at {side} ({rev}) declares missing "
            f"records file '{declared}'. {_NOTHING}",
            block,
            [envelope_path, declared],
        )
    lines = _side_lines(records[1], side, rev, declared, inventory, block)
    mismatches = _uncovered(doc, lines)
    if mismatches:
        raise Refusal(
            f"the records in '{declared}' at {side} ({rev}) do not match "
            f"attestation.covered in '{envelope_path}'. {_NOTHING}",
            block,
            [declared, envelope_path],
        )
    return ParentEvidence(
        {_unique_key(line): line for line in lines},
        {check["id"]: check for check in doc["attestation"]["checks"]},
    )


def parent_evidence(
    root: str, sides: MergeSides, rel: str, fresh: Mapping[str, Any], block: dict
) -> tuple[ParentEvidence, ParentEvidence, ParentEvidence]:
    """Load the evidence pairs of the merge base, ours and theirs, in order.

    Each commit can use different artifact paths. An incomplete or mismatched
    pair refuses before either half is used to infer a branch's changes.
    """
    inventory = fresh["source"]
    item = fresh["t1_item"]
    records_rel = fresh["provenance"]["input"]["records"]["path"]
    aliases = functools.cache(lambda: inventory_names(root, sides, inventory))

    def owns_records(data: bytes) -> bool:
        return records_owner(data.decode("utf-8", "surrogateescape")) in aliases()

    def owns_envelope(data: bytes) -> bool:
        doc = _record_format_envelope(data)
        if doc is None or doc.get("t1_item") != item:
            return False
        source = doc.get("source")
        return isinstance(source, str) and source in aliases()

    def read(side: str, rev: str | None) -> ParentEvidence:
        records = contribution(
            root, rev, records_rel, '"inventory"', owns_records, side, block
        )
        envelope = contribution(
            root, rev, rel, RECORDS_ENVELOPE_KIND, owns_envelope, side, block
        )
        return _side_evidence(side, rev, records, envelope, inventory, item, block)

    return (
        read("the merge base", sides.base),
        read("ours", sides.ours),
        read("theirs", sides.theirs),
    )


#: How a run obtained a command's outcome (a ledger result, an earlier run's),
#: not what was judged: two runs of one audit may differ here.
_RUN_PROVENANCE = frozenset({"ledger_sourced", "carried"})


def _differing(attested: Mapping[str, Any], fresh: Mapping[str, Any]) -> list[str]:
    """The fields two entries of one judgment disagree on."""
    return sorted(
        key
        for key in (attested.keys() | fresh.keys()) - _RUN_PROVENANCE
        if json.dumps(attested.get(key), sort_keys=True)
        != json.dumps(fresh.get(key), sort_keys=True)
    )


def _same_judgment(
    first: Mapping[str, Any] | None, second: Mapping[str, Any] | None
) -> bool:
    if first is None or second is None:
        return first is second
    return not _differing(first, second)


def reconcile_judgments(
    parents: tuple[ParentEvidence, ParentEvidence, ParentEvidence],
    fresh: Mapping[str, Any],
    block: dict,
) -> None:
    """Fill ``block["judgments"]`` from the three envelopes and the fresh
    result, refusing an id judged differently on both sides and a judgment
    a branch attested that the resolved inventory and the current checks no
    longer produce, or now produce with other fields."""
    base, ours, theirs = (parent.judgments for parent in parents)
    merged, clashes = three_way(base, ours, theirs, _same_judgment)
    judged = block["judgments"]
    judged["incompatible"] = [
        {
            "id": key,
            "base": base.get(key),
            "ours": ours.get(key),
            "theirs": theirs.get(key),
        }
        for key in clashes
    ]
    clash_set = set(clashes)
    for key in sorted(merged):
        if key in clash_set:
            continue
        stands = merged[key]
        if stands is None:
            judged["removed"].append(key)
        elif _same_judgment(ours.get(key), theirs.get(key)):
            judged["shared"].append(key)
        elif _same_judgment(stands, ours.get(key)):
            judged["from_ours"].append(key)
        else:
            judged["from_theirs"].append(key)
    produced = {check["id"]: check for check in fresh["attestation"]["checks"]}
    surviving = {key: entry for key, entry in merged.items() if entry is not None}
    judged["missing"] = [key for key in surviving if key not in produced]
    judged["altered"] = [
        {"id": key, "attested": entry, "resolved": produced[key]}
        for key, entry in surviving.items()
        if key in produced and _differing(entry, produced[key])
    ]
    judged["new"] = sorted(key for key in produced if merged.get(key) is None)
    if clashes:
        shown = ", ".join(f"'{key}'" for key in clashes)
        raise Refusal(
            f"both branches judged {shown} differently -- settle which "
            "audit that is in the inventory and, having reviewed both "
            "entries, write the pair with the ordinary --records write. "
            f"{_NOTHING}",
            block,
            list(clashes),
        )
    if judged["altered"]:
        shown = "; ".join(
            f"'{entry['id']}' (attested on "
            f"{_attested_by(entry['id'], ours, theirs)}, differs in "
            f"{', '.join(_differing(entry['attested'], entry['resolved']))})"
            for entry in judged["altered"]
        )
        raise Refusal(
            f"the merge resolution changed {shown}: the resolved inventory and "
            "the current checks do not reproduce what was attested -- restore "
            "the attested declaration, or settle it deliberately with the "
            f"ordinary --records write. {_NOTHING}",
            block,
            [entry["id"] for entry in judged["altered"]],
        )
    if judged["missing"]:
        shown = ", ".join(
            f"'{key}' (attested on {_attested_by(key, ours, theirs)})"
            for key in judged["missing"]
        )
        raise Refusal(
            f"the merge resolution dropped {shown}: a branch attested it, "
            "but the resolved inventory and the current checks produce no "
            "such judgment -- restore its declaration in the inventory, or "
            f"settle it deliberately with the ordinary --records write. {_NOTHING}",
            block,
            judged["missing"],
        )


def _attested_by(key: Any, ours: Mapping[Any, Any], theirs: Mapping[Any, Any]) -> str:
    sides = [
        side for side, entries in (("ours", ours), ("theirs", theirs)) if key in entries
    ]
    return "both sides" if len(sides) == 2 else sides[0]
