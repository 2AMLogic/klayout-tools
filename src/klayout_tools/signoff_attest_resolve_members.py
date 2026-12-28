"""The member side of ``--resolve`` (issue #5946): the records files of both
branches and their merge base, merged by member and held against the lines
re-derived from the merged tree.

As with judgments (:mod:`.signoff_attest_resolve_merge`), what the branches
attested is compared with what the resolution now produces. A member a branch
removed may go. One the resolution drops on its own, or attests under another
role or hashing rule, weakens the audit in a way no later ``--check`` can see
(the pair is self-consistent), so it needs ``--accept-member`` like a member
both branches changed. A digest alone may differ: pins are re-derived.
"""

from __future__ import annotations

import functools
from collections.abc import Mapping, Sequence
from typing import Any

from .signoff_attest_resolve_git import _NOTHING, MergeSides
from .signoff_attest_resolve_merge import (
    Refusal,
    _attested_by,
    contribution,
    inventory_names,
    three_way,
)
from .signoff_git_source import member_label
from .signoff_records import _unique_key, parse_records, records_owner

_Lines = dict[tuple[Any, ...], dict[str, Any]]


def side_members(
    blob: bytes | None,
    side: str,
    rev: str | None,
    rel: str,
    inventory: str,
    block: dict,
) -> _Lines:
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


def _rule_changes(attested: Mapping[str, Any], fresh: Mapping[str, Any]) -> list[str]:
    """The fields, other than the digest, two lines of one member disagree
    on: its roles and how it is hashed."""
    return sorted(
        key
        for key in (attested.keys() | fresh.keys()) - {"path", "sha256"}
        if attested.get(key) != fresh.get(key)
    )


def _classify(base: _Lines, ours: _Lines, theirs: _Lines, fresh: _Lines) -> dict:
    """``block["members"]``: each member of either side in at most one place.
    ``changed_on_one_side`` describes only what the written pair holds, so a
    removal the resolution undid is not listed."""
    merged, clashes = three_way(base, ours, theirs)
    clash_set = set(clashes)
    members: dict[str, Any] = {
        "changed_on_both_sides": [],
        "changed_on_one_side": [],
        "same_on_both": 0,
        "missing": [],
        "altered": [],
    }
    one = members["changed_on_one_side"]
    for key in sorted(merged):
        b, o, t = base.get(key), ours.get(key), theirs.get(key)
        path = _standing(o, t, b)["path"]
        sides = {"path": path, "base": b, "ours": o, "theirs": t}
        # What the branches leave standing; a clash neither side removed
        # stands too.
        stands = (o and t) if key in clash_set else merged[key]
        if stands is not None and key not in fresh:
            members["missing"].append(sides)
        elif key in clash_set:
            members["changed_on_both_sides"].append(sides)
        elif stands is None:
            if key not in fresh:
                side = "both" if o is None and t is None else None
                side = side or ("theirs" if o is not None else "ours")
                one.append({"path": path, "side": side, "change": "removed"})
        elif _rule_changes(stands, fresh[key]):
            members["altered"].append(
                {"path": path, "attested": stands, "resolved": fresh[key]}
            )
        elif o == t:
            members["same_on_both"] += 1
        else:
            side = "theirs" if o == b else "ours"
            change = "added" if b is None else "renewed"
            one.append({"path": path, "side": side, "change": change})
    return members


def _accept(members: Mapping[str, Any], accept: Sequence[str], block: dict) -> None:
    """Mark each member needing a decision ``accepted`` or not; refuse an
    acceptance that names none of them."""
    gated = [
        *members["changed_on_both_sides"],
        *members["missing"],
        *members["altered"],
    ]
    taken: set[str] = set()
    for entry in gated:
        label = member_label(entry["path"])
        matched = [value for value in accept if value in (label, entry["path"])]
        entry["accepted"] = bool(matched)
        taken.update(matched)
    unused = [value for value in accept if value not in taken]
    if not unused:
        return
    shown = ", ".join(f"--accept-member '{value}'" for value in unused)
    both = [member_label(e["path"]) for e in members["changed_on_both_sides"]]
    own = [member_label(e["path"]) for e in (*members["missing"], *members["altered"])]
    raise Refusal(
        f"{shown}: neither branch changed that member on both sides and the "
        "resolution keeps it as attested, so there is nothing to accept"
        + (f" (changed on both sides: {', '.join(both)})" if both else "")
        + (f" (dropped or re-ruled by the resolution: {', '.join(own)})" if own else "")
        + f". {_NOTHING}",
        block,
        [*accept, *both, *own],
    )


