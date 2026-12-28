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

from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import quote

from .signoff_attest_resolve_git import _NOTHING
from .signoff_attest_resolve_merge import (
    MemberLines,
    ParentEvidence,
    Refusal,
    _attested_by,
    three_way,
)
from .signoff_git_source import git_scoped, member_label
from .signoff_records import _unique_key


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


def _classify(
    base: MemberLines, ours: MemberLines, theirs: MemberLines, fresh: MemberLines
) -> dict:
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
        # A restored member still derives its rule from the parent that kept it.
        attested = stands or o or t
        if stands is not None and key not in fresh:
            members["missing"].append(sides)
        elif key in clash_set:
            members["changed_on_both_sides"].append(sides)
        elif (
            attested is not None
            and key in fresh
            and _rule_changes(attested, fresh[key])
        ):
            members["altered"].append(
                {"path": path, "attested": attested, "resolved": fresh[key]}
            )
        elif stands is None:
            if key not in fresh:
                side = "both" if o is None and t is None else None
                side = side or ("theirs" if o is not None else "ours")
                one.append({"path": path, "side": side, "change": "removed"})
        elif o == t:
            members["same_on_both"] += 1
        else:
            side = "theirs" if o == b else "ours"
            change = "added" if b is None else "renewed"
            one.append({"path": path, "side": side, "change": change})
    return members


def _selector(path: Any) -> str:
    """Keep scope and field boundaries even when two locators print alike."""
    if not git_scoped(path):
        return f"./{path}"
    repo = quote(path["repo"])
    name = quote(path["path"])
    return f"git://{repo}@{path['commit'].lower()}:{name}"


def _accept(
    members: Mapping[str, Any], known: MemberLines, accept: Sequence[str], block: dict
) -> None:
    """Resolve each spelling to one record identity before granting any decision."""
    decisions = [
        *members["changed_on_both_sides"],
        *members["missing"],
        *members["altered"],
    ]
    gated = {_unique_key(entry): entry for entry in decisions}
    names: dict[str, set[tuple[Any, ...]]] = defaultdict(set)
    for key, line in known.items():
        path = line["path"]
        names[member_label(path)].add(key)
        names[_selector(path)].add(key)
    for entry in decisions:
        entry["accepted"] = False
        if len(names[member_label(entry["path"])]) > 1:
            entry["selector"] = _selector(entry["path"])

    unused = []
    for value in accept:
        matches = names[value]
        if len(matches) > 1:
            choices = sorted(_selector(known[key]["path"]) for key in matches)
            flags = " or ".join(f"--accept-member {choice}" for choice in choices)
            raise Refusal(
                f"--accept-member '{value}' is ambiguous. Select each member "
                f"separately with {flags}. {_NOTHING}",
                block,
                [value, *choices],
            )
        selected = next(iter(matches)) if matches else None
        if selected is None or selected not in gated:
            unused.append(value)
        else:
            gated[selected]["accepted"] = True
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
    flags = [
        f"--accept-member {entry.get('selector', member_label(entry['path']))}"
        for entry in refused
    ]
    return refused, names, " ".join(flags)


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
    members: Mapping[str, Any], ours: MemberLines, theirs: MemberLines, block: dict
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
    parents: tuple[ParentEvidence, ParentEvidence, ParentEvidence],
    records: Mapping[str, Any],
    accept: Sequence[str],
    block: dict,
) -> None:
    """Fill ``block["members"]`` from the three records files and ``records``,
    the freshly derived ``{path, lines}``, refusing a member both branches
    changed, or one the resolution dropped or re-ruled, that the user has not
    accepted."""
    base, ours, theirs = (parent.members for parent in parents)
    fresh = {_unique_key(line): line for line in records["lines"]}
    block["members"] = members = _classify(base, ours, theirs, fresh)
    _accept(members, base | ours | theirs | fresh, accept, block)
    _refuse_changed_on_both(members, block)
    _refuse_missing(members, ours, theirs, block)
    _refuse_altered(members, block)
