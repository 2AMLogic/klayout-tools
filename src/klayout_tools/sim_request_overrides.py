"""CLI-flag overrides folded into a loaded ``klt sim`` request.

Split out of :mod:`klayout_tools.sim` (file-size ratchet, issue #4758). Each
helper returns the request unchanged when its flag is unset, and otherwise a
copy with the flag written into the field it overrides; the loaded request is
never mutated.
"""

from __future__ import annotations

import os
from typing import Any

from . import (
    _warn,
    sim_batch_instance_refresh,
    sim_batch_legacy_fingerprint,
    sim_closure_paths,
    sim_report_terminals,
)
from .sim_echo_checks import OFFHOST_BACKENDS
from .sim_errors import SimError
from .sim_model_closure_requirement import refuse_unobservable_request

#: Report-level ``diagnostics[]`` code: ``--wait-for-capacity`` was ignored
#: because the single-unit rule kept the run local (issue #11793).
CAPACITY_WAIT_IGNORED_CODE = "capacity_wait_ignored"


def _with_max_units_override(
    request: dict[str, Any], max_units_per_job: int | None
) -> dict[str, Any]:
    """Fold the ``--max-units-per-job`` CLI override into ``request.batch``
    (issue #3446), leaving the loaded request untouched."""
    if max_units_per_job is None:
        return request
    return {
        **request,
        "batch": {
            **(request.get("batch") or {}),
            "max_units_per_job": max_units_per_job,
        },
    }


def _with_max_concurrent_override(
    request: dict[str, Any], max_concurrent_jobs: int | None
) -> dict[str, Any]:
    """Fold the ``--max-concurrent-jobs`` CLI override into ``request.batch``
    (issue #3914), leaving the loaded request untouched."""
    if max_concurrent_jobs is None:
        return request
    return {
        **request,
        "batch": {
            **(request.get("batch") or {}),
            "max_concurrent_jobs": max_concurrent_jobs,
        },
    }


def _with_forwarded_budget(
    request: dict[str, Any],
    options: dict[str, Any],
    backend: str,
    budget_s: float,
) -> dict[str, Any]:
    """Return ``request`` with ``budget_s`` written into a copy of its options.

    Issue #3167: `_build_remote_request` forwards ``request["options"]`` to the
    worker, so a CLI ``--budget-s`` must be written into a copy of it (never
    the caller's dict) or the off-host worker never sees it. On-host backends
    consume ``budget_s`` directly and get ``request`` back unchanged.
    """
    if backend not in OFFHOST_BACKENDS:
        return request
    return {**request, "options": {**options, "wall_clock_budget_s": budget_s}}


def with_forwarded_max_workers(
    request: dict[str, Any], backend: str, max_workers: int | None
) -> dict[str, Any]:
    """Write the resolved ``max_workers`` into a copy of ``request.options``
    for the ``batch`` backend (issue #8348).

    ``run_sim`` resolves ``--max-workers`` over ``options.max_workers``, but
    the batch job is staged from the *request* (`_prepare_batch_job_spec`),
    so the argument has to travel inside it -- through the one-job,
    sharded, ``--submit-only`` and ``--batch-set`` member paths alike. The
    staged cap then replaces the job's ``--max-workers "$EDA_PHYSICAL_CORES"``
    default. ``remote`` passes its argument to `_build_remote_request`
    itself; local backends read the argument directly. A request whose own
    option already holds the value comes back unchanged.
    """
    options = request.get("options") or {}
    if backend != "batch" or max_workers is None:
        return request
    if options.get("max_workers") == max_workers:
        return request
    return {**request, "options": {**options, "max_workers": max_workers}}


def with_pdk_root_override(
    request: dict[str, Any], pdk_root: str | None
) -> dict[str, Any]:
    """Fold the ``--pdk-root`` CLI override into ``request.models.pdk_root``
    (issue #4758), leaving the loaded request untouched. The flag wins over the
    request field and is resolved against the CWD (not the request directory),
    so every downstream ``models.pdk_root`` consumer sees the pin unchanged."""
    if pdk_root is None:
        return request
    models = request.get("models")
    if not isinstance(models, dict):
        raise SimError(
            "--pdk-root needs a request with a `models` block (nothing in this "
            "request resolves a PDK)"
        )
    return {
        **request,
        "models": {**models, "pdk_root": os.path.abspath(os.path.expanduser(pdk_root))},
    }


def _with_capacity_wait_override(
    request: dict[str, Any], capacity_wait_s: float | None
) -> dict[str, Any]:
    """Fold the ``--wait-for-capacity`` CLI override into
    ``request.batch.capacity_wait_s`` (issue #3564), leaving the loaded request
    untouched. The flag wins over the request field, and the value is validated
    by the one resolver the field uses, so a bad value is refused before any
    S3 write. A ``batch`` field that is not an object is left as it is: a
    local run never reads it, so the flag must not fail there (#11793)."""
    if capacity_wait_s is None:
        return request
    from .sim_batch import resolve_capacity_wait_s

    value = resolve_capacity_wait_s({"capacity_wait_s": capacity_wait_s})
    batch = request.get("batch") or {}
    if not isinstance(batch, dict):
        return request
    return {**request, "batch": {**batch, "capacity_wait_s": value}}


