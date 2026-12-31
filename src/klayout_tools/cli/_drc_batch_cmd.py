"""``klt drc --backend batch`` dispatch (issue #8360).

Kept out of ``cli/drc_cmd.py`` (under a file-size ceiling), which calls
:func:`maybe_run` once before its local path. Both input forms are normalized
by ``drc_cmd``'s own request-document loader, then turned back into one
``klt.drc.request/1`` body for the runner, which executes exactly the
request a local run would have minus the caller-side fields; the
request-document validation is shared rather than copied. The one field not
forwarded as the caller left it is an unstated ``timeout_s`` (issue #11420):
the parser default is ``None``, never the local 300 s, so :func:`to_request`
leaves it out and :mod:`klayout_tools.drc_batch` derives the ``klayout``
engine's budget from ``--batch-timeout-s`` instead. ``portable_paths`` is one
of those caller-side fields (issue #9007): the collected report is rewritten
here, where the layout's repository exists, by the same ``_drc_portable.apply``
the local path uses. ``omit_deck_output`` (issue #11117) is another, applied by
``drc_cmd._emit_report``.
"""

from __future__ import annotations

import argparse
import json
import os
from typing import Any

from .. import _drc_batch_release_input as release_input
from .. import drc_batch
from .._paths import looks_like_request_document
from ..drc import REQUEST_SCHEMA, DrcError, load_request_arg
from . import _drc_deck_output, _drc_native, _drc_portable
from .output import emit_error

#: Batch-only flags and their parser defaults; set under ``--backend local``
#: they are refused rather than silently ignored.
BATCH_ONLY_DEFAULTS: dict[str, Any] = {
    "wait_for_capacity": None,
    "batch_timeout_s": drc_batch.DEFAULT_TIMEOUT_S,
    "batch_root": None,
    "batch_include": None,
    "batch_exclude": None,
    "expect_input_hash": None,
}

#: Request fields that hold a path, resolved against a request document's
#: directory before it is re-read inline. ``output`` is the one caller-side
#: field that does; ``portable_paths`` is a boolean.
_PATH_FIELDS = (*drc_batch.INPUT_FILE_FIELDS, *drc_batch.REFUSED_PATH_FIELDS, "output")


def maybe_run(args: argparse.Namespace) -> int | None:
    """The batch run's exit code, or ``None`` when DRC runs locally."""
    from . import drc_cmd  # runtime import: drc_cmd imports this module

    explicit = getattr(args, "backend", None)
    try:
        if (
            args.check is not None
            or args.rerun
            or args.list_rules
            or args.list_rule_categories
        ):
            if explicit == "batch":
                raise DrcError(
                    "--backend batch only runs a fresh DRC of one layout; --check, "
                    "--rerun, --list-rules and --list-rule-categories run on this host"
                )
            _refuse_batch_only_flags(args)
            return None
        if drc_batch.resolve_backend(explicit) != "batch":
            _refuse_batch_only_flags(args)
            return None
        batch_spec = None
        if args.file is not None and looks_like_request_document(args.file):
            request, base_dir = load_request_arg(args.file)
            batch_spec = request.pop("batch", None)
            for key in _PATH_FIELDS:
                value = request.get(key)
                if key == "file" and release_input.is_reference(value):
                    continue
                if isinstance(value, str) and not os.path.isabs(value):
                    request[key] = os.path.join(base_dir, value)
            args = drc_cmd._apply_request(
                argparse.Namespace(**{**vars(args), "file": json.dumps(request)})
            )
        _drc_deck_output.check_engine(args)  # before anything is submitted
        _drc_native.check_define_engine(args)
        report = drc_batch.run_drc_batch(
            to_request(args, drc_cmd._REQUEST_FIELD_DESTS),
            os.getcwd(),
            timeout_s=args.batch_timeout_s,
            capacity_wait_s=drc_batch.resolve_capacity_wait_s(
                args.wait_for_capacity, batch_spec
            ),
            batch_root=args.batch_root,
            batch_include=args.batch_include or (),
            batch_exclude=args.batch_exclude or (),
        )
    except DrcError as exc:
        return emit_error(
            "drc",
            str(exc),
            args.format,
            code=getattr(exc, "code", None),
            details=getattr(exc, "details", None) or None,
        )
    # Issue #9007: the rewrite runs here, not on the runner -- ``args`` is
    # normalized by ``_apply_request`` in the request-document branch, so
    # ``args.portable_paths`` and ``args.file`` are set exactly as locally.
    return drc_cmd._emit_report(_drc_portable.apply(report, args), args)


def refuse_release_input(args: argparse.Namespace) -> None:
    """Refuse, on the local path, the batch-only layout URL and its pin (issue
    #12363) -- including from a request document, which only now is read."""
    if args.expect_input_hash is not None or release_input.is_reference(args.file):
        raise DrcError(
            "a layout URL and expect_input_hash require --backend batch; "
            "download the layout and give its path to run locally"
        )


def _refuse_batch_only_flags(args: argparse.Namespace) -> None:
    flags = getattr(args, "request_argv_flags", None) or {}
    given = sorted(
        flags.get(dest, (f"--{dest.replace('_', '-')}", None))[0]
        for dest, default in BATCH_ONLY_DEFAULTS.items()
        if getattr(args, dest, default) != default
    )
    if given:
        raise DrcError(f"{', '.join(given)} requires --backend batch")


def to_request(args: argparse.Namespace, field_dests: dict[str, str]) -> dict[str, Any]:
    """A ``klt.drc.request/1`` body from a normalized ``klt drc`` namespace:
    every field ``field_dests`` maps that is set (not ``None``/``False``)."""
    request: dict[str, Any] = {"schema": REQUEST_SCHEMA}
    for field, dest in field_dests.items():
        value = getattr(args, dest, None)
        if value is None or value is False:
            continue
        if field in ("deck_vars", "deck_defines"):
            value = _pair_map(value, f"--{dest.replace('_', '-')}")
        elif field == "repeat":
            value = _repeat_int(value)
        request[field] = value
    return request


def _pair_map(pairs: list[str], flag: str) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for pair in pairs:
        name, sep, value = pair.partition("=")
        if not sep or not name:
            raise DrcError(f"{flag} must be NAME=VALUE (got {pair!r})")
        mapping[name] = value
    return mapping


def _repeat_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        raise DrcError(f"--repeat must be an integer (got {value!r})") from None
