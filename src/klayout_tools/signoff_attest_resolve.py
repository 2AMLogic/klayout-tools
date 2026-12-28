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
  member a branch legitimately removed disappears; one the resolution drops
  on its own, or re-rules, needs the same acceptance.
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
:mod:`.signoff_attest_resolve_merge` and its member side
:mod:`.signoff_attest_resolve_members`; the attestation itself is
:mod:`.signoff_attest`.
"""

from __future__ import annotations

import fnmatch
import os
import posixpath
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .signoff_attest import _read_inventory
from .signoff_attest_drift import drift_result
from .signoff_attest_glob import _validated_pattern
from .signoff_attest_resolve_git import (
    _NOTHING,
    MergeSides,
    git_text,
    hold_checkout_index,
    index_snapshot,
    merge_sides,
    relative,
    repo_root,
    unmerged_paths,
)
from .signoff_attest_resolve_members import reconcile_members
from .signoff_attest_resolve_merge import (
    Refusal,
    bound_audit,
    decode_record_envelope,
    parent_evidence,
    reconcile_judgments,
    record_format_envelope,
)
from .signoff_base import AttestationError
from .signoff_git_source import git_entry, member_label
from .signoff_records import _unique_key, committed_view, declared_records, read_text


@dataclass(frozen=True)
class Resolution:
    """The checkout, index and parent commits observed before running any checks."""

    root: str
    sides: MergeSides | None
    head: str | None
    index: bytes

    @classmethod
    def capture(cls, root: str) -> Resolution:
        sides = merge_sides(root)
        # Outside a merge the checkout may have a HEAD, or be unborn.
        head = sides.ours if sides else git_text(root, "rev-parse", "--verify", "HEAD")
        return cls(root, sides, head, index_snapshot(root))

    def verify(self) -> None:
        current = self.capture(self.root)
        if (current.sides, current.head) != (self.sides, self.head):
            raise AttestationError(
                f"--resolve: the merge changed during attestation. Retry against "
                f"the current checkout. {_NOTHING}"
            )
        if current.index != self.index:
            raise AttestationError(
                f"--resolve: the Git index changed during attestation. Retry against "
                f"the current checkout. {_NOTHING}"
            )

    @contextmanager
    def publication_guard(
        self, output: str, fresh: Mapping[str, Any]
    ) -> Iterator[None]:
        """Hold off a concurrent merge/abort between verification and replacement."""
        with hold_checkout_index(self.root):
            self.verify()
            _check_output_owner(output, fresh)
            yield

    def records_conflicted(self, records_file: str) -> bool:
        if self.sides is None:
            return False
        return relative(records_file, self.root) in unmerged_paths(self.root)


def _check_output_owner(output: str, fresh: Mapping[str, Any]) -> None:
    """The working envelope may have been created after both parents."""
    try:
        existing = decode_record_envelope(Path(output).read_bytes())
    except FileNotFoundError:
        return
    if existing is None:
        return  # A conflict rendering or a damaged envelope can be regenerated.
    owner = bound_audit(existing)
    if owner is not None and owner != bound_audit(fresh):
        raise AttestationError(
            f"--output '{output}' already records the audit of '{owner[0]}' "
            f"with records '{owner[1]}' -- conflicting audit ownership. "
            f"Choose another output. {_NOTHING}"
        )


def prepare_resolution(inventory: str, records_file: str, output: str) -> Resolution:
    """Capture the merge and require this audit's inputs to be resolved."""
    root = repo_root(inventory)
    if root is None:
        raise AttestationError(f"--resolve needs a Git checkout for '{inventory}'")
    resolution = Resolution.capture(root)
    artifacts = {relative(records_file, root), relative(output, root)}
    listed = unmerged_paths(root)
    stranded = [path for path in listed if path in artifacts]
    if stranded and resolution.sides is None:
        shown = ", ".join(f"'{path}'" for path in stranded)
        raise Refusal(
            f"--resolve found {shown} unmerged but no MERGE_HEAD (a squash "
            "merge, cherry-pick, rebase or stash leaves none), so it cannot "
            "tell which branches to reconcile -- redo it as a git merge, or "
            "settle both files yourself, git add them and use the ordinary "
            f"--records write. {_NOTHING}",
            {},
            stranded,
        )
    unmerged = [path for path in listed if path not in artifacts]
    own = relative(inventory, root)
    if own in unmerged:  # Unreadable until resolved, so it is all there is.
        unresolved = [own]
    elif unmerged:
        unresolved = _named_by(_read_inventory(inventory)[0], unmerged, root)
    else:
        unresolved = []
    if unresolved:
        shown = ", ".join(f"'{path}'" for path in unresolved)
        raise Refusal(
            "--resolve needs this audit's inputs resolved; still unmerged: "
            f"{shown} -- resolve and git add the inventory and every covered file "
            f"first, then retry. {_NOTHING}",
            {},
            unresolved,
        )
    return resolution


