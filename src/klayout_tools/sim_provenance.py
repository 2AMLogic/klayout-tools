"""Report provenance for a staged off-host `klt sim` job (issue #5325).

`sim_staging` stages the files; this module shapes what the report *says*
about them, so the two concerns stay separable -- and so neither
`sim.py` nor `sim_staging.py` has to grow past the per-file size ratchet
(`scripts/README.md`).

Two fields live here:

- ``environment.staged_model_inputs[].transform`` -- what staging did to a
  file whose ``sha256`` therefore differs from its ``source_sha256``.
  Present exactly when ``rewritten`` is true, so a reader can tell an
  expected rewrite from a content change.
- ``environment.pdk_revision_asserted`` -- the caller's own claim about the
  PDK revision behind the staged models (``options.pdk_revision``). It is
  *caller-asserted*, never worker-observed, and is deliberately kept out of
  ``worker_environment.pdk``, which describes the runner's image tree.

Since issue #5593 a third sits beside the second when a worker-observed
stamp exists to compare it with:

- ``environment.pdk_revision_comparison`` -- the advisory result of
  comparing the asserted value with each worker's stamp (match by sha256, by
  ``SOURCES`` revision token or by the ``open_pdks <token>`` line carrying
  it; mismatch otherwise; ``not_comparable`` when no readable stamp). It
  never changes the run's outcome -- enforcement of a pin is #3462's, not
  this field's.

:func:`staged_environment` gathers the report keys of one staged job. On a
real run they are the two fields above; a ``--dry-run`` instead previews the
staged netlist closure (issue #11335), which this module also owns:

- ``staged_includes[]`` -- every include the stager would ship, as
  ``{"name", "source_path", "sha256"}``: the job-relative staged name, the
  client path the stager read and the digest of those bytes, which is the
  value ``environment.netlist_closure[]`` records for the same file.
  ``sim_staging`` decides which files leave the client, and a netlist may
  ``.include`` an absolute path outside ``$PDK_ROOT`` -- another install's
  ``design.ngspice``, say -- that it reads on this host and uploads under a
  job-relative name. Before this preview a client could not see, before
  submitting, which file would ship or what its ``sha256`` was: the
  collected report pinned the digest only once the job had been paid for,
  and -- under the committable-evidence rule of issues #9454 and #9460 --
  with ``path: null``, so not where the file came from.
- ``closure_warnings`` -- with ``models.pdk`` naming a variant, one warning
  per staged include that sits in a PDK install directory (under
  ``libs.tech``/``libs.ref``, the markers :mod:`klayout_tools.pdk` resolves
  an install by). The stager leaves a file under ``$PDK_ROOT`` or
  ``models.pdk_root`` to the runner, so a staged include in a PDK tree is
  from neither, and the job ships it at a revision the ``models.pdk`` stamp
  does not describe -- while ``pdk_stamp_comparison`` still reads ``match``.
  A repo-local DUT is in no PDK tree and warns nothing.

A dry run is read on the client before anything is submitted and is not
committed evidence, so it may carry client paths -- it already echoes the
request's own ``netlist`` and ``models_lib``. The collected report is
unchanged: its external closure entries keep ``path: null``. A deck-list dry
run stages at declared relative paths instead of rewriting, so it lists its
includes in ``staged_files[]``; :func:`deck_staged_entry` gives those
entries the same ``source_path`` and ``sha256``.
"""

from __future__ import annotations

import hashlib
import os
from typing import TYPE_CHECKING, Any

from ._provenance import sha256_file, sha256_file_required
from .pdk import PdkNotFoundError, find_pdk
from .pdk_store import sources_revision_token
from .sim_errors import SimError
from .sim_osdi_manifest import STAGED_KIND as STAGED_MANIFEST_KIND

if TYPE_CHECKING:
    from .sim_staging import StagedFile, StagedModelAsset, StagedNetlist, StagedSimJob

_PDK_MARKER_DIRS = ("libs.tech", "libs.ref")

#: ``staged_model_inputs[].transform`` for a file whose ``.include``/``.lib``
#: targets were rewritten to flat job-relative names.
STAGED_TRANSFORM_INCLUDE_REWRITE = "include-path-rewrite"
#: ... and for a build manifest written from the judged sidecar (#12279).
STAGED_TRANSFORM_MANIFEST = "build-manifest-projection"


