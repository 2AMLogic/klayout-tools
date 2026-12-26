"""``klt drc`` command: serialise the DRC report as text or JSON.

Output goes through the shared envelope helpers in :mod:`.output`, as with
every other ``klt`` subcommand — see ``docs/json-contract.md``.

Exit codes (see ``docs/cli/drc.md`` for the full table):
    0 - ran clean, no violations (or, under --check, the report still holds).
        Also ``status: "clean_partial"`` — every check that ran passed and
        some requested rule did not (issue #2110): a real result, but not
        this verb's unconditional success.
    1 - failed to run (bad file, unknown deck, engine error) — returned by
        ``emit_error`` as ``output.ERROR_EXIT_CODE``
    3 - ran successfully, violations found (or, under --check, drifted)
    4 - reached no usable verdict: ``status: "not_checked"`` (known zero
        checked work) or ``"coverage_unknown"`` (unmeasurable execution)
(2 is reserved for argparse usage errors, as with every other ``klt`` subcommand.)

Every one of those codes below ``1`` is assigned by the common rollup table in
:mod:`klayout_tools.coverage`, via :func:`~klayout_tools.drc.drc_exit_code` —
never by a status comparison in this module (see ``docs/coverage-contract.md``).

``--engine`` (issue #565) selects between the default curated engine
(``run_drc``, klt's own pip-only ``Region``-primitive deck) and the opt-in
``klayout`` engine (``run_drc_klayout_engine``, a subprocess wrapper around
the standalone ``klayout`` application binary running a PDK-native DRC-DSL
script) -- see ``docs/cli/drc.md``, "Engine". It is a CLI flag first (it
predates this command's request-document form); the request document's own
``engine`` field mirrors it exactly, the same way ``klt lvs``'s request-body
``engine`` field does.

The positional input slot also accepts a **request document** (issue #1867) --
a path to a JSON file, ``-`` for stdin, or an inline JSON object string --
carrying every flag below as a field, so the whole stage can be committed as
one diffable, content-hashable file the way ``klt lvs``/``klt sta``/``klt
synthesize``/``klt place-and-route`` already are. The two forms are **mutually
exclusive**: a request document plus any of this command's own input flags is
a clean application error (exit 1), never a silent override -- see
``cli/_request_document.py`` for why, and ``docs/cli/drc.md``'s "Request
document" section for the schema.

``--check <report>`` (issue #1106) switches ``klt drc`` from running a fresh
DRC into *verifying a previously committed* ``--format json`` report still
reproduces -- see ``docs/cli/drc.md``, "--check". The input path is read from
the committed report itself unless the positional ``file`` is also given
(issue #2699), which then overrides the recorded input unconditionally.
Cheap mode (default): re-hash the input/deck named in the report and compare
against its own recorded ``content_hash`` values, no DRC engine re-run. Full mode
(``--check <report> --rerun``): actually
re-run the deck the report names and diff verdict-bearing fields. Both reuse
``status: "match"`` / ``"drifted"`` and the same 0/3 exit-code split as a
normal run (see ``klayout_tools._report_verify``).
"""

import argparse

from .. import pdk as pdk_module
from .._paths import looks_like_request_document
from ..deck_hash_assertion import assert_deck_hash
from ..drc import (
    REQUEST_SCHEMA,
    DrcError,
    drc_exit_code,
    list_deck_rules,
    load_request_arg,
    load_rule_category_manifest,
    parse_rule_selectors,
    run_drc,
)
from ..drc_crosscheck import crosscheck_exit_code, run_drc_crosscheck
from ..drc_klayout_artifacts import check_deck_artifact_paths, hold_deck_artifacts_dir
from ..drc_klayout_repeat import check_repeat_engine, run_drc_klayout_engine_repeated
from . import _drc_batch_cmd, _drc_list_categories, _drc_portable
from . import _drc_native as native_deck
from . import _request_document as reqdoc
from ._drc_check import run_check as _run_check
from ._drc_request_fields import (
    _expect_deck_hash,
    _expect_rule_categories,
    _request_rules,
)
from .drc_text import _print_crosscheck_text, _print_rule_list, _print_text
from .output import (
    emit_error,
    emit_success,
    write_json_file,
)

