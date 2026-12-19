"""Store-pinned evidence companions for :mod:`.signoff` (issue #5963):
resolving a ``klt yield`` citation's samples-document hash from a
**committed** artifact-store manifest when the samples bytes are not on
disk, plus the report-relative path resolvers the envelope-companion
lookups share (issues #2197, #2608 and #8822; moved out of ``signoff.py`` for the
file-size ratchet, re-imported there by name).

Per the operator ruling of 2026-11-17 (option ``a``, issue #5963): the
envelope stays file-backed and committed -- the verdict is read from it --
and only the *large companion* (the Monte Carlo samples document) is
store-pinned, via the manifest entry's recorded ``sha256``. The grade stays
a pure function of the git tree: the manifest is read from the tree, no
broker is contacted, and a store-resolved hash never supplies a verdict --
it only lets the existing ``content_hash`` staleness gate compare a pin it
otherwise could not (the bytes were not re-hashed; ``klt artifact
get/verify`` remains the byte-level check)."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ._git_tracked import is_untracked_working_tree_file
from .artifact_verify import URI_SCHEME, ArtifactError, load_manifest
from .env_provenance import find_repo_root, repo_root_for

#: ``citation.content_hash_basis`` when the live hash is the ``sha256`` a
#: committed store manifest records for the pinned companion (issue #5963):
#: the samples bytes were **not** read -- unlike the disk re-hash, this
#: path's ``input_verified`` stays ``None``.
CONTENT_HASH_BASIS_ARTIFACT_MANIFEST = "artifact_manifest"

#: ``content_hash_unresolved["reason"]`` vocabulary: why a declared store
#: pin could not supply a live hash. Named so a failed pin reads as "this
#: input could not be verified", never as a silent ``met`` and never as an
#: exception (issue #5963).
MANIFEST_UNREADABLE = "manifest_unreadable"
MANIFEST_INVALID = "manifest_invalid"
MEMBER_MISSING = "member_missing"
DUPLICATE_MEMBER = "duplicate_member"
AMBIGUOUS_MEMBER = "ambiguous_member"

#: :class:`~.artifact_verify.ArtifactError` codes mapped onto the
#: ``content_hash_unresolved`` reason vocabulary; anything unmapped is still
#: a refusal-to-resolve, reported as an invalid manifest.
_ERROR_CODE_REASONS = {
    "unreadable_input": MANIFEST_UNREADABLE,
    "invalid_manifest": MANIFEST_INVALID,
}


def _named_entries(entries: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    """The manifest entries whose optional ``name`` equals ``name``
    (:func:`~.artifact_verify.load_manifest` already validated each entry,
    so ``name`` is absent or a string -- never another type)."""
    return [entry for entry in entries if entry.get("name") == name]


def _select_member(
    entries: list[dict[str, Any]], member: str | None, samples: str
) -> tuple[dict[str, Any] | None, str | None]:
    """The one manifest entry a store pin names, or ``(None, reason)``.

    An explicit ``member`` (``artifact_member``) must match exactly one
    entry's ``name``: none is :data:`MEMBER_MISSING`, more than one
    :data:`DUPLICATE_MEMBER`. Without one, the default is the envelope's
    own ``samples`` reference -- an exact ``name`` match first, then a
    single basename match (the recorded ``name`` is the store's full
    member path, the ``samples`` reference what the run was invoked with;
    they usually differ in directory only); a basename matching more than
    one entry is :data:`AMBIGUOUS_MEMBER`, never a guess."""
    if member is not None:
        matches = _named_entries(entries, member)
        if len(matches) == 1:
            return matches[0], None
        return None, DUPLICATE_MEMBER if matches else MEMBER_MISSING
    exact = _named_entries(entries, samples)
    if len(exact) == 1:
        return exact[0], None
    if len(exact) > 1:
        return None, DUPLICATE_MEMBER
    basename = os.path.basename(samples)
    by_basename = [
        entry
        for entry in entries
        if isinstance(entry.get("name"), str)
        and os.path.basename(entry["name"]) == basename
    ]
    if len(by_basename) == 1:
        return by_basename[0], None
    if len(by_basename) > 1:
        return None, AMBIGUOUS_MEMBER
    return None, MEMBER_MISSING


def store_pin_samples_entry(
    samples: str, spec: Mapping[str, Any]
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Return the selected samples entry with its recorded name and sha256.

    Called after disk lookup fails. A declared manifest that cannot resolve
    a unique member yields a failure disclosure with its path and reason.
    With no declared manifest, both results are None.
    """
    manifest_path = spec.get("artifact_manifest")
    if not isinstance(manifest_path, str) or not manifest_path:
        return None, None
    try:
        manifest = load_manifest(manifest_path)
    except ArtifactError as exc:
        return None, {
            "artifact_manifest": manifest_path,
            "reason": _ERROR_CODE_REASONS.get(exc.code, MANIFEST_INVALID),
        }
    member = spec.get("artifact_member")
    if not isinstance(member, str):
        member = None
    entry, reason = _select_member(manifest["entries"], member, samples)
    if entry is None:
        return None, {"artifact_manifest": manifest_path, "reason": reason}
    return entry, None


