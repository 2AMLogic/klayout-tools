"""``klt signoff --bound-by PATH...``: which inventories bind a file (issue #10832).

``klt signoff --attest`` binds the files an inventory names, and nothing
mapped a file back to the inventories that bind it: the cost of editing a
member first appeared when a ``--check`` went red, and a repository with
several inventories had to run each one's ``--check`` in turn to learn which
one drifted. :func:`bound_by` is the read-only reverse lookup over the
**git-tracked** inventories of a checkout -- the scan the item-9 pin remedy
runs when it lists the inventories sharing a pin
(:mod:`.signoff_attest_pin_remedy`) -- keyed by member path. Which files are
scanned, and how each is read, is :mod:`.signoff_bound_by_tree`'s.

What binds a working-tree file: every inventory field whose named file
attestation hashes or records -- each reported under the ``lists`` value
named here -- and nothing else. Item 1: ``sources``, ``derived[].path``.
Item 2: ``inputs``. Item 8: ``report``, ``citations``, ``external_records``.
Item 9: ``testbenches``, ``testbenches[].sources``,
``testbenches[].depends_on``, ``documentation``. Item 10: ``hygiene``. And
every inventory binds itself (``inventory``): attestation hashes its bytes.

Three things deliberately do not. A pinned Git source (item 1) is read from
the commit it names, so an edit to the checkout does not drift it. A path
named only in a command ``argv`` is not hashed. An item-9 ``pins``
``{"from", "key"}`` reference binds the value at ``key``, not the file's
bytes. An item-2 ``--input`` stream is bound, but it is named on the command
line, never in a tracked inventory, so no scan of inventories can find it.

The query reads, it does not validate: the attestation validator refuses
exactly the inventories whose bindings matter most here, the ones an edit has
already made unattestable.

- A path is compared by name, so an inventory with a missing member, a
  duplicate path or a symlinked one still answers.
- A ``{"glob": ...}`` entry matches the queried path with the ``fnmatch`` rule
  attestation expands it by, applied to the path instead of to ``git
  ls-files`` -- so a member that is deleted, or not yet tracked, is found.
- A case- or Unicode-form-insensitive disk (the macOS default) attests a file
  under another spelling of its name. A listed path that is no tracked file
  binds a queried path it differs from only so; the record says how it is
  listed (``spelled_as``).
- An inventory this build cannot read *as an inventory* is reported in
  ``unreadable[]`` rather than skipped, because it may bind the queried path:
  one whose text names the inventory ``kind`` but cannot be parsed (a merge
  conflict, a truncated write), one that cannot be opened, or one declaring a
  ``schema_version`` or ``t1_item`` this build does not read. A symlink, which
  ``--attest`` refuses, is passed over; the real file behind it is scanned
  under its own path.
- An unbound path that is not a tracked file is named in ``not_tracked[]``:
  a path typed from a subdirectory, quoted by git or spelled in another case
  matches nothing, which is not the same as being bound by nothing.

Nothing here mints or changes an envelope, so the owner-only re-attest rule
(issue #4839) is untouched.
"""

from __future__ import annotations

import fnmatch
import os
import reprlib
import unicodedata
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from ._jsonnum import is_int
from .env_provenance import find_repo_root
from .signoff_attest import INVENTORY_KIND, SUPPORTED_INVENTORY_SCHEMA_VERSIONS
from .signoff_attest_glob import _validated_pattern, is_glob_entry
from .signoff_attest_presence import accepted_modes
from .signoff_base import (
    ATTESTABLE_ITEMS,
    CHARACTERIZATION_ITEM,
    STREAM_ATTESTABLE_ITEM,
    AttestationError,
    SignoffError,
)
from .signoff_bound_by_tree import Checkout, Unreadable
from .signoff_git_source import git_entry

#: ``schema_version`` of this mode's own JSON payload, versioned alone the
#: way each ``klt signoff`` mode versions its own shape.
BOUND_BY_SCHEMA_VERSION = 1

#: The T1 items whose inventory this build reads: the items attested from an
#: inventory, plus item 2's optional declared-checks/``inputs`` inventory.
INVENTORY_ITEMS = frozenset({*ATTESTABLE_ITEMS, STREAM_ATTESTABLE_ITEM})

#: An entry's ``attest`` mode: the file's raw bytes (the default).
CONTENT = "content"
#: An entry's ``attest`` mode: the canonical YAML parse of the file, or of
#: its ``select`` subtree.
YAML = "yaml"
#: The ``lists`` value of the inventory's binding of itself.
ITSELF = "inventory"


