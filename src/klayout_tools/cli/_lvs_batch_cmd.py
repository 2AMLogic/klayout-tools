"""``klt lvs --backend batch`` dispatch (issue #10076).

Kept out of :mod:`cli.lvs_cmd` (file-size ratchet), which calls
:func:`maybe_run` once before its local path. The caller's request document
is loaded by ``klt lvs``'s own loader, so the three ``<request>`` forms and
the unknown-field validation are shared rather than copied; the ``batch``
knobs are popped and the rest travels to the runner field for field, as
:mod:`cli._drc_batch_cmd` does for ``klt drc``. ``portable_paths`` is one of
the caller-side fields: the collected report is rewritten here, where the
layout's repository exists, by the same rewrite the local path uses.

``--submit-only`` and ``--attach JOB_ID`` (issue #11486) split the run at
the job, as ``klt place-and-route``'s do: a submit-only run emits the
``status: "submitted"`` payload and exits ``0`` once the job is launched;
``--attach`` collects an already-submitted job by id, with the request it was
submitted from, and reports as the blocking run would. Exit codes follow the
verb's table.
"""

from __future__ import annotations

import argparse
from typing import Any

from .. import lvs_batch, lvs_batch_attach
from ..deck_hash_assertion import assert_deck_hash
from ..lvs import load_request_arg
from ..lvs_base import LvsError
from ..lvs_deck_module import merge_layout_deck
from ..lvs_portable import portable_lvs_response
from ..lvs_replay import _validate_omit_mismatches, _validate_omit_net_correspondence
from ..lvs_run_options import _validate_portable_paths, _validate_request_fields
from .output import emit_error, emit_success

#: ``error.code`` for a flag combination the submit-and-collect-later forms
#: cannot represent, refused before the request is read.
ASYNC_UNSUPPORTED_CODE = "lvs_async_unsupported"

#: Batch-only flags and their parser defaults; set under ``--backend local``
#: they are refused rather than silently ignored.
BATCH_ONLY_DEFAULTS: dict[str, Any] = {
    "wait_for_capacity": None,
    "batch_timeout_s": lvs_batch.DEFAULT_TIMEOUT_S,
    "batch_root": None,
    "batch_include": None,
    "batch_exclude": None,
    "submit_only": False,
    "attach_job_id": None,
}

#: The flag a ``dest`` above is spelled as, where that is not the dest with
#: ``_`` for ``-``.
_FLAG_NAMES = {"attach_job_id": "--attach"}


def maybe_run(args: argparse.Namespace) -> int | None:
    """The batch run's exit code, or ``None`` when LVS runs locally.

    ``lvs_cmd`` is imported here rather than at module level because it
    imports this module."""
    from . import lvs_cmd

    explicit = getattr(args, "backend", None)
    try:
        if args.check is not None:
            if explicit == "batch":
                raise lvs_batch.LvsBatchError(
                    "--backend batch only runs a fresh compare; --check (with "
                    "or without --rerun) runs on this host"
                )
            _refuse_batch_only_flags(args)
            return None
        if lvs_batch.resolve_backend(explicit) != "batch":
            _refuse_batch_only_flags(args)
            return None
        refusal = lvs_cmd._fresh_run_refusal(args)
        if refusal is not None:
            return emit_error("lvs", refusal, args.format)
        if args.deck_file is not None or args.deck_var:
            raise lvs_batch.LvsBatchError(
                "--deck-file/--deck-var cannot be forwarded by --backend "
                "batch: a --deck-var needs engine 'klayout-runset', which the "
                "runner does not support, and a --deck-file deck module must "
                "be imported on the executing host; use --backend local"
            )
        refusal = _async_refusal(args)
        if refusal is not None:
            return emit_error("lvs", refusal, args.format, code=ASYNC_UNSUPPORTED_CODE)
        if getattr(args, "submit_only", False):
            request, base_dir, batch_spec, _ = _loaded(args)
            payload = lvs_batch.submit_lvs_batch(
                request, base_dir, **_submit_args(args, batch_spec)
            )
            emit_success(payload, args.format, _print_submitted_text)
            return 0
        report = _collected(args)
    except LvsError as exc:
        return emit_error(
            "lvs",
            str(exc),
            args.format,
            code=getattr(exc, "code", None),
            details=getattr(exc, "details", None) or None,
        )
    return lvs_cmd.emit_report(report, args)