def _with_capacity_retries_override(
    request: dict[str, Any], capacity_retries: int | None
) -> dict[str, Any]:
    """Fold the ``--capacity-retries`` CLI value into the batch config for a
    sharded single request (issue #5567), leaving the loaded request
    untouched. Validated by the resolver the batch config uses, so a bad
    value is refused before any S3 write. The CLI value overrides any
    ``batch.capacity_retries`` the request file carries, which the batch
    config resolves the same way as ``batch.capacity_wait_s``."""
    if capacity_retries is None:
        return request
    from .sim_batch import resolve_capacity_retries

    value = resolve_capacity_retries({"capacity_retries": capacity_retries})
    return {
        **request,
        "batch": {**(request.get("batch") or {}), "capacity_retries": value},
    }


def _with_timeout_override(
    request: dict[str, Any], timeout_s: float | None
) -> dict[str, Any]:
    """Fold the ``--timeout-s`` CLI override into ``request.options.timeout_s``
    (issue #5036), leaving the loaded request untouched. The flag wins over the
    request field; it must be a positive number. Applied before the batch
    job-ceiling assessment, so a lowered bound legitimately silences the
    warning while a bound that still exceeds the ceiling warns as before."""
    if timeout_s is None:
        return request
    if isinstance(timeout_s, bool) or not timeout_s > 0:
        raise SimError("--timeout-s must be a positive number of seconds")
    return {
        **request,
        "options": {**(request.get("options") or {}), "timeout_s": timeout_s},
    }


def refuse_corner_only_flags(
    request: dict[str, Any],
    pdk_root: str | None,
    timeout_s: float | None,
    collect_partial: bool,
    adopt_legacy_fingerprint: bool = False,
    *,
    retry_errored: bool = False,
    refresh_instance_time: bool = False,
    unit_slice: Any = None,
) -> None:
    """Refuse the corner-request-only flags on a command-list or deck-list
    request (``--pdk-root`` #4758, ``--timeout-s`` #5036, ``--retry-errored``
    #11689, ``--refresh-instance-time`` #12613, ``--shard``/``--units``
    #12425); ``--collect-partial`` is refused
    on a command list only (a deck list shards since #5378).
    ``--adopt-legacy-fingerprint`` (#11555, #11960)
    adopts a corner request's shard map only.
    ``--closure-ignored-paths`` (#10246) is read from the run's own binding
    (:func:`~klayout_tools.sim_closure_paths.ignored_paths_requested`): a
    list report records no ``environment.netlist_closure`` to name a file
    in, so the opt-in is refused there rather than silently doing nothing.
    ``options.require_model_library_closure`` (#12406) is refused on those
    lists and on a Xyce request, none of which observes a closure."""
    refuse_unobservable_request(request)
    if "commands" not in request and "decks" not in request:
        return
    sim_report_terminals.resolve(request)
    if sim_closure_paths.ignored_paths_requested():
        raise SimError(
            f"{sim_closure_paths.FLAG} only applies to corner requests: a "
            "command-list or deck-list report records no "
            "environment.netlist_closure"
        )
    # The forms that leave the check off are as good as omitting the field.
    if request.get("checks") not in (None, {}, {"terminal_voltage": None}):
        raise SimError(
            "request.checks only applies to corner requests: klt sim neither "
            "composes nor reads a command-list or deck-list's circuit"
        )
    if unit_slice is not None:
        raise SimError(
            f"{unit_slice.spelling()} only applies to corner requests: it selects "
            "units of a corner/Monte Carlo expansion"
        )
    if pdk_root is not None:
        raise SimError("--pdk-root only applies to corner requests (with `models`)")
    if timeout_s is not None:
        raise SimError("--timeout-s only applies to corner requests (with `models`)")
    if adopt_legacy_fingerprint:
        raise SimError(
            sim_batch_legacy_fingerprint.FLAG + " only applies to corner requests "
            "(it adopts a corner request's shard map)",
            code="adopt_legacy_requires_corners",
        )
    if collect_partial and "decks" not in request:
        raise SimError(
            "--collect-partial only applies to corner requests (with `models`) "
            "and deck-list requests (`decks`)",
            code="collect_partial_requires_attach",
        )
    if retry_errored:
        raise SimError(
            "--retry-errored only applies to corner requests: a deck list keeps "
            "its own resume records and a command list none"
        )
    sim_batch_instance_refresh.refuse_list_request(refresh_instance_time)


def _refuse_corner_only_deck_flags(
    budget_s: float | None,
    plot_dir: str | None,
    fail_fast_probe: bool | None,
    fail_on_diagnostic: list[str] | tuple[str, ...] | None,
) -> None:
    """Refuse, by name, the corner-only flags a deck-list request has no
    machinery for (see ``sim._dispatch_deck_request``)."""
    if budget_s is not None:
        raise SimError(
            "--budget-s/options.wall_clock_budget_s is not supported for "
            "deck-list requests -- bound each unit with decks[].timeout_s "
            "instead"
        )
    if plot_dir is not None:
        raise SimError(
            "--plot writes waveform artifacts, which deck-list requests do not produce"
        )
    if fail_fast_probe:
        raise SimError(
            "--fail-fast-probe calibrates the corner engine, which "
            "deck-list requests do not run"
        )
    if fail_on_diagnostic:
        raise SimError(
            "--fail-on-diagnostic grades corner diagnostics, which "
            "deck-list requests do not produce"
        )