@dataclass(frozen=True)
class _Entry:
    """One place an inventory names a file: a path, or a glob pattern."""

    path: str
    lists: str
    mode: str = CONTENT
    select: str | None = None
    glob: bool = False
    #: The inventory's spelling, on a match that is not letter for letter.
    spelled: str | None = None


# --------------------------------------------------------------------------- #
# Walking one inventory
# --------------------------------------------------------------------------- #


def _norm(raw: Any) -> str | None:
    """A path in the form ``--attest`` compares paths in: ``/``-separated and
    normalised (``a/./b`` is ``a/b``), or ``None`` for anything else."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    return os.path.normpath(raw).replace(os.sep, "/")


def _mode(entry: Mapping[str, Any], modes: Sequence[str]) -> tuple[str, str | None]:
    """``(mode, select)`` of a ``{"path", ...}`` entry: its declared ``attest``
    where its list takes that mode (``modes``, the list's
    :func:`~.signoff_attest_presence.accepted_modes`), else ``content``. A
    value the list does not take, which ``--attest`` refuses, reads as
    ``content``: the mode that treats an edit as drift."""
    mode = entry.get("attest", CONTENT)
    if mode not in modes:
        return CONTENT, None
    if mode != YAML:
        return mode, None
    select = entry.get("select")
    return YAML, select if isinstance(select, str) and select.strip() else None


def _member(raw: Any, lists: str, *, modes: Sequence[str] = ()) -> _Entry | None:
    """One path-list member as an entry, or ``None`` when it names no
    working-tree file: a ``{"glob": ...}`` object is a pattern, a pinned Git
    source is read from its commit, and any other shape is not a path."""
    if isinstance(raw, str):
        path = _norm(raw)
        return None if path is None else _Entry(path, lists)
    if not isinstance(raw, Mapping):
        return None
    if is_glob_entry(raw):
        try:
            return _Entry(_validated_pattern(raw["glob"], lists), lists, glob=True)
        except AttestationError:
            return None  # Absolute, empty or escaping: names no tracked file.
    if git_entry(raw) or "path" not in raw:
        return None
    path = _norm(raw["path"])
    if path is None:
        return None
    mode, select = _mode(raw, modes)
    return _Entry(path, lists, mode, select)


def _path_list(raw: Any, lists: str, *, modes: Sequence[str] = ()) -> list[_Entry]:
    """A field whose members are literal paths, ``{"path", "attest"}``
    objects or ``{"glob": ...}`` objects. A container that is not a list
    (which ``--attest`` refuses) names nothing."""
    if not isinstance(raw, list):
        return []
    return [
        entry
        for member in raw
        if (entry := _member(member, lists, modes=modes)) is not None
    ]


def _strings(raw: Any, lists: str) -> list[_Entry]:
    """A field whose members are literal path strings and nothing else."""
    if not isinstance(raw, list):
        return []
    return [
        entry
        for member in raw
        if isinstance(member, str) and (entry := _member(member, lists)) is not None
    ]


def _citations(raw: Any) -> list[_Entry]:
    """Item 8's ``citations``: ``{row: [envelope path, ...]}``."""
    if not isinstance(raw, Mapping):
        return []
    return [entry for listed in raw.values() for entry in _strings(listed, "citations")]


def _derived(raw: Any) -> list[_Entry]:
    """Item 1's ``derived[].path`` -- the artifact; its ``generator`` names a
    command, and ``recorded.sources`` must also appear in top-level
    ``sources``."""
    if not isinstance(raw, list):
        return []
    return [
        entry
        for entry in (
            _member(artifact.get("path"), "derived[].path")
            for artifact in raw
            if isinstance(artifact, Mapping)
        )
        if entry is not None
    ]


def _bench_edges(raw: Any) -> list[_Entry]:
    """The ``sources`` and ``depends_on`` of object-form ``testbenches``
    entries: the files a bench reads besides itself."""
    if not isinstance(raw, list):
        return []
    entries: list[_Entry] = []
    for bench in raw:
        if not isinstance(bench, Mapping):
            continue
        entries += _strings(bench.get("sources"), "testbenches[].sources")
        entries += _strings(bench.get("depends_on"), "testbenches[].depends_on")
    return entries


