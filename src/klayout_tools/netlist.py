"""``klt netlist``: export an xschem schematic to a SPICE netlist, headlessly.

This is the step immediately upstream of everything else ``klt`` does on the
SPICE side: turning a schematic into the netlist ``klt sim`` simulates and
(eventually) ``klt lvs`` compares layout against. Issue #55 filed it as
recurring friction -- every block repo on the open flow (xschem + ngspice) was
hand-rolling the same wrapper, and rediscovering the same three tool
behaviours, one of which is silent.

**This module owns the xschem invocation; the caller never spells it.** That
is the whole point, not an implementation detail:

1. **A missing ``-x`` does not fail, it hangs** (issue #55's fifth sharp edge,
   observed twice: gf180-bandgap 2026-07-31, sg13g2-vco 2026-10-01). Without
   ``-x``, xschem initialises its full Tk GUI *despite* the other batch flags,
   writes a plausible-looking netlist, and then never exits -- it sits in the
   Tk event loop, and a signal arriving during teardown re-enters xschem's own
   non-async-signal-safe ``sig_handler``, which then wedges permanently and
   **ignores SIGTERM**. Nothing is printed, so the caller sees an idle process
   and a stale artifact rather than an error. There is therefore no
   caller-supplied flag list here: :data:`FORCED_XSCHEM_FLAGS` is always
   passed, so the flag cannot be dropped by a copy-pasted command line.
2. **Batch netlisting exits non-zero on success** (edge #1). ``xschem -n -s -q
   -x`` returns a non-zero status after a *successful* export, so the exit
   status is recorded (``xschem.exit_status``) and explicitly **not** the
   verdict (``xschem.exit_status_trusted: false``). Selecting the export requires
   a fresh output file and no disk-undo failure in xschem's diagnostics
   -- see :func:`_resolve_produced_netlist`.
3. **A committed netlist drifts from its schematics silently** (edge #4). The
   netlist is a generated artifact repos commit (so simulation and CI need no
   schematic-capture tool installed), and nothing told them when it went
   stale. :func:`run_netlist` with ``check=True`` regenerates into a temp
   directory and diffs against the committed file, reporting
   ``status: "drifted"`` (exit 3) rather than overwriting it.

Because of (1), every run is bounded: xschem is launched in its own process
group and, on timeout, is sent SIGTERM and then -- since a wedged xschem
ignores SIGTERM -- escalated to SIGKILL on the whole group (see
:func:`klayout_tools.netlist_xschem._terminate_escalating`). A timeout is
reported as a :class:`NetlistError` naming the bound, the escalation, and the
known cause, never as a silent empty result.

Issue #55's two sharp edges the first slice deliberately left out (maintainer
scope-narrowing comment, 2026-10-01) are both now addressed, via #2680:

4. **A block's export is shaped for a testbench, not for reuse** (edge #2).
   xschem comments out the top sheet's own ``.subckt``/``.ends`` pair
   (``**.subckt ...`` / ``**.ends``) and always appends a trailing ``.end`` --
   correct when the top sheet is a testbench, wrong when it is a reusable
   block meant to be ``.include``d elsewhere. ``block=True`` post-processes
   the export: the commented ``.subckt``/``.ends`` pair is uncommented, the
   cell's subcircuit parameters restored onto it (#5439), and the trailing
   ``.end`` dropped, so the result is ``.include``able without a duplicate
   ``.end`` terminating the including deck early (:func:`apply_block_mode`).
5. **PDK-root disagreement between the schematic and simulation sides is
   silent** (edge #3). Addressed as a *consistency check*, not
   auto-generation: ``--pdk``/``--pdk-root`` resolve through
   :mod:`klayout_tools.pdk` and any PDK root the ``--rcfile`` declares is
   compared against it, so a disagreement is surfaced
   (:func:`_pdk_consistency`) rather than silently ignored. The ``xschemrc``
   is still passed through verbatim and never generated.

One more xschem behaviour is absorbed in the command line itself
(:data:`klayout_tools.netlist_xschem.STOCK_LIBRARY_TCL`, issue #10029): a
symbol reference carries its directory part, so the stock ``devices/``
library resolves only through its *parent* on ``XSCHEM_LIBRARY_PATH``, which
xschem's compile-time default does not name. The forced ``--tcl`` command
appends the running xschem's own ``$XSCHEM_SHAREDIR/xschem_library`` after
every rc file, so the stock pins resolve on a moved install or under a PDK
rc that resets the path, without displacing anything an rc file set. Ahead of
that it appends each ``--symbol-path`` directory the rc files did not place
(:data:`klayout_tools.netlist_xschem.SYMBOL_PATH_TCL`, issue #11138). The
command also reports the path it leaves
(:data:`klayout_tools.netlist_xschem.FORCED_XSCHEM_TCL`, issue #10845), so an
``unresolved_symbol`` error lists the search path in order and labels what
klt itself added to it.

The module is the orchestrator; the pieces live in sibling modules, each
re-exported here so the ``klayout_tools.netlist`` import surface is unchanged
(issue #8678): the xschem subprocess (:mod:`klayout_tools.netlist_xschem`),
input validation and output (:mod:`klayout_tools.netlist_export`), the
``--check`` comparison (:mod:`klayout_tools.netlist_diff`), the SPICE
content gates (:mod:`klayout_tools.netlist_diagnostics`) and the gates on a
symbol that loaded empty (:mod:`klayout_tools.netlist_symbol_content`).
"""

