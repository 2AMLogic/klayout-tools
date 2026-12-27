"""``klt lvs --backend batch`` dispatch (issue #10076).

Kept out of :mod:`cli.lvs_cmd` (file-size ratchet), which calls
:func:`maybe_run` once before its local path. The caller's request document
is loaded by ``klt lvs``'s own loader, so the three ``<request>`` forms and
the unknown-field validation are shared rather than copied; the ``batch``
knobs are popped and the rest travels to the runner field for field, as
:mod:`cli._drc_batch_cmd` does for ``klt drc``. ``portable_paths`` is one of
the caller-side fields: the collected report is rewritten here, where the
layout's repository exists, by the same rewrite the local path uses.
"""

from __future__ import annotations

import argparse
from typing import Any

from .. import lvs_batch
from ..deck_hash_assertion import assert_deck_hash
from ..lvs import load_request_arg
from ..lvs_base import LvsError
from ..lvs_deck_module import merge_layout_deck
from ..lvs_portable import portable_lvs_response
from ..lvs_replay import _validate_omit_mismatches, _validate_omit_net_correspondence
from ..lvs_run_options import _validate_portable_paths, _validate_request_fields
from .output import emit_error

#: Batch-only flags and their parser defaults; set under ``--backend local``
#: they are refused rather than silently ignored.
BATCH_ONLY_DEFAULTS: dict[str, Any] = {
    "wait_for_capacity": None,
    "batch_timeout_s": lvs_batch.DEFAULT_TIMEOUT_S,
    "batch_root": None,
    "batch_include": None,
    "batch_exclude": None,
}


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
        report = _run(args)
    except LvsError as exc:
        return emit_error(
            "lvs",
            str(exc),
            args.format,
            code=getattr(exc, "code", None),
            details=getattr(exc, "details", None) or None,
        )
    return lvs_cmd.emit_report(report, args)


def _refuse_batch_only_flags(args: argparse.Namespace) -> None:
    given = sorted(
        f"--{dest.replace('_', '-')}"
        for dest, default in BATCH_ONLY_DEFAULTS.items()
        if getattr(args, dest, default) != default
    )
    if given:
        raise lvs_batch.LvsBatchError(f"{', '.join(given)} requires --backend batch")


def _run(args: argparse.Namespace) -> dict[str, Any]:
    """The collected batch report: the request loaded by ``klt lvs``'s own
    loader (``batch`` popped, every other field validated here as a local run
    validates it, then sent), the deck pin asserted against the collected
    report so a failure names the job, and ``portable_paths`` applied last."""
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
    elif not request.get("omit_net_correspondence", False):
        # An explicit `false` is the default, and a runner predating the field
        # would refuse it as unknown, so it is not sent.
        request.pop("omit_net_correspondence", None)
    report = lvs_batch.run_lvs_batch(
        request,
        base_dir,
        timeout_s=args.batch_timeout_s,
        capacity_wait_s=lvs_batch.resolve_capacity_wait_s(
            args.wait_for_capacity, batch_spec
        ),
        batch_root=args.batch_root,
        batch_include=args.batch_include or (),
        batch_exclude=args.batch_exclude or (),
        progress=args.progress,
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