def deck_pdk_root(pdk: dict[str, Any] | None, engine: str) -> str | None:
    """The PDK root a local run pins ``$PDK_ROOT`` to, or ``None`` to leave it
    to the environment.

    For ``ngspice`` it is the install resolved for ``models.pdk`` /
    ``models.pdk_root`` (``pdk`` is that :func:`~klayout_tools.pdk.find_pdk`
    result): the deck writer expands an ``.include`` target with it and the
    engine inherits it as ``$PDK_ROOT``. The resume key and the report's
    ``runner_sha256`` take the same value, so both read the file the engine
    is handed (issues #10544, #10556). An ``xyce`` run, and a request that
    resolved no install, read the environment.
    """
    return pdk["root"] if pdk and engine == "ngspice" else None


def request_pdk_root(request: dict[str, Any]) -> str | None:
    """:func:`deck_pdk_root` for a deck-list run on this host (issue #11826):
    the install ``models.pdk`` / ``models.pdk_root`` resolves to here. ``None``
    -- leave the environment as it is -- without ``models.pdk``, or when it
    resolves to no install: the decks may need no PDK file at all."""
    models = request.get("models") or {}
    variant, root = models.get("pdk"), models.get("pdk_root")
    if not isinstance(variant, str) or not variant:
        return None
    try:
        pdk = find_pdk(variant=variant, root=root if isinstance(root, str) else None)
    except PdkNotFoundError:
        return None
    return deck_pdk_root(pdk, "ngspice")


def closure_entries(
    staged: StagedNetlist, repo_root: str | None
) -> list[dict[str, Any]]:
    """Source identities in staging order, followed by worker-resolved targets.

    Each hashed entry's ``{path, scope}`` comes from
    :func:`klayout_tools.sim_closure_paths.entry_fields`: the shared
    normalizer's answer, or -- only inside a ``klt sim`` run that opted in
    (issue #10246) -- a Git-ignored file's path under ``repo-ignored``.
    """
    from . import env_provenance_repo, sim_closure_paths

    entries: list[dict[str, Any]] = []
    # One git call for the whole closure, not one per entry (issue #9460).
    env_provenance_repo.prime_exclusions(
        repo_root, [item.source_path or item.local_path for item in staged.files]
    )
    for item in staged.files:
        source = item.source_path or item.local_path
        entry = sim_closure_paths.entry_fields(source, repo_root)
        entry["sha256"] = (
            sha256_file(source)
            if item.source_bytes is None
            else hashlib.sha256(item.source_bytes).hexdigest()
        )
        entries.append(entry)
    for target, reason in staged.host_resolved_detail:
        entries.append({"target": target, "sha256": None, "unhashed_reason": reason})
    return entries


def staged_asset_json(asset: StagedModelAsset) -> dict[str, Any]:
    """The report document for one staged model file (issue #2668's shape,
    plus ``transform`` when the file was rewritten)."""
    doc: dict[str, Any] = {
        "name": asset.name,
        "field": asset.field,
        "kind": asset.kind,
        "sha256": asset.sha256,
        "rewritten": asset.rewritten,
        "source_sha256": asset.source_sha256 if asset.rewritten else asset.sha256,
    }
    if asset.rewritten:
        doc["transform"] = (
            STAGED_TRANSFORM_MANIFEST
            if asset.kind == STAGED_MANIFEST_KIND
            else STAGED_TRANSFORM_INCLUDE_REWRITE
        )
    return doc


def source_fields(item: StagedFile) -> dict[str, str]:
    """``{"source_path", "sha256"}`` of one staged file: the client path the
    stager read it from, and the SHA-256 of those source bytes -- never that
    of the rewritten copy the worker receives."""
    source = item.source_path or item.local_path or ""
    return {"source_path": source, "sha256": sha256_file_required(source)}


def deck_staged_entry(item: StagedFile) -> dict[str, str]:
    """One ``staged_files[]`` entry of a deck-list ``--dry-run``: the staged
    name, what the file is (the deck, a declared input or a staged include,
    as the stager labelled it), and the file's :func:`source_fields`
    (issue #11335)."""
    return {"name": item.staged_name, "kind": item.label, **source_fields(item)}


def pdk_install_dir(path: str) -> str | None:
    """The PDK install directory ``path`` sits in, or ``None`` when it is in
    no PDK tree: the directory holding its first ``libs.tech``/``libs.ref``
    component -- a variant directory in the nested layout, the install
    itself in the flat one."""
    parts = os.path.normpath(path).split(os.sep)
    for index, part in enumerate(parts):
        if part in _PDK_MARKER_DIRS:
            return os.sep.join(parts[:index]) or os.sep
    return None


