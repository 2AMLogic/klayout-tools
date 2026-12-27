"""The deck-list ``options.ngspice_init`` recording gap on a batch runner
(issue #11353).

A fleet runner applies ``options.ngspice_init`` on a deck list from the
registry row's application floor (``REQUEST_FEATURE_MIN_RUNNER_VERSION``'s
``"decks[] options.ngspice_init"``, 0.10.0) but records
``environment.ngspice_init`` on a deck report only from
:data:`RECORDING_MIN_RUNNER_VERSION` (0.10.8, issue #9908). Between the two
the lines are applied and nothing says so: the worker's block is ``null`` and
the runner gate reports a match, so a consumer that requires worker-observed
init evidence learns of the gap only after collection.

The gap is a warning, never a refusal -- a runner in it runs the request
correctly -- so it is not a registry row: under the default
``runner_version_check: "enforce"`` a missing row refuses the submit. Instead:

- :func:`from_config` runs with a deck list's pre-launch runner assessment
  (:mod:`klayout_tools.sim_decks_batch`, beside the ``decks[]`` support
  check). When every image the batch image pointer publishes is *known* to
  sit in the gap, :func:`assess` prints one stderr warning and returns the
  ``manifest`` diagnostic, which a deck-list ``--dry-run`` report and a
  ``--submit-only`` payload carry (:func:`klayout_tools.sim_decks_batch
  .prelaunch_diagnostics_field`) and a submit hands to
  :func:`klayout_tools.sim_decks_collect.collect`.
- :func:`collected` runs as the collected report's diagnostics are lifted
  (:func:`klayout_tools.sim_decks_pool.hoist_batch_diagnostics`): the
  ``runner`` diagnostic when the instance's own identity names a runner in
  the gap and the worker's report carried no init block, else the ``manifest``
  one when that identity cannot be read. A block that is present always
  wins -- even one too large to copy into ``worker_environment`` -- so a
  post-tag dev build that already records (judged by its release segment
  before launch) never gets a signal contradicting its own evidence.
- :func:`merged` folds the per-slice entries of a split run into one whose
  ``jobs[]`` names every affected slice.

``worker_environment.ngspice_init`` is left exactly as the worker reported
it: the client never fills it in.
"""

from __future__ import annotations

import functools
import threading
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from . import _provenance, _warn
from .sim_batch_contract_spec import (
    _feature_release_key,
    _release_key,
    _release_segment,
)

if TYPE_CHECKING:
    from .sim_batch import BatchConfig

#: Report-level warning diagnostic code of the gap.
CODE = "batch_deck_ngspice_init_unrecorded"
#: The registry row whose application floor is the gap's lower bound.
FEATURE = "decks[] options.ngspice_init"
#: First ``klt`` release whose runner records ``environment.ngspice_init`` on
#: a deck report: #9908 landed in ``0f4a9e37b``, ``v0.10.5-82-g0f4a9e37b``,
#: and ``git tag --contains`` lists ``v0.10.8`` only.
RECORDING_MIN_RUNNER_VERSION = "0.10.8"


def _floor_key(version: str) -> int:
    key = _release_key(version)
    if key is None:
        raise ValueError(f"not a release version: {version!r}")
    return key


_APPLY_KEY = _feature_release_key(FEATURE)
_RECORD_KEY = _floor_key(RECORDING_MIN_RUNNER_VERSION)
#: The pre-launch warning is printed once per process, so a split list's
#: per-slice configuration does not repeat it (as #5010's serial bound does).
#: Never reset: a test asserting the line clears it first.
_WARNED = threading.Event()


@functools.cache
def _client_version() -> str:
    """The submitting client's build string, probed once per process. The
    probe shells out to git on a source checkout, and a submit asks again
    between a job's launch and its first poll, where the added latency counts
    against a ``--batch-set`` member's launch budget."""
    return _provenance.klt_version()


def declared(request: dict[str, Any] | None) -> bool:
    """Whether ``request`` is a deck list carrying ``options.ngspice_init``:
    the one shape whose worker report may lack init provenance a newer
    runner records. A corner request, a deck list without the option, or an
    empty ``[]`` is not."""
    if not request or not request.get("decks"):
        return False
    return bool((request.get("options") or {}).get("ngspice_init"))


def unrecorded(version: str | None) -> bool | None:
    """Whether a runner ``klt --version`` build string applies deck-list
    ``options.ngspice_init`` yet records no ``environment.ngspice_init`` for
    it: ``True`` for a release segment from the application floor (0.10.0)
    up to :data:`RECORDING_MIN_RUNNER_VERSION`, ``False`` for any other
    readable version -- an older runner is the registry row's to refuse or
    report ``unsupported``, and its "may have ignored the lines" must not be
    contradicted -- and ``None`` when the version cannot be read. A post-tag
    dev build compares by its release segment, so a ``0.10.6.devN`` that
    already records is judged as its release is."""
    release = _release_segment(version or "")
    key = _release_key(release) if release else None
    if key is None:
        return None
    return _APPLY_KEY <= key < _RECORD_KEY