def _entries(item: int, inventory: Mapping[str, Any]) -> list[_Entry]:
    """Every file ``inventory`` binds, as the entries that name it."""
    get = inventory.get
    if item == 1:
        return [*_path_list(get("sources"), "sources"), *_derived(get("derived"))]
    if item == STREAM_ATTESTABLE_ITEM:
        return _path_list(get("inputs"), "inputs")
    if item == CHARACTERIZATION_ITEM:
        return [
            *_strings([get("report")], "report"),
            *_citations(get("citations")),
            *_strings(get("external_records"), "external_records"),
        ]
    if item == 9:
        docs = accepted_modes(9, "documentation")
        return [
            *_path_list(get("testbenches"), "testbenches"),
            *_bench_edges(get("testbenches")),
            *_path_list(get("documentation"), "documentation", modes=docs),
        ]
    return _path_list(get("hygiene"), "hygiene", modes=accepted_modes(10, "hygiene"))


# --------------------------------------------------------------------------- #
# Reading the tracked inventories
# --------------------------------------------------------------------------- #


def _scan(checkout: Checkout, name: str) -> tuple[int, list[_Entry]] | None:
    """``(item, entries)`` of the tracked inventory at ``name``, or ``None``
    when the file is no inventory. Raises :class:`Unreadable` for one that
    declares itself an inventory this build cannot read: its fields may bind
    the queried path in a shape this build does not know."""
    document = checkout.load(name)
    if document is None or document.get("kind") != INVENTORY_KIND:
        return None
    version = document.get("schema_version")
    supported = sorted(SUPPORTED_INVENTORY_SCHEMA_VERSIONS)
    if not is_int(version):
        raise Unreadable("declares no integer 'schema_version'")
    if version not in SUPPORTED_INVENTORY_SCHEMA_VERSIONS:
        raise Unreadable(
            f"declares schema_version {version}, which this build does not "
            f"read (supported: {supported})"
        )
    item = document.get("t1_item")
    if not is_int(item) or item not in INVENTORY_ITEMS:
        raise Unreadable(
            "declares no t1_item this build attests (got "
            f"{reprlib.repr(item)}; attested: {sorted(INVENTORY_ITEMS)})"
        )
    return item, [*_entries(item, document), _Entry(name, ITSELF)]


# --------------------------------------------------------------------------- #
# Matching
# --------------------------------------------------------------------------- #


def queried_path(raw: Any) -> str:
    """One ``--bound-by`` argument in normalised, ``/``-separated
    repository-relative form -- the form inventory paths are compared in.

    The path need not exist on disk (``git diff --name-only`` names a deleted
    file too), so, unlike an inventory path, it is checked for shape only:
    refused when empty, absolute, the repository root itself, or outside the
    repository."""
    if not isinstance(raw, str) or not raw.strip():
        raise AttestationError(
            "--bound-by paths must be non-empty repository-relative path strings"
        )
    if os.path.isabs(raw) or raw.startswith(("/", "\\")):
        raise AttestationError(
            f"--bound-by path '{raw}' is absolute -- queried paths are "
            "repository-relative, as `git diff --name-only` prints them"
        )
    normalized = os.path.normpath(raw).replace(os.sep, "/")
    if normalized == ".":
        raise AttestationError(
            f"--bound-by path '{raw}' names the repository root, not a file"
        )
    if normalized == ".." or normalized.startswith("../"):
        raise AttestationError(f"--bound-by path '{raw}' is outside the repository")
    return normalized


def _fold(path: str) -> str:
    """``path`` as a case- and Unicode-form-insensitive disk compares it."""
    folded = unicodedata.normalize("NFD", path).casefold()
    return unicodedata.normalize("NFD", folded)


def _hits(
    entries: Sequence[_Entry], queries: Sequence[str], files: Collection[str]
) -> list[tuple[str, _Entry]]:
    """``(queried path, entry)`` for every entry that binds a queried path: a
    literal by its normalised name, a glob by the rule attestation expands
    it with. A literal that is not one of the tracked ``files`` also binds a
    path it differs from only in case or Unicode form."""
    wanted: dict[str, list[str]] = {}
    for path in queries:
        wanted.setdefault(_fold(path), []).append(path)
    hits: list[tuple[str, _Entry]] = []
    for entry in entries:
        if entry.glob:
            hits += [
                (path, entry)
                for path in queries
                if fnmatch.fnmatchcase(path, entry.path)
            ]
            continue
        for path in wanted.get(_fold(entry.path), ()):
            if path == entry.path:
                hits.append((path, entry))
            elif entry.path not in files:
                hits.append((path, replace(entry, spelled=entry.path)))
    return hits


