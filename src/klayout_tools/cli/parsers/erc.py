"""Argument registration for ``klt erc``."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from .. import erc_cmd


def add_erc_parser(
    subparsers: argparse._SubParsersAction,
    _deck_names_str: Callable[[], str],
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``erc`` verb: connectivity model + antenna-ratio verdict."""
    erc_parser = subparsers.add_parser(
        "erc",
        help=(
            "build a per-gate layer-by-layer connectivity model and "
            "antenna-ratio verdict (antenna/ERC signoff)"
        ),
        description=(
            "Build the klt erc layer-by-layer connectivity model (issue "
            "#859, Phase 1a) and the per-gate antenna-ratio verdict (issue "
            "#860, Phase 1b) of the antenna + ERC signoff epic #713. For "
            "every net whose geometry includes the declared gate-role "
            "layer, accumulate that net's connected conductor area at each "
            "fabrication step (the spec's stackup order), and, when --pdk "
            "is given, compare each level's cumulative-area/gate-area "
            "ratio against that PDK's real antenna-ratio limit. Also "
            "reports the ERC finding list (issue #861, Phase 1c) and, for "
            "every antenna violation, a diode-insertion/layer-jumping "
            "remedy naming the specific net and layer (issue #908, "
            "Phase 3). See docs/cli/erc.md for the spec-file schema and "
            "the JSON contract."
        ),
    )
    erc_input_group = erc_parser.add_mutually_exclusive_group()
    erc_input_group.add_argument(
        "file",
        nargs="?",
        help=("path to the routed GDSII or OASIS layout for an ERC run"),
    )
    erc_parser.add_argument(
        "spec",
        nargs="?",
        help=(
            "path to a JSON spec file: a 'stackup' array (>= 2 entries) "
            "mapping GDS layer/datatype pairs to fabrication-order "
            'conductor roles -- stackup[0] sets "role": "gate" -- and '
            "an optional 'vias' array -- see docs/cli/erc.md's 'Spec file' "
            "section. Required for an ERC run"
        ),
    )
    erc_parser.add_argument(
        "--top",
        help=(
            "top cell to analyse when the stream has more than one "
            "(required in that case -- klt erc operates on exactly one "
            "top cell, unlike klt layers' default of summing across all)"
        ),
    )
    erc_parser.add_argument(
        "--pdk",
        help=(
            "PDK antenna-ratio limit table to check each level's "
            "antenna_ratio against (currently: sky130, ihp-sg13g2, "
            "ihp-sg13cmos5l, gf180mcu). "
            "Only roles the table names are graded: a role it has no limit "
            "for (e.g. sky130 met3 and above) stays 'unchecked' unless the "
            "spec's antenna_limits array supplies one -- see docs/cli/erc.md, "
            "'Sky130 antenna-ratio limits' and 'Caller-supplied antenna "
            "limits'. ihp-sg13g2 also credits connected protection "
            "diffusion (gates[].antenna_diode), and gf180mcu connected "
            "diode and well area (levels[].diode_credit). "
            "Optional -- omit to still report every level's "
            "antenna_ratio, graded only where a spec antenna_limits entry "
            "applies and 'unchecked' everywhere else (status 'not_checked', "
            "exit 4, when nothing is graded and erc_findings is empty; any "
            "finding gives 'violations' (exit 3)). Not validated by argparse "
            "-- an unknown name exits 1 with a clean error, per "
            "docs/cli/erc.md's exit-code contract, rather than argparse's "
            "usage-error exit 2."
        ),
    )
    erc_parser.add_argument(
        "--deck",
        help=(
            "curated extraction deck (currently: "
            f"{_deck_names_str()}) whose own device-body marker "
            "declarations (poly resistors, MiM/MOM caps) are auto-"
            "detected and carved out of the matching 'stackup'/'vias' "
            "role wherever a marker's conducting-body layer equals that "
            "role's own layer exactly -- the deck-driven alternative to "
            "hand-transcribing a 'devices[]' entry (issue #2183). "
            "Independent of --pdk (which selects only the antenna-ratio "
            "limit table) -- needs no PDK install, the same curated "
            "registry 'klt extract --deck'/'klt lvs --deck' resolve. An "
            "explicit 'devices[]' entry for a role still wins over this "
            "deck's own detection for that role. Optional -- omitted, no "
            "auto-detection is attempted and every output is byte-"
            "identical to a run before this flag existed. Not validated "
            "by argparse -- an unknown name exits 1 with a clean error, "
            "per docs/cli/erc.md's exit-code contract, rather than "
            "argparse's usage-error exit 2."
        ),
    )
    erc_parser.add_argument(
        "--findings-only",
        action="store_true",
        help=(
            "report the erc_findings half only, skipping the per-gate "
            "per-level antenna accumulation that dominates runtime on a "
            "dense layout (issue #2219). Every ERC finding is identical "
            "to a full run -- including erc.floating_gate, whose predicate "
            "is evaluated directly off the connectivity graph -- while "
            "gates[].levels[]'s accumulated areas/ratios come back null, "
            "every antenna verdict 'unchecked', with every level in "
            "coverage.skipped for reason 'findings_only'. No antenna level "
            "is graded, so status is 'not_checked' (exit 4) only when "
            "erc_findings is empty -- any finding gives 'violations' (exit "
            "3). Gate on erc_status, as any --pdk-less run already must. "
            "Mutually exclusive with --pdk (a limit table with nothing to "
            "grade) -- passing both exits 1."
        ),
    )
    erc_parser.add_argument(
        "--antenna-only",
        action="store_true",
        help=(
            "report the antenna half only, the mirror of --findings-only "
            "(issue #12120): no tie extraction, substrate pass or "
            "net-connectivity findings, and no other erc_findings rule "
            "(erc.floating_gate, keepouts, rail_bindings) either. gates[] and "
            "the antenna coverage are identical to a full run; nets[] and "
            "devices[] still shape the graph and the supply-net exemption. "
            "status and the exit code report the antenna verdict alone, so a "
            "tie or net defect does not change them. The skipped work is "
            "listed in erc_coverage.skipped (reason 'antenna_only'), "
            "erc_status is 'not_checked', the report carries antenna_only: "
            "true, and klt signoff does not count it as a passing erc run. "
            "Mutually exclusive with --findings-only (exit 1)."
        ),
    )
    erc_parser.add_argument(
        "--omit-antenna-tables",
        action="store_true",
        help=(
            "shrink the report so a dense layout's output is small enough "
            "to commit verbatim (issue #3011). Sets antenna_tables_omitted: "
            "true; every verdict, erc_findings, coverage and the exit code "
            "are identical to the same run without it. With --findings-only, "
            "or without --pdk when no antenna level is graded (issue #4385), "
            "gates becomes [] and the antenna coverage collapses to one "
            "aggregate entry per category. With --pdk (issue #10216), gates "
            "keeps only the gates that did not pass or pass_partial -- "
            "violate, unchecked and exempt rows, verbatim -- and a new "
            "antenna_summary object counts the rest per verdict and per "
            "stackup level; gate_count keeps the real count. Without --pdk, "
            "spec antenna_limits that grade a level exit 1, so a real "
            "verdict is never dropped."
        ),
    )
    erc_parser.add_argument(
        "--compact",
        action="store_true",
        help=(
            "with --findings-only, replace the per-gate gates[] rows, the "
            "per-(gate, level) coverage.skipped 'findings_only' records and "
            "the per-gate erc.floating_gate checked ids with one aggregate "
            "record each plus a top-level 'compact' counts block "
            "(issue #2965). gates stays a list (empty); nets, erc_findings, "
            "erc_status and the tie entries of erc_coverage are unchanged. "
            "Requires --findings-only -- passing it alone exits 1. Omitted, "
            "output is byte-identical."
        ),
    )
    erc_parser.add_argument(
        "-o",
        "--output",
        metavar="PATH",
        help="also write the full ERC report as JSON (gzip for .gz) on a layout run",
    )
    erc_input_group.add_argument(
        "--check",
        metavar="REPORT",
        help=(
            "verify a previously committed 'klt erc --format json' report "
            "(REPORT). Mutually exclusive with the positional 'file'/'spec' "
            "arguments. Cheap mode (default): "
            "re-hash REPORT's layout and spec (and --deck source, when one "
            "was used) and compare against the recorded "
            "provenance.input/spec/deck content_hash values, no ERC re-run. "
            "Combine with --rerun for full mode. Exits 0 if still "
            "consistent, 3 if drifted -- see docs/cli/erc.md, "
            "'--check / --rerun'"
        ),
    )
    erc_parser.add_argument(
        "--layout",
        metavar="PATH",
        help=(
            "with --check only, hash PATH in place of the recorded layout, "
            "e.g. for a git-ignored layout with scope 'external'. The spec "
            "and deck checks still apply. Cannot be used with --rerun"
        ),
    )
    erc_input_group.add_argument(
        "--pnr-response",
        metavar="RUN",
        help=(
            "generate a supply spec from a routed place-and-route response "
            "(sky130hd, gf180mcu, IHP SG13 or ASAP7 RVT standard cells)"
        ),
    )
    erc_input_group.add_argument(
        "--validate-spec",
        metavar="SPEC",
        help=(
            "validate the JSON spec file SPEC (schema, unknown keys, and "
            "cross-references such as ties[].connect_to, vias[].between, "
            "nets[].same_net_as and devices[].on) without reading any "
            "layout and without producing a verdict (issue #4034). Exits 0 "
            "with status 'valid', or 1 with the usual field-path error. "
            "Mutually exclusive with 'file' and --check; the layout-only "
            "flags (--output, --top, --pdk, --deck, --findings-only, "
            "--antenna-only, --omit-antenna-tables, --compact, --rerun, "
            "--progress) are rejected"
        ),
    )
    erc_parser.add_argument(
        "--rerun",
        action="store_true",
        help=(
            "full mode for --check (issue #3060): re-run ERC from REPORT's "
            "echoed file/spec/pdk/findings_only/antenna_only (and "
            "provenance.deck) and "
            "diff verdict-bearing fields against the committed report, "
            "excluding provenance.klt_version/klayout_version/pdk.version. "
            "--top is not echoed in the report, so it is not replayed. "
            "Requires --check; a clean error (exit 1) otherwise"
        ),
    )
    erc_parser.add_argument(
        "--progress",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=(
            "write stage start/finish lines and a periodic heartbeat to "
            "stderr (stdout stays the pure response). Default: heartbeat "
            "lines only (every 30s of a long stage) when stderr is not a "
            "TTY, nothing on a TTY; --no-progress forces off. Ignored with "
            "--check"
        ),
    )
    _add_format_arg(erc_parser)
    erc_parser.set_defaults(func=erc_cmd.run)
