"""``klt signoff --attest ... --records FILE -o ENVELOPE --resolve`` (issue #5946).

A git merge can leave a record-format pair unmerged: both branches
re-attested, so two PRs that renewed the same member's line, or added
members at one sorted position, conflict in the records file, and two PRs
that each added an audit command conflict in the judgment envelope. An
ordinary ``--records`` write regenerates the pair from the merged tree, but
cannot say which member both branches changed, and reconciles nothing.

``--resolve`` is that write with a reconciliation held in front of it. The
pair itself is re-derived -- coverage and pins by the normal attestation
rules over the resolved tree and index, never copied from a parent -- and
the result is held against the two branches git is merging:

* **Members.** A line one branch renewed or added stands; its pin is
  whatever the merged tree hashes to. A member both branches changed, whose
  pins disagree, is named and refused until the user accepts the merged
  bytes with ``--accept-member PATH``: git may have merged the source
  cleanly, yet the merged file matches neither attested byte string. A
  member a branch legitimately removed disappears.
* **Judgments.** The non-``present`` checks are merged three ways by ``id``:
  identical entries once, one side's change kept, both sides' additions
  kept. The same ``id`` judged differently on both sides, or a judgment a
  branch made that the resolved inventory and the current checks no longer
  produce, or now produce with other fields, is named and refused -- a
  resolution must not drop or reword an audit unawares.

Every refusal exits ``1`` with both artifacts as they were, so nothing here
runs after a write: this audit's inventory and covered files must be resolved
(first, before any check runs), then the pair is attested, reconciled and
only then published. With no merge in progress nothing is reconciled, and a
current pair is left byte for byte. Git facts are
:mod:`.signoff_attest_resolve_git`, the three-way merge
:mod:`.signoff_attest_resolve_merge`; the attestation itself is
:mod:`.signoff_attest`.
"""

from __future__ import annotations

import fnmatch
import posixpath
from collections.abc import Mapping, Sequence
from typing import Any

from .signoff_attest import _read_inventory
from .signoff_attest_glob import _validated_pattern
from .signoff_attest_resolve_git import (
    _NOTHING,
    merge_sides,
    relative,
    repo_root,
    unmerged_paths,
)
from .signoff_attest_resolve_merge import (
    Refusal,
    reconcile_judgments,
    reconcile_members,
)
from .signoff_git_source import member_label
from .signoff_records import committed_view


def input_problem(
    inventory: str, records_file: str, output: str
) -> tuple[str, list[str]] | None:
    """Why ``--resolve`` cannot attest this tree yet, with the paths it
    names, else ``None``: an input of this audit -- its inventory, or a file
    the inventory names or globs -- still unmerged. An unmerged input would
    be attested with its conflict markers in it, so this is asked before any
    check runs, whatever state the artifacts themselves are in. A conflict
    this audit does not read (another audit's pair) does not hold it up."""
    root = repo_root(inventory)
    if root is None:
        return None  # The attestation refuses an inventory outside a repository.
    artifacts = {relative(records_file, root), relative(output, root)}
    unmerged = [path for path in unmerged_paths(root) if path not in artifacts]
    own = relative(inventory, root)
    if own in unmerged:  # Unreadable until resolved, so it is all there is.
        unresolved = [own]
    elif unmerged:
        unresolved = _named_by(_read_inventory(inventory)[0], unmerged)
    else:
        unresolved = []
    if not unresolved:
        return None
    shown = ", ".join(f"'{path}'" for path in unresolved)
    return (
        "--resolve needs this audit's inputs resolved; still unmerged: "
        f"{shown} -- resolve and git add the inventory and every covered file "
        f"first, then retry. {_NOTHING}",
        unresolved,
    )


def _named_by(inventory: Mapping[str, Any], paths: Sequence[str]) -> list[str]:
    """Those of ``paths`` the inventory names -- as a literal path, a command
    argument (from the repository root or the command's ``cwd``) or a match
    of one of its globs. Read off the raw document, whatever key holds it:
    the attestation validates it afterwards."""
    names: set[str] = set()
    patterns: set[str] = set()

    def walk(node: Any, cwd: str) -> None:
        if isinstance(node, Mapping):
            if set(node) == {"glob"}:
                patterns.add(_validated_pattern(node["glob"], "glob"))
                return
            if isinstance(node.get("cwd"), str):
                cwd = node["cwd"]
            for key, value in node.items():
                walk(key, cwd)
                walk(value, cwd)
        elif isinstance(node, list):
            for value in node:
                walk(value, cwd)
        elif isinstance(node, str):
            for text in (node, node.partition("=")[2]):  # ``--flag=path`` too
                names.add(posixpath.normpath(text))
                names.add(posixpath.normpath(posixpath.join(cwd, text)))

    walk(inventory, ".")
    return [
        path
        for path in paths
        if path in names or any(fnmatch.fnmatchcase(path, each) for each in patterns)
    ]


