"""``klt netlist`` command: export an xschem schematic to SPICE, or verify a
committed netlist is still what the schematics produce.

Output goes through the shared envelope helpers in :mod:`.output`, as with
every other ``klt`` subcommand -- see ``docs/json-contract.md``.

Exit codes (see ``docs/cli/netlist.md`` for the full table):
    0 - the netlist was exported (``status: "generated"``), ``--check``
        found the committed netlist still matches (``status: "match"``), or
        ``--render`` drew the image (``status: "rendered"``)
    1 - failed to run: unreadable schematic, xschem not found, xschem hung
        (timeout, after SIGTERM->SIGKILL escalation), no fresh output file
        -- returned by ``emit_error`` as ``output.ERROR_EXIT_CODE``. Under
        ``--backend batch`` every batch failure is also exit 1, never a
        local fallback (``klayout_tools.netlist_batch``)
    2 - usage error: argparse's own, as with every other ``klt`` subcommand,
        ``--ignore-comments`` without ``--check``, ``--subckt`` without
        ``--block --check``, or a flag that shapes the export given with
        ``--render`` (the envelope, via ``output.EXIT_USAGE_ERROR``)
    3 - ``--check`` found the committed netlist drifted (or is absent)

The 0/3 split under ``--check`` is deliberately the same one ``klt drc
--check`` / ``klt lvs --check`` use for ``"match"``/``"drifted"``, so a CI
gate treats a stale committed netlist exactly as it already treats a stale
committed report. ``--check`` differs from those verbs' in one respect worth
stating: theirs take a committed ``--format json`` *report* path as the flag's
value, whereas the artifact being re-verified here is the netlist itself,
which is already named by ``--output`` -- so ``--check`` is a boolean switch
rather than taking a second path.
"""

import argparse

from .. import _warn as _warn_deferral
from .. import netlist_diagnostics
from ..netlist import NetlistError, run_netlist
from ..netlist_batch import resolve_backend, run_netlist_batch
from ..netlist_render import run_render
from ._stdout_encoding import escaped, escaped_within
from .output import EXIT_USAGE_ERROR, emit_error, emit_success

EXIT_OK = 0
EXIT_DRIFTED = 3

#: Flags that shape the SPICE export, so there is nothing for them to act on
#: under ``--render``. In the order they are refused. ``--erc`` is added by
#: :func:`register` below, the others by ``parser_netlist``.
_RENDER_INCOMPATIBLE = (
    ("check", "--check"),
    ("block", "--block"),
    ("black_box", "--black-box"),
    ("subckt", "--subckt"),
    ("ignore_comments", "--ignore-comments"),
    ("relative_paths", "--relative-paths"),
    ("no_provenance_header", "--no-provenance-header"),
    ("canonical_wrap", "--canonical-wrap"),
    ("allow_unevaluated_expr", "--allow-unevaluated-expr"),
    ("erc", "--erc"),
)


def _warn(message: str) -> None:
    _warn_deferral.warn(f"klt netlist: warning: {message}")


def register(parser: argparse.ArgumentParser) -> None:
    """Add the ``--erc`` flag (issue #4953) and bind :func:`run` to ``parser``."""
    parser.add_argument(
        "--erc",
        action="store_true",
        default=False,
        help=(
            "fail (error.code erc_findings) when xschem reports ERC findings "
            "such as 'Error: undriven node' on its stdout/stderr. Local "
            "backend only (issue #4953)"
        ),
    )
    parser.set_defaults(func=run)