EXIT_CLEAN = 0
EXIT_VIOLATIONS = 3
#: Aliases for the --check/--rerun outcome (issue #1106) -- same numeric
#: values as a normal run's 0/3 split (see this module's docstring), just
#: named for the "match"/"drifted" vocabulary those modes report under.
#: Kept as the canonical 0/3 anchor `equiv_cmd`/`synthesize_cmd` cite in prose.
EXIT_MATCH = EXIT_CLEAN
EXIT_DRIFTED = EXIT_VIOLATIONS


def run(args: argparse.Namespace) -> int:
    # `file`/`--check`/`--list-rules`/`--list-rule-categories`: at least one
    # is required and the two listing modes each stand alone -- both usage
    # errors (exit 2) enforced by `parser._require_one_input` before `run()`
    # is ever called. `file` may accompany `--check` (issue #2699) as an
    # explicit input override.
    if (rc := _drc_batch_cmd.maybe_run(args)) is not None:  # issue #8360
        return rc
    if args.check is not None:
        return _run_check(args)

    if args.rerun:
        return emit_error("drc", "--rerun requires --check <report>", args.format)

    if args.list_rules:
        return _run_list_rules(args)

    # Issue #5444: the native-deck counterpart of `--list-rules` -- what a
    # PDK-native deck *declares*, derived by running it on a tool-generated
    # empty layout, so the result can be fed back in as
    # `--expect-rule-categories-file` without being circular.
    if args.list_rule_categories:
        return _drc_list_categories.run_list_rule_categories(
            args, _non_default_flags, EXIT_CLEAN
        )

    try:
        # Issue #1867: the positional slot carries either a layout path or a
        # request document; `_apply_request` normalizes the latter into the
        # same namespace fields the argv form produces, so `_run` below sees
        # exactly one shape and the two forms cannot drift.
        request_arg = args.file
        if args.file is not None and looks_like_request_document(args.file):
            args = _apply_request(args)
        if args.keep_deck_artifacts is not None and args.engine == "curated":
            raise DrcError("--keep-deck-artifacts requires --engine klayout or both")
        with hold_deck_artifacts_dir(args.keep_deck_artifacts):
            check_deck_artifact_paths(args.keep_deck_artifacts, args.output)
            return _emit_report(_drc_portable.apply(_run(args), args), args)
    except DrcError as exc:
        reqdoc.annotate_missing_file(exc, str(request_arg), str(args.file))
        return emit_error("drc", str(exc), args.format, **vars(exc))
    except pdk_module.PdkNotFoundError as exc:
        return emit_error("drc", str(exc), args.format)


def _emit_report(report: dict, args: argparse.Namespace) -> int:
    write_failure = _write_output(report, args)
    if write_failure is not None:
        return write_failure

    if report.get("mode") == "crosscheck":
        emit_success(report, args.format, _print_crosscheck_text)
        return crosscheck_exit_code(report)

    emit_success(report, args.format, _print_text)

    # Issue #2110: the common rollup table decides this, not a local
    # status->code mapping -- `clean_partial` is a real, exit-0 result that
    # is not this verb's unconditional success, and adding it to a local
    # `status == "clean"` test is exactly the per-verb divergence
    # `docs/coverage-contract.md` exists to prevent.
    return drc_exit_code(report)


def _write_output(report: dict, args: argparse.Namespace) -> int | None:
    """Write the ``-o/--output`` file copy; return an exit code only on failure.

    Issue #4393: an additive copy of the envelope, written before emitting so
    it lands regardless of the verdict's exit code and an unwritable path
    fails with the error envelope. Stdout is unchanged.
    """
    if not args.output:
        return None
    try:
        write_json_file(report, args.output)
    except OSError as exc:
        return emit_error(
            "drc", f"could not write report to '{args.output}': {exc}", args.format
        )
    return None


