"""``klt pex`` command: serialise the schematic-vs-extracted delta report as
text or JSON.

Output goes through the shared envelope helpers in :mod:`.output`, as with
every other ``klt`` subcommand -- see ``docs/json-contract.md``.

Exit codes (see ``docs/cli/pex.md`` for the full table):
    0 - every delta row passed
    1 - failed to run at all (bad layout/testbench, unresolvable deck/PDK, a missing,
        ambiguous, or implausible `.include` DUT reference (issue #1255, Gap 1),
        disagreeing schematic references, an extraction or simulation failure) --
        returned by ``emit_error`` as ``output.ERROR_EXIT_CODE``
    3 - ran successfully, at least one delta row failed its measurement limit
    4 - at least one delta row errored (schematic or extracted side did not produce a
        trustworthy value, or, with ``--device-only-leg``, the device-only leg did not
        -- ``device_only_status: "error"``, issue #10787, while ``status`` still grades
        the two measured legs) -- including a schematic/extracted pin-list mismatch (a
        named ``pin_count_mismatch`` block, issue #1030), a flat-schematic-DUT-vs-
        `.SUBCKT`-wrapped-extraction mismatch (``flat_dut_mismatch``, issue #1255, Gap
        2) and a same-pins-different-order mismatch (``pin_order_mismatch``, issue
        #2890), each reported here as that block rather than by aborting with exit 1 --
        or no row failed or errored yet nothing can be called checked: no comparison
        ran, or the two legs instantiate different device model sets (``status:
        "not_checked"`` with a ``warnings[]`` entry beside ``model_mismatch.kind:
        "model_set"``, issue #9443)
(2 is reserved for argparse usage errors, as with every other ``klt``
subcommand. Exit codes 3/4 mirror `klt sim`'s own precedent: docs/cli/sim.md.)
"""

import argparse
import os
import sys

from .. import pex_async, pex_runset
from .._broken_pipe import print_diagnostic
from ..extract import ExtractError
from ..extract_progress_wrapper import nested_heartbeat
from ..extract_runset import parse_device_params
from ..output_lock import OutputLockError
from ..output_lock_details import lock_details
from ..parasitics_temperature import resistance_temperature_from_flags
from ..pex import PexError, run_pex
from ..pex_device_delta import (
    DEVICE_EQUIVALENCE_CODE,
    DeviceEquivalenceError,
    parse_device_equivalence,
)
from ..pex_dry_run import run_pex_dry_run
from ..pex_merged_flags import check_attached_form, refuse_unmapped_net_resistance
from ..pex_progress_pipe import finish_progress_line
from ._declared_pin_parsing import parse_def_pins, parse_pin_source_cells
from ._parsing import (
    parse_deck_options,
    parse_declared_pins,
    parse_device_models,
    parse_label_layers,
    parse_resistance_graph_caps,
    parse_tie_nets,
)
from .extract_text import render_deck_option_error
from .output import EXIT_USAGE_ERROR, emit_error, emit_success, write_json_file
from .pex_measure_options import measure_options
from .pex_text import (
    _device_only_failure_summary,
    _errored_rows_summary,
    _print_dry_run_text,
    _print_submitted_text,
    _print_text,
)

EXIT_PASS = 0
EXIT_ROW_FAILED = 3
EXIT_ROW_ERRORED = 4

#: Namespace fields a ``--submit-only`` run does not record in its manifest
#: (issue #4692): the verb plumbing, the output format, and the async flags
#: themselves -- a bare ``--attach`` supplies its own. ``dry_run`` (issue
#: #5464) is per-invocation plumbing in the same sense: a dry run is a
#: property of the *invocation*, not of the recorded run, and recording it
#: would let a manifest clobber the ``--dry-run`` the caller just typed on a
#: bare ``--attach`` (see ``_rehydrate_bare_attach``).
_REQUEST_EXCLUDED = frozenset(
    {
        "command",
        "func",
        "format",
        "submit_only",
        "attach_manifest",
        "envelope_out",
        "dry_run",
        # `--no-progress` (issue #11256): stderr presentation, like `format`.
        "no_progress",
    }
)
#: Request fields holding filesystem paths, stored absolute so a bare
#: ``--attach`` from another working directory resolves them identically.
_REQUEST_PATH_FIELDS = (
    "layout",
    "output",
    "outdir",
    "pdk_root",
    "reference_netlist",
    "deck_file",
    # `--def-pins` (issue #9556): a DEF path, re-read on a bare `--attach`.
    "def_pins",
    # `--parasitics-file` (issue #11236): the coefficient file, likewise.
    "parasitics_file",
    "resistance_tempco_file",
)