from __future__ import annotations

import os
import shutil
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from . import pdk as pdk_module
from .netlist_diagnostics import (  # noqa: F401 -- the _check_no_* gates are re-exported for netlist_batch
    _check_no_unevaluated_expr,
    _check_no_unresolved_symbol,
    check_no_empty_symbol_reference,
    content_gates,
    diagnostics_block,
)
from .netlist_diff import (  # noqa: F401 -- the comparison helpers stay importable from here
    MAX_DIFF_LINES,
    _check_result,
    _normalize_layout,
    _normalize_path_comments,
    _subckt_card,
    _subckt_port_order_drift,
    unified_diff,
)
from .netlist_diff import (
    STATUS_DRIFTED as STATUS_DRIFTED,
)
from .netlist_diff import (
    STATUS_MATCH as STATUS_MATCH,
)
from .netlist_dropped_instances import check_no_dropped_instance
from .netlist_dropped_wires import check_no_dropped_wire
from .netlist_export import (
    FRESHNESS_TOLERANCE_S as FRESHNESS_TOLERANCE_S,
)
from .netlist_export import (
    NetlistError as NetlistError,
)
from .netlist_export import (  # noqa: F401 -- _validate_schematic is re-exported for netlist_batch
    _fresh_files,
    _netlist_block,
    _resolve_produced_netlist,
    _validate_run_inputs,
    _validate_schematic,
    _write_output,
    export_destination,
    publish_split_netlists,
    split_warning,
)
from .netlist_inputs import generation_inputs, inputs_record_line
from .netlist_instances import instances_payload
from .netlist_paths import postprocess_netlist
from .netlist_pdk import (
    _pdk_root_consistent,
    _pdk_xschem_env,
    _rcfile_pdk_root,
    _with_writable_home,
    unestablished_variant_warning,
)
from .netlist_port_order import sibling_symbol as _sibling_symbol
from .netlist_record_braces import check_no_record_without_braces
from .netlist_search_path import REPORT_ENV, REPORT_PATH, symbol_search_path
from .netlist_short_records import check_no_short_record
from .netlist_symbol_content import (
    check_no_missing_schematic,
    check_symbol_content,
)
from .netlist_unopened_include import _unopened_include_warnings
from .netlist_xschem import (
    DEFAULT_TIMEOUT_S as DEFAULT_TIMEOUT_S,
)
from .netlist_xschem import (
    DEFAULT_XSCHEM_BINARY as DEFAULT_XSCHEM_BINARY,
)
from .netlist_xschem import (
    FORCED_XSCHEM_FLAGS as FORCED_XSCHEM_FLAGS,
)
from .netlist_xschem import (  # noqa: F401 -- _timeout_message is re-exported for the tests
    SYMBOL_PATH_ENV,
    _build_argv,
    _launch_xschem,
    _probe_xschem_version,
    _timeout_message,
    read_layer_count,
)
from .netlist_xschem import (
    VERSION_PROBE_TIMEOUT_S as VERSION_PROBE_TIMEOUT_S,
)

#: Payload schema version (``docs/json-contract.md``; versioned per command).
SCHEMA_VERSION = 1

