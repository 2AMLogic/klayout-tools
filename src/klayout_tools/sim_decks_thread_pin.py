"""The implicit deck-list thread pin on a batch runner that predates it
(issue #11748).

The runner that executes a deck list pins its ngspice units to one thread when
they share the host (:mod:`klayout_tools.sim_decks_launch`, issue #9908, first
in klt 0.10.8). An older runner leaves each unit on ngspice's default thread
team, so the units oversubscribe the host and time out. For a job in scope --
:func:`in_scope` -- the pin therefore no longer depends on the runner:

- :func:`job_step` adds a step to the job command that, on a runner older than
  :data:`PIN_FEATURE`'s release, prepends ``set num_threads=1`` to the
  ``options.ngspice_init`` of the request the instance runs. Deciding on the
  instance covers a runner whose version is only learned there, and never
  touches a newer one. The request, its inputs and the resume keys on the
  submitting host are unchanged.
- The pin cannot be forwarded to units that stage their own ``.spiceinit``, nor
  to a runner that drops ``options.ngspice_init`` on a deck list
  (:func:`klayout_tools._deck_thread_pin_program.forward_gap`). Then
  ``runner_version_check: "enforce"`` refuses and ``"warn"`` reports
  :data:`FEATURE` as missing: before launch from the published image
  (:func:`assess_prelaunch`), else from the instance.
- A runner that drops the option (before 0.10.0) is a major.minor mismatch for
  any client with this module, so under ``enforce`` the version gate already
  refuses it and nothing here does; only ``warn`` can reach it.
- :func:`job_identity` reads what the step did into ``environment.remote``.
"""

from __future__ import annotations

import json
import os
import shlex
from collections.abc import Callable, Sequence
from dataclasses import replace
from importlib.resources import files
from typing import TYPE_CHECKING, Any

from . import _deck_thread_pin_program as program
from . import _provenance, _warn, remote_transport, sim_batch
from .sim_batch_contract_spec import (
    _feature_release_key,
    _release_key,
    _release_segment,
)
from .sim_batch_runner_version import SUBMISSION
from .sim_errors import SimError

if TYPE_CHECKING:
    from .sim_batch import BatchConfig

#: The name ``missing`` / ``features`` lists carry for units left unpinned.
FEATURE = "decks[] implicit thread pin"
#: The registry rows whose releases bound the forwarding: the runner that pins
#: by itself, and the oldest that applies ``options.ngspice_init`` to decks.
PIN_FEATURE = "decks[] options.threads_per_worker"
APPLY_FEATURE = "decks[] options.ngspice_init"
#: The job step's outcome, in the job's output root.
MARKER_FILENAME = "deck_thread_pin.json"

_STATUSES = ("forwarded", "unpinned", "refused")
_REMEDIES = {
    program.STAGED_INIT: (
        "units stage their own '.spiceinit', which klt does not edit -- give "
        "every unit one that has 'set num_threads=1', or remove those files so "
        "klt can forward the pin"
    ),
    program.NO_INIT_SUPPORT: (
        "the runner drops options.ngspice_init on a deck list -- rebuild the "
        "runner image from klt 0.10.8 or later"
    ),
}


def in_scope(options: dict[str, Any], unit_count: int) -> bool:
    """Whether a job of ``unit_count`` deck units needs the implicit pin: two
    or more may run at once, and the request sets no thread count itself."""
    return (
        unit_count > 1
        and options.get("max_workers") != 1
        and options.get("threads_per_worker") is None
        and not program.sets_num_threads(options.get("ngspice_init") or ())
    )


def job_step(worker_request: dict[str, Any], version_check: str) -> str:
    """Shell for the job command, after the runner preflight (which sets
    ``$rfull``); empty when the job is out of scope. It runs on a runner
    predating the implicit pin -- under ``enforce`` only one that applies the
    forwarded line. Under ``warn`` a step that fails leaves the job running,
    recorded as unpinned."""
    options = worker_request.get("options") or {}
    units = len(worker_request.get("decks") or ())
    if worker_request.get("engine", "ngspice") != "ngspice" or not in_scope(
        options, units
    ):
        return ""
    source = files("klayout_tools").joinpath("_deck_thread_pin_program.py")
    marker = f'"$EDA_OUTPUT_DIR/{MARKER_FILENAME}"'
    apply_min = sim_batch.REQUEST_FEATURE_MIN_RUNNER_VERSION[APPLY_FEATURE]
    args = [
        shlex.quote(version_check),
        '"$rfull"',
        shlex.quote(str(apply_min)),
        f'"$EDA_INPUT_DIR/{remote_transport.REMOTE_REQUEST_FILENAME}"',
        marker,
        f'"$EDA_OUTPUT_DIR/{sim_batch.BATCH_REPORT_FILENAME}"',
        sim_batch.BATCH_RUNNER_FEATURE_CODE,
        str(sim_batch._BATCH_PREFLIGHT_REJECT_EXIT),
    ]
    enforce = version_check == "enforce"
    lowest = _feature_release_key(APPLY_FEATURE) if enforce else 0
    failed = (
        "exit $?"
        if enforce
        else 'printf \'{"status": "unpinned", "reason": "pin_step_failed"}\' >' + marker
    )
    return (
        'IFS=. read -r f1 f2 f3 _ <<<"${rfull:-0}"; '
        "pk=$(( (10#${f1:-0} * 1000000 + 10#${f2:-0}) * 1000000 + 10#${f3:-0} )); "
        f'if [ "$pk" -ge {lowest} ] && '
        f'[ "$pk" -lt {_feature_release_key(PIN_FEATURE)} ]; then '
        f"python3 -I -c {shlex.quote(source.read_text('utf-8'))} {' '.join(args)} "
        f"|| {failed}; fi; "
    )


