"""Text rendering for ``klt pex``, split out of :mod:`pex_cmd` (size
ratchet, issue #5464).

``--format text`` is a courtesy; the JSON envelope is the contract (see
``docs/json-contract.md``). Everything here only formats a report that
:mod:`pex_cmd` has already obtained.
"""

from __future__ import annotations

import shlex
from collections.abc import Mapping
from typing import Any

from .. import pex_sim_evidence
from ..env_provenance import render_path_field
from ..pex import _error_stage
from ..pex_boundary_paths import format_coverage
from ._stdout_encoding import escaped

# Issue #2686: the same one-line `label_layers:` text rendering `klt extract`
# prints for its own echo, reused rather than copied.
from .extract_text import print_label_layers


def _print_submitted_text(report: dict) -> None:
    print(f"submitted: {report['leg_count']} legs  manifest: {report['manifest_path']}")
    for leg in report["legs"]:
        print(f"  {leg['testbench']} {leg['side']}: {leg['attach']}")


def _errored_rows_summary(report: dict) -> str | None:
    """One stderr line for a run that exited 4 on errored ``delta[]`` rows
    (issue #3062): the count, the first distinct cause and its stage -- so
    the cause is visible without opening the JSON. ``None`` when no row
    carries an ``error`` object. The message is engine text shown through
    ``escaped()`` (issue #10805), so an escape code in it reaches the
    terminal as ``\\x1b``, never raw."""
    errored = [row for row in report.get("delta", []) if row.get("error")]
    if not errored:
        return None
    first = errored[0]["error"]
    text = " ".join(str(first["message"]).split())
    return (
        f"klt pex: {len(errored)} of {len(report['delta'])} delta rows errored; "
        f"first cause ({first['side']} side, stage {first['stage']}"
        + (f", {first['code']}" if first.get("code") else "")
        + f"): {escaped(text)}"
    )


def _stage_and_code(code: str | None, text: str) -> str:
    """``stage <stage>[, <code>]`` for one failure whose message ``text`` is
    already on one line."""
    return f"stage {_error_stage(code, text)}" + (f", {code}" if code else "")


def _first_device_only_diagnostic(
    report: dict,
) -> tuple[str, str, Mapping[str, Any]] | None:
    """``(testbench, corner_id, diagnostic)`` for the first device-only corner
    that produced no value and carries a diagnostic (issue #10787), else
    ``None``. The diagnostic is chosen as an errored row's own is."""
    for entry in report.get("testbenches") or ():
        side = (entry.get("sides") or {}).get("device_only") or {}
        for corner in side.get("corners") or ():
            if corner.get("status") == "error" or not corner.get("produced_value"):
                chosen = pex_sim_evidence.explaining_diagnostic(
                    corner.get("diagnostics") or [], None
                )
                if chosen is not None:
                    return (
                        render_path_field(entry["request"]),
                        corner["corner_id"],
                        chosen,
                    )
    return None


def _device_only_failure_summary(report: dict) -> str | None:
    """One stderr line for a run that exits 4 because ``delta[]`` rows have no
    trustworthy device-only value (issue #10787), so the cause is visible
    without opening the JSON: the count, then the cause -- the
    ``backend_failure`` record when the leg raised, else the first diagnostic
    of an errored corner in ``testbenches[].sides.device_only``. ``None`` when
    no row's ``device_only_status`` is ``"error"`` (every row without the leg,
    and a leg that produced its values), so those runs print nothing extra.

    The testbench name, the corner id and the message are each shown through
    ``escaped()`` (issue #10805): a caller's path or the engine's log shapes
    them, and written raw a line break in one forges an output line and an
    escape code drives the terminal. A message keeps its whitespace collapsed
    first, so its line break reads as a space; ``_error_stage`` is still given
    the message as it was, so the stage it reports does not move."""
    rows = [
        row
        for row in report.get("delta") or ()
        if row.get("device_only_status") == "error"
    ]
    if not rows:
        return None
    head = (
        f"klt pex: no trustworthy device-only value for {len(rows)} of "
        f"{len(report['delta'])} delta rows"
    )
    failure = report.get("backend_failure")
    if failure is not None and failure.get("side") == "device-only":
        text = " ".join(str(failure["message"]).split())
        return (
            f"{head}; the device-only leg of testbench "
            f"'{escaped(failure['testbench'])}' raised "
            f"({_stage_and_code(failure.get('code'), text)}): {escaped(text)}"
        )
    found = _first_device_only_diagnostic(report)
    if found is None:
        return f"{head}; no diagnostic was recorded for the device-only leg"
    testbench, corner_id, diagnostic = found
    text = " ".join(str(diagnostic.get("message") or diagnostic.get("code")).split())
    return (
        f"{head}; first cause (device-only side, "
        f"{_stage_and_code(diagnostic.get('code'), text)}) at corner "
        f"{escaped(corner_id)} of testbench {escaped(testbench)}: {escaped(text)}"
    )