#: Inventory keys whose value names input files: a path, a list of them, or
#: an entry object (:func:`_inputs` reads inside it).
_PATH_KEYS = (
    "sources",
    "derived",
    "hygiene",
    "documentation",
    "testbenches",
    "report",
    "external_records",
)


def _mapping(node: Any) -> Mapping[str, Any]:
    return node if isinstance(node, Mapping) else {}


def _declared(inventory: Mapping[str, Any]) -> tuple[list[Any], list[Any]]:
    """The raw path values and command specs of ``inventory``'s input
    fields."""
    envelope_checks = _mapping(inventory.get("envelope_checks"))
    paths = [inventory.get(key) for key in _PATH_KEYS]
    paths += _mapping(inventory.get("citations")).values()
    paths += envelope_checks  # its keys are the cited envelopes
    paths += [
        _mapping(binding).get("envelope")
        for corner in _mapping(inventory.get("metrics")).values()
        for binding in _mapping(corner).values()
    ]
    paths += [
        _mapping(leaf).get("from")
        for section in _mapping(inventory.get("pins")).values()  # pdk, tools
        for leaf in _mapping(section).values()
    ]
    commands = [inventory.get("checks"), inventory.get("cold_start")]
    return paths, [*commands, *envelope_checks.values()]


def _argument_paths(spec: Mapping[str, Any], root: str) -> set[str]:
    """The checkout-relative paths a command's arguments could name, read from
    its ``cwd``."""
    argv = spec.get("argv")
    if not isinstance(argv, list):
        return set()
    cwd = spec.get("cwd", ".")
    cwd = cwd if isinstance(cwd, str) else "."
    names: set[str] = set()
    for index, arg in enumerate(argv):
        if not isinstance(arg, str) or "\0" in arg or (index == 0 and "/" not in arg):
            continue  # not a path, or a program looked up on PATH
        for text in filter(None, (arg, arg.partition("=")[2])):  # ``-f=path``
            names.add(posixpath.normpath(posixpath.join(cwd, text)))
            names.add(relative(os.path.join(root, cwd, text), root))
    return names


def _inputs(inventory: Mapping[str, Any], root: str) -> tuple[set[str], set[str]]:
    """The checkout-relative paths and the glob patterns ``inventory`` reads,
    taken only from the fields that denote inputs -- never a check's name or
    other text. The raw document is read leniently: the attestation validates
    it afterwards."""
    names: set[str] = set()
    patterns: set[str] = set()
    paths, commands = _declared(inventory)
    while paths:
        node = paths.pop()
        if isinstance(node, str):
            names.add(posixpath.normpath(node))
        elif isinstance(node, list):
            paths += node
        elif "glob" in _mapping(node):
            patterns.add(_validated_pattern(node["glob"], "glob"))
        elif isinstance(node, Mapping) and not git_entry(node):  # not another repo
            entry = node
            paths += [entry.get(key) for key in ("path", "depends_on", "sources")]
            commands += [entry.get(key) for key in ("check", "cold_start")]
    while commands:
        spec = commands.pop()
        if isinstance(spec, list):  # several checks or named cold starts
            commands += spec
        else:
            names |= _argument_paths(_mapping(spec), root)
    return names, patterns


