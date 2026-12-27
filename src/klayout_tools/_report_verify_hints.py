"""Diagnostic payloads that make a failed ``--check`` / signoff comparison legible.

Issue #4795. These build *additional, optional* keys only; verdicts and the
``expected``/``actual``/``match`` triple of every comparison are unchanged.
Kept out of :mod:`klayout_tools._report_verify` (and ``lvs``/``signoff``)
because those files are under the per-file size ratchet.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from typing import Any

from . import env_provenance
from ._provenance import sha256_file
from ._report_verify import hash_check, resolve_committed_path
from .pdk_root_token import is_pdk_root_token

#: ``hash_check.field`` for a yield citation (issue #5392): its report has no
#: ``provenance.input``; the compared value is the samples document's sha256.
_YIELD_HASH_FIELD = "samples (sha256 of the named samples document)"
_LVS_OVERRIDE_HINT = "--layout/an absolute path"

#: Issue #10218: why a ``scope: "repo"`` echo whose committed report sits
#: outside every git checkout resolved to no path. No root exists to join the
#: recorded relative path to, so nothing was looked for -- worth saying,
#: because ``actual: null`` on its own reads as "the recorded hash moved".
#: ``--check``'s ``hint`` (:data:`_UNPLACED_REPO_PATH_HINT`) and ``--rerun``'s
#: error (:func:`unplaced_repo_path_rerun_message`, issue #11361) share it
#: and differ only in the mode each remedy names.
_REPO_SCOPED_PATH_UNPLACED = (
    'the recorded path is repo-scoped (scope: "repo") and resolves against '
    "the checkout containing the report, but no git checkout contains the "
    "report's directory ({report_dir})"
)

#: The ``hint`` for that echo on a ``--check`` input line.
_UNPLACED_REPO_PATH_HINT = (
    _REPO_SCOPED_PATH_UNPLACED + "; run --check on a report kept inside the checkout"
)


def _cwd_anchored_hint(cwd: str | None, report_dir: str) -> str:
    """Name the cwd and the checkout a repo-scoped echo would use."""
    repo_root = env_provenance.find_repo_root(report_dir)
    hint = (
        f"a plain path resolves against the current working directory ({cwd}), "
        "not the report's directory; a repo-scoped echo "
        '({path, scope: "repo"}) resolves against the checkout containing the report'
    )
    if repo_root is None:
        return (
            f"{hint}, but no git checkout contains "
            f"the report's directory ({report_dir})"
        )
    return f"{hint} ({repo_root})"


def input_not_found_entry(
    path: str,
    report_path: str,
    found_relative_to_report: str | None,
    *,
    override_hint: str | None = _LVS_OVERRIDE_HINT,
    include_repo_root: bool = False,
    echoed: Any = None,
    override: str | None = None,
) -> dict[str, Any]:
    """The ``input_not_found`` diagnostic for an echoed input path that does
    not name an existing file (issues #2595, #4795).

    - ``path`` -- the path verbatim, as the report recorded it.
    - ``resolved`` -- the absolute path that was actually looked for (a
      ``$PDK_ROOT/`` token no root could place is echoed as recorded, issue
      #8493; so is the recorded relative path of a repo-scoped echo no
      checkout placed, issue #10218 -- nothing was looked for).
    - ``found_relative_to_report`` -- where the input *does* live relative to
      the committed report's directory, or ``None``.
    - ``resolved_against`` -- the directory a relative ``path`` was anchored
      to (the cwd); ``None`` for an absolute path, which has no anchor, and
      for a repo-scoped echo no checkout placed (its anchor, the report's
      checkout, is missing).
    - ``resolved_repo_root`` -- emitted exactly when the caller opts in
      with ``include_repo_root``, whatever ``echoed`` is (an absent echo
      under an override still reports the key, as ``None``). The value is
      the repo root a repo-scoped ``{path, scope}`` echo (issue #5845) was
      anchored on; ``None`` for every other echo shape and whenever
      ``override`` supplied the reported ``path`` (issue #6461: anchored on
      the cwd, not a repo root).
    - ``hint`` -- with the input beside the report, how to reach it, then the
      root each echo shape resolves against (issue #10218); with a plain or
      unplaced path missing everywhere, which root it was resolved against.
      ``None`` for a path looked for as absolute and not beside the report
      (one recorded absolute, or a repo-scoped echo whose checkout exists but
      lacks the file), and for a ``$PDK_ROOT/`` token no root could place
      (not a cwd-anchored path). ``override_hint=None`` (issue #6840) means
      no override flag exists for this input, and the remedy names no flag.
    """
    report_dir = os.path.dirname(os.path.abspath(report_path))
    remedy = (
        f"run --check from the report's directory, or pass {override_hint}"
        if override_hint is not None
        else "run --check from the report's directory"
    )
    # A repo-scoped echo anchors on its checkout, never the cwd, and its
    # recorded relative path reaches here only when no checkout placed it (a
    # placed one is joined onto an absolute root).
    repo_scoped = (
        not override and isinstance(echoed, Mapping) and echoed.get("scope") == "repo"
    )
    unplaced = repo_scoped and not os.path.isabs(path)
    token = is_pdk_root_token(path)
    resolved_against = None if unplaced or os.path.isabs(path) else os.getcwd()
    if unplaced:
        resolved = path
        hint = _UNPLACED_REPO_PATH_HINT.format(report_dir=report_dir)
    else:
        resolved = path if token else os.path.abspath(path)
        if found_relative_to_report is not None:
            # Only a relative path has a report-relative copy, so there is
            # always a cwd to name here.
            anchors = _cwd_anchored_hint(resolved_against, report_dir)
            hint = (
                f"{remedy}; request-file-relative paths resolve against "
                f"{report_dir}; {anchors}"
            )
        elif resolved_against is None or token:
            # A `$PDK_ROOT/` token no root could place is not anchored on the cwd.
            hint = None
        else:
            hint = _cwd_anchored_hint(resolved_against, report_dir)
    entry = {
        "path": path,
        "resolved": resolved,
        "found_relative_to_report": found_relative_to_report,
        "resolved_against": resolved_against,
        "hint": hint,
    }
    if include_repo_root:
        # Key presence is the caller's opt-in, never inferred from `echoed`
        # (a report with no echo + an override still emits it, as `None`).
        # Issue #6461: the value gates on the override *here* -- an override
        # supplied the reported `path` (anchored on the cwd), so the echo's
        # repo root must never name an anchor the path did not use.
        entry["resolved_repo_root"] = (
            env_provenance.find_repo_root(report_dir) if repo_scoped else None
        )
    return entry


def _unplaced_repo_path(echoed: Any) -> str | None:
    """The path a ``scope: "repo"`` echo recorded, for a report that sits
    outside every git checkout so that no root exists to join it to (issue
    #10218). ``None`` for any other echo that resolved to no path --
    ``external``/``absent``, or a repo scope with no path: nothing to locate."""
    if isinstance(echoed, Mapping) and echoed.get("scope") == "repo":
        recorded = echoed.get("path")
        if isinstance(recorded, str) and recorded:
            return recorded
    return None


def unplaced_repo_path_rerun_message(echoed: Any, report_path: str) -> str | None:
    """The ``--rerun`` counterpart of :data:`_UNPLACED_REPO_PATH_HINT` (issue
    #11361): the error for re-running a committed report whose ``scope:
    "repo"`` input echo recorded a path but sits outside every git checkout,
    so no root exists to join that path to.

    ``klt drc --check --rerun`` raises whenever
    :func:`~klayout_tools._report_verify.resolve_committed_path` returns
    ``None``, and until #11361 gave every such report its "no ``file`` field
    to rerun" message -- false for this echo, which does record a path; what
    is missing is the checkout. This names the recorded path and the
    report's directory and offers the one remedy that reaches ``match``: the
    report kept inside the checkout. An explicit input is deliberately not
    offered, because outside a checkout the fresh report records that input
    ``external``, so the rerun ends in ``drifted`` on ``file.path``/
    ``file.scope`` whatever file is passed.

    ``None`` for any other echo that resolved to no path -- an absent field,
    ``scope: "external"``/``"absent"``, or a repo scope with no path -- so
    the caller keeps its own "no ... field to rerun" message. Call it only
    once resolution has returned ``None`` for ``echoed``, as
    :func:`input_hash_check` does :func:`_unplaced_repo_path`: the missing
    checkout is the caller's finding, not re-derived here.
    """
    recorded = _unplaced_repo_path(echoed)
    if recorded is None:
        return None
    report_dir = os.path.dirname(os.path.abspath(report_path))
    return (
        f"cannot resolve the input {recorded!r} recorded by committed report "
        f"{report_path}: "
        + _REPO_SCOPED_PATH_UNPLACED.format(report_dir=report_dir)
        + "; run --rerun on a report kept inside the checkout"
    )


def input_hash_check(
    field: str,
    expected: str | None,
    echoed: Any,
    report_path: str,
    override: str | None = None,
    hasher: Callable[[str | None], str | None] = sha256_file,
    *,
    override_hint: str | None = _LVS_OVERRIDE_HINT,
    include_repo_root: bool = False,
) -> dict[str, Any]:
    """One :func:`~klayout_tools._report_verify.hash_check` entry for an
    input path the committed report echoes back (``klt lvs``'s ``layout``/
    ``reference``/runset ``deck_file``, ``klt drc``'s ``file``, ``klt erc``'s
    ``file``/``spec``), with issue #2595's ``input_not_found`` diagnostic
    attached when that path does not name an existing file.

    Shared by ``klt lvs --check`` (issues #2595, #6223), ``klt drc --check``
    (issue #6466) and ``klt erc --check`` (issue #6655, which until then kept
    a smaller local copy).

    :func:`~klayout_tools._provenance.sha256_file` returns ``None`` both for
    "the file is not there" and (vacuously) for "no path was recorded", so a
    plain ``hash_check`` renders an unresolvable input as ``actual: null`` --
    indistinguishable, to a reader, from a recorded hash that no longer
    matches. That is exactly the confusing shape issue #2595 reported when a
    committed request/report pair with *request-file-relative*
    ``layout``/``reference`` paths is ``--check``ed from a different
    directory.

    This does **not** change where the path is resolved: ``--check`` still
    anchors a relative echoed path to the current working directory, the
    same convention ``klt drc --check``'s ``file`` field uses (re-anchoring
    one verb and not the other would make the two silently disagree). It
    only makes the failure legible, as an *additional*, optional key on the
    entry -- ``expected``/``actual``/``match`` and the resulting ``status``
    are byte-identical to before:

    - ``path`` -- the echoed path verbatim, as the report recorded it.
    - ``resolved`` -- the absolute path that was actually looked for.
    - ``found_relative_to_report`` -- the absolute path the input *does*
      occupy relative to the committed report's own directory, when it is
      there; ``null`` otherwise (including for an echoed absolute path,
      which has no report-relative candidate to try).

    ``hasher`` is the recorded digest form: ``sha256_file`` (bare hex, default;
    ``klt lvs``'s ``environment.*_sha256``) or ``content_hash``
    (``sha256:``-prefixed; the LVS runset deck, issue #6223, and ``klt drc``'s
    ``provenance.input.content_hash``, issue #6466).

    ``override_hint`` may be ``None`` (issues #6840, #6655): the input then
    has no override flag on its verb -- the runset ``deck_file`` on ``klt lvs
    --check``, whose ``--deck-file`` is refused with ``--check``, and every
    ``klt erc --check`` input, since ``--check`` is mutually exclusive with
    ERC's positional ``file``/``spec`` -- and the ``input_not_found`` remedy
    names no flag, only the report directory.

    Issue #2659: ``echoed`` is resolved through
    :func:`klayout_tools._report_verify.resolve_committed_path`, so the
    ``{path, scope}`` object ``layout`` carries today is joined to the repo
    root of the committed report's own directory -- which is precisely the
    case the "known limitation" above describes, now *resolved* for the
    layout side rather than merely diagnosed; ``reference`` too since #4984
    (only a bare-string one keeps the cwd anchoring). An
    entry naming no path at all (``scope: "external"``/``"absent"``, or a
    report with no such field) resolves to ``None`` and renders exactly as
    an absent one always has.

    The two shapes anchor differently, and a report that moved reads as
    drift on whichever line its anchor stopped matching (issue #10218): a
    bare string against the cwd, a ``scope: "repo"`` echo against the
    checkout containing the *report*. With the report outside every
    checkout, that echo resolves to ``None`` like an absent one -- but it
    did record a path, so it is diagnosed from what it recorded (nothing was
    looked for) rather than left as a bare ``actual: null``.
    """
    path = resolve_committed_path(echoed, report_path=report_path, override=override)
    check = hash_check(field, expected, hasher(path))
    found_relative_to_report: str | None = None
    if path is not None and os.path.isfile(path):
        return check
    if path is None:
        path = _unplaced_repo_path(echoed)
    elif not os.path.isabs(path):
        candidate = os.path.join(os.path.dirname(os.path.abspath(report_path)), path)
        if os.path.isfile(candidate):
            found_relative_to_report = os.path.abspath(candidate)
    if path is None:
        return check
    check["input_not_found"] = input_not_found_entry(
        path,
        report_path,
        found_relative_to_report,
        override_hint=override_hint,
        include_repo_root=include_repo_root,
        echoed=echoed,
        override=override,
    )
    return check


#: Issue #11243: the ``reason`` on a ``provenance.input.content_hash`` row whose
#: recorded hash could not be re-derived because the report alone names no
#: path for its input, on the verb that also takes that input as a positional
#: argument beside ``--check``. ``klt extract``'s ``netlist_sha256`` row says
#: the same for the netlist (``supply --netlist FILE``).
_POSITIONAL_INPUT_REASON = (
    "report records no path that resolves from here for its input; "
    "supply the layout as the positional <file> beside --check to verify "
    "this hash"
)


def positional_input_hash_check(
    field: str,
    expected: str | None,
    echoed: Any,
    report_path: str,
    *,
    override: str | None = None,
    hasher: Callable[[str | None], str | None] = sha256_file,
) -> dict[str, Any]:
    """One :func:`~klayout_tools._report_verify.hash_check` entry for an input
    the verb also accepts as a positional argument beside ``--check``
    (``klt extract``'s ``<file>``, issue #2699), with a ``reason`` when the
    report alone cannot locate that input (issue #11243).

    ``echoed`` resolves exactly as it would in the caller's own inline
    ``hash_check``, so ``expected``/``actual``/``match`` are unchanged. When
    that resolves to no path -- a ``scope: "external"``/``"absent"`` echo or
    no field, or a repo-scoped echo whose report sits outside every checkout
    -- the recorded hash could not be compared at all, so the row says which
    argument completes the check:
    :func:`~klayout_tools._report_verify.build_input_check_result` marks it
    ``unverifiable`` and the ``--format text`` heading prints the ``reason``
    (issue #10946). Without a recorded hash the row is ``drifted`` and carries
    nothing: no argument would make it match. With an ``override``, or any
    resolved path, the hash was compared and the entry is the plain one.
    """
    path = resolve_committed_path(echoed, report_path=report_path, override=override)
    check = hash_check(field, expected, hasher(path))
    if path is None and expected is not None:
        check["reason"] = _POSITIONAL_INPUT_REASON
    return check


def deck_not_found_entry(
    recorded: str, name: Any, *, override: bool = False, resolved: str | None = None
) -> dict[str, Any]:
    """The ``deck_not_found`` diagnostic for a ``--engine klayout`` report
    whose deck resolves by no route (issue #5709). Additive key on the
    still-failing ``provenance.deck.content_hash`` check; never a skip.

    - ``recorded`` -- the ``deck`` path the report recorded. The entry's
      ``resolved`` is the ``resolved`` argument when the caller expanded a
      ``$PDK_ROOT/`` token against a root (issue #8493: the path looked for,
      or the token itself when no root could place it), else ``recorded``'s
      absolute form (what was looked for first).
    - ``name`` -- ``provenance.deck.name``, the basename looked up among the
      packaged decks (``packaged_dir``); ``None`` when the report has none.
    - ``hint`` -- how to supply the deck.
    - ``override`` -- ``recorded`` is the ``--deck-file`` path itself, the
      thing that was looked for (a miss is the flag's, not the report's);
      ``name`` is ``None`` (no packaged lookup happened) and the hint names
      the flag instead of suggesting it.
    """
    looked = recorded if resolved is None else resolved
    return {
        "recorded": recorded,
        "resolved": looked if is_pdk_root_token(looked) else os.path.abspath(looked),
        "name": None if override else name,
        "packaged_dir": os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "decks"
        ),
        "hint": (
            "--deck-file names no existing file; point it at the deck "
            "script to verify against"
            if override
            else "pass --deck-file <path to the deck script> to verify against it"
        ),
    }


def _stale_pin_target(
    resolution: Mapping[str, Any],
) -> tuple[str, str | list[str] | None, str]:
    """Return the compared field, its source when known, and the hash to pin."""
    samples = resolution.get("yield_samples_source")
    if isinstance(samples, str):
        if resolution.get("content_hash_basis") == "artifact_manifest":
            return (
                "artifact_manifest.entries[].sha256",
                samples,
                f"the recorded sha256 for {samples}, prefixed with 'sha256:'",
            )
        return (
            _YIELD_HASH_FIELD,
            samples,
            f"the sha256 of the samples document {samples} (samples document)",
        )

    field = "provenance.input.content_hash"
    envelope = resolution.get("envelope")
    provenance = envelope.get("provenance") if isinstance(envelope, Mapping) else None
    block = provenance.get("input") if isinstance(provenance, Mapping) else None
    block = block if isinstance(block, Mapping) else {}
    members = block.get("paths")
    if isinstance(members, list) and members:
        names = []
        for member in members:
            path = member.get("path") if isinstance(member, Mapping) else None
            path = path.get("path") if isinstance(path, Mapping) else path
            if isinstance(path, str):
                names.append(path)
        return (
            field,
            names,
            f"the input-set digest over the files in compared_against ({field})",
        )
    if isinstance(block.get("path"), str):
        path = block["path"]
        return field, path, f"the sha256 of the input artifact {path} ({field})"
    return field, None, f"the envelope's {field} (the recorded input hash)"


def stale_pin(spec: Mapping[str, Any], resolution: Mapping[str, Any]) -> dict[str, Any]:
    """``detail`` for a ``stale_evidence`` verdict: names the failed
    comparison (field / expected / actual, the entry shape ``--check`` emits)
    so the author can tell which input to regenerate or re-pin (issue #4795).

    Issue #4837 adds, additively, ``compared_against`` (what ``actual`` was
    computed over) and ``hint`` (which hash ``content_hash`` must be), plus
    ``pin_is_envelope_file_hash`` when the pin is the cited envelope file's own
    sha256 -- the usual mistake.

    Issue #5837 extends both to a ``provenance.input`` that carries only
    ``content_hash``/``role`` -- the shape ``build_provenance`` emits, with no
    ``path``/``paths`` to name in ``compared_against``: the hint states the pin
    must be the envelope's recorded input hash, and the envelope-own-hash check
    still flags a pin of the evidence file's own sha256.

    Issue #9486: that own-hash check hashes the file grading *read*
    (``resolution["local_file"]``, falling back to the label exactly as
    :func:`~klayout_tools.signoff_artifact.evidence_file_of` does -- read
    inline here because a shared-core module may not import the ``signoff``
    group), never the citation label: for an ``artifact:`` URI
    ``resolution["file"]`` is not a path, so hashing it found nothing and the
    flag could never be set. The prose still names the label.
    """
    expected = spec.get("content_hash")
    actual = resolution["content_hash"]
    if resolution.get("content_hash_basis") == "evidence_file":
        path = resolution["file"]
        return {
            "content_hash_pin": "stale",
            "hash_check": hash_check(
                "evidence_file (sha256 of the cited evidence file)", expected, actual
            ),
            "compared_against": path,
            "hint": (
                f"content_hash must be the sha256 of the evidence file itself ({path})"
            ),
        }
    field, source, what = _stale_pin_target(resolution)
    detail: dict[str, Any] = {
        "content_hash_pin": "stale",
        "hash_check": hash_check(field, expected, actual),
    }
    if source is not None:
        detail["compared_against"] = source
    hint = f"content_hash must be {what}, not the hash of the evidence envelope file"
    label = resolution.get("file")
    evidence_file = resolution.get("local_file", label)
    own = sha256_file(evidence_file) if isinstance(evidence_file, str) else None
    if own is not None and expected == f"sha256:{own}":
        hint = (
            "the pinned content_hash is the sha256 of the evidence envelope "
            f"file {label} itself; " + hint
        )
        detail["pin_is_envelope_file_hash"] = True
    detail["hint"] = hint
    return detail