def _print_mismatch(mismatch: dict | None, name: str) -> None:
    """Print ``mismatch`` (``pin_count_mismatch``, ``flat_dut_mismatch`` or
    ``pin_order_mismatch`` --
    both share the same structured shape: ``subcircuit``, a ``schematic``
    and ``extracted`` per-side detail dict, ``ngspice_message``, and
    ``detail``) under its own ``<name>:`` heading, or nothing at all when
    ``mismatch`` is ``None``."""
    if mismatch is None:
        return
    print()
    print(f"{name}:")
    for side in ("schematic", "extracted"):
        entry = mismatch[side]
        pins = entry["pins"]
        print(
            f"  {side}: {entry['netlist']}  "
            f"subckt={entry['subcircuit']}  pins={entry['pin_count']}"
            + (f"  ({', '.join(pins)})" if pins else "")
        )
    if mismatch["ngspice_message"]:
        print(f"  ngspice: {mismatch['ngspice_message']}")
    print(f"  {mismatch['detail']}")


def _print_runset_engine(extraction: dict) -> None:
    """The additive runset-engine line(s) (issues #6559, #6606): nothing for
    the curated engine.

    ``parasitics:`` renders the envelope's own ``parasitics_carried`` rather
    than a constant: a plain runset leg carries none, but a merged leg
    (``--deck <curated>``, issue #6606) attaches the curated parasitic network
    to the runset devices, and its ``extraction.deck`` is that curated deck.
    The substrate return is the one fact of that attachment a reader of the
    cards cannot see from the leg's own nets, so it is named here as the
    ``klt signoff`` citation names it."""
    if not extraction.get("engine"):
        return
    uncarried = extraction.get("params_not_carried") or {}
    correspondence = extraction.get("net_correspondence") or {}
    if extraction.get("parasitics_carried"):
        parasitics = (
            f"carried ({correspondence.get('attached_card_count', 0)} cards, "
            f"{len(correspondence.get('matched') or [])} nets matched)"
        )
    else:
        parasitics = "none"
    print(
        f"engine: {extraction['engine']}  parasitics: {parasitics}  "
        f"params_not_carried: {', '.join(sorted(uncarried)) or 'none'}"
    )
    substrate = correspondence.get("substrate_return")
    if extraction.get("parasitics_carried") and substrate:
        print(
            f"substrate_return: {substrate.get('node')} "
            f"(runset {substrate.get('runset') or 'unmatched'})"
        )


def _print_schematic_flatten(block: dict | None) -> None:
    """One ``schematic_flatten:`` line (issue #2889), or nothing when
    ``--flatten-schematic`` was not given."""
    if block is None:
        return
    print(
        f"schematic_flatten: {render_path_field(block['netlist'])}  "
        f"inlined={block['inlined_instances']}  {block['netlist_sha256']}"
    )


def _print_device_only_leg(report: dict) -> None:
    """One ``device_only_netlist:`` line (issue #3298), or nothing when
    ``--device-only-leg`` was not given."""
    if "device_only_netlist" not in report:
        return
    print(
        f"device_only_netlist: {render_path_field(report['device_only_netlist'])}  "
        f"device_cards={report['device_card_count']}  "
        f"match={report['device_cards_match']}"
    )