#: ``status`` values. ``"generated"`` is the normal export; ``"match"`` /
#: ``"drifted"`` are ``--check``'s verdicts (:mod:`klayout_tools.netlist_diff`),
#: reusing the same vocabulary (and the same 0/3 exit split) as
#: ``klt drc --check`` and friends.
STATUS_GENERATED = "generated"


def _pdk_consistency(
    rcfile: str | None, pdk: str | None, pdk_root: str | None
) -> dict[str, Any] | None:
    """Resolve the PDK like ``klt sim`` and compare it to the ``--rcfile``.

    Returns ``None`` when no PDK is in play (the pre-#2680 behaviour,
    unchanged). ``--pdk``/``--pdk-root`` are strict: an unresolvable PDK is a
    :class:`NetlistError`. Without either flag, ``$PDK``/``$PDK_ROOT`` are
    consulted only when an ``--rcfile`` is given, best-effort (failure to
    resolve is silently "no PDK").

    ``consistent`` is ``True``/``False`` when the rcfile declares a PDK root
    that does/doesn't match the resolved root (a declared root may be the
    install root itself, or the resolved variant directory under it, e.g.
    ``$PDK_ROOT`` holding ``sky130A/``), and ``None`` when there is nothing
    to compare.

    ``variant_established`` is ``False`` when the variant was defaulted, not
    selected -- no ``--pdk``/``$PDK`` and the root holds more than one (issue
    #5639); ``unestablished_warning`` then carries the ``payload.warnings``
    entry, and the generation-inputs record says ``pdk_variant: null``.
    """
    explicit = pdk is not None or pdk_root is not None
    if not explicit and not (
        rcfile and (os.environ.get("PDK") or os.environ.get("PDK_ROOT"))
    ):
        return None
    try:
        found = pdk_module.find_pdk(pdk, pdk_root)
    except pdk_module.PdkNotFoundError as exc:
        if explicit:
            raise NetlistError(str(exc)) from exc
        return None

    declared = _rcfile_pdk_root(rcfile) if rcfile else None
    consistent: bool | None = None
    warning: str | None = None
    if declared is not None:
        consistent = _pdk_root_consistent(declared, found["root"], found["variant"])
        if not consistent:
            warning = (
                f"xschemrc {rcfile} declares PDK root {declared}, but the "
                f"resolved PDK {found['variant']} is at {found['root']} "
                f"(via {found['resolved_via']}); the schematic and "
                "simulation sides may be using different PDKs"
            )
    unestablished = unestablished_variant_warning(found)
    return {
        "variant": found["variant"],
        "version": found.get("version"),
        "resolved_via": found["resolved_via"],
        "root": found["root"],
        "rcfile_pdk_root": declared,
        "consistent": consistent,
        "warning": warning,
        "ambiguity_warning": pdk_module.ambiguity_warning(found),
        "variant_established": unestablished is None,
        "unestablished_warning": unestablished,
    }


def _resolve_symbol_path(symbol_path: Sequence[str]) -> list[str]:
    """Absolute-resolve each ``--symbol-path`` DIR, refusing a non-directory."""
    resolved: list[str] = []
    for entry in symbol_path:
        if not os.path.isdir(entry):
            raise NetlistError(f"--symbol-path is not a directory: {entry}")
        real = os.path.realpath(entry)
        if os.pathsep in real:  # xschem would split it into other directories.
            raise NetlistError(
                f"--symbol-path cannot contain {os.pathsep!r}, which separates "
                f"the entries of xschem's search path: {real}"
            )
        resolved.append(real)
    return resolved


