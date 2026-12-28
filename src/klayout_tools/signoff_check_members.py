"""Name the bound files behind ``klt signoff --manifest --check`` drift
(issue #11186).

A ``drift[]`` entry points at a report field (``items.8.status``), never at
the file whose change moved it, and a stale single-path binding leaves no
trace of that file in the fresh report at all. Adding one to the report would
change what ``--check`` compares against older committed reports, so this
module watches the fresh grade from the side and annotates only the *check
response*, with ``drift_files[]``.

While :func:`recording` is active the hooks below note, per graded T1 row,
each bound file that did not verify and what grading did about it.
:func:`annotate` then names a file only for an item that has a ``drift[]``
entry, and only when the file can account for it (:func:`_explains`): a file
that was already unreadable must not be named beside drift that something
else caused, such as a manifest pin that does not match its envelope.

Nothing here grades. Outside :func:`recording` every hook is a pass-through.
Imports nothing from ``signoff``, which imports this module.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
from pathlib import Path
from typing import Any

from ._digest import sha256_file
from .signoff_artifact import _REASONS, input_artifact_value
from .signoff_git_source import member_label
from .signoff_input_set import uses_record_format, verify_generic_input_set
from .signoff_justified_gap import (
    _REASON_JUSTIFIED_GAP_RATIONALE_STALE,
    _REASON_JUSTIFIED_GAP_RATIONALE_UNREADABLE,
    _REASON_STRUCTURAL_ARTIFACT_STALE,
    _REASON_STRUCTURAL_ARTIFACT_UNREADABLE,
)
from .signoff_records_index import REASONS as _RECORDS_REASONS
from .signoff_unmet_reasons import (
    _REASON_STALE_EVIDENCE,
    _REASON_UNREADABLE_EVIDENCE,
    _REASON_UNVERIFIABLE_PROVENANCE,
)

_STALE = "stale"
_UNVERIFIABLE = "unverifiable"

#: ``detail.hint`` per unverifiable member ``reason``: the #9471 vocabulary
#: and the records file's own (issue #11578).
_HINTS = {**_REASONS, **_RECORDS_REASONS}

#: When a finding is named beside its item's drift: whenever the item drifted
#: (grading refused on the file), only when the item's verdict or disclosure
#: says a pin is stale, or only when a verification field itself drifted.
_REFUSED = "refused"
_PIN = "pin"
_MOVED = "moved"

#: A ``drift[].field`` at or under one report item, capturing its index. The
#: whole-list ``items`` entry names no single item and does not match.
_ITEM_FIELD = re.compile(r"items\.(\d+)(?:\.|\Z)")
#: A drifted field that states how a bound file verified.
_VERIFICATION_FIELD = re.compile(
    r"\.(?:input_verified|pex_inputs|fv_inputs|sim_closure)(?:\.|\Z)"
)

#: Spec-row artifact refusals, whose item ``detail.file`` names the artifact.
_DECLARED_ARTIFACT_REASONS = {
    _REASON_JUSTIFIED_GAP_RATIONALE_STALE: _STALE,
    _REASON_JUSTIFIED_GAP_RATIONALE_UNREADABLE: _UNVERIFIABLE,
    _REASON_STRUCTURAL_ARTIFACT_STALE: _STALE,
    _REASON_STRUCTURAL_ARTIFACT_UNREADABLE: _UNVERIFIABLE,
}

#: ``(path, status, role)`` of one bound file that did not verify.
_File = tuple[str, str, str | None]


@dataclass(frozen=True)
class _Finding:
    row: tuple[int, str]  # (T1 item id, partition)
    block: str | None  # the `composed_of` sub-block that graded it
    when: str
    path: str
    status: str
    role: str | None


@dataclass
class Findings:
    """What one :func:`recording` observed."""

    repo_root: str | Path | None
    entries: list[_Finding] = field(default_factory=list)


_ACTIVE: ContextVar[Findings | None] = ContextVar("signoff_findings", default=None)
_ROW: ContextVar[tuple[int, str] | None] = ContextVar("signoff_row", default=None)
_BLOCK: ContextVar[str | None] = ContextVar("signoff_block", default=None)


@contextlib.contextmanager
def _scoped(var: ContextVar[Any], value: Any) -> Iterator[None]:
    token = var.set(value)
    try:
        yield
    finally:
        var.reset(token)


@contextlib.contextmanager
def recording(repo_root: str | Path | None = None) -> Iterator[Findings]:
    """Observe the grade run inside this block."""
    findings = Findings(repo_root)
    with _scoped(_ACTIVE, findings):
        yield findings


def row(item_id: int, partition: str) -> contextlib.AbstractContextManager[None]:
    """Scope the grading of one T1 row, so hooks file under it."""
    return _scoped(_ROW, (item_id, partition))


def sub_block(name: str) -> contextlib.AbstractContextManager[None]:
    """Scope the grading of one ``composed_of`` sub-block."""
    return _scoped(_BLOCK, name)


def _add(when: str, files: Iterable[_File]) -> None:
    findings, graded_row = _ACTIVE.get(), _ROW.get()
    if findings is None or graded_row is None:
        return
    findings.entries.extend(
        _Finding(graded_row, _BLOCK.get(), when, path, status, role)
        for path, status, role in files
    )


def _label(path: Any) -> str | None:
    """A readable locator, ``None`` for a redacted (``external``) or absent one."""
    if isinstance(path, Mapping):
        return member_label(path) if path.get("path") else None
    return path if isinstance(path, str) and path else None


def _listed(entries: Any) -> Iterator[_File]:
    """The ``stale``/``unverifiable`` members of a ``{path, status}`` list."""
    for entry in entries or ():
        status = entry.get("status")
        path = _label(entry.get("path"))
        if path is not None and status in (_STALE, _UNVERIFIABLE):
            yield path, status, entry.get("role")


def _primary_file(
    resolution: Mapping[str, Any], repo_root: str | Path | None
) -> Iterator[_File]:
    """The single artifact ``provenance.input`` pins, re-hashed on its own:
    ``input_verified`` also folds in a report's other inputs, so it cannot say
    which file moved. A ``paths`` set lists that artifact among its members
    (:func:`_member_files`); a records file does not, so it is checked here."""
    if resolution.get("input_verified") is True or (
        resolution.get("input_members")
        and not uses_record_format(resolution["envelope"])
    ):
        return
    recorded = resolution.get("content_hash")
    value = input_artifact_value(resolution["kind"], resolution["envelope"])
    if (
        resolution.get("content_hash_basis") is not None
        or not isinstance(recorded, str)
        or _label(value) is None
    ):
        return
    yield from _listed(
        verify_generic_input_set(
            [(value, recorded)],
            resolution["spec"],
            resolution.get("local_file"),
            repo_root,
        )
    )


def _resolution_files(
    resolution: Mapping[str, Any], repo_root: str | Path | None
) -> Iterator[_File]:
    """Every bound file of one resolved citation that did not verify, other
    than the members of an input set (:func:`_member_files`)."""
    yield from _primary_file(resolution, repo_root)
    yield from _listed(resolution.get("pex_inputs"))
    yield from _listed(resolution.get("fv_inputs"))
    reference = resolution.get("reference_drift") or {}
    path = _label(reference.get("reference"))
    if reference.get("state") == _STALE and path is not None:
        yield path, _STALE, "reference"
    closure = resolution.get("sim_closure") or {}
    for status in (_STALE, _UNVERIFIABLE):
        for entry in closure.get(status) or ():
            path = _label(entry.get("path"))
            if path is not None:
                yield path, status, "include"


def _member_files(resolution: Mapping[str, Any]) -> Iterator[_File]:
    return _listed(resolution.get("input_members"))


def _pin_file(resolution: Mapping[str, Any]) -> Iterator[_File]:
    """The file a manifest pin is compared with directly -- `klt yield`'s
    samples document, or a report's own bytes (issue #4893) -- when the pin
    no longer matches it. Any other pin is compared with an envelope's claim,
    where a mismatch names no file."""
    pin = resolution["spec"].get("content_hash")
    if pin is None:
        return
    basis = resolution.get("content_hash_basis")
    unresolved = resolution.get("content_hash_unresolved")
    if unresolved and (path := _label(unresolved.get("samples"))):
        yield path, _UNVERIFIABLE, "samples"
        return
    if basis == "evidence_file":
        path, role = _label(resolution.get("file")), "evidence"
    elif basis is None and resolution.get("yield_samples_source"):
        path, role = _label(resolution["envelope"].get("samples")), "samples"
    else:
        return
    if path is not None and pin != resolution["content_hash"]:
        yield path, _STALE, role


def resolved(resolution: Mapping[str, Any]) -> None:
    """Note one resolved citation of the row being graded."""
    findings = _ACTIVE.get()
    if findings is None or _ROW.get() is None:
        return
    _add(_MOVED, _resolution_files(resolution, findings.repo_root))
    _add(_MOVED, _member_files(resolution))
    _add(_PIN, _pin_file(resolution))


def _refused(
    reason: str,
    detail: Mapping[str, Any] | None,
    resolutions: list[Mapping[str, Any]],
) -> None:
    """Note a refusal. Members of a set or an attestation are what was graded,
    so each counts; an unverifiable file elsewhere keeps its grade unless the
    refusal itself says unverifiable."""
    findings = _ACTIVE.get()
    if findings is None:
        return
    for resolution in resolutions:
        for found in _resolution_files(resolution, findings.repo_root):
            counts = found[1] == _STALE or reason == _REASON_UNVERIFIABLE_PROVENANCE
            _add(_REFUSED if counts else _MOVED, [found])
        _add(_REFUSED, _member_files(resolution))
    binding = (detail or {}).get("artifact_binding") or {}
    _add(_REFUSED, _listed(binding.get("members")))


def observes_binding(bind: Callable[..., str | None]) -> Callable[..., str | None]:
    """Watch ``signoff._bind_anchored_citation``, where a citation is refused
    over a file."""

    @wraps(bind)
    def wrapped(
        check_kind: str,
        item_id: int | None,
        resolution: Mapping[str, Any],
        citation: dict[str, Any],
        **options: Any,
    ) -> str | None:
        reason = bind(check_kind, item_id, resolution, citation, **options)
        if reason is not None:
            _refused(reason, options.get("execution_detail"), [resolution])
        return reason

    return wrapped


def observes_parts(refuse: Callable[..., Any]) -> Callable[..., Any]:
    """Watch item 11's late refusal over its resolved parts."""

    @wraps(refuse)
    def wrapped(by_kind: Mapping[str, Any], citation_of: Any) -> Any:
        result = refuse(by_kind, citation_of)
        if result is not None:
            _refused(result[0], result[1], list(by_kind.values()))
        return result

    return wrapped


