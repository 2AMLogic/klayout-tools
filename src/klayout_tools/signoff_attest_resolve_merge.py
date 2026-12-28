"""The three-way reconciliation behind ``--resolve`` (issue #5946).

Both branches' artifacts and their merge base are merged by key -- records
lines by member, judgment checks by ``id`` -- and the result is held against
the pair re-derived from the merged tree. Identical entries stand once; a
change on one side stands; a change on both sides is a member the user must
accept (its merged bytes match neither attested pin) or a judgment the user
must settle. A judgment a branch made that the resolved inventory no longer
produces is refused too: a resolution must not drop an audit unawares. Every
refusal is a :class:`Refusal`, raised before anything is written.

Git facts come from :mod:`.signoff_attest_resolve_git`; the entry point,
which turns a refusal into the CLI's error envelope, is
:mod:`.signoff_attest_resolve`.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from .signoff_attest_resolve_git import _NOTHING, MergeSides, blob
from .signoff_base import RECORDS_ENVELOPE_KIND
from .signoff_git_source import member_label
from .signoff_records import _unique_key, parse_records, records_owner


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
    base: Mapping[Any, Any], ours: Mapping[Any, Any], theirs: Mapping[Any, Any]
) -> tuple[dict[Any, Any], list[Any]]:
    """``(merged, clashes)`` over every key either side has: the entry that
    stands -- ``None`` where both branches dropped it -- and the keys whose
    two changes disagree (neither side kept the base entry)."""
    merged: dict[Any, Any] = {}
    clashes: list[Any] = []
    for key in sorted(base.keys() | ours.keys() | theirs.keys()):
        b, o, t = base.get(key), ours.get(key), theirs.get(key)
        if o == t:
            merged[key] = o
        elif o == b:
            merged[key] = t
        elif t == b:
            merged[key] = o
        else:
            clashes.append(key)
            merged[key] = None
    return merged, clashes


def side_members(
    blob: bytes | None,
    side: str,
    rev: str | None,
    rel: str,
    inventory: str,
    block: dict,
) -> dict[tuple[Any, ...], dict[str, Any]]:
    """One side's records lines by member, ``{}`` where that side has no
    records file. A file that is no records file, or holds another audit's
    pins, refuses: the ownership is in conflict."""
    if blob is None:
        return {}
    text = blob.decode("utf-8", "surrogateescape")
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
    return {_unique_key(line): line for line in lines}


def side_judgments(
    blob: bytes | None, side: str, rev: str | None, rel: str, block: dict
) -> dict[str, dict[str, Any]]:
    """One side's judgment checks by ``id``, ``{}`` where that side has no
    envelope. Anything but a record-format envelope refuses."""
    if blob is None:
        return {}
    try:
        doc = json.loads(blob.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        doc = None
    attestation = doc.get("attestation") if isinstance(doc, dict) else None
    checks = attestation.get("checks") if isinstance(attestation, dict) else None
    if not (
        isinstance(doc, dict)
        and doc.get("kind") == RECORDS_ENVELOPE_KIND
        and isinstance(checks, list)
        and all(
            isinstance(check, dict) and isinstance(check.get("id"), str)
            for check in checks
        )
    ):
        raise Refusal(
            f"the envelope '{rel}' at {side} ({rev}) is not a record-format "
            "envelope -- --resolve reconciles keyed judgments; write the pair "
            f"with the ordinary --records write. {_NOTHING}",
            block,
            [rel],
        )
    return {check["id"]: check for check in checks}


def _pin(line: Mapping[str, Any] | None) -> str:
    if line is None:
        return "no line"
    if "sha256" not in line:
        return str(line.get("attest", "presence"))
    return f"sha256 {line['sha256'][:12]}"


def _standing(*lines: dict[str, Any] | None) -> dict[str, Any]:
    """The first of ``lines`` that exists: a member some side has."""
    for line in lines:
        if line is not None:
            return line
    raise AssertionError("no side has this member")  # pragma: no cover


def reconcile_members(
    root: str,
    sides: MergeSides,
    rel: str,
    inventory: str,
    accept: Sequence[str],
    block: dict,
) -> None:
    """Fill ``block["members"]`` from the three records files, refusing a
    member both branches changed whose pin the user has not accepted."""
    base = side_members(
        blob(root, sides.base, rel), "the merge base", sides.base, rel, inventory, block
    )
    ours = side_members(
        blob(root, sides.ours, rel), "ours", sides.ours, rel, inventory, block
    )
    theirs = side_members(
        blob(root, sides.theirs, rel), "theirs", sides.theirs, rel, inventory, block
    )
    merged, clashes = three_way(base, ours, theirs)
    both: list[dict[str, Any]] = []
    one: list[dict[str, Any]] = []
    same = 0
    clash_set = set(clashes)
    for key in sorted(merged):
        b, o, t = base.get(key), ours.get(key), theirs.get(key)
        path = _standing(o, t, b)["path"]
        if key in clash_set:
            both.append({"path": path, "base": b, "ours": o, "theirs": t})
        elif merged[key] is None:
            side = (
                "both"
                if o is None and t is None
                else ("theirs" if o is not None else "ours")
            )
            one.append({"path": path, "side": side, "change": "removed"})
        elif o == t:
            same += 1
        else:
            one.append(
                {
                    "path": path,
                    "side": "theirs" if o == b else "ours",
                    "change": "added" if b is None else "renewed",
                }
            )
    taken: set[str] = set()
    for entry in both:
        label = member_label(entry["path"])
        entry["accepted"] = any(value in (label, entry["path"]) for value in accept)
        taken.update(value for value in accept if value in (label, entry["path"]))
    block["members"] = {
        "changed_on_both_sides": both,
        "changed_on_one_side": one,
        "same_on_both": same,
    }
    unused = [value for value in accept if value not in taken]
    if unused:
        shown = ", ".join(f"--accept-member '{value}'" for value in unused)
        known = ", ".join(member_label(entry["path"]) for entry in both)
        raise Refusal(
            f"{shown}: neither branch changed that member on both sides, "
            "so there is nothing to accept"
            + (f" (changed on both sides: {known})" if known else "")
            + f". {_NOTHING}",
            block,
            [*accept, *(member_label(entry["path"]) for entry in both)],
        )
    refused = [entry for entry in both if not entry["accepted"]]
    if refused:
        names = [member_label(entry["path"]) for entry in refused]
        shown = "; ".join(
            f"'{member_label(entry['path'])}' (ours {_pin(entry['ours'])}, "
            f"theirs {_pin(entry['theirs'])})"
            for entry in refused
        )
        flags = " ".join(f"--accept-member {name}" for name in names)
        raise Refusal(
            f"both branches changed the pin of {shown} -- the merged file "
            "hashes to neither; review it, then pass "
            f"{flags} to pin its merged bytes. {_NOTHING}",
            block,
            names,
        )


def reconcile_judgments(
    root: str, sides: MergeSides, rel: str, fresh: Mapping[str, Any], block: dict
) -> None:
    """Fill ``block["judgments"]`` from the three envelopes and the fresh
    result, refusing an id judged differently on both sides and a judgment
    the resolved inventory and the current checks no longer produce."""
    base = side_judgments(
        blob(root, sides.base, rel), "the merge base", sides.base, rel, block
    )
    ours = side_judgments(blob(root, sides.ours, rel), "ours", sides.ours, rel, block)
    theirs = side_judgments(
        blob(root, sides.theirs, rel), "theirs", sides.theirs, rel, block
    )
    merged, clashes = three_way(base, ours, theirs)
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
        elif ours.get(key) == theirs.get(key):
            judged["shared"].append(key)
        elif stands == ours.get(key):
            judged["from_ours"].append(key)
        else:
            judged["from_theirs"].append(key)
    fresh_ids = {check["id"] for check in fresh["attestation"]["checks"]}
    judged["missing"] = [
        key
        for key, stands in merged.items()
        if stands is not None and key not in fresh_ids and key not in clashes
    ]
    judged["new"] = sorted(key for key in fresh_ids if merged.get(key) is None)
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


def _attested_by(key: str, ours: Mapping[str, Any], theirs: Mapping[str, Any]) -> str:
    sides = [
        side for side, entries in (("ours", ours), ("theirs", theirs)) if key in entries
    ]
    return "both sides" if len(sides) == 2 else sides[0]
