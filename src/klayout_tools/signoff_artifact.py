"""Resolve manifest-backed signoff citations to verified files for one grading run."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from functools import wraps
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, ParamSpec

from ._git_tracked import is_untracked_working_tree_file, repo_scoped_candidates
from .artifact_objects import fetch_to
from .artifact_verify import (
    URI_SCHEME,
    ArtifactError,
    load_manifest,
    resolve_broker,
    target_for_entry,
    uri_key,
)
from .signoff_store_pin import (
    _graded_checkout_root,
    _resolve_relative_to_checkout,
    _resolve_relative_to_spec,
)
from .signoff_unmet_reasons import _REASON_UNVERIFIABLE_PROVENANCE

#: Per kind, the top-level envelope field(s) naming the **input artifact**
#: whose bytes ``provenance.input.content_hash`` covers -- the file
#: :func:`~.signoff._verify_input_artifact` re-hashes to check that self-reported hash
#: against the artifact itself (issue #2196).
#:
#: Each entry is the producing verb's own ``input_path=`` argument to
#: :func:`klayout_tools._provenance.build_provenance`, named by the field
#: that run echoes it back under -- so this table cannot claim to verify a
#: hash of something the envelope does not actually point at:
#:
#: - ``drc``/``extract``/``erc`` -- ``file``, the layout stream each ran on.
#: - ``lvs`` -- ``layout``: the *layout side* is what `klt lvs` hashes into
#:   ``provenance.input`` (issue #1969), either the GDS/OASIS stream of the
#:   ``layout.file`` request shape or the SPICE file of the pre-extracted
#:   ``layout.netlist`` one. ``reference`` is deliberately **absent**: the
#:   reference netlist is pinned under ``environment.reference_sha256``, a
#:   different digest, so re-hashing it here would compare two unrelated
#:   values and report a mismatch that is not one.
#: - ``sim`` -- ``netlist``, the SPICE deck it simulated.
#: - ``pex`` -- ``layout``: `klt pex` republishes its own `klt extract`
#:   run's ``provenance`` block verbatim (``pex.py``), and that run's input
#:   is this layout stream.
#: - ``sta`` -- ``def_path`` when the run was given a DEF, else
#:   ``verilog_path``, mirroring `klt sta`'s own
#:   ``input_path = def_path if has_def else verilog_path`` branch. Ordered,
#:   and only the first *present* field is consulted, so the two can never
#:   be crossed.
#:
#: Yield verifies samples separately in :func:`~.signoff._yield_samples_content_hash`.
#: A successful re-hash sets ``input_verified`` to true. A digest supplied by
#: the committed store manifest leaves it null (#5963).
#: ``functional-verification``/``power``/``place-and-route``
#: populate no ``provenance.input`` at all today, or echo no path for
#: the artifact they hashed (`klt place-and-route` pins the gate-level
#: netlist it placed but echoes only its *outputs*); ``error`` envelopes
#: carry no verdict to anchor.
#:
#: ``generic`` is deliberately absent from this table -- a generic
#: envelope's author chooses their own field names, so this module must
#: never guess which one is the artifact. It is handled by a separate,
#: **opt-in** branch in :func:`input_artifact_value` instead (issue
#: #2403): an envelope that sets ``provenance.input.path`` is asking to be
#: verified against it; one that does not keeps ``input_verified: null``,
#: unchanged from before this field existed.
_INPUT_ARTIFACT_FIELDS: dict[str, tuple[str, ...]] = {
    "drc": ("file",),
    "extract": ("file",),
    "erc": ("file",),
    "lvs": ("layout",),
    "sim": ("netlist",),
    "pex": ("layout",),
    "sta": ("def_path", "verilog_path"),
    "lef-abstract": ("file",),
    "seam-check": ("file",),
}


def input_artifact_value(kind: str, envelope: Mapping[str, Any]) -> Any:
    """Return the first named input that the producer hashed."""
    for field in _INPUT_ARTIFACT_FIELDS.get(kind, ()):
        if envelope.get(field) is not None:
            return envelope[field]
    if kind in ("generic", "model-run"):
        provenance = envelope.get("provenance")
        input_block = (
            provenance.get("input") if isinstance(provenance, Mapping) else None
        )
        if isinstance(input_block, Mapping):
            return input_block.get("path")
    return None


class ArtifactUnavailable(Exception):
    """The URI and broker or manifest failure reported by this citation."""

    def __init__(self, uri: str, problem: str) -> None:
        super().__init__(problem)
        self.detail = {"artifact": uri, "problem": problem}


_Params = ParamSpec("_Params")
_Grade = tuple[str, str | None, dict[str, Any] | None, dict[str, Any]]


def report_artifact_unavailable(
    grade: Callable[_Params, _Grade],
) -> Callable[_Params, _Grade]:
    """Grade a single or compound citation with an unavailable artifact as unmet."""

    @wraps(grade)
    def wrapped(*args: _Params.args, **kwargs: _Params.kwargs) -> _Grade:
        try:
            return grade(*args, **kwargs)
        except ArtifactUnavailable as exc:
            return "unmet", "artifact_unavailable", None, exc.detail

    return wrapped


_Resolve = Callable[..., tuple[dict[str, Any] | None, str | None]]


def unavailable_is_unresolved(resolve: _Resolve) -> _Resolve:
    """Adapt an evidence resolver for the static spec-row projection (#5691).

    Grading reports an unavailable artifact on the item axis
    (:func:`report_artifact_unavailable`); the projection re-resolves the same
    citation and must read it as "did not resolve", never raise.
    """

    @wraps(resolve)
    def wrapped(*args: Any, **kwargs: Any) -> tuple[dict[str, Any] | None, str | None]:
        try:
            return resolve(*args, **kwargs)
        except ArtifactUnavailable:
            return None, "artifact_unavailable"

    return wrapped


class _ArtifactResolver:
    def __init__(self, manifests: list[str], directory: str) -> None:
        self.manifests = manifests
        self.directory = directory
        self.entries: dict[str, dict[str, dict[str, Any]]] = {}
        self.files: dict[str, str] = {}
        self.failures: dict[str, str] = {}

    def _entry(self, uri: str) -> dict[str, Any]:
        key = uri_key(uri)
        for path in self.manifests:
            if path not in self.entries:
                by_key: dict[str, dict[str, Any]] = {}
                for entry in load_manifest(path)["entries"]:
                    by_key.setdefault(uri_key(entry["uri"]), entry)
                self.entries[path] = by_key
            if key in self.entries[path]:
                return self.entries[path][key]
        raise ArtifactError(
            f"no entry for {uri} in the given artifact manifest(s)", "no_entry"
        )

    def resolve(self, uri: str) -> str:
        if uri in self.failures:
            raise ArtifactUnavailable(uri, self.failures[uri])
        if uri not in self.files:
            try:
                target = target_for_entry(self._entry(uri))
                path = os.path.join(
                    self.directory, f"{len(self.files)}-{target.sha256}"
                )
                fetch_to(resolve_broker(None), target, path)
                self.files[uri] = path
            except ArtifactError as exc:
                problem = f"{exc.code}: {exc}"
                self.failures[uri] = problem
                raise ArtifactUnavailable(uri, problem) from exc
        return self.files[uri]


_resolver: ContextVar[_ArtifactResolver | None] = ContextVar(
    "signoff_artifact_resolver", default=None
)


@contextmanager
def artifact_resolution(manifests: Iterable[str] | None) -> Iterator[None]:
    """Keep verified files and parsed manifests local to this grading run."""
    paths = list(manifests or ())
    temp = (
        TemporaryDirectory(prefix=".klt-signoff-artifact-")
        if paths
        else nullcontext(None)
    )
    with temp as directory:
        token = _resolver.set(
            _ArtifactResolver(paths, directory) if directory is not None else None
        )
        try:
            yield
        finally:
            _resolver.reset(token)


def citation_uri(value: Any) -> str | None:
    """Extract an artifact URI from a path or a repo-scoped path record."""
    if isinstance(value, Mapping) and value.get("scope") == "repo":
        value = value.get("path")
    if not isinstance(value, str) or not value.startswith(f"{URI_SCHEME}:"):
        return None
    return value


def materialize_citation(value: Any) -> str | None:
    """Return a verified file for an artifact URI, or None for ordinary path values."""
    uri = citation_uri(value)
    if uri is None:
        return None
    resolver = _resolver.get()
    if resolver is None:
        raise ArtifactUnavailable(
            uri, "no_manifest: no artifact manifest given (pass --artifact-manifest)"
        )
    return resolver.resolve(uri)


def evidence_file_of(resolution: Mapping[str, Any]) -> str | None:
    """The file grading read ``resolution``'s evidence from -- the path every
    site deriving an evidence directory must start from (issue #9478).

    ``resolution["file"]`` is the citation *label* exactly as the manifest
    wrote it. For an ``artifact:`` URI that is not a path, and
    ``os.path.abspath`` of it lands under this process's cwd, so
    ``find_repo_root`` could walk into whatever checkout the grader happens to
    sit in and resolve a root the evidence never implied. ``resolution
    ["local_file"]`` is ``materialize_citation(file) or file`` -- what
    ``signoff._resolve_evidence`` re-hashed -- and is ``None`` for
    command-sourced evidence, which has no file. A resolution that predates
    the key falls back to its label, the same string for a plain-path
    citation. Read the key, never call :func:`materialize_citation` again
    here: that would re-resolve the artifact per site and raise
    :class:`ArtifactUnavailable` outside the resolver context."""
    return resolution.get("local_file", resolution.get("file"))


def evidence_dir_of(resolution: Mapping[str, Any]) -> str | None:
    """The directory of :func:`evidence_file_of` -- the base a relative input
    path an envelope names is resolved against -- or ``None`` when the
    evidence is command-sourced (issue #9478)."""
    evidence_file = evidence_file_of(resolution)
    return os.path.dirname(os.path.abspath(evidence_file)) if evidence_file else None


def resolve_input_artifact_value(
    value: Any,
    spec: Mapping[str, Any],
    evidence_dir: str | None,
    repo_root: str | Path | None = None,
) -> list[str]:
    """Every filesystem path one input-artifact field's raw envelope
    ``value`` could mean **from this grading context** -- ``[]`` when the
    value's shape cannot be resolved here. Shared by every per-field branch
    in :func:`_input_artifact_candidates`, native and ``generic`` alike, so
    the two agree on exactly one resolution convention.

    A path an envelope names is not portable: it was written relative to
    whatever directory the producing run used, which is not necessarily the
    one grading happens in. Rather than guess a single interpretation, this
    returns each plausible one and lets :func:`_verify_input_artifact`
    prefer a *match* over a mismatch, so a coincidentally same-named file
    beside the envelope can never turn a genuinely fresh citation into a
    reported mismatch:

    - as the producing run itself named it -- :func:`_resolve_relative_to_spec`
      (``spec["cwd"]`` for a command-backed entry, this process's cwd
      otherwise), the same convention `klt drc --check`/`klt lvs --check`
      re-hash a committed report under;
    - relative to the **evidence file's own directory**, for a file-backed
      entry. This is the case the two ``--check`` modes document as a known
      limitation (``lvs.py``): ``klt lvs`` echoes ``layout``/``reference``
      exactly as the *request document* gave them, so evidence committed
      beside its inputs (``examples/signoff/`` -- ``lvs.json`` naming
      ``layout.spice``) is only resolvable this way.
    - for an **absolute** string, the evidence directory joined with the
      path's *basename* (issue #2340). A legacy `klt drc`/`klt extract`/
      `klt erc` envelope records its layout exactly as invoked -- often an
      absolute ``$PWD/...`` host path from the producing run's checkout,
      which never exists in a different one (a CI runner, another
      worktree). When the artifact is committed beside its evidence under
      the same name, this candidate finds it. It is appended *after* the
      as-named candidate, and like every candidate here it only ever
      verifies on a **hash match**: a same-named file with different bytes
      reports a mismatch (``False``) unless another candidate matches, and
      it never verifies on its name alone.
    - for a **relative** string, the **evidence file's own checkout root**
      (issue #8822, :func:`~.signoff_store_pin._resolve_relative_to_checkout`):
      a run invoked from its checkout root records a plain root-relative
      path, which only a caller whose cwd *is* that root could follow --
      the same manifest then graded ``met`` inside the checkout and
      ``unmet`` from its parent. The root is discovered per evidence file,
      so a fleet's blocks each resolve against their own; the same
      matching-digest selection above decides, never the name.

    The ``{path, scope}`` shape (issue #1261 -- `klt sim`'s ``netlist``,
    `klt pex`'s ``layout``; issue #2879 -- `klt sta` schema 2's
    ``def_path``/``verilog_path``; issue #2403 -- a ``generic`` envelope's
    opt-in ``provenance.input.path``) is resolved against the repo root discovered
    from the evidence file's own location, which is what ``scope: "repo"``
    means by construction. ``scope: "external"`` carries no path at all (it
    is ``null`` on purpose, so a host-specific absolute path never lands in
    committed evidence) and is therefore unresolvable here -- correctly
    reported as "not verified" rather than guessed at.

    ``repo_root`` (``klt signoff --repo-root``, issue #2878) names that root
    explicitly and replaces the discovery: evidence graded outside any git
    checkout (a source archive, a vendored copy, an unpacked CI artifact)
    has no ``.git`` ancestor to find, so every repo-scoped path would be
    unresolvable without it. The caller validates the directory exists --
    an explicit root is never second-guessed by a ``.git`` walk here.

    **The grading basis is the git index, not the working tree** (issue
    #5857): a candidate inside a functioning checkout whose index does
    not track it is dropped here -- :mod:`klayout_tools._git_tracked`
    holds the contract and the fallbacks. Only the graded checkout's index
    speaks (issue #9327, :func:`~.signoff_store_pin._graded_checkout_root`):
    a candidate outside it is kept on every host.
    """
    root = _graded_checkout_root(spec, repo_root)
    return [
        candidate
        for candidate in _input_artifact_candidates_unfiltered(
            value, spec, evidence_dir, repo_root
        )
        if not is_untracked_working_tree_file(candidate, checkout_root=root)
    ]


def _input_artifact_candidates_unfiltered(
    value: Any,
    spec: Mapping[str, Any],
    evidence_dir: str | None,
    repo_root: str | Path | None = None,
) -> list[str]:
    """:func:`resolve_input_artifact_value` before its git-index filter --
    every candidate as the resolution convention derives it, so the two
    cannot drift. Only :func:`unverifiable_input_reason` asks for these, on a
    refusal path, to say which candidates the filter dropped."""
    local = materialize_citation(value)
    if local is not None:
        return [local]
    candidates: list[str] = []
    if isinstance(value, str) and value:
        candidates.append(_resolve_relative_to_spec(value, spec))
        if evidence_dir is not None:
            if not os.path.isabs(value):
                candidates.append(os.path.join(evidence_dir, value))
            else:
                # Issue #2340: a legacy absolute host path from the producing
                # run's checkout -- also try its basename beside the evidence.
                basename = os.path.basename(value)
                if basename:
                    candidates.append(os.path.join(evidence_dir, basename))
        checkout_relative = _resolve_relative_to_checkout(value, spec)
        if checkout_relative is not None:
            candidates.append(checkout_relative)
    elif isinstance(value, Mapping) and value.get("scope") == "repo":
        candidates.extend(repo_scoped_candidates(value, spec, evidence_dir, repo_root))
    return list(dict.fromkeys(candidates))


#: ``reason`` on the one ``detail.artifact_binding.members[]`` entry an
#: unverifiable single-path binding carries (issue #9471), so the reader can
#: tell which remedy applies: commit the artifact, restore or re-point it,
#: make it readable, name a repo root, or re-produce the evidence. All but
#: ``no_recorded_hash`` reuse the vocabulary of
#: :mod:`klayout_tools.signoff_sim_closure`'s ``unverifiable[]`` rows.
_NO_RECORDED_HASH = "no_recorded_hash"
_UNRESOLVABLE_SCOPE = "unresolvable_scope"
_UNTRACKED = "untracked"
_UNREADABLE = "unreadable"
_NOT_FOUND = "not_found"

#: ``detail.hint`` for each ``reason`` above -- the remedy the reason implies.
_REASONS: dict[str, str] = {
    _NO_RECORDED_HASH: (
        "provenance.input.content_hash names no hash to re-hash the artifact "
        "against; re-produce the envelope with one"
    ),
    _UNRESOLVABLE_SCOPE: (
        'no repo root resolved the {path, scope: "repo"} input; pass '
        "--repo-root or grade from inside the checkout"
    ),
    _UNTRACKED: (
        "the git index does not track the bound artifact, and the index -- "
        "not the working tree -- is the grading basis (issue #5857): `git add` "
        "and commit it, or point provenance.input.path at a committed file"
    ),
    _UNREADABLE: (
        "the bound artifact is on disk here but is not a file the grader can "
        "read; check that provenance.input.path names a file, and its permissions"
    ),
    _NOT_FOUND: (
        "the bound artifact is not on disk from this grading context; restore "
        "it (git checkout -- <path> for a tracked file deleted from the working "
        "tree) or fix provenance.input.path"
    ),
}


def unverifiable_input_reason(
    value: Any,
    recorded_hash: Any,
    spec: Mapping[str, Any],
    evidence_dir: str | None,
    repo_root: str | Path | None = None,
) -> str:
    """Why the input artifact ``value`` could not be re-hashed against
    ``recorded_hash`` from this grading context (issue #9471) -- one of the
    ``_REASONS`` keys. Re-derives the pre-filter candidates, so it runs only
    on a refusal path; the happy path pays nothing.

    ``untracked`` is asked of the git index, never of the working tree: a
    candidate the index does not track is as untracked when absent (a fresh
    clone of a never-committed file) as when present (the producing host), so
    the cause reads alike everywhere, as #5857 already made the verdict. A
    candidate that is on disk takes precedence over one that is not, and a
    dropped one over a kept one.
    """
    if not (isinstance(recorded_hash, str) and recorded_hash):
        return _NO_RECORDED_HASH
    candidates = _input_artifact_candidates_unfiltered(
        value, spec, evidence_dir, repo_root
    )
    if not candidates:
        return _UNRESOLVABLE_SCOPE
    root = _graded_checkout_root(spec, repo_root)  # the filter's root (#9327)
    dropped = [
        c for c in candidates if is_untracked_working_tree_file(c, checkout_root=root)
    ]
    if any(os.path.isfile(c) for c in dropped):
        return _UNTRACKED
    if any(os.path.exists(c) for c in candidates):
        return _UNREADABLE
    return _UNTRACKED if dropped else _NOT_FOUND


def unverifiable_input_refusal(
    resolution: Mapping[str, Any],
    repo_root: str | Path | None,
    detail: dict[str, Any] | None,
) -> str:
    """:data:`~.signoff_unmet_reasons._REASON_UNVERIFIABLE_PROVENANCE` for an
    anchored citation whose input artifact did not verify (``input_verified``
    ``None``), filling ``detail`` for a single-path binding (issue #9471):
    ``artifact_binding.members`` names the bound artifact with the
    :func:`unverifiable_input_reason` cause, and ``hint`` the remedy. A set
    binding already reports its members and is left alone; its ``hint`` is
    composed beside them (:func:`~.signoff_check_members.add_input_members_detail`)."""
    if detail is None or resolution.get("input_members"):
        return _REASON_UNVERIFIABLE_PROVENANCE
    value = input_artifact_value(resolution["kind"], resolution["envelope"])
    # The evidence directory grading itself used: the *materialized* file for
    # an ``artifact:`` URI citation (``resolution["file"]`` is the label as the
    # manifest wrote it, and ``abspath`` of a URI lands under this process's
    # cwd), the path itself otherwise -- ``materialize_citation(file) or file``,
    # as ``signoff._resolve_evidence`` derives ``local_file``. The resolver
    # caches by URI, so this is a dict hit, not a second fetch.
    file_label = resolution.get("file")
    local_file = (
        (materialize_citation(file_label) or file_label) if file_label else None
    )
    reason = unverifiable_input_reason(
        value,
        resolution["content_hash"],
        resolution["spec"],
        os.path.dirname(os.path.abspath(local_file)) if local_file else None,
        repo_root,
    )
    detail["artifact_binding"] = {
        "members": [
            {
                "path": value.get("path") if isinstance(value, Mapping) else value,
                "content_hash": resolution["content_hash"],
                "status": "unverifiable",
                "reason": reason,
            }
        ]
    }
    detail["hint"] = _REASONS[reason]
    return _REASON_UNVERIFIABLE_PROVENANCE