def _submit_request(args: argparse.Namespace) -> dict:
    """The invocation's request, as recorded in a ``--submit-only`` manifest
    (issue #4692): every flag that shapes the run, paths made absolute."""
    request = {k: v for k, v in vars(args).items() if k not in _REQUEST_EXCLUDED}
    if isinstance(request.get("top"), list) and len(request["top"]) == 1:
        request["top"] = request["top"][0]
    for key in ("timeout_s", "resistance_graph_max_net_seconds"):
        if request.get(key) is None:
            request.pop(key, None)
    # Keep symlink/.. traversal intact when attach reopens the submitter's files.
    cwd = os.getcwd()
    for key in _REQUEST_PATH_FIELDS:
        if request.get(key):
            request[key] = os.path.join(cwd, request[key])
    request["testbenches"] = [os.path.join(cwd, t) for t in args.testbenches]
    return request


def _write_envelope(path: str | None, payload: dict) -> str | None:
    """Write ``payload`` to ``--envelope-out`` (issue #4692); an error message
    when that fails, ``None`` otherwise (or when the flag was not given)."""
    if path is None:
        return None
    try:
        write_json_file(payload, path)
    except OSError as exc:
        return f"cannot write --envelope-out '{path}': {exc}"
    return None


def _fail(
    args: argparse.Namespace,
    message: str,
    *,
    code: str | None = None,
    details: dict | None = None,
    exit_code: int | None = None,
    carried: tuple[str, ...] = (),
    exc: PexError | None = None,
) -> int:
    """``emit_error`` for ``klt pex``, mirroring the envelope to
    ``--envelope-out`` too."""
    error: dict = {"command": "pex", "message": message}
    if code is not None:
        error["code"] = code
    for key, value in (details or {}).items():
        error.setdefault(key, value)
    # Best effort: the original failure is what the caller must see.
    _write_envelope(
        getattr(args, "envelope_out", None), {"schema_version": 1, "error": error}
    )
    if args.format == "text":
        message = render_deck_option_error(message, exc)
    kwargs = {} if exit_code is None else {"exit_code": exit_code}
    finish_progress_line(sys.stderr)
    return emit_error(
        "pex",
        message,
        args.format,
        code=code,
        details=details,
        carried=(*carried, *_carried(exc)),
        **kwargs,
    )


def _carried(exc: BaseException | None) -> tuple[str, ...]:
    """The caller-supplied strings ``exc`` names in its message, and those of
    every error it wraps (issue #10481): ``klt pex`` re-raises an extraction
    failure as a ``PexError`` whose own prose carries none, so the ``-o``
    path a failed netlist write names is read off the error it wraps."""
    values: list[str] = []
    while exc is not None:
        values.extend(getattr(exc, "carried", ()))
        exc = exc.__cause__
    return tuple(values)


def _rehydrate_bare_attach(args: argparse.Namespace) -> None:
    """``klt pex --attach MANIFEST`` with no layout, ``--deck`` or testbenches
    (issue #4692): take the request the ``--submit-only`` run recorded.

    ``_REQUEST_EXCLUDED`` keys are skipped (issue #5464). Current code never
    records them, but a manifest written by an older ``klt`` -- or by hand --
    can still carry one, and those fields describe *this* invocation (the
    output format, the async flags, ``--dry-run``), not the recorded run. A
    stale ``"dry_run": false`` must not overwrite the ``--dry-run`` the caller
    just typed, which would turn the refusal into a real attach.

    A typed ``--top`` list is not restored over (issue #11583): it must be the
    recorded one, in order, or the attach is refused before any leg is
    collected. A manifest recording no ``--top`` keeps the typed one, which
    the netlist hash then judges.
    """
    request = pex_async.load_request(args.attach_manifest)
    check_attached_form(args.unmapped_net_resistance, request, args.attach_manifest)
    recorded = request.get("top")
    submitted = [recorded] if isinstance(recorded, str) else recorded
    if args.top is not None and submitted is not None and args.top != submitted:
        typed, expected = (
            " ".join(f"--top {top}" for top in tops) for tops in (args.top, submitted)
        )
        raise PexError(
            f"--attach: '{typed}' is not the submitted '{expected}' of manifest "
            f"'{args.attach_manifest}'; drop --top to collect the submitted run, "
            "or submit again for the other list",
            code=pex_async.FINGERPRINT_MISMATCH_CODE,
            carried=(args.attach_manifest, *args.top, *submitted),
        )
    for key, value in request.items():
        if key in _REQUEST_EXCLUDED or (key == "top" and value is None):
            continue
        if hasattr(args, key):
            setattr(args, key, value)


