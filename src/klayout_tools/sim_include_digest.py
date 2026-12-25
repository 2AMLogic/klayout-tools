"""The executing host's digest of a runner-resolved ``.include`` (issue #10544).

An ``.include`` the executing host resolves for itself -- a ``$VAR`` target,
or a path under the forwarded ``models.pdk_root`` -- is reported in
``environment.netlist_closure`` as ``{"target", "sha256": null,
"unhashed_reason"}``: the submitting host cannot hash a file it does not
read. The host that does read it said nothing about it either, so an
off-host report could not state which bytes that include contributed.

``runner_sha256`` closes that. It is a key *beside* ``sha256``, which stays
``null`` -- ``klt sim --check``, the batch completion record and the staged
closure comparison all read that ``null`` as "this host did not hash it".
The three stages, in the order a batch run meets them:

* :func:`settle` -- the executing host hashes the file each include target
  expands to, by the deck writer's own expansion. On an off-host backend
  this host is the *submitter*, so every entry is ``null``: a file at the
  same path here is not the one the runner reads.
* :func:`lifted_target` -- the client lifts the runner's value into
  ``environment.remote.runner_netlist_closure`` (each ``fleet[]`` member
  under sharding).
* :func:`attach_runner_include_digests` -- the client joins it onto the
  top-level ``environment.netlist_closure``, only when every job agrees.

``null`` always means "unknown" and never fails a run or raises a
diagnostic. The digest covers the named file's own bytes, not the files it
includes in turn. A netlist-body ``.lib`` target stays ``null``: klt does
not expand that directive, so it cannot say which file it named. So does a
``$PDK_ROOT/<rel>`` entry klt made from a written path that the run's pin
would expand to another file.
"""

from __future__ import annotations

import os
from collections import Counter
from typing import Any

from . import sim_local_closure, sim_staging
from ._digest import normalize_sha256, sha256_file
from .sim_batch_contract_worker import _bounded_str
from .sim_echo_checks import OFFHOST_BACKENDS
from .sim_netlist_scope import RUNNER_CLOSURE

#: The key carrying the executing host's digest on a ``target`` entry of
#: ``environment.netlist_closure`` and of ``runner_netlist_closure``.
RUNNER_SHA256 = "runner_sha256"


def host_target_sha256(target: str, pdk_root: str | None) -> str | None:
    """SHA-256 of the file ``target`` expands to on *this* host, or ``None``.

    ``pdk_root`` is the pin the local deck writer expands ``$PDK_ROOT`` with
    (``None`` reads the environment), so the file hashed is the one the
    engine is handed. A variable that is unset, a target that is not an
    absolute path once expanded, and a file that is missing or unreadable
    are all ``None``: the digest is evidence, never a reason to fail.
    """
    try:
        path = sim_local_closure._expand_host_target(target, pdk_root)
        # A relative path here would be read against klt's working directory.
        return sha256_file(path) if os.path.isabs(path) else None
    except (sim_staging.IncludeStagingError, OSError):
        return None


class _DigestStager(sim_staging._Stager):
    """The walk `sim_staging.netlist_closure` builds the report's entries from,
    also noting in ``misread`` the entries whose ``target`` does not name the
    file the engine reads.

    A path the netlist writes under this host's ``$PDK_ROOT`` is reported as
    ``$PDK_ROOT/<rel>``, but the engine is handed the path as written. A pin on
    another tree expands the reported form to another file."""

    # Without this a `.lib` card is not listed at all.
    local_libraries = True

    def __init__(self, request: dict[str, Any], pdk_root: str | None) -> None:
        super().__init__(
            reserved_names=("netlist.cir",),
            roots=sim_staging.host_resolved_roots(request),
        )
        self.pdk_root = pdk_root
        self.misread: set[str] = set()

    def _client_pdk_root_form(self, target: str, *, origin: str) -> str | None:
        form = super()._client_pdk_root_form(target, origin=origin)
        if form is not None:
            try:
                expanded = sim_local_closure._expand_host_target(form, self.pdk_root)
                same = os.path.samefile(expanded, self.search.resolve(target, origin))
            except (sim_staging.IncludeStagingError, OSError):
                same = False
            if not same:
                self.misread.add(form)
        return form


def _include_targets(
    request: dict[str, Any], netlist_path: str, pdk_root: str | None
) -> set[str]:
    """The targets whose digest can be attributed: those only ``.include``/
    ``.inc`` directives name, and whose expansion is the file the engine reads.

    A target a ``.lib`` card also names is left out, since the entry does not
    record which directive it came from. So is one that any directive reads
    from another file (:class:`_DigestStager`): the entries of one ``target``
    share its digest."""
    stager = _DigestStager(request, pdk_root)
    try:
        staged = sim_staging._stage_netlist_with(stager, netlist_path, "netlist.cir")
    except sim_staging.IncludeStagingError:
        return set()
    named = Counter(target for target, _ in staged.host_resolved_detail)
    included = Counter(target for target, _ in staged.host_resolved_includes)
    attributable = {t for t, count in included.items() if named[t] == count}
    return attributable - stager.misread