def _print_digital_in_place(block: dict | None) -> None:
    """The ``digital_in_place:`` lines (issue #10244), or nothing when the
    run declared no placed digital block.

    The second line names each boundary path as modelled or not, with how far
    the lateral and distributed-RC passes reached, so the courtesy output
    cannot be read as the coupled claim while the shared-supply and substrate
    paths -- never modelled by this extraction -- stay out of sight. A merged
    runset leg's coupling entry also states its coverage (issue #11089):
    which nets and couplings the correspondence left out."""
    if block is None:
        return
    stimulus = block["stimulus"]
    leg_field = "planned_legs" if "planned_legs" in stimulus else "legs"
    print(
        f"digital_in_place: cell={block['cell']}  "
        f"instances={block['instance_count']}  "
        f"switched_by={','.join(stimulus['sources'])}  "
        f"{leg_field}={','.join(stimulus[leg_field])}  ({stimulus['verification']})"
    )
    print(
        "  boundary_paths: "
        + "  ".join(
            f"{name}={'modelled' if entry['modelled'] else 'not_modelled'}"
            + "".join(
                f"({key}={'critical_nets_only' if entry[key] else 'off'})"
                for key in ("lateral", "distributed_rc")
                if key in entry
            )
            + (
                f"(coverage={format_coverage(entry['coverage'])})"
                if "coverage" in entry
                else ""
            )
            for name, entry in block["boundary_paths"].items()
        )
    )


def _device_only_desc(row: dict) -> str:
    """The ``--device-only-leg`` split of one delta row (issue #3298), or
    nothing for a row that carries none."""
    if "device_only_value" not in row:
        return ""

    def pct(value: float | None) -> str:
        return f"{value:+.3f}%" if value is not None else "-"

    return (
        f"  device_only={row['device_only_value']!r}  "
        f"representation={pct(row['representation_delta_pct'])}  "
        f"parasitic={pct(row['parasitic_delta_pct'])}"
    )


def _print_measurement(measurement: dict) -> None:
    """The text report's ``measurement:`` line(s): ``--extract-only``
    (issue #3739) and ``--measure-command`` runs only."""
    if measurement.get("mode") == "extract-only":
        print("measurement: extract-only  (nothing measured; no delta rows)")
    if measurement.get("mode") == "command":
        print(f"measurement: command  {shlex.join(measurement['command'])}")
        for side, entry in (measurement.get("sides") or {}).items():
            print(
                f"  {side}: {render_path_field(entry['netlist'])}  "
                f"exit={entry['exit_status']}  "
                f"corners={entry['corner_count']}  "
                f"measurements={', '.join(entry['measurement_names'])}"
            )


def _print_instance_params_not_carried(uncarried: dict[str, list[str]] | None) -> None:
    """One ``instance_params_not_carried:`` line (issue #8196), or nothing
    when the field is ``null`` (no reference netlist) or ``{}``: per shared
    leaf model, the call-site parameters the reference sets that the
    extracted cards leave at the subcircuit's own default."""
    if not uncarried:
        return
    listed = "  ".join(
        f"{model}({', '.join(params)})" for model, params in uncarried.items()
    )
    print(f"instance_params_not_carried: {listed}")


def _print_model_selections(selections: list[dict] | None) -> None:
    """One ``model_selection:`` line per fixed-width wrapper the extracted
    cards were rewritten to (issue #12224); nothing without one."""
    for entry in selections or ():
        print(
            f"model_selection: {entry['extracted_model']} "
            f"w={entry['width_um']:g}um -> {entry['selected_model']}  "
            f"cards={entry['cards']}"
        )


def _print_device_delta(entries: list[dict] | None) -> None:
    """One ``device_delta:`` line per entry (issue #9409), nothing when the
    field is ``null`` (no reference netlist) or ``[]`` (every shared
    parameter value agrees): the model, the parameter -- or, for a
    ``--device-equivalence`` model, its expression -- the verdict, and each
    side's values, as written for a parameter and as evaluated for an
    expression (``-`` where a card's parameters could not evaluate it)."""
    for entry in entries or ():
        values = []
        for side in ("reference", "extracted"):
            listed = ", ".join(
                "-"
                if value is None
                else value
                if isinstance(value, str)
                else f"{value:g}"
                for value in entry[side]
            )
            values.append(f"{side}=[{listed}]")
        print(
            f"device_delta: {entry['model']}.{entry['parameter']}  "
            f"[{entry['status']}]  " + "  ".join(values)
        )