def _message(runner: str, source: str, affected: str = "") -> str:
    recorded = "will be null" if source == "manifest" else "is null"
    return (
        f"the fleet runner (klt {runner}) applies options.ngspice_init on a "
        f"deck list but predates klt {RECORDING_MIN_RUNNER_VERSION}, which "
        "records it; environment.remote.worker_environment.ngspice_init "
        f"{recorded}{affected}, so the report cannot show which init file was "
        f"in effect -- rebuild the runner image from klt "
        f"{RECORDING_MIN_RUNNER_VERSION} or later"
    )


def _diagnostic(
    runner: str, client: str | None, source: str, affected: str = ""
) -> dict[str, Any]:
    return {
        "code": CODE,
        "severity": "warning",
        "message": _message(runner, source, affected),
        "feature": FEATURE,
        "runner_klt_version": runner,
        "client_klt_version": client,
        "recording_min_runner_version": RECORDING_MIN_RUNNER_VERSION,
        "source": source,
    }


def assess(
    request: dict[str, Any] | None, images: list[dict[str, Any]] | None
) -> dict[str, Any] | None:
    """The pre-launch ``manifest`` diagnostic: ``request`` declares deck-list
    init lines and every published image is *known* to apply them without
    recording. Printed to stderr once per process and never a refusal, so
    the submit proceeds under ``runner_version_check: "enforce"`` as under
    ``warn``. ``None`` with no images (the runner check did not run, or the
    pointer was unreadable), or when any image records, predates the
    application floor or cannot be read; the collected report then judges
    the instance that ran. The client version is probed only for a finding
    (:func:`_client_version`)."""
    if not declared(request) or not images:
        return None
    if any(unrecorded(image.get("klt_version")) is not True for image in images):
        return None
    versions = sorted({str(image["klt_version"]) for image in images})
    diagnostic = _diagnostic(", ".join(versions), _client_version(), "manifest")
    if not _WARNED.is_set():
        _WARNED.set()
        _warn.warn(f"klt sim: warning: {diagnostic['message']}")
    return diagnostic


def from_config(
    request: dict[str, Any] | None, config: BatchConfig
) -> dict[str, Any] | None:
    """:func:`assess` over the images a resolved batch configuration saw
    (:attr:`BatchConfig.runner_images`, set only when the runner check ran)."""
    return assess(request, config.runner_images)


def collected(
    request: dict[str, Any] | None,
    environment: dict[str, Any],
    prelaunch: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """The diagnostic for a collected report's ``environment``: nothing unless
    ``request`` declares deck-list init lines and the worker's report carried
    no init block -- a block that is present always wins. Presence is read
    from the worker's own ``environment.ngspice_init``, not from the bounded
    ``remote.worker_environment`` copy, which is also ``null`` for a block too
    large to copy. Then the ``runner`` entry when the instance's own identity
    names a runner in the gap, and ``prelaunch`` (the submit's manifest
    finding) when that identity cannot be read."""
    if environment.get("ngspice_init") is not None or not declared(request):
        return None
    remote = environment.get("remote") or {}
    runner = remote.get("runner_klt_version")
    in_gap = unrecorded(runner)
    if in_gap is None:
        return prelaunch
    if not in_gap:
        return None
    return _diagnostic(
        str(runner), remote.get("client_klt_version"), "runner", " for this job"
    )


def merged(reports: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """The one diagnostic for a merged split deck report: the first slice's
    entry, its ``jobs[]`` naming every affected slice -- ``shard_index`` (the
    slice's position, as ``remote.shards[]``), ``job_id`` and the
    ``runner_klt_version`` / ``source`` that slice established -- and
    ``runner_klt_version`` the distinct versions, sorted and comma-joined.
    ``None`` when no slice reported the gap."""
    jobs: list[dict[str, Any]] = []
    first: dict[str, Any] | None = None
    for index, report in enumerate(reports):
        remote = (report.get("environment") or {}).get("remote") or {}
        for diagnostic in report.get("diagnostics") or []:
            if diagnostic.get("code") != CODE:
                continue
            first = first or diagnostic
            jobs.append(
                {
                    "shard_index": index,
                    "job_id": remote.get("job_id"),
                    "runner_klt_version": diagnostic.get("runner_klt_version"),
                    "source": diagnostic.get("source"),
                }
            )
    if first is None:
        return None
    versions = sorted({str(job["runner_klt_version"]) for job in jobs})
    named = ", ".join(
        f"batch job {job['job_id']} (shards[{job['shard_index']}])" for job in jobs
    )
    return {
        **first,
        "message": _message(
            ", ".join(versions), first.get("source") or "runner", f" for {named}"
        ),
        "runner_klt_version": ", ".join(versions),
        "jobs": jobs,
    }