def foreign_pdk_warnings(
    includes: list[dict[str, str]], request: dict[str, Any]
) -> list[str]:
    """One warning per staged include that sits in a PDK install directory,
    when ``models.pdk`` names a variant; ``[]`` otherwise (issue #11335).

    The stager leaves a file under ``$PDK_ROOT`` or ``models.pdk_root`` to
    the runner, so a staged include in a PDK tree is from neither: the job
    ships it at a revision the ``models.pdk`` stamp does not describe. A
    file in no PDK tree -- a repo-local DUT -- is nothing to warn about.
    """
    variant = (request.get("models") or {}).get("pdk")
    if not variant:
        return []
    warnings = []
    for entry in includes:
        install = pdk_install_dir(entry["source_path"])
        if install is not None:
            warnings.append(
                f"staged include {entry['name']!r} comes from another PDK tree, "
                f"{entry['source_path']}, which is neither under $PDK_ROOT nor "
                f"models.pdk_root: the job ships a file the models.pdk "
                f"{variant!r} stamp does not describe"
            )
    return warnings


def staged_environment(
    staged_job: StagedSimJob, request: dict[str, Any], *, enabled: bool, dry_run: bool
) -> dict[str, Any]:
    """The additive report keys for one staged off-host job (issue #2668).

    Under ``options.stage_model_inputs`` (``enabled``): ``staged_model_inputs``
    and ``pdk_revision_asserted``. On a ``dry_run``: the preview of the
    staged netlist closure, ``staged_includes`` -- one ``{"name",
    "source_path", "sha256"}`` per include the stager would ship, the netlist
    itself excepted, in staging order -- and ``closure_warnings``
    (:func:`foreign_pdk_warnings`; issue #11335). A real run without the
    option gets ``{}``, so its ``environment`` gains no key.
    """
    fields: dict[str, Any] = {}
    if enabled:
        fields["staged_model_inputs"] = [
            asset.to_json() for asset in staged_job.model_assets
        ]
        fields.update(pdk_revision_environment(request))
    if dry_run:
        includes = [
            {"name": item.staged_name, **source_fields(item)}
            for item in staged_job.netlist.includes
        ]
        fields["staged_includes"] = includes
        fields["closure_warnings"] = foreign_pdk_warnings(includes, request)
    return fields


def pdk_revision_asserted(request: dict[str, Any]) -> str | None:
    """Validate and return ``request.options.pdk_revision``: absent ->
    ``None``, anything but a non-empty string is a :class:`SimError`.

    Called for *every* run -- every backend, staging on or off -- so a
    malformed value is a named exit-1 error rather than a silently dropped
    one. Only a run that actually stages model inputs off-host echoes it
    (:func:`pdk_revision_environment`, and docs/cli/sim.md's option table).
    """
    options = request.get("options") or {}
    if not isinstance(options, dict) or "pdk_revision" not in options:
        return None
    value = options["pdk_revision"]
    if not isinstance(value, str) or not value.strip():
        raise SimError(
            f"request.options.pdk_revision must be a non-empty string (got {value!r})"
        )
    return value


def pdk_revision_environment(request: dict[str, Any]) -> dict[str, Any]:
    """The additive ``environment`` key a declared ``options.pdk_revision``
    contributes -- ``{}`` when the request declared none."""
    asserted = pdk_revision_asserted(request)
    if asserted is None:
        return {}
    return {"pdk_revision_asserted": {"value": asserted, "scope": "caller-asserted"}}


def _is_sources_revision_line(value: str, token: str) -> bool:
    """Whether a stripped asserted ``options.pdk_revision`` is the ``SOURCES``
    revision line, ``open_pdks <token>``, naming ``token`` (issue #10978).

    The line is the form a caller copies from the PDK's ``SOURCES`` file, and
    names the same revision as the bare token. Compared ignoring case
    throughout, like the token itself (issue #6362), and whatever spaces or
    tabs separate the two. The line has to be the *whole* value:
    :func:`klayout_tools.pdk_store.sources_revision_token` reads the first
    such line anywhere in a stamp text, so it is applied to one line only --
    a multi-line ``SOURCES`` text, or other text beside the line, does not
    name a revision.
    """
    lines = value.lower().splitlines()
    return len(lines) == 1 and sources_revision_token(lines[0]) == token.lower()