def refuse_unsupported_submit_only(
    backend: str, resume: bool | None, plot_dir: str | None
) -> None:
    """``--submit-only`` is one batch job: refuse everything else by name,
    before the first S3 write (issue #3073)."""
    from .sim_batch_async import SUBMIT_ONLY_UNSUPPORTED_CODE

    reason = None
    if backend != "batch":
        reason = f"requires backend 'batch' (resolved backend: '{backend}')"
    elif resume:
        reason = "cannot be combined with --resume"
    elif plot_dir is not None:
        reason = "cannot be combined with --plot (nothing is collected)"
    if reason is not None:
        raise SimError(f"--submit-only {reason}", code=SUBMIT_ONLY_UNSUPPORTED_CODE)


def refuse_deck_flag_conflicts(
    dry_run: bool, submit_only: bool, attach_job_id: str | None, hosts: int | None
) -> None:
    """Refuse the flag combinations a deck-list request has no meaning for."""
    if dry_run and (submit_only or attach_job_id is not None):
        raise SimError("--dry-run cannot be combined with --submit-only or --attach")
    if hosts is not None and hosts != 1:
        raise SimError(
            "--hosts/remote.hosts sharding is not supported for "
            "deck-list requests -- one off-host job runs the whole deck "
            "list across its own worker pool (options.max_workers)"
        )


def refuse_sharded_deck_submit(hosts: int | None) -> None:
    """Deck lists stay one job; only corner requests shard (#5281)."""
    from .sim_batch_async import SUBMIT_ONLY_UNSUPPORTED_CODE

    if hosts not in (None, 1):
        raise SimError(
            "--submit-only submits one job; --hosts sharding is not "
            "supported for deck-list requests",
            code=SUBMIT_ONLY_UNSUPPORTED_CODE,
        )


def _check_capacity_wait_applies(
    capacity_wait_s: Any,
    backend: str,
    attach_job_id: Any,
    pre_yield: str | None = None,
    units: int = 1,
    recovered: bool = False,
) -> list[dict[str, Any]]:
    """Refuse ``--wait-for-capacity`` where it has nothing to wait for.

    With ``--attach`` it is ignored instead (issue #12097): the collection
    submits nothing, so the caller drops the flag and the returned list holds
    the note.

    The other exception (issue #11793) is a one-unit run that the single-unit
    rule moved from a ``batch`` host default to ``local``. The caller did not
    choose ``local``, so the flag is ignored and the returned list holds the
    note for the report's ``diagnostics[]``. It is empty otherwise.

    ``pre_yield`` is the backend before that rule was applied (``None`` where
    another rule may also move the run) and ``units`` the run's unit count.
    ``recovered`` says ``--resume`` found every unit in the local checkpoint,
    so the note must not say anything ran. An explicit choice is never moved,
    so it is refused as before.
    """
    if capacity_wait_s is None:
        return []
    single_unit = units == 1 and pre_yield == "batch" and backend == "local"
    if single_unit and attach_job_id is None:
        # No `--backend batch` advice: not every one-unit request can run there.
        reason = (
            "--resume found this one-unit request's result in its local "
            "checkpoint, so there is nothing to send to"
            if recovered
            else "the single-unit rule kept this one-unit request on this host "
            "instead of sending it to"
        )
        reason = f"{reason} the $KLT_SIM_BACKEND=batch host default"
        return [_ignored_capacity_wait_note(capacity_wait_s, reason)]
    if backend != "batch":
        raise SimError(
            f"--wait-for-capacity requires backend 'batch' (got '{backend}')"
        )
    if attach_job_id is not None:
        reason = "--attach collects existing jobs and submits none"
        return [_ignored_capacity_wait_note(capacity_wait_s, reason)]
    return []


def _ignored_capacity_wait_note(capacity_wait_s: Any, reason: str) -> dict[str, Any]:
    """The ``diagnostics[]`` entry for an ignored wait, also said on stderr.
    A bad value is still refused, by the resolver ``batch`` runs apply."""
    from .sim_batch import resolve_capacity_wait_s

    resolve_capacity_wait_s({"capacity_wait_s": capacity_wait_s})
    message = f"--wait-for-capacity ignored: {reason}"
    _warn.warn(f"klt sim: note: {message}")
    return {"severity": "info", "code": CAPACITY_WAIT_IGNORED_CODE, "message": message}


def with_report_notes(
    report: dict[str, Any], notes: list[dict[str, Any]]
) -> dict[str, Any]:
    """Append ``notes`` to ``report["diagnostics"]``, leaving the report alone
    when there is nothing to say."""
    if notes:
        report["diagnostics"] = [*(report.get("diagnostics") or []), *notes]
    return report