def _record(
    path: str, inventory: str, item: int, hits: Sequence[_Entry]
) -> dict[str, Any]:
    """One ``(path, inventory)`` pair as the JSON reports it.

    Several lists of one inventory may name the same file -- an item-8
    ``external_records`` path is always a citation too, and an item-9 member
    may be another bench's ``depends_on`` -- so ``lists`` is sorted and
    complete. ``mode`` is the one every hit agrees on, else ``content``, the
    mode that treats an edit as drift; ``select`` rides along only for a
    ``yaml`` entry whose hits name one subtree, and ``spelled_as`` only when
    no entry names the path letter for letter."""
    modes = {hit.mode for hit in hits}
    mode = modes.pop() if len(modes) == 1 else CONTENT
    record: dict[str, Any] = {
        "path": path,
        "inventory": inventory,
        "t1_item": item,
        "lists": sorted({hit.lists for hit in hits}),
        "mode": mode,
    }
    selects = {hit.select for hit in hits if hit.mode == YAML}
    if mode == YAML and len(selects) == 1 and None not in selects:
        record["select"] = selects.pop()
    if all(hit.spelled for hit in hits):
        record["spelled_as"] = sorted({str(hit.spelled) for hit in hits})
    return record


def _bind(
    checkout: Checkout, queries: Sequence[str]
) -> tuple[dict[tuple[str, str], tuple[int, list[_Entry]]], list[dict[str, str]]]:
    """``({(queried path, inventory): (item, hits)}, unreadable)`` over the
    tracked inventory candidates of ``checkout``."""
    records: dict[tuple[str, str], tuple[int, list[_Entry]]] = {}
    unreadable: list[dict[str, str]] = []
    for name in checkout.candidates():
        try:
            found = _scan(checkout, name)
        except Unreadable as exc:
            unreadable.append({"inventory": name, "reason": str(exc)})
            continue
        if found is None:
            continue
        item, entries = found
        for path, entry in _hits(entries, queries, checkout.files):
            hits = records.setdefault((path, name), (item, []))
            hits[1].append(entry)
    return records, unreadable


def bound_by(
    paths: Sequence[str],
    *,
    root: str | None = None,
    tracked: Sequence[str] | None = None,
) -> dict[str, Any]:
    """``klt signoff --bound-by PATH...``: for each queried
    repository-relative path, every tracked inventory that binds it.

    Returns ``{schema_version, mode, paths, bound_by, unbound, not_tracked,
    unreadable}``:
    ``paths`` is the queried paths normalised and in the order given;
    ``bound_by`` holds one record per ``(path, inventory)`` pair -- the
    inventory path, ``t1_item``, the sorted ``lists`` naming the file and the
    entry's ``mode`` (plus ``select`` for a ``yaml`` entry with one, and
    ``spelled_as`` for a match only up to case or Unicode form) -- in
    ``paths`` order, then by inventory path; ``unbound`` names the queried
    paths no inventory binds, and ``not_tracked`` those of them that are not
    git-tracked files; ``unreadable`` names, with a reason, each tracked
    inventory that could not be read and may bind any queried path.

    Read-only. ``root`` is the checkout to scan (default: the nearest ``.git``
    ancestor of the cwd) and ``tracked`` its tracked paths (read
    from git by default). Raises :class:`AttestationError` for a queried path
    that is not repository-relative, and :class:`SignoffError` outside a git
    checkout or when git cannot list the tracked files.
    """
    queries = list(dict.fromkeys(queried_path(raw) for raw in paths))
    if root is None:
        root = find_repo_root()
        if root is None:
            raise SignoffError(
                "--bound-by reads the git-tracked inventories of the checkout: "
                f"'{os.getcwd()}' is not inside a git repository"
            )
    checkout = Checkout(root, tracked)
    records, unreadable = _bind(checkout, queries)
    return _result(queries, records, unreadable, checkout.files)


def _result(
    queries: Sequence[str],
    records: Mapping[tuple[str, str], tuple[int, list[_Entry]]],
    unreadable: list[dict[str, str]],
    files: Collection[str],
) -> dict[str, Any]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for (path, inventory), (item, hits) in records.items():
        grouped.setdefault(path, []).append(_record(path, inventory, item, hits))
    for group in grouped.values():
        group.sort(key=lambda record: record["inventory"])
    bound = [record for path in queries for record in grouped.get(path, ())]
    unbound = [path for path in queries if path not in grouped]
    return {
        "schema_version": BOUND_BY_SCHEMA_VERSION,
        "mode": "bound-by",
        "paths": list(queries),
        "bound_by": bound,
        "unbound": unbound,
        "not_tracked": [path for path in unbound if path not in files],
        "unreadable": unreadable,
    }