def run(args: argparse.Namespace) -> int:
    render = getattr(args, "render", None)
    if render is not None:
        return _run_render(args, render)
    subckt = getattr(args, "subckt", None)
    if subckt is not None and not (args.check and args.block):
        return emit_error(
            "netlist",
            "--subckt requires --block --check",
            args.format,
            exit_code=EXIT_USAGE_ERROR,
        )
    if getattr(args, "ignore_comments", False) and not args.check:
        return emit_error(
            "netlist",
            "--ignore-comments requires --check",
            args.format,
            exit_code=EXIT_USAGE_ERROR,
        )
    try:
        # `--backend` > $KLT_NETLIST_BACKEND > local. `batch` never falls
        # back to a local xschem run: every batch failure is exit 1.
        backend = resolve_backend(getattr(args, "backend", None))
        allow_expr = bool(getattr(args, "allow_unevaluated_expr", False))
        ignore_comments = bool(getattr(args, "ignore_comments", False))
        canonical_wrap = bool(getattr(args, "canonical_wrap", False))
        erc = bool(getattr(args, "erc", False))
        no_header = bool(getattr(args, "no_provenance_header", False))
        output_dir = getattr(args, "output_dir", None)
        black_box = getattr(args, "black_box", None) or ()
        if backend == "batch":
            # The local-only options, in the order they are refused. Every
            # message names the flag and the way out.
            for active, message in (
                (output_dir is not None, "--output-dir requires --backend local"),
                (black_box, "--black-box requires --backend local"),
                (
                    erc,
                    "--erc is not supported with --backend batch; use --backend local",
                ),
                (
                    no_header,
                    "--no-provenance-header is not supported with --backend "
                    "batch; use --backend local",
                ),
                (
                    allow_expr,
                    "--allow-unevaluated-expr is not supported with "
                    "--backend batch (the runner applies the expr() gate "
                    "itself); use --backend local",
                ),
                (
                    subckt is not None,
                    "--subckt is not supported with --backend batch; use "
                    "--backend local",
                ),
            ):
                if active:
                    raise NetlistError(message)
            report = run_netlist_batch(
                args.schematic,
                args.output,
                check=args.check,
                timeout_s=args.timeout_s,
                rcfile=args.rcfile,
                pdk=args.pdk,
                pdk_root=args.pdk_root,
                block=args.block,
                batch_root=getattr(args, "batch_root", None),
                batch_include=getattr(args, "batch_include", None) or (),
                batch_exclude=getattr(args, "batch_exclude", None) or (),
                xschem_binary=args.xschem_binary,
                ignore_comments=ignore_comments,
                symbol_path=getattr(args, "symbol_path", None) or (),
                relative_paths=args.relative_paths,
                canonical_wrap=canonical_wrap,
                warn=_warn,
            )
        else:
            report = run_netlist(
                args.schematic,
                args.output,
                output_dir=output_dir,
                check=args.check,
                timeout_s=args.timeout_s,
                xschem_binary=args.xschem_binary,
                rcfile=args.rcfile,
                pdk=args.pdk,
                pdk_root=args.pdk_root,
                block=args.block,
                allow_unevaluated_expr=allow_expr,
                ignore_comments=ignore_comments,
                symbol_path=getattr(args, "symbol_path", None) or (),
                erc=erc,
                relative_paths=args.relative_paths,
                canonical_wrap=canonical_wrap,
                provenance_header=not no_header,
                subckt=subckt,
                black_box=black_box,
            )
    except NetlistError as exc:
        return emit_error(
            "netlist", str(exc), args.format, code=exc.code, details=exc.details
        )

    _print_warnings(report)
    emit_success(report, args.format, _print_text)
    return EXIT_DRIFTED if report["status"] == "drifted" else EXIT_OK


def _print_warnings(report: dict) -> None:
    """Print the warnings we can describe, including messages from newer runners."""
    for entry in report.get("warnings") or ():
        match entry:
            case {
                "code": netlist_diagnostics.UNEVALUATED_EXPR_CODE,
                "line": int(line),
                "snippet": str(snippet),
            }:
                source = f"{entry['file']}: " if "file" in entry else ""
                _warn(
                    f"{source}unevaluated expr(...) at line {line}: {snippet!r} "
                    f"(xschem version: {entry.get('xschem_version') or 'unknown'}); "
                    "written anyway because --allow-unevaluated-expr was given"
                )
            case {"message": str(message)}:
                _warn(message)


def _run_render(args: argparse.Namespace, render: str) -> int:
    """``--render``: draw the schematic instead of netlisting it (issue #11345).

    A flag that only shapes the SPICE export is a usage error, never silently
    ignored, and the image is always drawn here -- the batch runner has no
    ``--render``, so an exported ``$KLT_NETLIST_BACKEND=batch`` is refused
    like the other local-only options rather than overridden. The
    ``--batch-*`` options are ignored, as in any local run of this verb.
    """
    for attribute, flag in _RENDER_INCOMPATIBLE:
        if getattr(args, attribute, None):
            return emit_error(
                "netlist",
                f"{flag} shapes the SPICE export and does not apply with --render",
                args.format,
                exit_code=EXIT_USAGE_ERROR,
            )
    try:
        if resolve_backend(getattr(args, "backend", None)) == "batch":
            raise NetlistError(
                "--render is not supported with --backend batch; use --backend local"
            )
        report = run_render(
            args.schematic,
            render,
            timeout_s=args.timeout_s,
            xschem_binary=args.xschem_binary,
            rcfile=args.rcfile,
            pdk=args.pdk,
            pdk_root=args.pdk_root,
            symbol_path=getattr(args, "symbol_path", None) or (),
        )
    except NetlistError as exc:
        return emit_error(
            "netlist", str(exc), args.format, code=exc.code, details=exc.details
        )
    _print_warnings(report)
    emit_success(report, args.format, _print_render_text)
    return EXIT_OK


def _print_render_text(report: dict) -> None:
    image = report["image"]
    print(f"schematic: {report['schematic']}")
    print(f"image: {image['path']}")
    size = f"{image['width'] or '?'}x{image['height'] or '?'}"
    print(f"format: {image['format']}  size: {size}  bytes: {image['bytes']}")
    print(f"status: {report['status']}")
    _print_xschem(report, "a fresh, well-formed image is")
    _print_pdk(report)