def _run_list_rules(args: argparse.Namespace) -> int:
    """``--list-rules`` (issue #2768): enumerate a curated deck's rules.

    Listing reads no layout and runs no check, so the only inputs it takes
    are ``--deck`` (required) and the default ``--engine curated``; any other
    input flag is rejected rather than silently ignored -- a caller passing
    ``--rules`` or ``--top`` here almost certainly meant to run DRC. Exit 0
    on success: a listing has no verdict, so it never borrows a DRC status.
    """
    try:
        if args.engine == "klayout":
            raise DrcError(
                "--list-rules is not supported with --engine klayout: a "
                "PDK-native runset does not share the curated rule "
                "registry. Use --list-rule-categories to list what a "
                "native deck declares (see docs/cli/drc.md, 'Rule listing "
                "and selection')"
            )
        extra = _non_default_flags(args, allowed=("deck", "engine"))
        if extra:
            raise DrcError(
                f"--list-rules takes only --deck; also given: {', '.join(extra)}"
            )
        if not args.deck:
            raise DrcError("--list-rules requires --deck <name>")
        listing = list_deck_rules(args.deck)
    except DrcError as exc:
        return emit_error("drc", str(exc), args.format)

    emit_success(listing, args.format, _print_rule_list)
    return EXIT_CLEAN


def _non_default_flags(
    args: argparse.Namespace, *, allowed: tuple[str, ...]
) -> list[str]:
    """Option strings of this command's input flags set away from their
    parser default, other than ``allowed`` dests -- the same table
    ``reject_argv_flags`` reads for request-document conflicts."""
    return [
        option
        for dest, (option, default) in sorted(args.request_argv_flags.items())
        if dest not in allowed and getattr(args, dest, default) != default
    ]


#: Map request fields to argparse destinations, including the positional file.
#: The repeatable --deck-var uses the singular dest. tests/test_drc.py checks
#: that every flag remains reachable through a request document (#1867).
_REQUEST_FIELD_DESTS = {
    "file": "file",
    "deck": "deck",
    "top": "top",
    "engine": "engine",
    "deck_file": "deck_file",
    "deck_vars": "deck_var",
    "timeout_s": "timeout_s",
    "allow_deck_errors": "allow_deck_errors",
    "keep_deck_artifacts": "keep_deck_artifacts",
    "allow_missing_host_tools": "allow_missing_host_tools",
    "expect_rule_categories": "expect_rule_categories",
    "expect_rule_categories_file": "expect_rule_categories_file",
    "expect_deck_hash": "expect_deck_hash",
    "min_klayout_version": "min_klayout_version",
    "klayout_binary": "klayout_binary",
    "negative_control": "negative_control",
    "negative_control_categories": "negative_control_categories",
    "pdk": "pdk",
    "pdk_root": "pdk_root",
    "rules": "rules",
    "waivers_file": "waivers",
    "output": "output",
    "tile": "tile",
    "max_violations": "max_violations",
    "portable_paths": "portable_paths",
    "repeat": "repeat",
}