def observes_document(load: Callable[..., Any]) -> Callable[..., Any]:
    """Watch the hash-pinned documents of item 6's ``not_applicable`` form."""

    @wraps(load)
    def wrapped(ref: dict[str, Any], label: str, repo_root: Any) -> Any:
        document, reason, detail = load(ref, label, repo_root)
        if reason == _REASON_STALE_EVIDENCE:
            _add(_REFUSED, [(ref["file"], _STALE, label)])
        elif reason == _REASON_UNREADABLE_EVIDENCE:
            if sha256_file(ref["file"]) is None:
                _add(_REFUSED, [(ref["file"], _UNVERIFIABLE, label)])
        return document, reason, detail

    return wrapped


def add_input_members_detail(
    detail: dict[str, Any], members: Sequence[Mapping[str, Any]] | None, refusal: str
) -> None:
    """Report the members and the first known remedy for unverifiable provenance.
    A more specific refusal (e.g. a glob re-check) owns any detail it supplied."""
    if not members:
        return
    detail.setdefault("artifact_binding", {"members": members})
    if refusal == _REASON_UNVERIFIABLE_PROVENANCE and "hint" not in detail:
        for member in members:
            reason = member.get("reason")
            if member["status"] == _UNVERIFIABLE and reason in _HINTS:
                detail["hint"] = _HINTS[reason]
                return