def _print_remote(report: dict) -> None:
    """The batch job line, only for a ``--backend batch`` run."""
    remote = (report.get("environment") or {}).get("remote")
    if remote is None:
        return
    print(
        f"batch: job {remote.get('job_id')} state={remote.get('state')} "
        f"instance={remote.get('instance_type') or '-'} "
        f"runner_klt={remote.get('runner_klt_version') or '-'} "
        f"({remote.get('runner_compatibility')})"
    )


def _print_port_order_drift(drift: dict) -> None:
    for entry in drift.get("subckt_port_order", []):
        print(
            f"drift: .subckt {entry['subckt']} ports "
            f"{' '.join(entry['committed'])} -> {' '.join(entry['regenerated'])}"
        )


def _print_check_hashes(report: dict) -> None:
    """The netlist line and, for ``--check``, the reconcilable hashes.

    Under ``--check`` the netlist block describes the raw bytes just
    generated, which are never written and are not what the verdict compared
    (issue #5743): label it, and print the hashes that can be reconciled
    instead. Under ``--subckt`` (issue #10851) ``compared`` is the normalized
    selected definition rather than the normalized file, and ``committed``
    still the whole ``-o`` file, so each label says which.
    """
    label = (
        "netlist (generated, not compared)" if report["mode"] == "check" else "netlist"
    )
    netlist = report["netlist"]
    print(
        f"{label}: {netlist['lines']} lines, {netlist['bytes']} bytes, "
        f"{netlist['content_hash']}"
    )
    if "produced_files" in report:
        print(f"produced files: {', '.join(report['produced_files'])}")
    drift = report.get("drift")
    if drift is not None:
        print(f"committed: {drift['committed_content_hash'] or '-'} (the -o file)")
        selection = drift.get("selection")
        scope = (
            f" .subckt {escaped(selection['subckt'])} definition"
            if selection is not None
            else ""
        )
        print(f"compared: {drift['compared_content_hash'] or '-'} (normalized{scope})")


def _print_selection(report: dict) -> None:
    """The ``--subckt`` scope (issue #10851): which definition was compared
    and, as important, that nothing else in the deck was."""
    selection = (report.get("drift") or {}).get("selection")
    if selection is None:
        return
    print(
        f"selection: .subckt {escaped(selection['subckt'])} only -- committed "
        f"{_selected_lines(selection['committed'], 'the -o file')}, regenerated "
        f"{_selected_lines(selection['regenerated'], 'the regenerated export')}; "
        "other blocks, deck-level cards and comments are not compared"
    )


def _selected_lines(side: dict, where: str) -> str:
    if side["problem"] is not None:
        return f"none ({side['problem']})"
    first, last = side["lines"]
    return f"lines {first}-{last} of {where}"


def _print_xschem(report: dict, verdict_note: str) -> None:
    """The xschem line and the forced flags, for a netlist and for an image.

    The exit status is printed *with* its disclaimer, never bare: a reader
    who sees "exit_status: 1" next to "status: generated" and no explanation
    reasonably concludes something went wrong (issue #55, edge #1).
    """
    xschem = report["xschem"]
    print(
        f"xschem: {xschem['binary']}  version={xschem.get('version') or 'unknown'}"
        f"  exit_status={xschem['exit_status']} "
        f"(not the verdict -- {verdict_note})"
        f"  duration={xschem['duration_s']}s"
    )
    print(f"  flags: {' '.join(xschem['forced_flags'])} (always forced)")


def _print_pdk(report: dict) -> None:
    pdk_block = report.get("pdk")
    if pdk_block is None:
        return
    print(
        f"pdk: {pdk_block['variant']} {pdk_block['version'] or '-'} "
        f"(via {pdk_block['resolved_via']})"
    )
    if pdk_block["warning"]:
        print(f"pdk: WARNING: {pdk_block['warning']}")
    if pdk_block["ambiguity_warning"]:
        print(f"pdk: {pdk_block['ambiguity_warning']}")


def _print_text(report: dict) -> None:
    print(f"schematic: {report['schematic']}")
    print(f"output: {report['output']}")
    print(f"mode: {report['mode']}")
    print(f"status: {report['status']}")

    _print_xschem(report, "xschem exits non-zero on a successful batch netlist")
    _print_remote(report)
    _print_check_hashes(report)
    _print_selection(report)
    _print_pdk(report)

    block_block = report.get("block")
    if block_block is not None:
        print(
            "block: subckt_uncommented="
            f"{block_block['subckt_uncommented']} "
            f"ends_uncommented={block_block['ends_uncommented']} "
            f"trailing_end_removed={block_block['trailing_end_removed']}"
        )
        if block_block["warning"]:
            print(f"block: WARNING: {block_block['warning']}")

    drift = report.get("drift")
    if drift is None:
        return

    if drift["reason"] is not None:
        # Under --subckt the reason quotes the caller's name.
        name = drift.get("selection", {}).get("subckt", "")
        print(f"drift: {escaped_within(drift['reason'], (name,))}")
    _print_port_order_drift(drift)
    for line in drift["diff"]:
        print(f"  {line}")
    if drift["diff_truncated"]:
        print("  ... diff truncated")