def _async_refusal(args: argparse.Namespace) -> str | None:
    """Why ``--submit-only`` / ``--attach`` cannot run with the other flags
    given, or ``None``: each flag that would silently do nothing -- one that
    shapes a launch or an upload the attach makes none of, or a report side
    effect a submit-only run has no report for."""
    submit = getattr(args, "submit_only", False)
    attach = getattr(args, "attach_job_id", None)
    if not submit and attach is None:
        return None
    if submit and attach is not None:
        return (
            "--submit-only and --attach are mutually exclusive: attach "
            "collects an already-submitted job, submit-only launches a new one"
        )
    if attach is None:
        if args.output or getattr(args, "markers", None) is not None:
            return (
                "--submit-only writes no report: pass -o / --markers to the "
                "--attach that collects the job"
            )
        if args.expect_deck_hash is not None:
            return (
                "--submit-only collects no report to assert --expect-deck-hash "
                "against: pass it to the --attach that collects the job"
            )
        return None
    if args.wait_for_capacity is not None:
        return (
            "--attach cannot be combined with --wait-for-capacity: it launches nothing"
        )
    if args.batch_timeout_s != lvs_batch.DEFAULT_TIMEOUT_S:
        return (
            "--attach cannot be combined with --batch-timeout-s: the job's "
            "bound is the one it was submitted with"
        )
    if args.batch_include or args.batch_exclude:
        return (
            "--attach cannot be combined with --batch-include / "
            "--batch-exclude: the job's inputs were selected when it was "
            "submitted"
        )
    if args.progress is not None:
        return (
            "--attach cannot be combined with --progress / --no-progress: the "
            "switch is forwarded to the runner's `klt lvs`, and the job is "
            "already submitted"
        )
    return None


def _refuse_batch_only_flags(args: argparse.Namespace) -> None:
    given = sorted(
        _FLAG_NAMES.get(dest, f"--{dest.replace('_', '-')}")
        for dest, default in BATCH_ONLY_DEFAULTS.items()
        if getattr(args, dest, default) != default
    )
    if given:
        raise lvs_batch.LvsBatchError(f"{', '.join(given)} requires --backend batch")


def _loaded(args: argparse.Namespace) -> tuple[dict[str, Any], str, Any, bool]:
    """The request loaded by ``klt lvs``'s own loader (``batch`` popped,
    every other field validated here as a local run validates it, ``--deck``
    and compaction flags applied), its directory, the popped ``batch``
    block and whether ``portable_paths`` is set: sent by a submit, compared
    with what was sent by ``--attach``, rewritten by a collection."""
    request, base_dir = load_request_arg(args.request)
    batch_spec = request.pop("batch", None)
    _validate_request_fields(request)
    if request.get("deck_file") is not None:
        raise lvs_batch.LvsBatchError(
            "deck_file cannot be forwarded by --backend batch: a "
            "klayout-runset deck needs the standalone klayout application "
            "and a klayout deck module must be imported on the executing "
            "host; use --backend local"
        )
    portable = _validate_portable_paths(request.get("portable_paths"))
    merge_layout_deck(request, args.deck)
    _validate_omit_mismatches(request.get("omit_mismatches"))
    if getattr(args, "omit_mismatches", False):
        request["omit_mismatches"] = True
    # Issue #11147: the net-correspondence compaction travels the same way,
    # and the collected report's own echo is bound to it (lvs_batch_echo).
    _validate_omit_net_correspondence(request.get("omit_net_correspondence", False))
    if getattr(args, "omit_net_correspondence", False):
        request["omit_net_correspondence"] = True
    return request, base_dir, batch_spec, portable


def _submit_args(
    args: argparse.Namespace, batch_spec: dict[str, Any] | None
) -> dict[str, Any]:
    """The submit-side keyword arguments both a submit-only and a blocking
    run pass to the batch module."""
    return {
        "timeout_s": args.batch_timeout_s,
        "capacity_wait_s": lvs_batch.resolve_capacity_wait_s(
            args.wait_for_capacity, batch_spec
        ),
        "batch_root": args.batch_root,
        "batch_include": args.batch_include or (),
        "batch_exclude": args.batch_exclude or (),
        "progress": args.progress,
    }


def _collected(args: argparse.Namespace) -> dict[str, Any]:
    """The collected batch report of a blocking run or of ``--attach``: the
    deck pin asserted against it so a failure names the job, and
    ``portable_paths`` applied last."""
    request, base_dir, batch_spec, portable = _loaded(args)
    attach = getattr(args, "attach_job_id", None)
    if attach is not None:
        report = lvs_batch_attach.attach_lvs_batch(
            request, base_dir, job_id=attach, batch_root=args.batch_root
        )
    else:
        report = lvs_batch.run_lvs_batch(
            request, base_dir, **_submit_args(args, batch_spec)
        )
    try:
        assert_deck_hash(report, args.expect_deck_hash, lvs_batch.LvsBatchError)
    except lvs_batch.LvsBatchError as exc:
        raise lvs_batch.LvsBatchError(
            str(exc), job_id=report["environment"]["remote"]["job_id"]
        ) from exc
    if portable:
        report = portable_lvs_response(report, request_dir=base_dir)
    return report


def _print_submitted_text(payload: dict[str, Any]) -> None:
    print(f"job: {payload['job_id']}  status: {payload['status']}")
    print(f"launched_at: {payload['launched_at']}")
    print(f"job_uri: {payload['job_uri']}")
    print()
    print(f"read it:    klt sim --job-status {payload['job_id']}")
    print(f"collect it: klt lvs REQUEST --backend batch --attach {payload['job_id']}")