def run(args: argparse.Namespace) -> int:
    try:
        if (
            args.attach_manifest
            and args.layout is None
            and args.deck is None
            and not args.testbenches
        ):
            _rehydrate_bare_attach(args)
        # Issue #6559: `--engine klayout-runset` -- usage errors (exit 2) use
        # `klt extract`'s own validation and text. `--deck` is not required
        # here; given, it selects the curated deck whose parasitics are
        # joined onto the runset devices by geometric net correspondence
        # (issue #6606) -- never forwarded to the runset extraction itself.
        try:
            runset = pex_runset.runset_from_args(
                args.engine,
                args.deck_file,
                parse_deck_options(args.deck_var, ExtractError, flag="--deck-var"),
                parse_device_params(args.device_params),
                args.runset_timeout,
            )
        except ExtractError as exc:
            return _fail(args, str(exc), exit_code=EXIT_USAGE_ERROR)
        # Issue #11236: `--parasitics-file` without `--deck` brings the deck
        # (its `layers` block), so `--deck` is optional then too.
        deck_optional = runset is not None or args.parasitics_file is not None
        missing = [
            flag
            for flag, value in (("layout", args.layout), ("--deck", args.deck))
            if value is None and not (flag == "--deck" and deck_optional)
        ]
        if missing:
            return _fail(
                args,
                f"{' and '.join(missing)} required (only a bare "
                "`--attach MANIFEST` may omit them)",
                exit_code=EXIT_USAGE_ERROR,
            )
        # Issue #12071: `--unmapped-net-resistance` is the merged runset
        # route's own. Refused here, as `run_pex` refuses it, because
        # `--def-pins` below reads a file and a dry run never reaches it.
        refuse_unmapped_net_resistance(
            args.unmapped_net_resistance,
            merged=runset is not None
            and pex_runset.has_parasitic_source(args.deck, args.parasitics_file),
        )
        # `--deck-option`/`--pins` (issue #1558): parsed with the same shared
        # helpers `klt extract` uses (`cli/_parsing.py`), bound to this
        # command's own `PexError` so a malformed entry is this command's
        # clean exit-1 error envelope rather than a traceback.
        deck_options = parse_deck_options(args.deck_options, PexError)
        declared_pins = parse_declared_pins(args.pins, PexError)
        # `--pin-source-cells` / `--def-pins` (issue #9556): the same shared
        # parsers `klt extract` uses (`cli/_declared_pin_parsing.py`), bound
        # to `PexError` -- a blank cell list or a DEF with no `PINS` section
        # is this command's clean exit-1 error envelope.
        pin_source_cells = parse_pin_source_cells(args.pin_source_cells, PexError)
        def_pins = parse_def_pins(args.def_pins, PexError)
        # `--label-layer` (issue #2686): the same shared parser `klt extract
        # --label-layer` uses (issue #2656), bound to `PexError`. Role names
        # are validated by the deck during extraction, not here.
        label_layers = parse_label_layers(args.label_layers, PexError)
        # `--tie-net` (issue #4245): `EXTRACTED=SCHEMATIC` pairs; whether the
        # extracted half is a reported unbiased net is checked by `run_pex`.
        tie_nets = parse_tie_nets(args.tie_nets, PexError)
        # `--device-model` (issue #4234): shared parser, bound to `PexError`.
        device_models = parse_device_models(args.device_models, PexError)
        # `--device-equivalence` (issue #9409): a usage error a command
        # detects itself, past the parser, so the documented envelope is
        # owed with exit 2 (docs/json-contract.md) -- before either entry
        # point reads a file.
        try:
            device_equivalence = parse_device_equivalence(args.device_equivalence)
        except DeviceEquivalenceError as exc:
            return _fail(
                args,
                str(exc),
                code=DEVICE_EQUIVALENCE_CODE,
                exit_code=EXIT_USAGE_ERROR,
            )
        measurement = measure_options(args)
        dry_run = getattr(args, "dry_run", False)
        if dry_run and runset is not None:
            raise PexError(
                "--dry-run does not model --engine klayout-runset: its "
                "preflight checks the curated deck and parasitics, which "
                "this engine does not use. Run `klt pex --extract-only` "
                "to exercise the extraction without a measurement leg"
            )
        # Issue #7818: the keyword arguments `run_pex_dry_run` and
        # `run_pex` take identically, built once so a new `klt pex` flag is
        # threaded to both entry points exactly once. Built after the
        # `--dry-run` + `--engine klayout-runset` refusal above so that
        # refusal keeps its place ahead of `parse_resistance_graph_caps`'s
        # own usage error (the exact precedence the two separate calls had).
        shared_kwargs = dict(
            top=args.top,
            pdk_variant=args.pdk,
            pdk_root=args.pdk_root,
            backend=args.backend,
            max_units_per_job=args.max_units_per_job,
            max_concurrent_jobs=args.max_concurrent_jobs,
            hosts=args.hosts,
            resume=args.resume,
            capacity_wait_s=args.wait_for_capacity,
            timeout_s=args.timeout_s,
            # `--deck-option` (issue #1558): selects a flavour of a shared-geometry
            # device family (e.g. gf180mcu's `poly_res`/`mim_cap`), passed to
            # `klt extract --deck-option`; `None` when the flag was never given.
            deck_options=deck_options,
            # `--pins` (issue #1558): the declared top-level pin set, passed
            # straight through to `klt extract --pins`. `None` when the flag
            # was never given, unchanged from every call site that predates
            # it.
            declared_pins=declared_pins,
            # `--rename-declared-pins` (issue #2854): renames each surviving
            # promoted pin net to its declared name, passed straight through
            # to `klt extract --rename-declared-pins`. `False` when the flag
            # was never given, unchanged from every call site that predates
            # it.
            rename_declared_pins=args.rename_declared_pins,
            # `--tie-declared-pins` (issue #4383), passed to `klt extract`.
            tie_declared_pins=args.tie_declared_pins,
            # `--top-cell-pins` / `--def-pins` / `--pin-source-cells`
            # (issue #9556): the controls that decide *which net a promoted
            # pin is*, passed to `klt extract`. `False`/`None`/`None` when
            # never given, unchanged from every call site that predates them.
            top_cell_pins_only=args.top_cell_pins,
            def_pins=def_pins,
            pin_source_cells=pin_source_cells,
            # `--label-layer` (issue #2686): which GDS purpose extraction
            # reads net/pin name text from, per label role, passed straight
            # through to `klt extract --label-layer`. `None` when the flag
            # was never given, unchanged from every call site that predates
            # it.
            label_layers=label_layers,
            # `--tie-net` (issue #4245): merges reported-unbiased body nets
            # into schematic nets in the simulated extracted netlist. `None`
            # when the flag was never given, unchanged from before it.
            tie_nets=tie_nets,
            # `--device-model` (issue #4234): passed straight through to
            # `klt extract --device-model`. `None` when never given.
            device_models=device_models,
            # `--critical-net` (issue #976, Epic #709 Phase 2a): scopes the
            # lateral coupling pass onto these net names. `None` when the
            # flag was never given, unchanged from every call site that
            # predates it.
            critical_nets=args.critical_nets,
            # Issue #2974: glob / all-nets forms of --critical-net.
            critical_net_patterns=args.critical_net_patterns,
            critical_net_all=args.critical_net_all,
            critical_net_excludes=args.critical_net_excludes,
            # `--distributed-rc` (issue #977, Epic #709 Phase 2b): replaces
            # the star/Gamma-shunt R/C model with a distributed ladder for
            # every `--critical-net`-named net. `False` when the flag was
            # never given, unchanged from every call site that predates it.
            distributed_rc=args.distributed_rc,
            # `--resistance-graph[-r-cut]` (issue #4037) and
            # `--resistance-network` (issue #6899): `False`/`None` when
            # never given, unchanged from every call site that predates
            # them.
            resistance_graph=args.resistance_graph,
            resistance_graph_r_cut_ohm=args.resistance_graph_r_cut,
            resistance_network=args.resistance_network,
            # `--resistance-graph-max-*` (issue #6964): the explicit caps as
            # `{builder keyword: value}`; `None` when never given.
            resistance_graph_caps=parse_resistance_graph_caps(args),
            # `--substrate-tie-ohms` (issue #3089): `None` when never given.
            substrate_tie_ohms=args.substrate_tie_ohms,
            # `--mom-rlc-net`/`--mom-rlc-resistance-ohm`/
            # `--mom-rlc-capacitance-ff`/`--mom-rlc-inductance-nh` (issue
            # #988, Epic #709 Phase 3a): substitutes a caller-supplied R/L/C
            # for one named net's Phase 1/2 lumped-RC/coupling-C value.
            # `None` for all four when the flags were never given,
            # unchanged from every call site that predates them.
            # `--parasitic-variant` (issue #3056): `None` when the flag was
            # never given, unchanged from every call site that predates it.
            parasitic_variants=args.parasitic_variants,
            mom_rlc_net=args.mom_rlc_net,
            mom_rlc_resistance_ohm=args.mom_rlc_resistance_ohm,
            mom_rlc_capacitance_ff=args.mom_rlc_capacitance_ff,
            mom_rlc_inductance_nh=args.mom_rlc_inductance_nh,
            # `--parasitics-file` (issue #11236): the JSON coefficient file
            # the extracted leg's R/C come from. `None` when never given.
            parasitics_file=args.parasitics_file,
            resistance_temperature=resistance_temperature_from_flags(
                args.resistance_temperature_c, args.resistance_tempco_file
            ),
            **measurement,
            # `--device-equivalence` (issue #9409): `{model: expression}`,
            # `None` when the flag was never given, which is the exact
            # `run_pex` call every site that predates it makes.
            device_equivalence=device_equivalence,
            # `--device-only-leg` (issue #3298): a parasitic-free third leg
            # splitting `delta[]` into representation and parasitic parts.
            # `False` when the flag was never given.
            device_only_leg=args.device_only_leg,
            # `--extract-only` (issue #3739): extract and report, no
            # measurement leg. `False` when the flag was never given.
            extract_only=args.extract_only,
            # `--submit-only` / `--attach` (issue #4619): async batch runs.
            submit_only=args.submit_only,
            attach=args.attach_manifest,
            # `--digital-in-place` / `--digital-switch-source` (issue #10244):
            # the coupled-run declaration. `None` when never given, which is
            # the exact `run_pex` call every site that predates them makes.
            digital_in_place_cell=args.digital_in_place_cell,
            digital_switch_sources=args.digital_switch_sources,
        )
        if dry_run:
            # Issue #5464: a separate entry point, not a `dry_run=` parameter
            # threaded through `run_pex`/`run_extract` -- a dry run performs a
            # strict, engine-free subset of the real run's checks and shares
            # their helpers, so a second control flow through the real path
            # would buy nothing. Returns early: a dry run has no delta rows to
            # grade and writes no `--envelope-out` file (see docs/cli/pex.md).
            dry_report = run_pex_dry_run(
                args.layout,
                args.testbenches,
                args.deck,
                **shared_kwargs,
            )
            emit_success(dry_report, args.format, _print_dry_run_text)
            return EXIT_PASS
        with nested_heartbeat(
            "klt pex", enabled=args.resistance_graph and not args.no_progress
        ):
            report = run_pex(
                args.layout,
                args.testbenches,
                args.deck,
                output=args.output,
                artifacts_dir=args.outdir,
                submit_request=_submit_request(args) if args.submit_only else None,
                # `None` unless `--engine klayout-runset` (issue #6559).
                runset=runset,
                # `--unmapped-net-resistance` (issue #12071): the form a
                # matched net nothing mapped takes, the merged runset route's
                # own like `runset`; `None` when never given, its default.
                unmapped_net_resistance=args.unmapped_net_resistance,
                **shared_kwargs,
            )
    except PexError as exc:
        return _fail(args, str(exc), code=exc.code, exc=exc)
    except OutputLockError as exc:
        return _fail(args, str(exc), code=exc.code, details=lock_details(exc))

    return _emit_report(args, report)


def _emit_report(args: argparse.Namespace, report: dict) -> int:
    """Mirror a completed ``run_pex`` report to ``--envelope-out``, print it
    in the requested format, and grade it into this command's exit code."""
    write_error = _write_envelope(args.envelope_out, report)
    if write_error is not None:
        return _fail(args, write_error, carried=(args.envelope_out,))

    if report["status"] == "submitted":
        # Issue #4619: submitted, not run -- there is no verdict to grade.
        emit_success(report, args.format, _print_submitted_text)
        return EXIT_PASS

    emit_success(report, args.format, _print_text)

    device_only = _device_only_failure_summary(report)
    if report["status"] in {"error", "not_checked"} or device_only:
        for line in filter(None, (_errored_rows_summary(report), device_only)):
            print_diagnostic(line)
        return EXIT_ROW_ERRORED
    if report["status"] == "fail":
        return EXIT_ROW_FAILED
    return EXIT_PASS