def _resolve_relative_to_report(path: str, spec: dict[str, Any]) -> str | None:
    """Resolve ``path`` -- a document a **file-backed** evidence entry's own
    report *names* (not one the manifest names) -- against that report
    file's own directory, the way a reader who opened the report and
    followed its reference would.

    Returns ``None`` when there is no report file to be relative to (a
    command-backed ``spec`` -- :func:`_resolve_relative_to_spec` already
    resolves such a reference against the producing subprocess's own
    ``cwd``, the command-backed analogue of "the report's own directory";
    or a file-backed ``spec`` with no ``file`` recorded), or when ``path``
    is already absolute (nothing to rebase).

    Issue #2197: `klt yield`'s JSON report records the samples document path
    exactly as it was invoked with -- the ordinary ``klt yield
    mc-samples.json`` run made from inside its own evidence directory
    records ``"samples": "mc-samples.json"``, a path that resolves only from
    that directory. Grading a manifest from the repo root -- the only place
    a manifest with repo-relative evidence paths *can* be graded from --
    previously resolved that path against this process's own cwd instead,
    silently failing to find it. Resolving it against the report file's own
    directory first -- see ``signoff._yield_samples_content_hash`` -- fixes
    that without requiring the manifest or the `klt yield` invocation to
    change.

    Issue #2608: `klt erc`'s spec document (``envelope["spec"]``) is the
    same shape of reference and is resolved the same way -- see
    ``signoff._erc_supply_spec_candidates``. A `klt erc` run made from the
    layout directory records ``"spec": "erc_supply_spec.json"``, which a
    repo-root ``klt signoff --manifest`` could not open before that
    fallback existed.
    """
    if os.path.isabs(path):
        return path
    if spec.get("kind") != "file":
        return None
    file = spec.get("file")
    if not file:
        return None
    return os.path.join(os.path.dirname(file), path)


def _resolve_relative_to_spec(path: str, spec: Mapping[str, Any]) -> str:
    """Resolve a path an envelope *names* (not one the manifest names)
    against the directory the producing run itself used: ``spec["cwd"]`` for
    a command-backed entry, this process's own cwd otherwise.

    Shared by ``signoff._yield_samples_content_hash`` (the `klt yield`
    samples document) and ``signoff._erc_supply_spec_candidates`` (the
    `klt erc` spec document) -- both are "the envelope points at a second
    document this module has to read, because the envelope itself does not
    carry what we need", and both try this resolution as the compatibility
    fallback *after* :func:`_resolve_relative_to_report` (issues #2197 and
    #2608).
    """
    cwd = spec.get("cwd") if spec.get("kind") == "command" else None
    if cwd and not os.path.isabs(path):
        return os.path.join(cwd, path)
    return path


def _resolve_relative_to_checkout(path: str, spec: Mapping[str, Any]) -> str | None:
    """Resolve ``path`` -- a relative reference a **file-backed** evidence
    entry's own report names -- against the report file's own **checkout
    root** (issue #8822): the root :func:`env_provenance.repo_root_for`
    discovers from the report's own location, which is the directory a run
    invoked from that root wrote its paths against.

    Issues #2197 and #2608 taught the envelope-companion lookups to look
    *beside* the report; a producer invoked from the checkout root records
    something else -- ``"samples": "mc/samples.json"``, ``"input": {"path":
    "reports/input.txt"}``, a path relative to the root. That spelling
    resolved only for a caller whose cwd was the root, so one manifest
    graded ``met`` from inside its checkout and ``unmet`` from the parent
    directory. The root belongs to each report, so a fleet's blocks each
    resolve against their own.

    Returns ``None`` when there is nothing to resolve: ``path`` is already
    absolute, the entry is command-backed (:func:`_resolve_relative_to_spec`
    already resolves such a reference against the producing subprocess's
    own ``cwd``), the entry names no report file, or the report is an
    artifact-store URI rather than a file on disk (a fetched envelope has
    no checkout to anchor on); when the report has no ``.git`` ancestor; and
    when the caller's cwd *is* that root -- ``_resolve_relative_to_spec``
    then already names the same file, and a second spelling of it would only
    duplicate an entry in ``content_hash_unresolved["searched"]``.
    """
    if os.path.isabs(path) or spec.get("kind") != "file":
        return None
    root = _checkout_root(spec)
    # Compare only the directories. A symlink in the recorded path determines
    # which directory a subsequent ".." reaches.
    if root is None or root == os.getcwd():
        return None
    return os.path.join(root, path)