def settle(
    closure: dict[str, Any],
    request: dict[str, Any],
    netlist_path: str,
    backend: str,
    pdk_root: str | None,
) -> None:
    """Give every ``target`` entry of a captured ``netlist_closure`` its
    ``runner_sha256``, in place.

    Call it once the backend is final. On ``local``/``local-parallel`` this
    host executes, so each include target gets :func:`host_target_sha256`.
    Off-host every entry gets ``None`` here and the batch client fills it
    from the runner's report (:func:`attach_runner_include_digests`). A
    closure that could not be resolved has no entries and is left alone.
    """
    entries = closure.get("netlist_closure")
    targets = [e for e in entries or () if isinstance(e, dict) and "target" in e]
    if not targets:
        return
    hashable = (
        set()
        if backend in OFFHOST_BACKENDS
        else _include_targets(request, netlist_path, pdk_root)
    )
    digests: dict[str, str | None] = {}
    for entry in targets:
        target = entry["target"]
        if target in hashable and target not in digests:
            digests[target] = host_target_sha256(target, pdk_root)
        entry[RUNNER_SHA256] = digests.get(target)


def lifted_target(entry: dict[str, Any]) -> dict[str, Any]:
    """One ``target`` entry of the runner's reported closure, as the client
    records it in ``runner_netlist_closure``.

    The report is untrusted input, so both strings are bounded and the
    digest is kept only when well formed. A target that bounding changed no
    longer names the directive the runner hashed, so its digest is dropped
    rather than attributed to the shortened string.
    """
    raw = entry.get("target")
    target = _bounded_str(raw)
    intact = isinstance(raw, str) and target == raw
    return {
        "target": target,
        "sha256": None,
        "unhashed_reason": _bounded_str(entry.get("unhashed_reason"), 40),
        RUNNER_SHA256: normalize_sha256(entry.get(RUNNER_SHA256)) if intact else None,
    }


def _job_digest(closure: Any, target: str) -> str | None:
    """The digest one job's lifted closure gives ``target``, or ``None``.

    The ``target`` string is the join key. A deck may name one target from
    several files; one runner expands each occurrence to the same file, so
    they must all carry the same digest. Entries that disagree mean the file
    changed under the job, and no single value describes it.
    """
    if not isinstance(closure, list):
        return None
    found = [
        entry.get(RUNNER_SHA256)
        for entry in closure
        if isinstance(entry, dict) and entry.get("target") == target
    ]
    if not found or any(value != found[0] for value in found):
        return None
    return normalize_sha256(found[0])


def _agreed_digest(remote: dict[str, Any], target: str) -> str | None:
    """The one digest a whole batch run reports for ``target``, or ``None``.

    A single job answers for itself. Every shard of a sharded run ran the
    same deck, so every shard must report the same digest: a disagreement
    means two hosts read different bytes, and a lost or field-less shard
    means the fleet has no answer. Both are ``None``, as in
    :func:`sim_batch_features._collected_runner_osdi_preload`.
    """
    fleet = remote.get("fleet")
    jobs = fleet if isinstance(fleet, list) else [remote]
    digests = [
        _job_digest(job.get(RUNNER_CLOSURE) if isinstance(job, dict) else None, target)
        for job in jobs
    ]
    if not digests or None in digests or any(d != digests[0] for d in digests):
        return None
    return digests[0]


def attach_runner_include_digests(environment: dict[str, Any], backend: str) -> None:
    """Give each ``target`` entry of ``environment.netlist_closure`` the
    digest the runner computed for it, in place; batch backend only.

    Never a client-side hash: a wrong digest is worse than an absent one.
    Purely additive and never fatal -- an absent, malformed or disagreeing
    digest is ``null``, with no diagnostic and no effect on the run's status.
    The SSH ``remote`` backend lifts no runner closure, so it is skipped and
    its entries keep the ``null`` :func:`settle` wrote.
    """
    entries = environment.get("netlist_closure")
    remote = environment.get("remote")
    if backend != "batch" or not isinstance(entries, list):
        return
    for entry in entries:
        if not isinstance(entry, dict) or "target" not in entry:
            continue
        target = entry["target"]
        entry[RUNNER_SHA256] = (
            _agreed_digest(remote, target)
            if isinstance(remote, dict) and isinstance(target, str)
            else None
        )