def _revision_comparison_one(
    asserted: str, worker_environment: Any
) -> dict[str, Any] | None:
    """The comparison of ``asserted`` with one worker block -- ``None`` when
    the block does not exist at all (nothing to compare, no field). The
    observed stamp rides along so a divergence is attributable from the
    report alone."""
    if not isinstance(worker_environment, dict):
        return None
    not_comparable: dict[str, Any] = {
        "status": "not_comparable",
        "reason": "worker_stamp_unavailable",
    }
    if worker_environment.get("capture") != "ok":
        return not_comparable
    pdk = worker_environment.get("pdk")
    if not isinstance(pdk, dict):
        return not_comparable
    stamp: dict[str, Any] = {
        "variant": pdk.get("variant"),
        "stamp_scheme": pdk.get("stamp_scheme"),
        "stamp_sha256": pdk.get("stamp_sha256"),
    }
    token = sources_revision_token(pdk.get("stamp_text"))
    if token is not None:
        stamp["revision_token"] = token
    if pdk.get("stamp_scope"):
        stamp["stamp_scope"] = pdk.get("stamp_scope")
    sha = pdk.get("stamp_sha256")
    if not (isinstance(sha, str) and sha):
        return {**not_comparable, "worker_stamp": stamp}
    value = asserted.strip()
    if value.lower() == sha.lower() or (
        token is not None
        and (value.lower() == token.lower() or _is_sources_revision_line(value, token))
    ):
        return {"status": "match", "worker_stamp": stamp}
    warning = (
        "the declared options.pdk_revision matches neither the worker-observed "
        "stamp_sha256 nor its revision token; advisory only, it does not fail "
        "the run"
    )
    if pdk.get("stamp_scope") == "image":
        warning += (
            " (the observed stamp describes the runner image's tree, not the "
            "staged files this revision was asserted for)"
        )
    return {"status": "mismatch", "worker_stamp": stamp, "warning": warning}


def _fleet_revision_comparison(
    asserted: str, fleet: list[Any]
) -> dict[str, Any] | None:
    """The aggregate over ``fleet[]`` members (issue #5593): each member is
    compared independently and stays individually visible; the top-level
    ``status`` is the worst member result (``mismatch`` over
    ``not_comparable`` over ``match``). ``None`` when no member carries a
    worker block at all."""
    members = []
    for entry in fleet:
        if not isinstance(entry, dict):
            continue
        one = _revision_comparison_one(asserted, entry.get("worker_environment"))
        if one is not None:
            members.append({"job_id": entry.get("job_id"), **one})
    if not members:
        return None
    statuses = {member["status"] for member in members}
    status = (
        "mismatch"
        if "mismatch" in statuses
        else "not_comparable"
        if "not_comparable" in statuses
        else "match"
    )
    return {
        "status": status,
        **(
            {"reason": next(m["reason"] for m in members if "reason" in m)}
            if status == "not_comparable"
            else {}
        ),
        "fleet": members,
    }


def pdk_revision_comparison_environment(
    remote_environment: dict[str, Any] | None, request: dict[str, Any] | None
) -> dict[str, Any]:
    """``{"pdk_revision_comparison": ...}`` (issue #5593) when a declared
    ``options.pdk_revision`` -- echoed as ``pdk_revision_asserted`` by
    :func:`pdk_revision_environment` -- meets a worker-observed stamp on
    ``remote_environment``; ``{}`` otherwise.

    Advisory by construction: the field records a comparison result, never a
    failure (enforcement of a PDK pin is issue #3462's). Compared only when
    both sides are present: a run with no ``worker_environment`` block at all
    (local backends, the ``remote`` backend's missing capture) adds no field.
    The asserted value matches the worker's ``stamp_sha256`` or the
    ``SOURCES`` revision token, each ignoring case (issue #6362) but
    otherwise exact -- an abbreviated revision is not a match -- or the
    ``open_pdks <token>`` revision line carrying that token, as a caller
    copies it from ``SOURCES`` (issue #10978; the line on its own, nothing
    beside it); anything else with a readable stamp is a ``mismatch``
    carrying the observed stamp.
    """
    if not isinstance(remote_environment, dict):
        return {}
    asserted: str | None = None
    try:
        asserted = pdk_revision_asserted(request or {})
    except SimError:
        # A malformed value was already rejected where every run validates
        # it; reaching here unarmed means there is nothing to compare.
        return {}
    if asserted is None:
        return {}
    fleet = remote_environment.get("fleet")
    if isinstance(fleet, list) and fleet:
        block = _fleet_revision_comparison(asserted, fleet)
        if block is not None:
            return {"pdk_revision_comparison": block}
        return {}
    one = _revision_comparison_one(
        asserted, remote_environment.get("worker_environment")
    )
    if one is None:
        return {}
    return {"pdk_revision_comparison": one}