def _apply_request(args: argparse.Namespace) -> argparse.Namespace:
    """Load the request document in ``args.file`` and return a namespace with
    its fields in place of the argv flags they mirror (issue #1867).

    Relative paths inside the document (``file``, ``deck_file``, ``pdk_root``,
    ``expect_rule_categories_file``, ``waivers_file``) resolve against the
    document's own directory (the cwd for stdin/inline) -- ``klt lvs``'s
    convention, via the same shared helper -- except a ``deck_file`` spelled as
    a ``$PDK_ROOT/`` token: :func:`.native_deck.request_deck_file` keeps that.
    """
    request, base_dir = load_request_arg(args.file)
    reqdoc.check_schema(
        request, expected=REQUEST_SCHEMA, verb="drc", error_cls=DrcError
    )
    reqdoc.check_known_fields(
        request, tuple(_REQUEST_FIELD_DESTS), verb="drc", error_cls=DrcError
    )
    reqdoc.reject_argv_flags(args, verb="drc", error_cls=DrcError)

    def _path(key: str) -> str | None:
        return reqdoc.get_path(
            request, key, base_dir=base_dir, verb="drc", error_cls=DrcError
        )

    def _str(key: str) -> str | None:
        return reqdoc.get_str(request, key, verb="drc", error_cls=DrcError)

    timeout_s = reqdoc.get_number(request, "timeout_s", verb="drc", error_cls=DrcError)
    engine = _str("engine")
    if engine is not None and engine not in ("curated", "klayout", "both"):
        raise DrcError(
            f"`klt drc` request field 'engine' must be 'curated', "
            f"'klayout' or 'both' (got {engine!r})"
        )

    return argparse.Namespace(
        **{
            **vars(args),
            "file": _path("file"),
            "deck": _str("deck"),
            "top": _str("top"),
            # `args.engine` (still its parser default; `reject_argv_flags`
            # raised otherwise) keeps the two forms' defaults from drifting.
            "engine": engine if engine is not None else args.engine,
            "deck_file": native_deck.request_deck_file(request, _path),
            "deck_var": reqdoc.get_str_map_as_pairs(
                request, "deck_vars", verb="drc", flag="--deck-var", error_cls=DrcError
            ),
            "timeout_s": args.timeout_s if timeout_s is None else timeout_s,
            "allow_deck_errors": reqdoc.get_bool(
                request, "allow_deck_errors", verb="drc", error_cls=DrcError
            ),
            "allow_missing_host_tools": reqdoc.get_bool(
                request, "allow_missing_host_tools", verb="drc", error_cls=DrcError
            ),
            "expect_rule_categories": _expect_rule_categories(request),
            # Issue #2806: resolved against the request document's own
            # directory, like every other path field.
            "expect_rule_categories_file": _path("expect_rule_categories_file"),
            "expect_deck_hash": _expect_deck_hash(request),
            "min_klayout_version": _str("min_klayout_version"),
            "klayout_binary": _path("klayout_binary"),
            "keep_deck_artifacts": _path("keep_deck_artifacts"),
            # Issue #3076: resolved against the request document's own
            # directory, like every other path field.
            "negative_control": _path("negative_control"),
            "negative_control_categories": _str("negative_control_categories"),
            "pdk": _str("pdk"),
            "pdk_root": _path("pdk_root"),
            "rules": _request_rules(request),
            # Issue #3483: resolved against the request document's directory.
            "waivers": _path("waivers_file"),
            # Issue #4393: resolved against the request document's directory.
            "output": _path("output"),
            "tile": _str("tile"),
            "max_violations": reqdoc.get_int(
                request, "max_violations", verb="drc", error_cls=DrcError
            ),
            "repeat": reqdoc.get_int(request, "repeat", verb="drc", error_cls=DrcError),
            "portable_paths": _drc_portable.request_field(request),
        }
    )


def _run_crosscheck(args: argparse.Namespace) -> dict:
    """``--engine both`` (issue #3973): both engines, one comparison report."""
    for flag, value in (
        ("--rules", args.rules),
        ("--waivers", args.waivers),
        ("--tile", args.tile),
        ("--max-violations", args.max_violations),
        ("--expect-deck-hash", args.expect_deck_hash),
    ):
        if value is not None:
            raise DrcError(
                f"{flag} is not supported with --engine both: the cross-check "
                "compares each engine's whole-deck report unchanged (see "
                "docs/cli/drc.md, 'Cross-check')"
            )
    if not args.deck:
        raise DrcError("argument --deck is required for --engine both")
    deck_file, deck_vars, min_version, native = native_deck.resolve_native_deck(args)
    result = run_drc_crosscheck(
        args.file,
        args.deck,
        deck_file,
        top=args.top,
        pdk_variant=args.pdk,
        pdk_root=args.pdk_root,
        repeat=args.repeat,
        native_unavailable_reason=native_deck.native_family_error(args),
        native_kwargs={
            "timeout_s": args.timeout_s,
            "deck_vars": deck_vars,
            "native_deck": native,
            "allow_deck_errors": args.allow_deck_errors,
            "allow_missing_host_tools": args.allow_missing_host_tools,
            "expected_rule_categories": args.expect_rule_categories,
            "min_klayout_version": min_version,
            "klayout_binary": args.klayout_binary,
            "keep_deck_artifacts": args.keep_deck_artifacts,
            "expected_rule_category_names": _expected_rule_category_names(args),
            "negative_control": args.negative_control,
            "negative_control_categories": _negative_control_categories(args),
        },
    )
    return native_deck.attach_native_deck(result, native)