def _explains(finding: _Finding, moved: bool, pinned: bool) -> bool:
    """Whether ``finding`` can account for its item's drift."""
    return moved or finding.when == _REFUSED or (finding.when == _PIN and pinned)


def _item_files(
    item: Mapping[str, Any], kind: str, findings: Findings, moved: bool
) -> Iterator[tuple[str, str, str | None, str | None]]:
    """``(path, status, role, block)`` behind one drifted item."""
    detail = item.get("detail") or {}
    graded_row = (item.get("id"), item.get("partition") or kind)
    pinned = (
        item.get("reason") in (_REASON_STALE_EVIDENCE, _REASON_UNVERIFIABLE_PROVENANCE)
        or detail.get("content_hash_pin") == _STALE
    )
    # A composed row rests on its sub-blocks' rows; any other row does not.
    composed = "composed_from" in item or "composition" in detail
    for found in findings.entries:
        if (
            found.row == graded_row
            and (found.block is None or composed)
            and _explains(found, moved, pinned)
        ):
            yield found.path, found.status, found.role, found.block
    status = _DECLARED_ARTIFACT_REASONS.get(str(item.get("reason")))
    if status is not None and detail.get("file"):
        yield detail["file"], status, detail.get("document"), None


def annotate(result: dict[str, Any], findings: Findings) -> None:
    """Add ``drift_files[]`` to a ``--check`` response, in place, when a bound
    file is behind a drifted item; ``result`` is otherwise unchanged."""
    fresh = result["fresh"]
    drifted: dict[int, bool] = {}
    for entry in result["drift"]:
        if matched := _ITEM_FIELD.match(entry["field"]):
            index = int(matched.group(1))
            verification = _VERIFICATION_FIELD.search(entry["field"]) is not None
            drifted[index] = drifted.get(index, False) or verification
    files: dict[tuple[int, str, str, str | None], dict[str, Any]] = {}
    for index, moved in sorted(drifted.items()):
        if index >= len(fresh["items"]):
            continue
        item = fresh["items"][index]
        for path, status, role, block in _item_files(
            item, fresh["kind"], findings, moved
        ):
            files.setdefault(
                (index, path, status, block),
                {
                    "field": f"items.{index}",
                    "item": item.get("id"),
                    "partition": item.get("partition"),
                    "path": path,
                    "status": status,
                    **({"role": role} if role else {}),
                    **({"block": block} if block else {}),
                },
            )
    if files:
        result["drift_files"] = list(files.values())
        result["fresh"] = result.pop("fresh")
