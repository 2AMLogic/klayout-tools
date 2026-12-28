"""Whether the conversions ``--migrate-records`` planned one at a time can all
be written together (issue #5947): no two write one file, none rewrites (or
adds a glob member to) something another citation reads, and nothing moved
between planning and publication."""

from __future__ import annotations

import fnmatch
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ._report_verify import load_committed_report
from .env_provenance import find_repo_root
from .signoff_artifact import resolve_input_artifact_value
from .signoff_attest import _PATH_LISTS, _read_inventory
from .signoff_attest_glob import _inventory_globs
from .signoff_attest_migrate_convert import _Plan
from .signoff_base import AttestationError, SignoffError
from .signoff_git_source import git_scoped
from .signoff_records_guard import ownership_problem


@dataclass
class Reader:
    """What grading one cited file reads. ``key`` is the conversion the
    citation belongs to (the envelope's real path), ``None`` for a citation
    that is never converted."""

    key: str | None
    file: str
    files: set[str]
    root: str | None
    globs: list[str]


def current_bytes(path: str) -> bytes | None:
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except OSError:
        return None


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _listed(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _named_files(envelope: Mapping[str, Any]) -> list[Any]:
    """Every path value an envelope names that grading it may open."""
    attestation = _mapping(envelope.get("attestation"))
    block = _mapping(_mapping(envelope.get("provenance")).get("input"))
    names = [envelope.get("source"), block.get("path"), block.get("records")]
    names += _listed(attestation.get("covered"))
    names += [_mapping(member).get("path") for member in _listed(block.get("paths"))]
    for check in _listed(attestation.get("checks")):
        check = _mapping(check)
        owners = _mapping(check.get("resolved_from")).values()
        names += [check.get("path"), *(_mapping(o).get("from") for o in owners)]
    return names


def _globs(envelope: Mapping[str, Any], root: str) -> list[str]:
    """The glob patterns of the inventory an attestation envelope names."""
    item, source = envelope.get("t1_item"), envelope.get("source")
    if "attestation" not in envelope or not isinstance(source, str):
        return []
    try:
        inventory, _ = _read_inventory(os.path.join(root, source))
    except (AttestationError, ValueError):
        return []
    fields = _PATH_LISTS.get(item, ()) if isinstance(item, int) else ()
    return [pattern for _role, pattern in _inventory_globs(inventory, fields) or ()]


def reader(key: str | None, file: str, repo_root: str | None) -> Reader:
    """The :class:`Reader` for one cited ``file``."""
    files = {os.path.realpath(file)}
    directory = os.path.dirname(os.path.realpath(file))
    root = repo_root or find_repo_root(directory)
    try:
        envelope = load_committed_report(file, SignoffError)
    except SignoffError:
        return Reader(key, file, files, root, [])
    spec = {"kind": "file", "file": file, "content_hash": None, "pointer": None}
    for name in _named_files(envelope):
        if git_scoped(name):
            continue
        plain = _mapping(name).get("path") if isinstance(name, Mapping) else name
        if not isinstance(plain, str) or not plain or "\0" in plain:
            continue
        candidates = resolve_input_artifact_value(name, spec, directory, root)
        if root is not None:
            candidates = [*candidates, os.path.join(root, plain)]
        files.update(os.path.realpath(candidate) for candidate in candidates)
    return Reader(key, file, files, root, _globs(envelope, root) if root else [])


def _collision(
    key: str,
    plan: _Plan,
    moves_pin: bool,
    readers: Sequence[Reader],
    manifest: str,
) -> str | None:
    """Why ``plan``'s writes would change what a citation reads, else ``None``."""
    records = os.path.realpath(plan.records_file)
    destinations = {records, os.path.realpath(plan.file)}
    for other in readers:
        if moves_pin and manifest in other.files:
            return (
                f"moving the manifest pin would change '{manifest}', which the "
                f"citation of '{other.file}' reads"
            )
        if other.key == key:
            continue
        if hit := sorted(destinations & other.files):
            return (
                f"writing '{hit[0]}' would change what the citation of "
                f"'{other.file}' reads"
            )
        if other.root is None:
            continue
        relative = os.path.relpath(records, os.path.realpath(other.root))
        relative = relative.replace(os.sep, "/")
        for pattern in other.globs:
            if fnmatch.fnmatchcase(relative, pattern):
                return (
                    f"the new records file '{records}' would join the inventory "
                    f"glob '{pattern}' of the citation of '{other.file}'"
                )
    return None


def write_conflicts(
    plans: Mapping[str, _Plan],
    movers: set[str],
    readers: Sequence[Reader],
    manifest: str,
) -> dict[str, str]:
    """``{key: why}`` for every plan that cannot be written beside the rest.
    ``movers`` are the plans whose citations move a manifest pin."""
    claims: dict[str, list[str]] = {}
    for key, plan in plans.items():
        for destination in (plan.records_file, plan.file):
            claims.setdefault(os.path.realpath(destination), []).append(key)
    problems = {
        key: (
            f"'{destination}' would be written by the conversions of "
            f"{', '.join(sorted(plans[k].file for k in keys))}"
        )
        for destination, keys in claims.items()
        if len(keys) > 1
        for key in keys
    }
    real_manifest = os.path.realpath(manifest)
    for key, plan in plans.items():
        problem = _collision(key, plan, key in movers, readers, real_manifest)
        if problem is not None:
            problems.setdefault(key, problem)
    return problems


def publication_problem(
    plans: Sequence[_Plan],
    expected: Mapping[str, tuple[bytes | None, bytes]],
) -> str | None:
    """Asked under the publication lock: every records file is still this
    audit's to take, and every destination still holds what it did when the
    conversion was planned (or already what is about to be written)."""
    for plan in plans:
        if (problem := ownership_problem(plan.records_file, plan.source)) is not None:
            return problem
    for path, states in expected.items():
        if current_bytes(path) not in states:
            return (
                f"'{path}' changed while the migration was being planned -- "
                "nothing was written; run it again"
            )
    return None