def _key(version: str | None) -> int | None:
    release = _release_segment(version or "")
    return _release_key(release) if release else None


def read_file(path: str) -> str:
    with open(path, encoding="utf-8", errors="replace") as handle:
        return handle.read()


def assess_prelaunch(
    config: BatchConfig,
    options: dict[str, Any],
    jobs: Sequence[Sequence[dict[str, Any]]],
    read: Callable[[dict[str, Any]], str],
) -> BatchConfig:
    """Check the planned ``jobs`` (each its units) before any upload or launch.
    Acts only when every published image is *known* to predate the implicit
    pin and on each of them some job cannot be given it: ``enforce`` raises,
    ``warn`` prints and returns ``config`` with :data:`FEATURE` added to its
    ``feature_diagnostic``. A job klt can forward the pin to is silent."""
    images = config.runner_images or []
    keys = [_key(image["klt_version"]) for image in images]
    pin_key = _feature_release_key(PIN_FEATURE)
    if not keys or any(key is None or key >= pin_key for key in keys):
        return config
    scoped = [units for units in jobs if in_scope(options, len(units))]
    reasons: set[str] = set()
    for key in keys:
        applies_init = key >= _feature_release_key(APPLY_FEATURE)  # type: ignore[operator]
        if not applies_init and config.runner_version_check == "enforce":
            return config  # the version gate's to refuse, see the module docstring
        gaps = {program.forward_gap(units, read, applies_init) for units in scoped}
        gaps -= {None, program.SELF_PINNED}
        if not gaps:
            return config
        reasons.update(gap for gap in gaps if gap)
    versions = ", ".join(sorted({str(image["klt_version"]) for image in images}))
    message = (
        f"the request needs the {FEATURE}, which the fleet runner image "
        f"(klt {versions}) predates and klt cannot forward: "
        + "; ".join(_REMEDIES[reason] for reason in sorted(reasons))
        + ". Unpinned units each start ngspice's default thread team and can "
        "time out"
    )
    if config.runner_version_check == "enforce":
        raise SimError(
            f"{SUBMISSION.prefix}: {message} -- {SUBMISSION.outcome} (or set "
            'request.batch.runner_version_check to "warn"; see docs/cli/sim.md)',
            code=sim_batch.BATCH_RUNNER_FEATURE_CODE,
        )
    _warn.warn(f"klt sim: warning: {message}; submitting anyway")
    found = config.feature_diagnostic
    diagnostic = sim_batch._feature_diagnostic(
        [*(found["features"] if found else ()), FEATURE],
        versions,
        _provenance.klt_version(),
        "manifest",
    )
    diagnostic["message"] = f"{found['message']}; {message}" if found else message
    return replace(config, feature_diagnostic=diagnostic)


def _read_marker(local_dir: str) -> dict[str, Any] | None:
    """The job step's outcome, or ``None``. The file is untrusted input, so
    only known values are passed on."""
    try:
        with open(os.path.join(local_dir, MARKER_FILENAME), "rb") as handle:
            document = json.loads(handle.read(1024))
        status, reason = document["status"], document["reason"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if status not in _STATUSES:
        return None
    known = (*_REMEDIES, "pin_step_failed")
    return {"status": status, "reason": reason if reason in known else None}


def _record_unpinned(identity: dict[str, Any], marker: dict[str, Any]) -> None:
    """Name :data:`FEATURE` as missing wherever the runner-identity fields
    report a predated request feature."""
    report = identity.get("runner_request_features") or {}
    missing = [*(report.get("missing") or ()), FEATURE]
    identity["runner_request_features"] = {
        "required": [*(report.get("required") or ()), FEATURE],
        "missing": missing,
        "status": "unsupported",
    }
    runner = str(identity.get("runner_klt_version") or "<unknown>")
    outcome = (
        "the request was not run"
        if marker["status"] == "refused"
        else "the units ran unpinned, each on ngspice's default thread team"
    )
    remedy = _REMEDIES.get(marker["reason"] or "", "the pin step on the runner failed")
    message = (
        f"the fleet runner (klt {runner}) predates the {FEATURE} and klt could "
        f"not forward it, so {outcome}: {remedy}"
    )
    diagnostic = sim_batch._feature_diagnostic(
        missing, runner, identity.get("client_klt_version"), "runner"
    )
    found = identity.get("request_feature_diagnostic")
    diagnostic["message"] = f"{found['message']}; {message}" if found else message
    identity["request_feature_diagnostic"] = diagnostic
    warning = identity.get("runner_compatibility_warning")
    identity["runner_compatibility_warning"] = (
        f"{warning}; {message}" if warning else message
    )


def job_identity(
    local_dir: str,
    request: dict[str, Any],
    *,
    report: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """:func:`sim_batch._read_job_identity` of a deck job plus, when the job
    step ran, ``deck_thread_pin``: ``{status, reason}``."""
    identity = sim_batch._read_job_identity(local_dir, request, report=report)
    marker = _read_marker(local_dir)
    if marker is not None:
        identity["deck_thread_pin"] = marker
        if marker["status"] != "forwarded":
            _record_unpinned(identity, marker)
    return identity