def _graph_counts(graph: dict) -> str:
    return (
        f"graph_nets={graph['graph_derived_nets']}/{len(graph['nets'])}  "
        f"legacy_nets={graph['legacy_nets']}"
    )


def _print_tops(tops: list | None) -> None:
    """The text report's ``tops:`` section (issue #5494) -- nothing at all on
    a single-top run, where ``tops`` is ``null``.

    One line per ``--top`` in ``--top`` order, naming the cell, its own staged
    extraction, its device/net counts and its ``body_bias`` verdict, so a
    reader of the courtesy output can attribute the summed counts on the
    ``extraction:`` line above to the tops that contributed them without
    reaching for ``--format json``.
    """
    if not tops:
        return
    print(f"tops: {len(tops)}  ({', '.join(entry['top'] for entry in tops)})")
    for entry in tops:
        extraction = entry["extraction"]
        print(
            f"  {entry['top']}: {render_path_field(entry['netlist'])}  "
            f"devices={extraction['device_count']}  "
            f"nets={extraction['net_count']}  "
            f"body_bias={entry['body_bias']['status']}"
        )
        if graph := extraction.get("resistance_graph"):
            print(f"    {_graph_counts(graph)}")
        for field in ("pin_count_mismatch", "flat_dut_mismatch", "pin_order_mismatch"):
            if entry[field] is not None:
                print(f"    {field}: {entry[field]['detail']}")


def _print_critical_nets(extraction: dict) -> None:
    """The ``critical_nets:`` echo (issue #976), only when ``--critical-net``
    was given, and -- on a merged runset leg given a ``--critical-net*``
    selector only (issue #11075) -- the lateral pass's own capability signal
    beside it. Nothing when neither applies."""
    critical_nets = extraction.get("critical_nets")
    if critical_nets:
        print(f"critical_nets: {', '.join(map(escaped, critical_nets))}")
    lateral_coupling = extraction.get("lateral_coupling")
    if lateral_coupling is not None:
        print(f"lateral_coupling: {lateral_coupling}")


