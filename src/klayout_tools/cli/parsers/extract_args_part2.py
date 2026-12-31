"""``klt extract`` argument groups, part 2 (parasitics options; issue #3962).

Registered from :func:`klayout_tools.cli.parsers.extract.add_extract_parser`.
"""

from __future__ import annotations

import argparse

from .._extract_passthrough_args import add_shared_arg
from .extract_on_resistance import add_on_resistance_args


def add_extract_args_part2(
    extract_parser: argparse.ArgumentParser,
) -> None:
    """Add the second block of ``klt extract`` arguments."""
    add_shared_arg(
        extract_parser,
        "--resistance-graph-r-cut",
        help=(
            "per-cut via/contact resistance for --resistance-graph (issue "
            "#2983); 0 is an ideal via, and when given it overrides every "
            "landing. Without it, each landing takes the deck's nominal "
            "per-cut value where curated (issue #6917); a landing type the "
            "deck does not curate is `unsupported` and "
            "`resistance_graph.selected_resistance_ohm` falls back to the "
            "legacy scalar. Must be >= 0. Requires --resistance-graph. See "
            "docs/cli/extract.md's '--resistance-graph' section."
        ),
    )
    add_shared_arg(
        extract_parser,
        "--resistance-graph-max-terminals",
        help=(
            "--resistance-graph terminal cap (positive integer, default 64) "
            "per net (issue #6964): a net with more terminals is "
            "`graph_too_large` before its geometry is examined and keeps the "
            "legacy R. Raising it lets a multi-terminal rail solve, at the "
            "cost of an N x N `pair_resistance_ohm` matrix and N - 1 "
            "injection solves for one connected net. Requires "
            "--resistance-graph. See docs/cli/extract.md's "
            "'--resistance-graph-max-*' section."
        ),
    )
    add_shared_arg(
        extract_parser,
        "--resistance-graph-max-cells",
        help=(
            "--resistance-graph mesh-cell cap (positive integer, default "
            "4096) per merged conductor polygon (issue #6964): one whose "
            "Manhattan decomposition needs more cells is `graph_too_large` "
            "and its net keeps the legacy R. The grid is every vertex x line "
            "times every vertex y line, so the count grows with the product "
            "of both, and each cell becomes a graph node. Requires "
            "--resistance-graph. See docs/cli/extract.md's "
            "'--resistance-graph-max-*' section."
        ),
    )
    add_shared_arg(
        extract_parser,
        "--resistance-graph-max-nodes",
        help=(
            "--resistance-graph node cap (positive integer, default 5000) "
            "per net (issue #6964): one node per mesh piece plus one per "
            "port; a larger net is `graph_too_large` and keeps the legacy R. "
            "Raise it together with --resistance-graph-max-cells for a large "
            "poured polygon. Requires --resistance-graph. See "
            "docs/cli/extract.md's '--resistance-graph-max-*' section."
        ),
    )
    add_shared_arg(
        extract_parser,
        "--resistance-graph-max-edges",
        help=(
            "--resistance-graph edge cap (positive integer, default 20000) "
            "per net (issue #6964): in-plane piece edges plus port and via "
            "edges; a larger net is `graph_too_large` and keeps the legacy "
            "R. A mesh of n pieces has at most about 2 n in-plane edges, plus "
            "one edge per port attachment. Requires --resistance-graph. See "
            "docs/cli/extract.md's '--resistance-graph-max-*' section."
        ),
    )
    extract_parser.add_argument(
        "--resistance-port",
        dest="resistance_ports",
        action="append",
        default=None,
        metavar="name=ID,net=NET,layer=ROLE,box=X0:Y0:X1:Y1|edge=SIDE|terminals=DEV.TERM[+...]",
        help=(
            "declare a measurement port for --resistance-graph (issue "
            "#10675); repeatable, at least two per net. NET is spelled as in "
            "`parasitics.nets[].net` and ROLE as in `by_layer[].layer` "
            "(`poly`, or `metal<i>` counted from 0). A box is in "
            "micrometres in the top cell's frame, and all of the net's "
            "metal inside it is one port. SIDE is left, right, bottom or "
            "top: the net's metal that ends on that side of the bounding "
            "box of the cell's drawn metal. In place of layer, box and "
            "edge, `terminals=` ties same-net MOS source or drain terminals "
            "(`$1.S+$2.D`, as `parasitics.nets[].terminals[]` names them, "
            "issue #10676) into one port through their own contacts. On "
            "that net the declared ports replace the graph's own "
            "terminals, and `terminals` and `pair_resistance_ohm` follow "
            "the order given. A port that touches none of the net's metal "
            "is an `unattached_port` diagnostic. Requires "
            "--resistance-graph. See docs/cli/extract.md's "
            "'--resistance-port' section."
        ),
    )
    extract_parser.add_argument(
        "--resistance-subcircuit",
        dest="resistance_subcircuit",
        default=None,
        metavar="PATH",
        help=(
            "write the declared ports' solved resistor network as a standalone "
            "SPICE deck of resistor-only '.SUBCKT <net>_RAIL <ports>' blocks, "
            "one per net with --resistance-port ports, pins in declaration "
            "order (issue #10677); a testbench includes it beside the "
            "schematic cell's netlist and instantiates the two in series. "
            "Plain R cards only, no resistor floor. A net whose matrix is "
            "not complete and solved is reported not_written with a reason "
            "and gets no block. Port names must be SPICE pins: letters, "
            "digits and underscores from a letter or underscore, none 'gnd', "
            "no two on one net differing only by case. Requires "
            "--resistance-port. See docs/cli/extract.md's "
            "'--resistance-subcircuit' section."
        ),
    )
    add_on_resistance_args(extract_parser)
    add_shared_arg(
        extract_parser,
        "--resistance-graph-max-net-seconds",
        help=(
            "--resistance-graph wall-time budget per net, in seconds (positive "
            "number, no default: unbounded) (issue #11175): a net whose graph "
            "build and solve run longer is `graph_time_budget_exceeded` and "
            "keeps the legacy R, and the other nets are still solved. Which "
            "nets run out depends on the host's speed. Requires "
            "--resistance-graph. See docs/cli/extract.md's "
            "'--resistance-graph-max-net-seconds' section."
        ),
    )
    add_shared_arg(
        extract_parser,
        "--distributed-rc",
        help=(
            "model every --critical-net-named net's parasitic R/C as a "
            "distributed, multi-segment ladder instead of a single lumped "
            "star (issue #977, Epic #709 Phase 2b): terminals are ordered "
            "along their approximate physical spread, the net's total "
            "resistance is split into series segments between adjacent "
            "terminals, and its total capacitance into per-terminal ground "
            "capacitors. Requires --critical-net (reuses that flag's own "
            "net set rather than a second net classification mechanism). A "
            "named net with fewer than 2 device terminals keeps the star "
            "model (nothing to chain) -- reported in `warnings`, not an "
            "error. Off by default -- byte-identical to today's behavior. "
            "See docs/cli/extract.md's '--distributed-rc' section."
        ),
    )
    add_shared_arg(
        extract_parser,
        "--substrate-tie-ohms",
        help=(
            "resistance of the DC-reference tie each synthesized substrate "
            "net gets to ground under --parasitics (issue #3089). Default "
            "1e12: the substrate is only capacitively held, i.e. floating "
            "in transient analysis. A small value pins it; 0 is a hard tie "
            "(written as a 1 mohm resistor -- SPICE has no zero-ohm "
            "resistor). Must be >= 0. Reported as "
            "`parasitics.substrate_dc_tie.resistance_ohm`/`mode`. Requires "
            "--parasitics. See docs/cli/extract.md's 'Substrate tie value' "
            "section."
        ),
    )
    extract_parser.add_argument(
        "--resistance-path",
        dest="resistance_paths",
        action="append",
        nargs=3,
        default=None,
        metavar=("NET_ID", "FROM", "TO"),
        help=(
            "report the shortest SERIES path resistance between two emitted "
            "node IDs (`terminals[].leg_net` values) of one --distributed-rc "
            "ladder, selected by its `parasitics.nets[].net_id` (issue "
            "#2765). Repeatable; results land in `parasitics."
            "resistance_paths[]` with status ok/limit_exceeded/"
            "node_not_found/no_path. Not an effective two-port resistance "
            "(parallel paths are not combined) and not a physical-route "
            "resistance -- the ladder is the terminal-ordered approximation "
            "--distributed-rc builds. Requires --parasitics and "
            "--distributed-rc. See docs/cli/extract.md's "
            "'--resistance-path' section."
        ),
    )
    extract_parser.add_argument(
        "--resistance-path-max-nodes",
        dest="resistance_path_max_nodes",
        type=int,
        default=None,
        metavar="N",
        help=(
            "--resistance-path node cap (positive integer, default 10000): a "
            "selected net with more ladder nodes is answered "
            "`limit_exceeded` before any search. Requires --resistance-path."
        ),
    )
    extract_parser.add_argument(
        "--resistance-path-max-resistors",
        dest="resistance_path_max_resistors",
        type=int,
        default=None,
        metavar="N",
        help=(
            "--resistance-path resistor cap (positive integer, default "
            "10000): a selected net with more ladder segments is answered "
            "`limit_exceeded` before any search. Requires --resistance-path."
        ),
    )
    extract_parser.add_argument(
        "--parasitics-exclude-mom-cap-metal",
        dest="parasitics_exclude_mom_cap_metal",
        action="store_true",
        help=(
            "leave each recognised MoM capacitor's own drawn metal (inside its "
            "marker, on its MMIN..MMAX levels, on its two terminal nets) out of "
            "--parasitics R, ground C and coupling, for a device model that "
            "already covers it (issue #11794). Routing outside the marker is "
            "kept. IHP's cap_cmomf model carries no series R or substrate C, so "
            "nothing models them once excluded. Requires --parasitics; not "
            "combinable with --mom-net or --resistance-graph. Off by default: "
            "the metal is included and `warnings` says so. See "
            "docs/cli/extract.md's 'MoM capacitor metal under --parasitics'."
        ),
    )
    add_shared_arg(
        extract_parser,
        "--parasitic-variant",
        help=(
            "drop parasitic elements at injection time (issue #3056); "
            "repeatable and composable. One of drop-r:NET|* (short the "
            "net's star legs into its hub -- no series R), "
            "drop-r-body:NET|* (keep body/bulk terminals on the hub, "
            "signal terminals keep the star, issue #7317), "
            "drop-c-ground:NET|* (omit the net's ground C), or "
            "drop-c-coupling (omit every Ccc_* card). Requires "
            "--parasitics. Anything else is a usage error; a NET matching "
            "no net is reported in `warnings`. Off by default -- "
            "byte-identical to today's behavior. See docs/cli/extract.md's "
            "'--parasitic-variant' section."
        ),
    )
    add_shared_arg(
        extract_parser,
        "--mom-rlc-net",
        help=(
            "substitute a caller-supplied R/L/C for this one net's "
            "--parasitics Phase 1/2 lumped-RC ground model -- e.g. from a "
            "separate `klt mom` (Method-of-Moments, Epic #701) run against "
            "this net's real geometry (issue #988, Epic #709 Phase 3a). "
            "Requires --parasitics and at least one of "
            "--mom-rlc-resistance-ohm/--mom-rlc-capacitance-ff/"
            "--mom-rlc-inductance-nh. Unlike --mom-net (which drives its "
            "own internal solve), this command never calls `klt mom` "
            "itself -- the values are opaque caller input, applied "
            "verbatim. Mutually exclusive with --distributed-rc naming the "
            "same net. A name matching no net with ground-eligible "
            "parasitics geometry is an error (unlike --critical-net's "
            "tolerant `warnings` convention -- a caller-supplied measured "
            "value is expected to land somewhere). Off by default -- "
            "byte-identical to today's behavior. See docs/cli/extract.md's "
            "'--mom-rlc-net' section."
        ),
    )
    add_shared_arg(
        extract_parser,
        "--mom-rlc-resistance-ohm",
        help=(
            "the --mom-rlc-net net's substituted total series resistance, "
            "ohms; replaces its written SPICE `R` card(s)' total and its "
            "`parasitics.nets[].resistance_ohm`. Requires --mom-rlc-net."
        ),
    )
    add_shared_arg(
        extract_parser,
        "--mom-rlc-capacitance-ff",
        help=(
            "the --mom-rlc-net net's substituted total ground capacitance, "
            "femtofarads; replaces its written SPICE `C` card's value and "
            "its `parasitics.nets[].capacitance_ff`. Requires "
            "--mom-rlc-net."
        ),
    )
    add_shared_arg(
        extract_parser,
        "--mom-rlc-inductance-nh",
        help=(
            "add one series inductor (henries, in the written SPICE `L` "
            "card) between the --mom-rlc-net net's hub and its ground "
            "capacitor, nanohenries. Purely additive -- there is no "
            "inductance term in this command's default RC-only model to "
            "replace. Requires --mom-rlc-net."
        ),
    )
    extract_parser.add_argument(
        "--def-net-names",
        dest="def_net_names",
        action="store_true",
        help=(
            "name routed nets from the DEF net name KLayout's LEF/DEF reader "
            "recorded on their geometry as a GDS shape property (property 1, "
            "`LEFDEFReaderConfiguration.net_property_name`'s default) instead "
            "of from GDS text labels (issue #951, Epic #700 Phase 3). On a "
            "routed GDS from `klt place-and-route` this recovers the design's "
            "own net names (`_019_`, `req_msg[3]`) in place of KLayout's "
            "synthesized `$<id>` placeholders and pin-label-joined `A,X` "
            "names, which is what lets the emitted SPICE/SPEF line up with "
            "the netlist an STA tool has linked. Off by default -- property 1 "
            "carries no guaranteed meaning in a GDS that did not come from a "
            "LEF/DEF merge, so this is opt-in, and every other layout's "
            "output is byte-identical to today's. A run that opts in and "
            "finds no such property says so in `warnings`. See "
            "docs/cli/extract.md's '--def-net-names' section."
        ),
    )
    extract_parser.add_argument(
        "--def-net-connections",
        dest="def_net_connections",
        default=None,
        metavar="PATH",
        help=(
            "correlate --spef's `*D_NET` blocks against real cell-instance "
            "pins by parsing this routed DEF file's own `NETS` section "
            "(issue #961, Epic #700 Phase 3) -- emits `*I <inst>:<pin>` "
            "`*CONN` entries (in addition to any `*P` port entry) and wires "
            "each into the RC network with a zero-ohm connectivity leg from "
            "the net's own node, which is what lets a real OpenSTA "
            "`read_spef` session actually attach this net's parasitics to a "
            "design pin instead of discarding the whole `*D_NET` block as "
            "unconnected. A net name that appears more than once in the "
            "extraction (e.g. several un-strapped `VGND` islands) is "
            "skipped -- see docs/cli/extract.md's 'SPEF export' section. "
            "Requires --spef. Off by default -- byte-identical to today's "
            "behavior."
        ),
    )
    extract_parser.add_argument(
        "--net-names-from-lvs",
        dest="net_names_from_lvs",
        default=None,
        metavar="PATH",
        help=(
            "rename every net a `klt lvs` report's net_correspondence "
            "covers to its reference (schematic) name (issue #9334): PATH is "
            "a `klt lvs --format json` report whose status is 'match', "
            "produced from this same layout with the same net-naming "
            "options. Nets it does not cover keep their names. Fail-closed: "
            "a report that does not describe this extraction (an unknown "
            "layout net, one reference name for two nets, a non-match "
            "verdict) is an error with a documented code, never a partial "
            "rename. Nets that share a name (sibling sub-circuit copies) "
            "cannot be told apart and are refused. Off by default -- "
            "byte-identical to today's behavior. See docs/cli/extract.md's "
            "'--net-names-from-lvs' section."
        ),
    )
    add_shared_arg(
        extract_parser,
        "--top-cell-pins",
        help=(
            "promote only labels drawn directly in the top cell to top-level "
            "pins. Extraction is flat, so by default every named net becomes a "
            "pin -- including nets named only by a label inside an instanced "
            "sub-cell, which are internal nodes once instanced (issue #291). "
            "With this flag such below-top labels keep their net name but stay "
            "internal. A warning naming any below-top label promotion is "
            "emitted either way. See docs/cli/extract.md."
        ),
    )
    add_shared_arg(
        extract_parser,
        "--pins",
        help=(
            "comma-separated declared pin set (e.g. 'A,B,VDD,VSS'), issue "
            "#514. Orthogonal to --top-cell-pins (a per-cell filter): this "
            "is per-net -- a promoted net matches this set when any one of "
            "its comma-joined component labels is in it (issue #1687, not "
            "a whole-string match), and every net that matches none of its "
            "labels keeps its name but is demoted to an internal node, "
            "instead of being promoted to a top-level pin. Use this to "
            "name an internal node of a lumped schematic device (e.g. one "
            "tap of a metal-option ladder) for documentation without "
            "blocking `klt lvs`'s options.combine_devices from folding the "
            "series chain. Off by default -- every named net still "
            "promotes to a pin, byte-identical to today's behavior. See "
            "docs/cli/extract.md."
        ),
    )
    add_shared_arg(
        extract_parser,
        "--def-pins",
        help=(
            "derive the declared pin set automatically from this routed "
            "DEF file's own PINS section (issue #1390), instead of "
            "requiring --pins to be hand-derived. The automatic counterpart "
            "to --top-cell-pins for a `klt place-and-route`-produced "
            "(DEF->GDS-merged) layout: that merge flattens the whole "
            "design into the top cell, so --top-cell-pins's below-top-label "
            "heuristic cannot tell a genuine top-level port from an "
            "internal DEF NETS connection point (both land 'in the top "
            "cell'). Reuses --pins' own per-net, any-component-label "
            "reconciliation (issue #1687), with the DEF's own PINS section "
            "as the declared set instead of a hand-derived --pins list. "
            "Without it (and without --pins), whether OpenSTA attaches the "
            "SPEF's nets is layout-dependent, not a stable signature -- "
            "assert on the --def-net-connections warning instead. "
            "Off by default -- byte-identical to today's behavior. See "
            "docs/cli/extract.md's 'DEF-derived declared pins' section."
        ),
    )
    add_shared_arg(
        extract_parser,
        "--rename-declared-pins",
        help=(
            "rename each surviving promoted pin net to its declared name "
            "(issue #2854): a net whose comma-joined component labels "
            "contain exactly one --pins/--def-pins name is renamed to it, "
            "so the written .SUBCKT header and nets[] carry the declared "
            "name (e.g. 'vss') instead of KLayout's joined multi-label "
            "form (e.g. 'VGND|g_vss_m1|vss') -- which is what lets `klt "
            "lvs`'s options.anchor_top_level_pins pair it with a "
            "same-named reference pin. A net matching 2+ declared names is "
            "reported (a short between interface pins), never renamed; a "
            "rename colliding with an existing net name is skipped and "
            "reported. Every rename is disclosed in a warnings entry and "
            "the additive pin_renames response field. Requires --pins or "
            "--def-pins. Off by default -- byte-identical to today's "
            "behavior. See docs/cli/extract.md's 'Renaming promoted pins "
            "to their declared name' section."
        ),
    )