def _no_merge(result: dict[str, Any], accept: Sequence[str]) -> Refusal | None:
    """Outside a merge nothing is reconciled: an acceptance has nothing to
    accept, and the pair is simply regenerated."""
    if accept:
        shown = ", ".join(f"--accept-member '{value}'" for value in accept)
        return Refusal(
            f"{shown}: no merge is in progress, so there is nothing to "
            f"accept -- --resolve found no MERGE_HEAD. {_NOTHING}",
            {"merge": None},
            list(accept),
        )
    result["resolve"] = {"merge": None}
    return None


def attach_resolve(
    args: Any, result: dict[str, Any], inventory: str, output: str
) -> Refusal | None:
    """Reconcile a passing live record-format ``result`` with the merge in
    progress around it: set ``result["resolve"]`` -- live only, never
    committed -- or return why nothing may be written. The caller publishes
    only on ``None``."""
    root = repo_root(inventory)
    accept = list(getattr(args, "accept_member", None) or [])
    if root is None or (sides := merge_sides(root)) is None:
        return _no_merge(result, accept)
    block: dict[str, Any] = {
        "merge": {"ours": sides.ours, "theirs": sides.theirs, "base": sides.base},
        "members": {},
        "judgments": {
            "shared": [],
            "from_ours": [],
            "from_theirs": [],
            "removed": [],
            "new": [],
            "altered": [],
            "incompatible": [],
            "missing": [],
        },
    }
    try:
        reconcile_members(
            root, sides, result["records"]["path"], result["source"], accept, block
        )
        reconcile_judgments(
            root, sides, relative(output, root), committed_view(result), block
        )
    except Refusal as refusal:
        return refusal
    result["resolve"] = block
    return None


def records_conflicted(
    result: Mapping[str, Any], inventory: str, records_file: str
) -> bool:
    """Whether a reconciled ``result`` replaces a records file git left
    unmerged. Both branches' copies are then verified to be this audit's
    (:func:`.signoff_attest_resolve_merge.reconcile_members`), which the
    conflicted file itself may no longer say."""
    root = repo_root(inventory)
    if root is None or result["resolve"]["merge"] is None:
        return False
    return relative(records_file, root) in unmerged_paths(root)


def resolve_lines(result: Mapping[str, Any]) -> list[str]:
    """The ``--format text`` lines of a live result's ``resolve`` block:
    what was reconciled, and what to stage."""
    block = result.get("resolve")
    if not isinstance(block, Mapping):
        return []
    merge = block["merge"]
    if merge is None:
        return ["resolve: no merge in progress -- nothing to reconcile"]
    base = merge["base"] or "none"
    lines = [
        f"resolve: merging {merge['theirs'][:7]} into {merge['ours'][:7]} "
        f"(base {base[:7]})"
    ]
    members = block["members"]
    for entry in members["changed_on_both_sides"]:
        lines.append(
            "  member changed on both sides, merged bytes accepted: "
            f"{member_label(entry['path'])}"
        )
    for entry in members["changed_on_one_side"]:
        lines.append(
            f"  member {entry['change']} on {entry['side']}: "
            f"{member_label(entry['path'])}"
        )
    judged = block["judgments"]
    lines.append(
        f"  judgments: {len(judged['shared'])} shared, "
        f"{len(judged['from_ours'])} from ours, "
        f"{len(judged['from_theirs'])} from theirs, "
        f"{len(judged['new'])} new in the resolution"
    )
    lines.append("  stage the records file and the envelope to record the resolution")
    return lines


def add_resolve_argument(parser: Any) -> None:
    """Register ``--resolve`` and ``--accept-member`` on the ``klt signoff``
    parser (issue #5946)."""
    parser.add_argument(
        "--resolve",
        action="store_true",
        help=(
            "with --records and --output (issue #5946): after a git merge "
            "leaves the records file or the judgment envelope conflicted, "
            "regenerate the pair from the resolved tree and reconcile it "
            "with both branches (HEAD, MERGE_HEAD and their merge base). A "
            "member both branches changed is named and refused until you "
            "pass --accept-member; an audit judged differently on both "
            "sides, or dropped or changed by the resolution, is named and "
            "refused. This audit's inventory and the files it names must be "
            "resolved first. "
            "Exit 1 and nothing written on a refusal; a current pair is "
            "left byte for byte."
        ),
    )
    parser.add_argument(
        "--accept-member",
        metavar="PATH",
        action="append",
        help=(
            "with --resolve (issue #5946): a covered member both branches "
            "changed whose merged bytes you have reviewed; its pin is "
            "re-derived from the merged file, never copied from either "
            "branch. Repeatable. Refused for a member nothing changed on "
            "both sides."
        ),
    )


def resolve_flag_problem(args: Any) -> str | None:
    """The one-line reason a ``--resolve`` invocation cannot run, else
    ``None``: it is the record format's write with a reconciliation in
    front, so it needs ``--records``, and ``--accept-member`` needs it."""
    if not getattr(args, "resolve", False):
        if getattr(args, "accept_member", None):
            return "--accept-member requires --resolve"
        return None
    if getattr(args, "records", None) is None:
        return (
            "--resolve applies to the record format: pass --records <file> "
            "(issue #5945)"
        )
    return None