def _print_text(report: dict) -> None:
    # Issue #1261: `layout`/`netlist`/`reference_netlist` are the
    # `{path, scope}` shape `env_provenance.repo_relative_path` defines --
    # `render_path_field` is the same courtesy-rendering helper `klt
    # env-provenance`'s own text output uses, so a path outside the repo
    # never prints an absolute path here either.
    print(f"layout: {render_path_field(report['layout'])}")
    print(f"netlist: {render_path_field(report['netlist'])}")
    print(f"reference_netlist: {render_path_field(report['reference_netlist'])}")
    # Additive (issue #2889): only printed when --flatten-schematic was given.
    _print_schematic_flatten(report.get("schematic_flatten"))
    # Additive (issue #3298): only printed when --device-only-leg was given.
    _print_device_only_leg(report)
    # Additive (issue #10244): only printed when --digital-in-place was given.
    _print_digital_in_place(report.get("digital_in_place"))
    print(f"status: {report['status']}")
    # Issue #9443: run-level `warnings[]` qualify the status line, so they
    # print directly under it -- a `not_checked` over passing rows is
    # otherwise unexplained in the courtesy output.
    _print_warnings(report)
    print(
        f"corners: {report['corner_count']}  "
        f"rows: {len(report['delta'])}  "
        f"passed: {report['passed']}  "
        f"failed: {report['failed']}  "
        f"errored: {report['errored']}"
    )

    extraction = report["extraction"]
    print(
        f"extraction: deck={extraction['deck']}  "
        f"devices={extraction['device_count']}  nets={extraction['net_count']}"
    )
    # Additive (issue #5494): only printed for a multi-top run, where the
    # counts above are sums over every `--top` and `netlist:` names the
    # combined file. Nothing is printed for a single-top run.
    _print_tops(report.get("tops"))
    # Additive (issues #6559, #6606): only printed for a runset-engine leg.
    _print_runset_engine(extraction)
    # Additive (issue #2686): only printed when --label-layer was given.
    print_label_layers(extraction.get("label_layers"))
    # Additive (issues #976, #11075): the --critical-net* echo.
    _print_critical_nets(extraction)
    # Additive (issue #977): only printed when --distributed-rc was given.
    if extraction.get("distributed_rc"):
        print("distributed_rc: on")
    # Additive (issue #4037): only printed when --resistance-graph was given.
    resistance_graph = extraction.get("resistance_graph")
    if resistance_graph is not None:
        print(f"resistance_graph: on  {_graph_counts(resistance_graph)}")
    # Additive (issue #988): only printed when --mom-rlc-net was given.
    mom_rlc_override = extraction.get("mom_rlc_override")
    if mom_rlc_override is not None:
        print(
            f"mom_rlc_override: net={mom_rlc_override['net']}  "
            f"r_ohm={mom_rlc_override['resistance_ohm']}  "
            f"c_ff={mom_rlc_override['capacitance_ff']}  "
            f"l_nh={mom_rlc_override['inductance_nh']}"
        )

    # Additive (issue #2478): only printed for a `--measure-command` run --
    # a testbench-mode report's `measurement` block carries no information
    # the `testbenches:` section below does not already show.
    measurement = report.get("measurement") or {}
    _print_measurement(measurement)

    # Additive (issue #1030): only printed when the extracted-side deck was
    # rejected for a schematic/extracted top-level pin-list mismatch.
    _print_mismatch(report.get("pin_count_mismatch"), "pin_count_mismatch")
    # Additive (issue #1255, Gap 2): only printed when the schematic DUT is
    # flat (no `.SUBCKT` wrapper) against a `.SUBCKT`-wrapped extraction.
    _print_mismatch(report.get("flat_dut_mismatch"), "flat_dut_mismatch")
    # Additive (issue #2890): only printed when both sides declare the same
    # pins in a different order.
    _print_mismatch(report.get("pin_order_mismatch"), "pin_order_mismatch")
    # Additive (issue #12224): only printed when extracted cards were
    # rewritten to the reference's fixed-width resistor wrappers.
    _print_model_selections(report.get("model_selections"))
    # Additive (issue #8196): only printed when the reference sets call-site
    # parameters the extracted cards of a shared model do not carry.
    _print_instance_params_not_carried(report.get("instance_params_not_carried"))
    # Additive (issue #9409): only printed when a shared parameter's value
    # differs or cannot be evaluated, or for a `--device-equivalence` model.
    _print_device_delta(report.get("device_delta"))

    testbenches = report["testbenches"]
    if testbenches:
        print()
        print("testbenches:")
        for tb in testbenches:
            print(
                f"  {render_path_field(tb['request'])}  corners={tb['corner_count']}  "
                f"measurements={', '.join(tb['measurement_names'])}"
            )

    delta = report["delta"]
    if not delta:
        return

    print()
    print("delta:")
    for row in delta:
        delta_pct = row["delta_pct"]
        delta_desc = f"{delta_pct:+.3f}%" if delta_pct is not None else "-"
        print(
            f"  {row['spec_row']} @ {row['corner_id']}  [{row['status']}]  "
            f"schematic={row['schematic_value']!r}  "
            f"extracted={row['extracted_value']!r}  delta={delta_desc}"
            + _device_only_desc(row)
        )


def _print_warnings(report: dict) -> None:
    for warning in report.get("warnings") or ():
        print(f"warning: {escaped(warning)}")


def _print_dry_run_text(report: dict) -> None:
    """``klt pex --dry-run``'s text output (issue #5464): one summary line,
    then one line per ``not_checked`` code.

    Every leg expands to the same unit list (the extracted / device-only
    requests are DUT-swapped copies of the testbench request), so one
    per-leg unit count describes all of them.
    """
    legs = report["legs"]
    units = sum(tb["sim"]["unit_count"] for tb in report["testbenches"])
    print(
        f"klt pex --dry-run: valid ({len(report['testbenches'])} testbench(es), "
        f"legs={'+'.join(legs) if legs else 'none'}, {units} unit(s) per leg)"
    )
    _print_warnings(report)
    for code in report["not_checked"]:
        print(f"  not checked: {code}")