def _named_by(
    inventory: Mapping[str, Any], paths: Sequence[str], root: str
) -> list[str]:
    """Those of ``paths`` the inventory reads (:func:`_inputs`)."""
    names, patterns = _inputs(inventory, root)
    return [
        path
        for path in paths
        if path in names or any(fnmatch.fnmatchcase(path, each) for each in patterns)
    ]


def _no_merge(result: dict[str, Any], accept: Sequence[str]) -> None:
    """Outside a merge nothing is reconciled: an acceptance has nothing to
    accept, and the pair is simply regenerated."""
    if accept:
        shown = ", ".join(f"--accept-member '{value}'" for value in accept)
        raise Refusal(
            f"{shown}: no merge is in progress, so there is nothing to "
            f"accept -- --resolve found no MERGE_HEAD. {_NOTHING}",
            {"merge": None},
            list(accept),
        )
    result["resolve"] = {"merge": None}


def attach_resolve(
    resolution: Resolution, result: dict[str, Any], output: str, accept: Sequence[str]
) -> None:
    """Reconcile with the original parents, or raise before either file is written."""
    resolution.verify()
    root, sides = resolution.root, resolution.sides
    if sides is None:
        _no_merge(result, accept)
        return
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
    fresh = committed_view(result)
    parents = parent_evidence(root, sides, relative(output, root), fresh, block)
    reconcile_members(parents, result["records"], accept, block)
    reconcile_judgments(parents, fresh, block)
    result["resolve"] = block


def current_pair(
    result: dict[str, Any], records_file: str, lines: str, output: str
) -> bool:
    """Compare the existing pair with this run using the committed check's rules."""
    existing = read_text(records_file)
    if existing is None or existing.replace("\r\n", "\n") != lines:
        return False
    try:
        committed = record_format_envelope(Path(output).read_bytes())
        if (
            committed is None
            or declared_records(committed) != result["records"]["path"]
        ):
            return False
    except (OSError, ValueError):
        return False
    return (
        drift_result(output, committed, result, view=committed_view)["status"]
        == "match"
    )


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
    written = {_unique_key(line) for line in result["records"]["lines"]}
    for entry in members["changed_on_both_sides"]:
        label = entry.get("selector", member_label(entry["path"]))
        what = "merged bytes" if _unique_key(entry) in written else "removal"
        lines.append(f"  member changed on both sides, {what} accepted: {label}")
    for key, what in (
        ("missing", "dropped by the resolution, removal accepted"),
        ("altered", "re-ruled by the resolution, accepted"),
    ):
        lines += [
            f"  member {what}: {e.get('selector', member_label(e['path']))}"
            for e in members[key]
        ]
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
            "member both branches changed, or one the resolution drops or "
            "re-rules on its own, is named and refused until you pass "
            "--accept-member; an audit judged differently on both "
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
            "with --resolve (issue #5946): a covered member whose outcome "
            "you have reviewed -- both branches changed it, or the resolution "
            "drops or re-rules it; any pin is re-derived from the merged "
            "file, never copied from a branch. Repeatable. Refused for a "
            "member needing no decision."
        ),
    )


def resolve_mode_problem(args: Any) -> str | None:
    """The refusal of ``--resolve``/``--accept-member`` beside a mode that
    dispatches before any ``--attest`` flag check, else ``None``."""
    if not (getattr(args, "resolve", False) or getattr(args, "accept_member", None)):
        return None
    others = [
        flag
        for flag, given in (
            ("--diff-reports", getattr(args, "diff_reports", None) is not None),
            ("--repin", getattr(args, "repin", False)),
            ("--record-run", getattr(args, "record_run", False)),
            ("--bound-by", getattr(args, "bound_by", None) is not None),
        )
        if given
    ]
    if not others:
        return None
    return (
        "--resolve/--accept-member only apply to an --attest --records write, "
        f"not {', '.join(others)}"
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