def _unaccepted(members: Mapping[str, Any], kind: str) -> tuple[list, list[str], str]:
    """The entries of ``members[kind]`` still to accept, their names and the
    flags that would accept them."""
    refused = [entry for entry in members[kind] if not entry["accepted"]]
    names = [member_label(entry["path"]) for entry in refused]
    return refused, names, " ".join(f"--accept-member {name}" for name in names)


def _refuse_changed_on_both(members: Mapping[str, Any], block: dict) -> None:
    refused, names, flags = _unaccepted(members, "changed_on_both_sides")
    if not refused:
        return
    shown = "; ".join(
        f"'{name}' (ours {_pin(entry['ours'])}, theirs {_pin(entry['theirs'])})"
        for name, entry in zip(names, refused, strict=True)
    )
    raise Refusal(
        f"both branches changed the pin of {shown} -- the merged file "
        "hashes to neither; review it, then pass "
        f"{flags} to pin its merged bytes. {_NOTHING}",
        block,
        names,
    )


def _refuse_missing(
    members: Mapping[str, Any], ours: _Lines, theirs: _Lines, block: dict
) -> None:
    refused, names, flags = _unaccepted(members, "missing")
    if not refused:
        return
    shown = ", ".join(
        f"'{name}' (attested on "
        f"{_attested_by(_unique_key(_standing(e['ours'], e['theirs'])), ours, theirs)})"
        for name, e in zip(names, refused, strict=True)
    )
    raise Refusal(
        f"the merge resolution dropped {shown}: neither branch's records "
        "removed it, but the resolved tree and inventory no longer cover it "
        "-- restore it, or review the removal and pass "
        f"{flags} to attest without it. {_NOTHING}",
        block,
        names,
    )


def _refuse_altered(members: Mapping[str, Any], block: dict) -> None:
    refused, names, flags = _unaccepted(members, "altered")
    if not refused:
        return
    shown = "; ".join(
        f"'{name}' (differs in "
        f"{', '.join(_rule_changes(entry['attested'], entry['resolved']))})"
        for name, entry in zip(names, refused, strict=True)
    )
    raise Refusal(
        f"the merge resolution changed how {shown} is attested -- restore the "
        "attested declaration, or review the change and pass "
        f"{flags} to accept it. {_NOTHING}",
        block,
        names,
    )


def reconcile_members(
    root: str,
    sides: MergeSides,
    records: Mapping[str, Any],
    inventory: str,
    accept: Sequence[str],
    block: dict,
) -> None:
    """Fill ``block["members"]`` from the three records files and ``records``,
    the freshly derived ``{path, lines}``, refusing a member both branches
    changed, or one the resolution dropped or re-ruled, that the user has not
    accepted."""
    rel = records["path"]
    # Asked only when a side has no file at ``rel``.
    aliases = functools.cache(lambda: inventory_names(root, sides, inventory))

    def owns(data: bytes) -> bool:
        return records_owner(data.decode("utf-8", "surrogateescape")) in aliases()

    def read(side: str, rev: str | None) -> _Lines:
        data = contribution(root, rev, rel, '"inventory"', owns, side, block)
        return side_members(data, side, rev, rel, inventory, block)

    base = read("the merge base", sides.base)
    ours = read("ours", sides.ours)
    theirs = read("theirs", sides.theirs)
    fresh = {_unique_key(line): line for line in records["lines"]}
    block["members"] = members = _classify(base, ours, theirs, fresh)
    _accept(members, accept, block)
    _refuse_changed_on_both(members, block)
    _refuse_missing(members, ours, theirs, block)
    _refuse_altered(members, block)
