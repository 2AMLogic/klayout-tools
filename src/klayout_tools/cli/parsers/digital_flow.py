"""Argument registration for the digital-flow ``klt`` CLI verbs.

Covers ``synthesize``, ``place-and-route``, ``sta``, and ``power``.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from ...equiv import SUPPORTED_ENGINES as SUPPORTED_EQUIV_ENGINES
from .. import place_and_route_cmd, power_cmd, sta_cmd, synthesize_cmd


def add_sta_parser(
    subparsers: argparse._SubParsersAction,
    _add_pdk_args: Callable[..., Any],
    _add_format_arg: Callable[..., Any],
    _add_flow_verify_args: Callable[..., Any],
) -> None:
    """Register the ``sta`` verb for standalone OpenSTA timing/power analysis.

    Analyses one fixed geometry source at a declared corner via OpenSTA --
    either a placed-and-routed DEF (``request.def``) or, DEF-free, a
    structural Verilog netlist (``request.verilog``, issue #1825) --
    independent of `klt place-and-route`'s own in-flow STA (issue #1099).
    See docs/cli/sta.md for the request/response contract.
    """
    sta_parser = subparsers.add_parser(
        "sta",
        help=(
            "standalone timing/power analysis via OpenSTA of a placed & "
            "routed DEF, or of a bare gate-level netlist with no DEF"
        ),
        description=(
            "Run a standalone OpenSTA timing/power analysis over one fixed geometry "
            "source, independent of `klt place-and-route`'s own in-flow STA (issue "
            "#1099). Exactly one geometry source is required, and they are mutually "
            "exclusive: `def` -- an already-routed (or pre-route) DEF -- or, "
            "DEF-free, `verilog` -- a structural gate-level netlist (e.g. `klt "
            "synthesize`'s own `netlist_path`) linked with "
            "`read_lef`/`read_verilog`/`link_design` and timed against liberty + "
            "`constraints.clock_port`/`clock_period_ns` alone, with no placement or "
            "routing of any kind and OpenSTA's own ideal wire-load estimate (optional "
            "`constraints.wire_load_model`/`wire_load_mode`); its response is "
            'labelled `geometry_source: "netlist_estimate"` rather than `def` mode\'s '
            '`"routed"`, so an estimate is never mistaken for a post-route number '
            "(issue #1825). Unlike `klt place-and-route`, this command never places, "
            "routes, or runs CTS -- there is no `target_stage`; the geometry handed "
            "in is the one and only geometry analysed. This is what makes correct "
            "corner characterization possible: analysing one fixed piece of geometry "
            "at N corners, rather than re-running `place-and-route` N times (which "
            "produces N different placements/routings, since global placement and "
            "detailed routing are not corner-invariant). `pdk.cell_library`/`corner` "
            "resolve via the same `find_pdk()`/`libs_ref` discovery `klt "
            "place-and-route` uses; `pdk.corners` (a list, mutually exclusive with "
            "the scalar `corner`) characterizes the same loaded geometry at N corners "
            "in one request/response round trip instead of N external invocations. "
            "`constraints.clock_port`/`clock_period_ns` are required (a standalone "
            "STA run has no meaning without a clock) -- or, for a multi-clock design, "
            "`constraints.clocks` (a list of {port, period_ns}; the first is primary) "
            "instead, with optional `constraints.clock_groups` declaring asynchronous "
            "clock groups (issue #4241). With `pdk.corners`, a "
            "`constraints.clocks[].period_ns` may be a {corner: period} map whose "
            "keys equal `pdk.corners` exactly (issue #5240). An optional "
            "`constraints.clock_duty_pct` -- or a per-entry `duty_pct` -- states "
            "the clock's high time as a percentage of its period, emitted as "
            "`create_clock -waveform` (issue #11013). A per-port "
            "`constraints.input_delays`/`.output_delays` entry may name the declared "
            "clock it is relative to via an optional `clock` key (issue #7399) -- "
            "e.g. a data pin against a secondary strobe clock -- defaulting to the "
            "primary clock. With `constraints.propagated_clock: true`, an entry may "
            "also name `reference_pin`, a pin or output port the clock reaches "
            "whose propagated clock arrival is added to its delay (issue #11037). "
            "With `pdk.corners`, an entry's `min_ns`/`max_ns` may each be a "
            "{corner: ns} map whose keys equal `pdk.corners` exactly (issue "
            "#11280). An optional `spef` path feeds a caller-supplied SPEF "
            "(e.g. from `klt extract --parasitics`) in via `read_spef`, with the same "
            "net-name-correlation sanity check `klt place-and-route`'s own "
            "`post_route_spef` pass runs. See docs/cli/sta.md for the full "
            "request/response contract. Runs `openroad` as a subprocess -- requires "
            "an `openroad` binary on `$PATH`. Takes a request-document path (like "
            "`klt place-and-route`/`klt synthesize`), not positional file args."
        ),
    )
    sta_parser.add_argument("request", help="path to a klt sta request JSON file")
    _add_pdk_args(sta_parser)
    sta_cmd.configure(sta_parser, _add_format_arg, _add_flow_verify_args)


def add_power_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[..., Any],
    _deck_names_str: Callable[[], str],
) -> None:
    """Register the ``power`` verb for power-grid IR-drop + EM signoff.

    Extracts a routed layout's power/ground nets into a resistive network
    and, when the spec declares pads/current_model, solves for static IR
    drop and reports a per-net EM current-density verdict (epic #712). See
    docs/cli/power.md.
    """
    power_parser = subparsers.add_parser(
        "power",
        help=(
            "extract a routed layout's power grid as a resistive network, "
            "solve it for static IR drop, and emit a per-net EM "
            "current-density verdict"
        ),
        description=(
            "Extract a routed layout's named power/ground nets into a graph "
            "of nodes + segment resistances and -- when the spec declares "
            "'pads' and/or a 'current_model' -- solve that network for its "
            "DC operating point, reporting an IR-drop map, the worst-case "
            "droop, and a per-net EM (electromigration) current-density "
            "verdict citing each 'stackup'/'vias' role's own declared limit "
            "(issues #844/#845/#846, Phases 1a/1b/1c of the power/IR-drop + "
            "EM signoff epic #712). See docs/cli/power.md for the spec-file "
            "schema and the JSON contract."
        ),
    )
    power_parser.add_argument(
        "file", help="path to a routed GDSII or OASIS layout file"
    )
    power_parser.add_argument(
        "spec",
        help=(
            "path to a JSON spec file: a non-empty 'power_nets' array, a "
            "non-empty 'stackup' array mapping GDS layer/datatype pairs to "
            "metal roles + sheet resistance + an optional EM current-density "
            "limit (at least one entry with a 'label_layer'), an optional "
            "'vias' array, and -- to ask for an IR-drop solve -- an optional "
            "'pads' array (where each net's supply is delivered) and "
            "'current_model' object (what each instance draws) -- see "
            "docs/cli/power.md's 'Spec file' section"
        ),
    )
    power_parser.add_argument(
        "--top",
        default=None,
        help=(
            "top cell to analyse when the stream has more than one "
            "(required in that case -- klt power operates on exactly one "
            "top cell, unlike klt layers' default of summing across all)"
        ),
    )
    power_parser.add_argument(
        "--deck",
        default=None,
        help=(
            f"parasitics deck (currently: {_deck_names_str()}) that supplies "
            "'vias[].resistance_ohm' for any via whose spec entry omits it "
            "(issue #3400); an explicit spec value always wins. Also "
            "populates provenance.deck"
        ),
    )
    power_parser.add_argument(
        "--resistance-corner",
        default=None,
        choices=("nominal", "high", "low"),
        help=(
            "which of --deck's published interconnect-resistance corners "
            "defaults a via's resistance (default: nominal). Distinct from "
            "`klt stackup --corner`'s tech-LEF min/nom/max; requires --deck"
        ),
    )
    power_parser.add_argument(
        "--max-ir-iterations",
        default=None,
        type=int,
        metavar="N",
        help=(
            "cap the IR solve's conjugate-gradient iterations per component "
            "(default: the spec's 'max_ir_iterations', else the solver's own "
            "cap, which does not bound run time in practice). An island that "
            "runs out is reported unsolved_reason 'not_converged' with null "
            "voltages instead of running until it is killed (issue #11561)"
        ),
    )
    power_parser.add_argument(
        "--progress",
        action=argparse.BooleanOptionalAction,
        # None means on. A True default would make Python <= 3.11 append
        # "(default: True)" to the help, which 3.12+ does not.
        default=None,
        help=(
            "write a long IR solve's iteration count and residual to stderr "
            "every 10s once it has run 5s (stdout stays the pure response); "
            "--no-progress silences it (issue #11561)"
        ),
    )
    _add_format_arg(power_parser)
    power_parser.set_defaults(func=power_cmd.run)


def add_synthesize_parser(
    subparsers: argparse._SubParsersAction,
    _add_pdk_args: Callable[..., Any],
    _add_format_arg: Callable[..., Any],
    _add_flow_verify_args: Callable[..., Any],
) -> None:
    """Register the ``synthesize`` verb: synthesize RTL against a
    standard-cell liberty via Yosys.
    """
    synthesize_parser = subparsers.add_parser(
        "synthesize",
        help="synthesize RTL against a standard-cell liberty via Yosys",
        description=(
            "Synthesize RTL sources against a resolved standard-cell "
            "liberty via Yosys + bundled ABC (`read_verilog` -> `hierarchy` "
            "-> `synth` -> `dfflibmap` -> `abc -liberty` -> `clean` -> "
            "`stat`/`write_verilog`), reporting instance count, area, and "
            "cell-type breakdown -- see "
            "docs/design/digital-flow-contracts-spike.md section 4 for the "
            "request/response contract and docs/cli/synthesize.md for the "
            "CLI surface. Phase 2 of Epic #391. `pdk.cell_library`/`corner` "
            "are resolved to a liberty file via the same `find_pdk()`/ "
            "`libs_ref` discovery `klt pdk`/`klt cells` already use -- no "
            "new PDK-fetch mechanism. Runs Yosys as a subprocess -- requires "
            "a `yosys` binary on `$PATH`. Takes a request-document path "
            "(like `klt lvs`/`klt sim`), not positional RTL file args. "
            "`--verify-equivalence` optionally gates the produced netlist "
            "through `klt equiv` against its own source RTL before "
            "returning -- a hard failure on a non-equivalent verdict, "
            "never a silent warning (#704 Phase 1). Set "
            '"preplacement_repair": {"enabled": true} in the request to '
            "repair Liberty max-capacitance and max-slew violations with "
            "OpenROAD and reload the flat netlist for verification. "
            "`--order-sensitivity N` optionally re-measures "
            "`instance_count`/`area_um2` over N seeded permutations of the "
            "`reg` declaration order of every module the design uses, each "
            "within its own module, and reports their band, since those "
            "figures depend on that order by several percent."
        ),
    )
    synthesize_parser.add_argument(
        "request", help="path to a klt synthesize request JSON file"
    )
    _add_pdk_args(synthesize_parser)
    synthesize_parser.add_argument(
        "--verify-equivalence",
        dest="verify_equivalence",
        action="store_true",
        help=(
            "gate the produced netlist through `klt equiv` against its own "
            "source RTL before returning -- a non-equivalent or "
            "inconclusive verdict is a hard failure (exit 1), never a "
            "silent warning. Combinational designs only (klt equiv's own "
            "Phase 0 scope, #707); off by default. See docs/cli/"
            "synthesize.md's 'Equivalence gate' section."
        ),
    )
    synthesize_parser.add_argument(
        "--equiv-timeout-s",
        dest="equiv_timeout_s",
        type=float,
        default=None,
        help=(
            "overall wall-clock timeout in seconds for the `--verify-"
            "equivalence` proof (default: klt equiv's own 60s default); "
            "has no effect unless `--verify-equivalence` is given. Also "
            "bounds the `klt equiv` check `--restructure-timing` runs."
        ),
    )
    synthesize_parser.add_argument(
        "--equiv-engine",
        dest="equiv_engine",
        choices=list(SUPPORTED_EQUIV_ENGINES),
        default=None,
        help=(
            "`klt equiv` proof engine for the `--verify-equivalence` gate "
            "(default: klt equiv's own default, `yosys`, combinational "
            "only); pass `yosys-sequential` for designs with flip-flops. A "
            "state machine Yosys re-encoded is proved through the run's "
            "FSM encoding map (`fsm_encoding_path`). Has no effect unless "
            "`--verify-equivalence` is given. Must be re-passed with "
            "`--check --rerun`, like `--equiv-timeout-s`."
        ),
    )
    synthesize_parser.add_argument(
        "--restructure-timing",
        dest="restructure_timing",
        action="store_true",
        help=(
            "close (or reduce) a setup violation on the native `sta` "
            "critical path via a bounded cell-resizing loop, when it "
            "exceeds `constraints.clock_period_ns`. Requires "
            "`constraints.clock_period_ns` and a working `sta` stage (the "
            "optional `klt_statime_native` extension) -- either missing is "
            "a hard failure. Any applied resize is validated by `klt "
            "equiv` before returning (combinational designs only, same "
            "scope as `--verify-equivalence`); off by default (#926, Epic "
            "#704 Phase 3). See docs/cli/synthesize.md's 'Timing-driven "
            "restructuring' section."
        ),
    )
    synthesize_parser.add_argument(
        "--restructure-max-iterations",
        dest="restructure_max_iterations",
        type=int,
        default=None,
        help=(
            "cap on the number of resize attempts `--restructure-timing` "
            "makes (default: klayout_tools.restructure's own "
            "DEFAULT_MAX_ITERATIONS); has no effect unless "
            "`--restructure-timing` is given."
        ),
    )
    synthesize_parser.add_argument(
        "--order-sensitivity",
        dest="order_sensitivity",
        type=int,
        default=None,
        metavar="N",
        help=(
            "measure how far a semantically neutral edit moves "
            "`instance_count`/`area_um2`: re-run this run's own mapping on "
            "N seeded permutations of the single-line `reg` declarations (no "
            "initializers, outside comments and conditionals; only those "
            "lines move) of every module the design uses, each within its "
            "own module (one `sources` do not declare literally and exactly "
            "once is listed in `modules_not_permuted` instead), "
            "and report min/median/max of both figures beside "
            "the as-written run, the control, in an additive `sensitivity` "
            "block. The top-level figures stay the as-written run. N >= 1; "
            "each variant is one more full mapping run. Off by default, when "
            "the response is unchanged. See docs/cli/synthesize.md, "
            "'Declaration-order sensitivity'."
        ),
    )
    synthesize_parser.add_argument(
        "--seed",
        dest="order_seed",
        type=int,
        default=None,
        metavar="S",
        help=(
            "seed for the `--order-sensitivity` permutations (default: 0); "
            "the same seed gives the same permutations. No effect unless "
            "`--order-sensitivity` is given."
        ),
    )
    _add_flow_verify_args(
        synthesize_parser,
        verb="synthesize",
        inputs="RTL sources and standard-cell liberty",
        engine="Yosys",
        docs="docs/cli/synthesize.md",
        check_extra=(
            ", or 4 if the recorded netlist is not on disk in cheap mode and "
            "nothing drifted (status: unverifiable)"
        ),
    )
    synthesize_parser.add_argument(
        "--netlist",
        metavar="FILE",
        default=None,
        help=(
            "with --check (cheap mode): the committed gate-level netlist to "
            "re-hash against the report's recorded `netlist_sha256`. Always "
            "wins over the report's own `netlist_path`; without it that path "
            "is used when it is repo-scoped. A netlist that is not on disk "
            "here makes the check unverifiable (exit 4), never silently "
            "skipped. See docs/cli/synthesize.md."
        ),
    )
    synthesize_parser.add_argument(
        "--skip-deck",
        dest="skip_deck",
        action="store_true",
        help=(
            "with --check (cheap mode only): do not resolve the standard-cell "
            "liberty, so the check runs on a host with no PDK install. The "
            "`provenance.deck.content_hash` check is omitted and listed in "
            "the response's `skipped[]`; a `match` then proves RTL, "
            "parameters, defines and netlist bytes, NOT the deck. Not valid "
            "with --rerun. See docs/cli/synthesize.md."
        ),
    )
    _add_format_arg(synthesize_parser)
    synthesize_cmd.configure(synthesize_parser)  # --yosys-timeout-s + func=run


def add_place_and_route_parser(
    subparsers: argparse._SubParsersAction,
    _add_pdk_args: Callable[..., Any],
    _add_format_arg: Callable[..., Any],
    _add_flow_verify_args: Callable[..., Any],
) -> None:
    """Register the ``place-and-route`` verb: place and route a synthesized
    netlist against a resolved PDK via OpenROAD.
    """
    place_and_route_parser = subparsers.add_parser(
        "place-and-route",
        help=(
            "place and route a synthesized netlist against a resolved PDK via OpenROAD"
        ),
        description=(
            "Place and route a gate-level netlist (`klt synthesize`'s own "
            "`netlist_path` output) against a resolved standard-cell "
            "LEF/liberty deck via OpenROAD's native Tcl API, stage by stage "
            "(floorplan -> global/detailed placement -> clock-tree synthesis "
            "-> global/detailed routing) -- see "
            "docs/design/digital-flow-contracts-spike.md section 5 for the "
            "request/response contract and docs/cli/place-and-route.md for "
            "the CLI surface. Phase 4 of Epic #391. `pdk.cell_library`/ "
            "`corner` resolve via the same `find_pdk()`/`libs_ref` "
            "discovery `klt synthesize` uses -- any standard-cell library "
            "the resolved PDK install ships resolves the same way (sky130 "
            "is the first proven example, not the only one); reaching the "
            "`cts`/`route` stages additionally needs a verified "
            "clock-buffer/routing-layer table entry for that cell library. "
            "`target_stage` (default `route`) controls how far the run "
            "goes; a run that reaches (or exceeds) the requested stage is "
            "always a success, even short of a full route. `def_path` is "
            "populated once `write_def` has run; `gds_path` only once the "
            "DEF is also merged with the standard-cell GDS views via "
            "KLayout's `pya`, in-process -- never a `klayout` subprocess; "
            "`verilog_path` is the matching `write_verilog` as-built "
            "gate-level netlist (CTS buffers, resizes, and antenna diodes "
            "included), the netlist a golden-reference LVS run should use "
            "as its reference instead of `klt synthesize`'s pre-CTS one. "
            "Runs `openroad` as a subprocess (once per stage) -- requires "
            "an `openroad` binary on `$PATH`. Takes a request-document path "
            "(like `klt synthesize`/`klt lvs`/`klt sim`), not positional file args."
        ),
    )
    place_and_route_parser.add_argument(
        "request", help="path to a klt place-and-route request JSON file"
    )
    place_and_route_cmd.add_shared_arguments(place_and_route_parser)
    _add_pdk_args(place_and_route_parser)
    place_and_route_parser.add_argument(
        "--backend",
        choices=("local", "batch"),
        default=None,
        help=(
            "where the units of a `pdk.rebuild_corners` request run (default: "
            "the request's `backend` field, then $KLT_SIM_BACKEND, then "
            "local). `batch` submits one job per corner to the Spot batch "
            "fleet and never falls back to running OpenROAD on this host; a "
            "single-unit request stays local under a host-default batch. See "
            "docs/cli/place-and-route.md, 'Physical rebuild per corner'"
        ),
    )
    place_and_route_parser.add_argument(
        "--resume",
        dest="resume",
        action="store_true",
        default=False,
        help=(
            "resume an interrupted run (issue #4411): reuse each leading "
            "stage whose <top>_<stage>.commit.json record matches a hash of "
            "its inputs and whose artifacts are on disk, re-run the rest "
            "(a fully-resumed run only redoes the DEF->GDS merge). Lifts "
            "the populated outputs.dir refusal; adds a `resume` response "
            "block. Not combinable with --check or pdk.rebuild_corners. "
            "See docs/cli/place-and-route.md, 'Resuming an interrupted run'"
        ),
    )
    place_and_route_parser.add_argument(
        "--route-checkpoint",
        dest="route_checkpoint",
        metavar="PASS",
        type=int,
        default=None,
        help=(
            "with --resume (issue #11979): finish the route stage from the "
            "checkpoint an earlier run of this request wrote after "
            "detailed_route pass PASS (<top>_route_pass_<PASS>.odb, listed in "
            "the failed run's error.route_checkpoints) instead of routing "
            "again: the repair passes after it and every finishing step run, "
            "global_route and the earlier passes do not. Changed inputs "
            "refuse the checkpoint. Not combinable with --check or "
            "--backend batch. See docs/cli/place-and-route.md, 'Checkpoints "
            "inside the route stage'"
        ),
    )
    _add_flow_verify_args(
        place_and_route_parser,
        verb="place-and-route",
        inputs="gate-level netlist and standard-cell liberty",
        engine="OpenROAD",
        docs="docs/cli/place-and-route.md",
        rerun_extra=place_and_route_cmd.RERUN_HELP_EXTRA,
    )
    _add_format_arg(place_and_route_parser)
    place_and_route_parser.set_defaults(func=place_and_route_cmd.run)
