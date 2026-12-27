"""The SDF back-annotation pipeline of ``klt functional-verification``:
preparing an ``options.sdf`` request's SDF text and scaffolding before the
build (:func:`prepare_sdf_annotation`), and gating the transcripts after the
run (:func:`verify_sdf_diagnostics`) -- shared by the cocotb path
(``functional_verification.run_functional_verification``) and the Verilog-bench
path (``functional_verification_verilog_top``).

Split out of those two modules (issue #8280, the #1909 SDF-split precedent).
A leaf: it imports only ``functional_verification_base``, the
``functional_verification_sdf*`` siblings and ``sdf_syntax``, never
``functional_verification`` itself, so ``functional_verification_sdf_units`` imports
:data:`_sdf_dropped_report` from here at top level instead of reaching back
into ``functional_verification`` at the bottom of its file. The per-step
rationale (which Icarus limitation each drop works around, measured live) is
in the reason table :data:`SDF_BENIGN_DIAGNOSTIC_REASONS`, the ``#:``
comments on the dropped-class constants, and ``functional_verification``'s
module docstring; each drop is decided from the SDF text before Icarus parses
it, so a dropped entry never emits a diagnostic at all. Issue #11383 added
the ``entries: "interconnect"`` model-delay zeroing
(:mod:`functional_verification_sdf_model_delays`) and the
``interconnect_delays`` count of what the run annotated.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from .functional_verification_base import (
    SDF_ALIAS_PORT_DROPPED_CLASS,
    SDF_ANNOTATE_MODULE,
    SDF_BUILD_ARGS,
    SDF_BUS_BIT_MODPATH_DROPPED_CLASS,
    SDF_IFNONE_EDGE_MODPATH_DROPPED_CLASS,
    SDF_IOPATH_DROPPED_CLASS,
    SDF_PHYSICAL_ONLY_DROPPED_CLASS,
    SDF_WRAPPER_DUT_INSTANCE,
    SDF_WRAPPER_MODULE,
    FunctionalVerificationError,
)
from .functional_verification_sdf import (
    _check_sdf_engine_capability,
    _collect_sdf_physical_only_instances,
    _drop_sdf_bit_selected_bus_iopaths,
    _drop_sdf_non_interconnect_entries,
    _drop_sdf_unsupported_edge_modpath_iopaths,
    _drop_sdf_zero_delay_physical_only_interconnects,
    _parse_toplevel_parameters,
    _parse_toplevel_ports,
    _read_sdf_text,
    _reject_sdf_escaped_divider_interconnects,
    _reject_sdf_mis_scoped_top_cell,
    _sdf_scope_reference,
    _split_sdf_bus_port_interconnects,
    _write_sdf_annotate_shim,
    _write_sdf_dut_wrapper,
)
from .functional_verification_sdf_cond_twin import (
    SDF_COND_UNSUPPORTED_REASONS,
    _reject_twinless_cond_arcs,
)
from .functional_verification_sdf_diagnostics import _scan_sdf_diagnostics
from .functional_verification_sdf_instance import (
    _reject_sdf_unresolvable_scopes,
    _sdf_scope_and_ports,
)
from .functional_verification_sdf_internal_bus import (
    SDF_INTERNAL_BUS_NET_REASONS,
    _apply_sdf_internal_bus_net_drop,
)
from .functional_verification_sdf_model_delays import zero_model_path_delays
from .functional_verification_sdf_rename import _apply_sdf_escaped_divider_rename
from .functional_verification_sdf_steps import (
    SDF_BUS_PORT_SOURCE_DROPPED_CLASS,
    SDF_IOPATH_SYNTAX_REASONS,
    _apply_sdf_alias_port_drop,
    _apply_sdf_bus_port_source_drop,
    _apply_sdf_header_normalization,
    _apply_sdf_iopath_syntax_drops,
    _bus_input_port_names,
    _sdf_refusal_attribution,
    _sdf_refusal_error,
    _write_sdf_drop_step,
)
from .functional_verification_sdf_timingcheck import _reconcile_sdf_dropped
from .sdf_syntax import interconnect_delay_counts

#: A human-readable reason per dropped class, surfaced in
#: ``environment.sdf.dropped`` (issue #1102) so a caller can explain *why* a
#: class was dropped without re-deriving it from this module's own comments.
#: Keyed by every :data:`SDF_BENIGN_DIAGNOSTIC_CLASSES` value and every
#: ``SDF_*_DROPPED_CLASS`` constant; docs/cli/functional-verification.md's class
#: table lists them all and names each count's source.
SDF_BENIGN_DIAGNOSTIC_REASONS: dict[str, str] = {
    "timingcheck": (
        "Icarus Verilog implements SDF delay annotation (IOPATH/INTERCONNECT) "
        "but not SDF TIMINGCHECK -- every TIMINGCHECK section in the SDF is "
        "dropped, so $setup/$hold/$width checks run against the cell "
        "library's own placeholder timing, not the characterised limits in "
        "the SDF"
    ),
    SDF_ALIAS_PORT_DROPPED_CLASS: (
        "Icarus Verilog cannot insert an intermodpath onto a top-level port "
        "bit the gate-level netlist drives through a Verilog 'assign' alias "
        "(the shape a P&R backend produces for a constant/tie-cell-driven "
        "output: 'assign uio_oe[0] = net0;'), so every INTERCONNECT entry "
        "with such a destination fails with 'Could not find intermodpath!'. "
        "Entries whose every min:typ:max delay value is zero model no delay "
        "at any corner, so they are removed before annotation and counted "
        "here instead of failing the run -- a non-zero-delay entry on the "
        "same destination is left in place and still fails loudly"
    ),
    SDF_PHYSICAL_ONLY_DROPPED_CLASS: (
        "Icarus Verilog can insert an intermodpath only for the last-declared "
        "load on a bit-selected top-level input port net. INTERCONNECT entries "
        "for other loads fail with 'Could not find intermodpath!'. A physical-only "
        "destination (such as a router-inserted antenna diode or a timing-empty "
        "filler/tapcell) has no specify block or output pin and can be the "
        "surviving load. Its entries are removed before annotation only when "
        "every min:typ:max delay value is zero, which preserves simulated "
        "timing at every corner. Non-zero entries remain subject to the "
        "annotation diagnostic gate"
    ),
    SDF_BUS_PORT_SOURCE_DROPPED_CLASS: (
        "Icarus Verilog can fail to insert an intermodpath for an "
        "INTERCONNECT entry whose source is a bit-selected top-level input "
        "port -- such an entry fails with 'Could not find intermodpath!'. "
        "Entries whose every min:typ:max delay value is zero model no delay "
        "at any corner, so they are removed before annotation and counted "
        "here instead of failing the run -- a non-zero-delay entry on the "
        "same source is left in place and still fails loudly"
    ),
    SDF_IOPATH_DROPPED_CLASS: (
        "The request selected options.sdf.entries: 'interconnect' "
        "(net-delay back-annotation only), so every non-INTERCONNECT delay "
        "entry -- on a real write_sdf output, the IOPATH module-path "
        "delays -- was removed from the SDF text before annotation and "
        "counted here. This drop is requested, not derived from an Icarus "
        "limitation: on a timing-clean design (positive setup/hold slack at "
        "the SDF's own corner) IOPATH annotation on the sky130 "
        "specify-branch models kills the design in Icarus even at a "
        "10x-relaxed clock period, while INTERCONNECT-only annotation "
        "simulates correctly (issue #2364) -- this mode makes that "
        "configuration first-class and honestly reported instead of "
        "hand-filtered. With no IOPATH left to override them, the cell "
        "models' own specify path delays would otherwise stay in force "
        "(issue #11383), so every request source carrying a non-zero one is "
        "compiled from a build-dir copy with them set to zero; "
        "environment.sdf.model_path_delays counts what was zeroed and "
        "lists any model whose own path delays remain. A run that did not "
        "select the mode never carries this class"
    ),
    SDF_IFNONE_EDGE_MODPATH_DROPPED_CLASS: (
        "The cell's own Verilog model declares this arc only through "
        "'ifnone' edge-sensitive module paths (e.g. 'ifnone (posedge A1 => "
        "(Z:A1))', the shape gf180mcu models give XOR/XNOR inputs and MUX "
        "selects), which Icarus Verilog does not support: it discards every "
        "such path at elaboration ('sorry: ifnone with an edge-sensitive path "
        "is not supported'), so no IOPATH entry -- unqualified or "
        "edge-qualified -- can match it ('Unable to match ModPath'). Those "
        "IOPATH entries were removed before annotation and counted here, and "
        "'arcs' names every affected cell arc. Removing them cannot change "
        "simulated timing relative to annotating them, but the listed arcs "
        "simulate with NO module-path delay at all (neither the SDF's nor "
        "the model's placeholder): their characterised cell delay is not "
        "represented in this run. An IOPATH that fails to match any other "
        "arc is left in place and still fails loudly"
    ),
    SDF_BUS_BIT_MODPATH_DROPPED_CLASS: (
        "The cell's own Verilog model declares this output as a bus and "
        "reaches it only through a whole-vector module path (e.g. '(A_CLK *> "
        "A_DOUT)', a hard macro's shape), which registers no per-bit modpath "
        "in Icarus Verilog: a per-bit 'IOPATH A_CLK A_DOUT[0]' entry (OpenSTA's "
        "write_sdf output) is a syntax error unescaped and 'Unable to match "
        "ModPath' escaped, so it can never annotate. Those IOPATH entries "
        "were removed before annotation and counted here, and 'arcs' names "
        "every affected cell arc (the bus, bit-select dropped). The listed "
        "arcs simulate with the model's own module-path delay, not the SDF's "
        "per-bit delay: their characterised cell delay is not represented in "
        "this run. An IOPATH onto a bus with a bit-indexed model path, a "
        "scalar port, or a cell with no model is left in place and still "
        "fails loudly"
    ),
    **SDF_IOPATH_SYNTAX_REASONS,
    **SDF_COND_UNSUPPORTED_REASONS,
    **SDF_INTERNAL_BUS_NET_REASONS,
}


def _sdf_dropped_report(
    sdf_dropped_counts: dict[str, int],
    sdf_pre_dropped_arcs: dict[str, list[dict[str, str]]],
) -> dict[str, dict[str, Any]]:
    """``environment.sdf.dropped``: per class, ``{count, reason}`` -- plus
    ``arcs`` for a class whose pass populates ``sdf_pre_dropped_arcs`` with
    the cell arcs it dropped (issues #2885, #2958, #5296; additive, absent
    on a class that records none)."""
    report: dict[str, dict[str, Any]] = {}
    for klass, count in sorted(sdf_dropped_counts.items()):
        entry: dict[str, Any] = {
            "count": count,
            "reason": SDF_BENIGN_DIAGNOSTIC_REASONS.get(klass, ""),
        }
        if klass in sdf_pre_dropped_arcs:
            entry["arcs"] = sdf_pre_dropped_arcs[klass]
        report[klass] = entry
    return report


def _sdf_annotate_scope(
    verilog_tb: dict[str, Any] | None, sdf_scope: str | None = None
) -> str:
    """Hierarchical scope the generated ``$sdf_annotate`` shim targets;
    ``options.sdf.scope`` (issue #4521) descends further below the DUT."""
    if verilog_tb is None:
        base = f"{SDF_WRAPPER_MODULE}.{SDF_WRAPPER_DUT_INSTANCE}"
        return f"{base}.{_sdf_scope_reference(sdf_scope)}" if sdf_scope else base
    dut_instance = verilog_tb["dut_instance"]
    assert dut_instance is not None
    return dut_instance


def _sdf_extend_sources(
    verilog_tb: dict[str, Any] | None,
    sources: list[str],
    *,
    wrapper_path: str,
    shim_path: str,
    hdl_toplevel: str,
    ports: Any,
    wrapper_parameters: tuple[str, list[str]] = ("", []),
) -> tuple[list[str], str]:
    """Add the SDF scaffolding to ``sources``; return it with the build top.

    A Verilog bench already nests the DUT one level down, so there is no
    pass-through wrapper: the bench itself is the second root alongside the shim.
    """
    if verilog_tb is not None:
        top = verilog_tb["verilog_top"]
        assert top is not None
        return [*sources, shim_path], top
    _write_sdf_dut_wrapper(
        wrapper_path,
        hdl_toplevel=hdl_toplevel,
        ports=ports,
        parameters=wrapper_parameters,
    )
    return [*sources, wrapper_path, shim_path], SDF_WRAPPER_MODULE


@dataclass(frozen=True)
class _PreparedSdf:
    """What :func:`prepare_sdf_annotation` hands its caller: the build
    sources with the SDF scaffolding appended, the Verilog toplevel the build
    must elaborate, the ``iverilog`` flags the annotation needs
    (:data:`SDF_BUILD_ARGS` plus ``-T <corner>``, the compile-time corner
    selection), the ``vvp`` arguments for after the compiled design (issue
    #9917; ``[]`` when none), the files ``$sdf_annotate`` reads in call order,
    and the two ``environment.sdf`` report lists."""

    sources: list[str]
    build_hdl_toplevel: str
    build_args: list[str]
    vvp_args: list[str]
    sdf_paths: list[str]
    renamed: list[dict[str, str]]
    output_concat: list[dict[str, Any]]


def _reject_unannotatable_sdf(
    sdf: dict[str, Any],
    sources: list[str],
    hdl_toplevel: str,
    parameters: dict[str, Any],
) -> None:
    """Refuse, before any build artifact is written, what would otherwise
    abort ``vvp`` rather than read as a request error: an escaped-divider
    pin/port in an ``INTERCONNECT`` (#1890; an *instance* of that shape is
    renamed instead, #2897), an SDF rooted below the annotation scope
    (#4521), an endpoint naming an instance the netlist lacks (#3740), and
    ``request.parameters``, whose override would silently target the
    generated wrapper instead of the real DUT (#1056)."""
    _reject_sdf_escaped_divider_interconnects(sdf["file"])
    _reject_sdf_mis_scoped_top_cell(
        sdf["file"], sources, hdl_toplevel, sdf.get("scope")
    )
    _reject_sdf_unresolvable_scopes(
        sdf["file"], sources, hdl_toplevel, sdf.get("scope")
    )
    if parameters:
        raise FunctionalVerificationError(
            "request.parameters cannot currently be combined with "
            "options.sdf on Icarus: the top-level-port workaround "
            "(issue #1056) elaborates a generated wrapper module as the "
            "new -s root, and cocotb's own parameter-override syntax "
            "would then target that wrapper instead of the real DUT"
        )


def _write_annotation_shim(
    output_dir: str,
    verilog_tb: dict[str, Any] | None,
    sdf: dict[str, Any],
    annotate_source_path: str,
    ports: list[tuple[str, str, str]],
) -> tuple[list[str], str]:
    """Write what ``$sdf_annotate`` reads and the module calling it; return
    ``(sdf_paths, shim_path)``. ``ports`` are those of the SDF's root module
    (the scope's module under ``hdl_toplevel``, issue #8380), which is what
    its paths resolve against.

    Issue #1619: a bit-selected top-level-port ``INTERCONNECT`` entry can
    poison a sibling entry on its own net within one ``$sdf_annotate`` call,
    so those entries are deferred to their own, later call
    (:func:`_split_sdf_bus_port_interconnects`; the scalar-ports-only no-op
    of #1069 keeps ``sdf_paths`` single-element). Issue #5769: those files are
    stashed into ``sdf`` (internal keys, never reported), so a later refusal
    resolves its intermodpath locators against what Icarus reads, not the request's SDF.
    """
    vector_ports = {name for _, width, name in ports if width}
    split = _split_sdf_bus_port_interconnects(annotate_source_path, vector_ports)
    if split is None:
        sdf_paths = [annotate_source_path]
    else:
        safe_text, deferred_text = split
        safe_path = os.path.join(output_dir, "klt_sdf_safe.sdf")
        deferred_path = os.path.join(output_dir, "klt_sdf_deferred_bus_ports.sdf")
        with open(safe_path, "w", encoding="utf-8") as handle:
            handle.write(safe_text)
        with open(deferred_path, "w", encoding="utf-8") as handle:
            handle.write(deferred_text)
        sdf_paths = [safe_path, deferred_path]
    sdf.update(_sdf_refusal_attribution(sdf_paths, ports))
    shim_path = os.path.join(output_dir, f"{SDF_ANNOTATE_MODULE}.v")
    _write_sdf_annotate_shim(
        shim_path,
        sdf_paths=sdf_paths,
        scope=_sdf_annotate_scope(verilog_tb, sdf.get("scope")),
    )
    return sdf_paths, shim_path


def _interconnect_delay_report(sdf_paths: list[str]) -> dict[str, int]:
    """``environment.sdf.interconnect_delays`` (issue #11383): over the
    files ``$sdf_annotate`` reads, how many ``INTERCONNECT`` entries there
    are and how many carry a non-zero delay at any corner. An all-zero
    population is timing-empty however many entries it has, and this is what
    makes ``0 of N`` visible in the JSON. An unreadable file adds nothing:
    the simulator reports that itself."""
    total = non_zero = 0
    for path in sdf_paths:
        text = _read_sdf_text(path)
        if text is not None:
            entries, delays = interconnect_delay_counts(text)
            total += entries
            non_zero += delays
    return {"total": total, "non_zero": non_zero}


def prepare_sdf_annotation(
    sdf: dict[str, Any],
    *,
    engine_version: str | None,
    sources: list[str],
    hdl_toplevel: str,
    verilog_tb: dict[str, Any] | None,
    parameters: dict[str, Any],
    output_dir: str,
    pre_dropped_counts: dict[str, int],
    pre_dropped_arcs: dict[str, list[dict[str, str]]],
    include_dirs: list[str],
) -> _PreparedSdf:
    """Prepare an ``options.sdf`` run's annotation; the caller then builds
    with what comes back.

    ``engine_version`` is the probed Icarus version, resolved by the caller
    (``None`` when the probe found none -- the capability check of issue
    #1004 is a courtesy, not a gate). ``sdf`` is the resolved option dict,
    mutated in place only by the #5769 attribution stash and the report
    fields ``_sdf_annotation_report`` reads. ``sources`` are the request's
    build sources; the #2897 escaped-divider rename, the #7534 concat
    rewrite and the #11383 model-delay zeroing may replace some with
    build-dir copies (the caller's files are untouched), and on the cocotb
    path the transparent pass-through wrapper (issue #1056) and
    ``$sdf_annotate`` shim are appended. ``include_dirs`` are the request's
    include directories, which the #11383 pass searches to disclose a model
    reached through `` `include ``. Every drop is recorded in place into
    ``pre_dropped_counts`` / ``pre_dropped_arcs``.

    Each normalization step reads the file the previous one wrote (or the
    request's own SDF while nothing has matched) and is a no-op -- returning
    its input path untouched, the SDF not even read -- on an SDF it does not
    touch. The steps are applied directly rather than through one wrapper per
    drop: those existed only to keep ``run_functional_verification``'s complexity flat.
    """
    _check_sdf_engine_capability(engine_version)
    _reject_unannotatable_sdf(sdf, sources, hdl_toplevel, parameters)
    ports = _parse_toplevel_ports(sources, hdl_toplevel)
    # SDF paths are relative to the annotation scope's module (the DUT when
    # a bench wraps it), so the SDF-path passes read *its* ports; only the
    # #1056 wrapper re-declares ``hdl_toplevel``'s own (issue #8380).
    sdf_module, sdf_ports = _sdf_scope_and_ports(
        sources, hdl_toplevel, sdf.get("scope"), ports
    )
    wrapper_parameters = _parse_toplevel_parameters(sources, hdl_toplevel)
    wrapper_path = os.path.join(output_dir, f"{SDF_WRAPPER_MODULE}.v")
    annotate_source_path, sources, renamed = _apply_sdf_escaped_divider_rename(
        sdf["file"], sources, output_dir
    )
    annotate_source_path = _apply_sdf_header_normalization(
        annotate_source_path, output_dir
    )
    # Entry-level IOPATH drops: #2364's requested net-delay-only mode, then
    # #2885's and #2958's unmatched arcs (with the arcs named), then #5296's.
    if sdf["entries"] == "interconnect":
        annotate_source_path = _write_sdf_drop_step(
            _drop_sdf_non_interconnect_entries(annotate_source_path),
            annotate_source_path,
            output_dir,
            "klt_sdf_interconnect_only.sdf",
            SDF_IOPATH_DROPPED_CLASS,
            pre_dropped_counts,
        )
        # With every IOPATH gone, nothing overrides the cell models' own
        # specify path delays (issue #11383): the mode is net-delay-only
        # only once those are zeroed in build-dir copies of the sources.
        sources, sdf["model_delays"] = zero_model_path_delays(
            sources, output_dir, include_dirs
        )
    annotate_source_path = _write_sdf_drop_step(
        _drop_sdf_unsupported_edge_modpath_iopaths(annotate_source_path, sources),
        annotate_source_path,
        output_dir,
        "klt_sdf_ifnone_edge_modpath_dropped.sdf",
        SDF_IFNONE_EDGE_MODPATH_DROPPED_CLASS,
        pre_dropped_counts,
        pre_dropped_arcs,
    )
    annotate_source_path = _write_sdf_drop_step(
        _drop_sdf_bit_selected_bus_iopaths(annotate_source_path, sources),
        annotate_source_path,
        output_dir,
        "klt_sdf_bus_bit_modpath_dropped.sdf",
        SDF_BUS_BIT_MODPATH_DROPPED_CLASS,
        pre_dropped_counts,
        pre_dropped_arcs,
    )
    earlier_drops = _sdf_dropped_report(pre_dropped_counts, pre_dropped_arcs)
    vvp_args = _reject_twinless_cond_arcs(  # #9513: before #5296's drop
        annotate_source_path, earlier_drops, pre_dropped_counts, pre_dropped_arcs
    )
    annotate_source_path = _apply_sdf_iopath_syntax_drops(
        annotate_source_path, output_dir, pre_dropped_counts, pre_dropped_arcs
    )
    # INTERCONNECT drops: #2285's alias-port entries (after #7534's
    # whole-vector rewrite of build-dir source copies, which may replace
    # ``sources``), #2363's physical-only destinations, #2984's remaining
    # bit-selected-input sources, #6075's internal-bus nets. The physical-only
    # pass runs before the bus-port-source pass so entries it claimed keep
    # their class and are not double counted.
    annotate_source_path, sources, output_concat = _apply_sdf_alias_port_drop(
        annotate_source_path, output_dir, sources, sdf_module, pre_dropped_counts
    )
    annotate_source_path = _write_sdf_drop_step(
        _drop_sdf_zero_delay_physical_only_interconnects(
            annotate_source_path,
            _bus_input_port_names(sdf_ports),
            _collect_sdf_physical_only_instances(sources, sdf_module),
        ),
        annotate_source_path,
        output_dir,
        "klt_sdf_physical_only_dropped.sdf",
        SDF_PHYSICAL_ONLY_DROPPED_CLASS,
        pre_dropped_counts,
    )
    annotate_source_path = _apply_sdf_bus_port_source_drop(
        annotate_source_path, output_dir, sdf_ports, pre_dropped_counts
    )
    annotate_source_path = _apply_sdf_internal_bus_net_drop(
        annotate_source_path, output_dir, sources, sdf_module, pre_dropped_counts
    )
    sdf_paths, shim_path = _write_annotation_shim(
        output_dir, verilog_tb, sdf, annotate_source_path, sdf_ports
    )
    # Counted once the files `$sdf_annotate` reads are final: the drops
    # above remove zero-delay entries into their own classes, so this is
    # the population the run actually annotated.
    sdf["interconnect_delays"] = _interconnect_delay_report(sdf_paths)
    sources, build_hdl_toplevel = _sdf_extend_sources(
        verilog_tb,
        sources,
        wrapper_path=wrapper_path,
        shim_path=shim_path,
        hdl_toplevel=hdl_toplevel,
        ports=ports,
        wrapper_parameters=wrapper_parameters,
    )
    return _PreparedSdf(
        sources=sources,
        build_hdl_toplevel=build_hdl_toplevel,
        build_args=[*SDF_BUILD_ARGS, "-T", sdf["corner"]],
        vvp_args=vvp_args,
        sdf_paths=sdf_paths,
        renamed=renamed,
        output_concat=output_concat,
    )


def verify_sdf_diagnostics(
    sdf: dict[str, Any] | None,
    engine: str,
    build_log: str,
    test_logs: Sequence[str],
    pre_dropped_counts: dict[str, int],
    pre_dropped_arcs: dict[str, list[dict[str, str]]],
) -> dict[str, int]:
    """The post-run SDF gate both report builders run before accepting a verdict: the
    per-class ``environment.sdf.dropped`` counts (``{}`` without ``options.sdf``), or
    the shared refusal on any actionable diagnostic, with that accounting as ``details``
    (issue #5854) and the #5769 attribution suffix from the context stashed in ``sdf``.

    Icarus exits 0 even when annotation fails, so every transcript is scanned: the build
    log and ``test_logs``, one per seed; benign drops are counted from the first test
    log only, actionable diagnostics from every one. The dropped-class sources are
    disjoint: the scan counts diagnostic *lines* Icarus emitted, ``pre_dropped_counts``
    the SDF *entries* removed before the run (issue #2285), for which Icarus emits
    nothing. Two classes are not the scan's alone (:func:`_reconcile_sdf_dropped`): its
    ``iopath_cond_unsupported`` count *replaces* the recorded one (issue #9917), and
    ``timingcheck`` is the SDF's section count, never below the scan's (issue #10257).
    """
    if sdf is None:
        return {}
    diagnostics, scanned = _scan_sdf_diagnostics(build_log, *test_logs[:1])
    for test_log in test_logs[1:]:
        diagnostics.extend(_scan_sdf_diagnostics(test_log)[0])
    merged = _reconcile_sdf_dropped(sdf, pre_dropped_counts, scanned)
    if diagnostics:
        raise _sdf_refusal_error(
            sdf, engine, diagnostics, _sdf_dropped_report(merged, pre_dropped_arcs)
        )
    return merged
