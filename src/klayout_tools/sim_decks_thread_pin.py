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
- A development build's release number does not say whether it has the pin
  (``0.10.6.dev84`` can). The step asks such a runner's own ``klt`` first and
  leaves one that pins alone; before launch its published version settles
  nothing, so it is never refused there.
- The pin cannot be forwarded to units that stage their own ``.spiceinit``, nor
  to a runner that drops ``options.ngspice_init`` on a deck list
  (:func:`klayout_tools._deck_thread_pin_program.forward_gap`). Then
  ``runner_version_check: "enforce"`` refuses and ``"warn"`` reports
  :data:`FEATURE` as missing: before launch from the published image
  (:func:`assess_prelaunch`), else from the instance.
- A runner that drops the option (before 0.10.0) is a major.minor mismatch for
  any client with this module, so under ``enforce`` the version gate already
  refuses it and nothing here does; only ``warn`` can reach it.
- :func:`sim_decks_collect_outputs.read_job_identity` records the outcome in
  ``environment.remote``.
"""

from __future__ import annotations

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

REMEDIES = {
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


# Run two decks at two workers over a stand-in engine with the runner's own
# ``klt`` and read the launch record: only a runner with the pin records one.
_NATIVE_PIN_PROBE = """(
    probe=$(mktemp -d) || exit 1
    trap 'rm -rf -- "$probe"' EXIT
    cd "$probe" || exit 1
    unset KLT_SIM_MAX_WORKERS
    echo '* probe' > deck.sp || exit 1
    printf '#!/bin/sh\\necho ngspice-47\\n' > engine || exit 1
    chmod +x engine || exit 1
    printf '{"options":{"max_workers":2,"ngspice_binary":"%s/engine"},"decks":[
{"id":"a","deck":"deck.sp"},{"id":"b","deck":"deck.sp"}]}' "$probe" \\
        > request.json || exit 1
    klt sim request.json --backend local-parallel --format json > result.json || :
    python3 -I -c 'import json
found = json.load(open("result.json"))["environment"].get("threads_per_worker")
print("supported" if found == 1 else "unsupported")'
)"""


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
    ``$rv`` and ``$rfull``); empty when the job is out of scope. It runs on a
    runner with a known release predating the implicit pin, unless that is a
    development build found to have it. Under ``enforce`` the runner must also
    support the forwarded line. Under ``warn`` a step that fails leaves the
    job running, recorded as unpinned."""
    options = worker_request.get("options") or {}
    units = len(worker_request.get("decks") or ())
    if worker_request.get("engine", "ngspice") != "ngspice" or not in_scope(
        options, units
    ):
        return ""
    source = files("klayout_tools").joinpath("_deck_thread_pin_program.py")
    marker = f'"$EDA_OUTPUT_DIR/{MARKER_FILENAME}"'
    apply_key = _feature_release_key(APPLY_FEATURE)
    args = [
        shlex.quote(version_check),
        '"$rfull"',
        f'"$((pk >= {apply_key}))"',
        f'"$EDA_INPUT_DIR/{remote_transport.REMOTE_REQUEST_FILENAME}"',
        marker,
        f'"$EDA_OUTPUT_DIR/{sim_batch.BATCH_REPORT_FILENAME}"',
        sim_batch.BATCH_RUNNER_FEATURE_CODE,
        str(sim_batch._BATCH_PREFLIGHT_REJECT_EXIT),
    ]
    enforce = version_check == "enforce"
    lowest = apply_key if enforce else 0
    failed = (
        "exit $?"
        if enforce
        else 'printf \'{"status": "unpinned", "reason": "pin_step_failed"}\' >' + marker
    )
    return (
        'if [ -n "$rfull" ]; then IFS=. read -r f1 f2 f3 _ <<<"$rfull"; '
        "pk=$(( (10#${f1:-0} * 1000000 + 10#${f2:-0}) * 1000000 + 10#${f3:-0} )); "
        f'if [ "$pk" -ge {lowest} ] && '
        f'[ "$pk" -lt {_feature_release_key(PIN_FEATURE)} ]; then native_pin=; '
        'if [ "${rv%%+*}" != "$rfull" ]; then '
        f"_klt_deck_pin_probe() {_NATIVE_PIN_PROBE}; "
        "native_pin=$(_klt_deck_pin_probe 2>/dev/null) || native_pin=; fi; "
        'if [ "$native_pin" != supported ]; then '
        f"python3 -I -c {shlex.quote(source.read_text('utf-8'))} {' '.join(args)} "
        f"|| {failed}; fi; fi; fi; "
    )


def _settled_key(version: str | None) -> int | None:
    """The release key of a published ``version``, or ``None`` when it cannot
    say what the runner has: unreadable, or a development build."""
    release = _release_segment(version or "")
    if release is None or release != str(version).strip().partition("+")[0]:
        return None
    return _release_key(release)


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
    pin (a development build is not) and on each of them some job cannot be
    given it: ``enforce`` raises, ``warn`` prints and returns ``config`` with
    :data:`FEATURE` added to its ``feature_diagnostic``. A job klt can forward
    the pin to is silent."""
    images = config.runner_images or []
    keys = [_settled_key(image["klt_version"]) for image in images]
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
        + "; ".join(REMEDIES[reason] for reason in sorted(reasons))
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