def run_netlist(
    schematic: str,
    output: str | None = None,
    *,
    output_dir: str | None = None,
    check: bool = False,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    xschem_binary: str = DEFAULT_XSCHEM_BINARY,
    rcfile: str | None = None,
    pdk: str | None = None,
    pdk_root: str | None = None,
    block: bool = False,
    allow_unevaluated_expr: bool = False,
    ignore_comments: bool = False,
    erc: bool = False,
    symbol_path: Sequence[str] = (),
    relative_paths: bool = False,
    canonical_wrap: bool = False,
    provenance_header: bool = True,
    subckt: str | None = None,
) -> dict[str, Any]:
    """Export ``schematic`` to a SPICE netlist at ``output`` via xschem.

    With ``output_dir``, local generation publishes the raw top-level and split
    SPICE files and returns their sorted basenames in ``produced_files``.

    ``check=True`` does not write ``output``: it regenerates into a temp
    directory and compares, reporting ``status: "match"`` or ``"drifted"``
    (with a capped unified diff under ``drift``). This is the staleness gate
    a repo runs in CI over a committed netlist.

    ``block=True`` post-processes the export into an includable block (issues
    #2680 edge 1, #5439): see :func:`apply_block_mode`. The transform runs
    before ``check``'s comparison/diff and before the normal write, so both
    modes operate on the block-shaped netlist, not xschem's raw export.

    ``subckt`` (issue #10851; ``check=True`` with ``block=True`` only) narrows
    the comparison to the top-level ``.subckt subckt`` definition on each
    side, for a committed deck that concatenates several exported cells; the
    payload's ``drift.selection`` says what was compared.

    ``allow_unevaluated_expr=True`` downgrades the unevaluated-``expr()`` gate
    (issue #4305) to a ``warnings`` entry in the payload, for callers that
    evaluate ``expr()`` downstream; ``unresolved_symbol`` stays a failure.

    ``ignore_comments=True`` (issue #4525; ``check=True`` only) makes the
    comparison ignore every comment line, for a committed netlist a project
    post-processes (header, rewritten ``sch_path``). Never affects a write.

    ``symbol_path`` (issue #4952) is a list of extra symbol directories. Each
    is on xschem's search path whatever the rc files say (issue #11138), and
    is exported as ``XSCHEM_USER_LIBRARY_PATH`` (prepended to any value
    already in the environment) for an rc file that places it itself. Each
    must be an existing directory without the path separator in its name.

    ``relative_paths=True`` (issue #5046) writes ``** sch_path:`` / ``** sym_path:``
    comments relative to the schematic's git toplevel (checkout-independent).

    ``canonical_wrap=True`` (issue #5715) writes the layout ``--check``
    compares, so two hosts whose ``--check`` says ``match`` write identical
    files (combine with ``--relative-paths`` and ``--no-provenance-header``).

    An include xschem could not open is a ``warnings`` entry in every mode
    (issue #10785); the status and the exit code are unchanged.

    Returns the documented payload (see ``docs/cli/netlist.md``). Raises
    :class:`NetlistError` for every failure mode: unreadable schematic,
    missing/unlaunchable xschem, the timeout (after SIGTERM->SIGKILL
    escalation), disk-undo failure, no fresh output file, a content gate
    (:mod:`klayout_tools.netlist_diagnostics`: a deck that names the temporary
    netlist directory among them), or an unwritable ``output``.
    """
    output = export_destination(
        output, output_dir, check, block, relative_paths, canonical_wrap
    )
    _validate_run_inputs(
        schematic, check, ignore_comments, timeout_s, rcfile, block=block, subckt=subckt
    )
    resolved_symbol_path = _resolve_symbol_path(symbol_path)
    pdk_block = _pdk_consistency(rcfile, pdk, pdk_root)

    stem = os.path.splitext(os.path.basename(schematic))[0]
    work_dir = tempfile.mkdtemp(prefix="klt-netlist-")
    try:
        argv = _build_argv(
            xschem_binary=xschem_binary,
            schematic=schematic,
            work_dir=work_dir,
            rcfile=rcfile,
        )
        # Captured *before* the launch, so the freshness test can never be
        # satisfied by a file that already existed (see `_resolve_produced_netlist`).
        started_at = time.time()
        # Netlist_pdk (size split); snapshot pre-dates the symbol-path merge.
        xschem_env, exported_pdk_env = _pdk_xschem_env(pdk_block, resolved_symbol_path)
        xschem_env = _with_writable_home(xschem_env, work_dir)
        report_file = Path(work_dir) / REPORT_PATH
        child_env = dict(os.environ if xschem_env is None else xschem_env)
        child_env[REPORT_ENV] = str(report_file)
        child_env[SYMBOL_PATH_ENV] = os.pathsep.join(resolved_symbol_path)
        exit_status, stdout, stderr, duration_s = _launch_xschem(
            argv, timeout_s, child_env
        )
        search_path = symbol_search_path(report_file, resolved_symbol_path)
        fresh = _fresh_files(work_dir, started_at)
        produced = _resolve_produced_netlist(
            work_dir,
            stem,
            started_at,
            exit_status=exit_status,
            stdout=stdout,
            stderr=stderr,
            fresh=fresh,
        )
        check_no_dropped_wire(stderr, schematic, work_dir, fresh)
        check_no_dropped_instance(stderr, schematic, work_dir, fresh)
        layer_count = read_layer_count(work_dir)
        check_no_short_record(
            stderr,
            schematic,
            work_dir,
            fresh,
            layer_count,
            None if search_path is None else [entry["path"] for entry in search_path],
        )
        with open(produced, "rb") as handle:
            fresh_data = handle.read()
        check_no_record_without_braces(schematic, work_dir, fresh, layer_count)

        top = os.path.basename(produced)
        siblings = [
            name for name in fresh if name != top and name.lower().endswith(".spice")
        ]
        check_no_empty_symbol_reference(schematic, work_dir, [top, *siblings])
        block_info = None
        if output_dir is not None:
            output = os.path.join(output_dir, top)
        else:
            fresh_data, block_info = postprocess_netlist(
                fresh_data,
                block=block,
                relative_paths=relative_paths,
                schematic=schematic,
                canonical_wrap=canonical_wrap,
            )

        version = _probe_xschem_version(
            xschem_binary, timeout_s=VERSION_PROBE_TIMEOUT_S, launch_fn=_launch_xschem
        )

        check_content, check_run = content_gates(
            version,
            allow_unevaluated_expr,
            rcfile,
            exported_pdk_env,
            stderr,
            search_path,
            stdout=stdout,
            work_dir=work_dir,
        )
        warnings = check_content(fresh_data)
        if output_dir is None:
            check_run()  # A split export runs it after its sibling decks.
        check_symbol_content(work_dir)
        check_no_missing_schematic(stdout, stderr, work_dir, [top, *siblings])
        if pdk_block is not None and pdk_block["unestablished_warning"] is not None:
            warnings.append(pdk_block["unestablished_warning"])

        payload: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "schematic": schematic,
            "output": output,
            "mode": "check" if check else "generate",
            "xschem": {
                "binary": xschem_binary,
                "version": version,
                "argv": argv,
                "forced_flags": list(FORCED_XSCHEM_FLAGS),
                "exit_status": exit_status,
                # Not a verdict: xschem exits non-zero on a good netlist (#55).
                "exit_status_trusted": False,
                "timeout_s": timeout_s,
                "duration_s": round(duration_s, 3),
                "symbol_path": resolved_symbol_path,
            },
            "diagnostics": diagnostics_block(stdout, stderr, erc=erc),
            **instances_payload(fresh_data),
        }

        if pdk_block is not None:
            payload["pdk"] = pdk_block
        if block_info is not None:
            payload["block"] = block_info
        if siblings and output_dir is None and not check:
            warnings.append(split_warning(siblings))

        if output_dir is not None:
            names, sibling_warnings = publish_split_netlists(
                work_dir,
                output_dir,
                top,
                fresh_data,
                siblings,
                check_content,
                check_run,
            )
            warnings.extend(sibling_warnings)
            payload.update(
                status=STATUS_GENERATED,
                produced_files=names,
                provenance_header=False,
                canonical_wrap=False,
                netlist=_netlist_block(output, fresh_data),
            )
        else:
            inputs = generation_inputs(version, rcfile, pdk_block)
            written_data = inputs_record_line(inputs, provenance_header) + fresh_data
            if check:
                status, drift = _check_result(
                    output,
                    fresh_data,
                    ignore_comments,
                    xschem_version=version,
                    inputs=inputs,
                    sibling_symbol=_sibling_symbol(schematic) if block else None,
                    subckt=subckt,
                )
                nb = _netlist_block(None, written_data)
                payload.update(status=status, netlist=nb, drift=drift)
            else:
                _write_output(output, written_data)
                payload.update(
                    status=STATUS_GENERATED, provenance_header=provenance_header
                )
                payload["canonical_wrap"] = canonical_wrap
                payload["netlist"] = _netlist_block(output, written_data)
        warnings.extend(_unopened_include_warnings(stdout))
        if warnings:
            payload["warnings"] = warnings
        return payload
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