def _run_klayout_engine(args: argparse.Namespace) -> dict:
    if args.tile is not None:
        raise DrcError(
            "--tile is not supported with --engine klayout: the abutment "
            "context is built by the curated engine (see docs/cli/drc.md, "
            "'Abutment context')"
        )
    if args.waivers is not None:
        raise DrcError(
            "--waivers is not supported with --engine klayout: "
            "only the curated engine matches waivers and reports waived violations "
            "(see docs/cli/drc.md, 'Waivers')"
        )
    if args.rules is not None:
        # Native categories have their own --list-rule-categories listing (#2768).
        raise DrcError(
            "--rules is not supported with --engine klayout: a PDK-native "
            "runset does not share the curated rule registry (see "
            "docs/cli/drc.md, 'Rule listing and selection')"
        )
    deck_file, deck_vars, min_version, native = native_deck.resolve_native_deck(args)
    if deck_file is None:
        raise DrcError(native_deck.no_deck_message(args))
    return run_drc_klayout_engine_repeated(
        args.file,
        deck_file,
        top=args.top,
        timeout_s=args.timeout_s,
        deck_vars=deck_vars,
        native_deck=native,
        pdk_variant=args.pdk,
        pdk_root=args.pdk_root,
        deck_name=args.deck or None,
        allow_deck_errors=args.allow_deck_errors,
        allow_missing_host_tools=args.allow_missing_host_tools,
        expected_rule_categories=args.expect_rule_categories,
        min_klayout_version=min_version,
        klayout_binary=args.klayout_binary,
        expected_rule_category_names=_expected_rule_category_names(args),
        negative_control=args.negative_control,
        negative_control_categories=_negative_control_categories(args),
        max_violations=args.max_violations,
        repeat=args.repeat,
        keep_deck_artifacts=args.keep_deck_artifacts,
        expect_deck_hash=args.expect_deck_hash,
    )


def _run(args: argparse.Namespace) -> dict:
    if args.repeat is not None:
        check_repeat_engine(args.engine)
    if args.engine == "both":
        return _run_crosscheck(args)
    if args.max_violations is not None and args.max_violations < 0:
        raise DrcError(f"--max-violations must be >= 0 (got {args.max_violations})")
    if args.engine == "klayout":
        return _run_klayout_engine(args)

    if not args.deck:
        raise DrcError("argument --deck is required for --engine curated")
    # Token syntax (empty tokens) is checked here, before any file is read;
    # matching against the deck happens in `run_drc`, still before the
    # layout is loaded.
    selectors = parse_rule_selectors(args.rules)
    report = run_drc(
        args.file,
        args.deck,
        top=args.top,
        pdk_variant=args.pdk,
        pdk_root=args.pdk_root,
        rules=selectors,
        waivers_file=args.waivers,
        tile=args.tile,
        negative_control=args.negative_control,
        negative_control_categories=_negative_control_categories(args),
        max_violations=args.max_violations,
    )
    assert_deck_hash(report, args.expect_deck_hash, DrcError)
    return report


def _negative_control_categories(args: argparse.Namespace) -> list[str] | None:
    """Split ``--negative-control-categories`` (issue #3076) into names;
    refused without ``--negative-control`` rather than silently ignored."""
    raw = args.negative_control_categories
    if raw is None:
        return None
    if args.negative_control is None:
        raise DrcError(
            "--negative-control-categories requires --negative-control <layout>"
        )
    names = sorted({name.strip() for name in raw.split(",") if name.strip()})
    if not names:
        raise DrcError("--negative-control-categories names no category")
    return names


def _expected_rule_category_names(args: argparse.Namespace) -> list[str] | None:
    """Resolve ``--expect-rule-categories-file`` (issue #2806) into the
    sorted, deduplicated names :func:`run_drc_klayout_engine` compares
    against, once, at the CLI/request boundary -- before KLayout is launched.
    Combining it with ``--expect-rule-categories`` is rejected first, so a
    conflicting invocation never even reads the manifest."""
    manifest = args.expect_rule_categories_file
    if manifest is None:
        return None
    if args.expect_rule_categories is not None:
        raise DrcError(
            "--expect-rule-categories and --expect-rule-categories-file are "
            "mutually exclusive -- pass one rule-category assertion"
        )
    return load_rule_category_manifest(manifest)