def _checkout_root(spec: Mapping[str, Any]) -> str | None:
    """The checkout being graded -- the one basis the envelope-companion
    lookups name.

    For a **file-backed** entry it is the checkout its own report lives in
    (issue #8822): the root :func:`env_provenance.repo_root_for` discovers
    from the report's own location. A fleet checkout may link to a report
    produced in another checkout; the real report's checkout is the one that
    counts.

    For a **command-backed** entry it is the checkout its command runs in
    (issue #9309): ``spec["cwd"]``, or this process's own cwd when none is
    recorded -- the directory ``signoff._resolve_evidence`` launches the
    command in, the command-backed analogue of "the report's own directory".
    That is the anchor :func:`~._git_tracked.repo_scoped_candidates` already
    gives such an entry's ``scope: "repo"`` inputs, so the two cannot drift.
    It is not a recorded path of some other host read against this one:
    the command is launched in that directory before any companion is looked
    up, and a ``cwd`` missing on the grading host fails the launch
    (``command_failed``) instead of reaching a lookup -- so the checkout
    discovered from it belongs to the very run being graded.

    The one spelling of "the checkout being graded":
    :func:`_resolve_relative_to_checkout` resolves against it, and
    ``signoff._yield_samples_content_hash`` names it as the index basis for
    the samples candidates (issue #9292 -- a candidate outside it is
    disclosed alike on every host, whatever repository sits above it there).

    ``None`` when there is none: the entry names no report file, cites an
    artifact-store URI rather than a file on disk (a fetched envelope has no
    checkout to anchor on), or its anchor has no ``.git`` ancestor."""
    if spec.get("kind") == "command":
        return find_repo_root(spec.get("cwd") or os.getcwd())
    file = spec.get("file")
    if spec.get("kind") != "file" or not file or file.startswith(f"{URI_SCHEME}:"):
        return None
    return repo_root_for(os.path.realpath(file))


def _graded_checkout_root(
    spec: Mapping[str, Any], repo_root: str | Path | None
) -> str | None:
    """The one checkout whose git index speaks for an **input artifact**
    (issue #9327 -- the rule #9292 set for yield samples): the explicit
    ``repo_root`` (``klt signoff --repo-root``, issue #2878) when given, else
    :func:`_checkout_root`, so the two cannot drift. A candidate outside it
    -- a legacy absolute host path from the producing run (issue #2340) --
    is asked of no index, whatever repository sits above it on the grading
    host, so a fresh clone and a developer box render alike. ``None`` when
    the entry has no checkout to name; the predicate then discovers one from
    the candidate itself, as before.

    An explicit root is made a real path -- the shape ``find_repo_root``
    returns and :func:`~._git_tracked.is_untracked_working_tree_file`
    compares against."""
    if repo_root is not None:
        return os.path.realpath(repo_root)
    return _checkout_root(spec)


def _companion_candidates(path: str, spec: dict[str, Any]) -> list[str]:
    """Every filesystem path ``path`` -- a document a **file-backed**
    evidence entry's own report names -- could mean from this grading
    context, in the order to try them: relative to the report file's own
    directory (:func:`_resolve_relative_to_report`), then to the report's
    checkout root (:func:`_resolve_relative_to_checkout`), then to the
    directory the producing run itself used (:func:`_resolve_relative_to_spec`).

    Shared by :func:`_index_filtered_companion_candidates` (the `klt yield`
    samples document, for ``signoff._yield_samples_content_hash``) and
    ``signoff_power_delivery._erc_supply_spec_candidates``
    (the `klt erc` spec document) -- both are "the envelope points at a
    second document this module has to read" -- so the two lookups cannot
    drift in where they look (issues #2197, #2608 and #8822). A path named
    twice keeps its first spelling only.
    """
    candidates: list[str] = []
    for candidate in (
        _resolve_relative_to_report(path, spec),
        _resolve_relative_to_checkout(path, spec),
        _resolve_relative_to_spec(path, spec),
    ):
        if candidate is not None and candidate not in candidates:
            candidates.append(candidate)
    return candidates


def _index_filtered_companion_candidates(path: str, spec: dict[str, Any]) -> list[str]:
    """:func:`_companion_candidates` minus the ones the git index does not
    track (#6139, #7195): the `klt yield` ``samples`` candidates that may be
    hashed, and the ones disclosed in ``content_hash_unresolved["searched"]``.

    The index asked is the one of the checkout being graded
    (:func:`_checkout_root`: the report's own for a file-backed entry, the
    command's ``cwd`` for a command-backed one) and no other repository's
    (issues #9292 and #9309). A candidate outside that checkout is kept
    whatever repository happens to sit above the path on the grading host,
    so a fresh clone and a developer box render alike -- kept when it cannot
    be read, hashed when it exists. An entry with no checkout has no basis
    to name, and the predicate discovers one from the path itself, as every
    input artifact does.
    """
    checkout_root = _checkout_root(spec)
    return [
        candidate
        for candidate in _companion_candidates(path, spec)
        if not is_untracked_working_tree_file(candidate, checkout_root=checkout_root)
    ]
