"""Argument registration for the ``klt yield*`` CLI verbs."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from .. import (
    yield_campaign_cmd,
    yield_cmd,
    yield_samples_cmd,
    yield_sensitivity_cmd,
    yield_threshold_cmd,
)


def add_yield_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``yield`` verb for Monte Carlo yield estimation.

    Turns a Monte Carlo sample set and its spec limits into a yield
    estimate that always carries its confidence interval, Cpk/sigma-to-spec,
    and a sample-size verdict (issue #816, Phase 1a of the statistical/
    yield epic #710). Requires the klt_yield_native Rust extension -- see
    docs/cli/yield.md#building-the-native-extension.
    """
    yield_parser = subparsers.add_parser(
        "yield",
        help=(
            "Monte Carlo sample set + spec limits -> yield estimate with CIs "
            "(needs the klt-yield-native extension)"
        ),
        description=(
            "Turn a Monte Carlo sample set and its spec limits into a yield "
            "estimate that always carries its confidence interval, "
            "Cpk/sigma-to-spec, and a sample-size verdict -- issue #816, "
            "Phase 1a of the statistical/yield epic #710. A `klt sim` Monte "
            "Carlo report is consumed directly (no intermediate format). "
            "The tool never emits a bare point estimate: a request that "
            "could only produce one -- a single sample, a confidence level "
            "of 0 or 1, a measurement with no limits -- is an error, not a "
            "warning. Statistics run in the klt_yield_native Rust "
            "extension (native/yield/). Install it with the extra: "
            "`pip install 'klayout-tools[yield]'` pulls the prebuilt "
            "`klt-yield-native` wheel (Linux x86_64, macOS arm64); other "
            "platforms need a repo checkout plus a Rust toolchain. See "
            "docs/cli/yield.md#building-the-native-extension for the "
            "input/output schema and install/build options."
        ),
    )
    # `samples` and `--check` are one input slot (issue #10807): argparse
    # refuses them together, and `yield_cmd.run` reports "one of them is
    # required" through the error envelope.
    yield_inputs = yield_parser.add_mutually_exclusive_group()
    yield_inputs.add_argument(
        "samples",
        nargs="?",
        default=None,
        help=(
            "path to a `klt sim --format json` Monte Carlo report, or a "
            "sample-set document ({'measurements': [{'name', 'samples', "
            "'limits'}, ...]}) -- auto-detected; see docs/cli/yield.md. "
            "Required unless --check is given"
        ),
    )
    yield_inputs.add_argument(
        "--check",
        dest="check",
        metavar="REPORT",
        default=None,
        help=(
            "instead of analysing, re-verify a finished 'klt yield --format "
            "json' report (REPORT): re-hash the samples file and --limits "
            "file it names and compare each with the sha256 digest it "
            "recorded (issue #10807). No statistics run, so no native "
            "extension, PDK or network; nothing is written. A relative "
            "recorded path resolves from the working directory. Exit 0 "
            "match, 3 drifted (an input edited or missing, or a report "
            "written before the digests existed), 1 unreadable report. See "
            "docs/cli/yield.md, '--check'"
        ),
    )
    yield_parser.add_argument(
        "--limits",
        default=None,
        help=(
            "path to a spec-limits file supplying (or overriding) each "
            "measurement's min/max/target_yield, plus optional run-level "
            "confidence/target_ci_halfwidth/min_samples defaults. Required "
            "when the sample document carries no limits of its own"
        ),
    )
    yield_parser.add_argument(
        "--confidence",
        type=float,
        default=None,
        help=(
            "two-sided confidence level for every reported interval, "
            "strictly between 0 and 1 (default: 0.95). A value of 1 admits "
            "no finite interval and is rejected"
        ),
    )
    yield_parser.add_argument(
        "--target-ci-halfwidth",
        dest="target_ci_halfwidth",
        type=float,
        default=None,
        help=(
            "half-width, in absolute yield, the sample-size verdict is "
            "measured against (default: 0.01, i.e. +/-1 percentage point)"
        ),
    )
    yield_parser.add_argument(
        "--min-samples",
        dest="min_samples",
        type=int,
        default=None,
        help=(
            "minimum usable samples per measurement (default and hard "
            "floor: 2 -- below that no confidence interval exists)"
        ),
    )
    yield_parser.add_argument(
        "--measurement",
        action="append",
        default=None,
        metavar="NAME",
        help=(
            "restrict the analysis to this measurement; repeatable, and "
            "comma-separated names are accepted. A named measurement with "
            "no spec limits is an error rather than a silent skip"
        ),
    )
    _add_format_arg(yield_parser)
    yield_parser.set_defaults(func=yield_cmd.run)


def add_yield_samples_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``yield-samples`` verb (issue #2563).

    Derives a `klt yield` sample-set document from two `klt sim` Monte Carlo
    reports -- the nominal campaign and a seeded known-bad variant that
    becomes each measurement's ``negative_control`` -- so a negative control
    can be graded without hand-editing a committed sim response. Pure JSON
    transformation; needs no native extension.
    """
    parser = subparsers.add_parser(
        "yield-samples",
        help=(
            "two `klt sim` MC reports (nominal + known-bad) -> a `klt yield` "
            "sample-set document carrying a negative control"
        ),
        description=(
            "Derive a `klt yield` sample-set document from two unedited `klt "
            "sim --format json` Monte Carlo reports: the nominal campaign and a "
            "seeded known-bad variant whose draw becomes each matched "
            "measurement's negative_control (issue #2563). Both reports are "
            "read with `klt yield`'s own sim-report reader; measurements match "
            "by exact name and unit; the control is graded against the nominal "
            "limits. The --format json output is the sample-set document "
            "itself (plus schema_version and a `derivation` block recording "
            "both source paths and SHA-256 hashes) -- redirect it to a file "
            "and pass that to `klt yield`. Does not run simulations or grade "
            "yield. See docs/cli/yield.md's 'Deriving a sample set from two "
            "`klt sim` reports'."
        ),
    )
    parser.add_argument(
        "nominal",
        help=(
            "path to the nominal campaign's `klt sim --format json` Monte Carlo report"
        ),
    )
    parser.add_argument(
        "--negative-control",
        dest="negative_control",
        required=True,
        metavar="REPORT",
        help=(
            "path to the seeded known-bad variant's own `klt sim --format "
            "json` Monte Carlo report; its draw becomes each matched "
            "measurement's negative_control"
        ),
    )
    parser.add_argument(
        "--description",
        default=None,
        help=(
            "optional description of the deliberate defect, recorded as every "
            "derived negative_control's description"
        ),
    )
    parser.add_argument(
        "--measurement",
        action="append",
        default=None,
        metavar="NAME",
        help=(
            "derive only this nominal measurement; repeatable, and "
            "comma-separated names are accepted (default: every measurement "
            "in the nominal report's rollup)"
        ),
    )
    _add_format_arg(parser)
    parser.set_defaults(func=yield_samples_cmd.run)


def add_yield_threshold_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``yield-threshold`` verb (issue #2976).

    Probit fit of a binary outcome against a swept stimulus: the threshold
    distribution of a comparator/latch/trip point. Pure Python; needs no
    native extension.
    """
    parser = subparsers.add_parser(
        "yield-threshold",
        help=(
            "per-sample (stimulus, binary outcome) records -> probit threshold "
            "mean/sigma with profile-likelihood CIs, per corner"
        ),
        description=(
            "Fit P(decided high | stimulus) = Phi((stimulus - mu) / sigma) to "
            "per-sample binary outcomes, per corner (issue #2976): the "
            "input-referred offset of a comparator, latch or trip point is never "
            "observed directly, only through which way each sample decided. "
            "Reports mu/sigma with profile-likelihood confidence intervals, "
            "per-stimulus proportions with Clopper-Pearson intervals, a "
            "chi-square goodness of fit and, with --target-error-rate, the "
            "stimulus at that error rate (flagged extrapolated beyond what the "
            "sample count resolves). Degenerate data (one outcome, separation, "
            "fewer than 2 stimulus levels) yields null estimates and a "
            "fit.status, never a fabricated sigma. See docs/cli/yield-threshold.md."
        ),
    )
    parser.add_argument(
        "records",
        help=(
            'path to the records JSON document: {"corners": [{"name", '
            '"records": [{"stimulus", "outcome"}]}]} or a flat '
            '{"records": [...]} with an optional per-record "corner"'
        ),
    )
    parser.add_argument(
        "--confidence",
        type=float,
        default=0.95,
        help="two-sided confidence level for every interval (default: 0.95)",
    )
    parser.add_argument(
        "--target-error-rate",
        dest="target_error_rate",
        type=float,
        default=None,
        metavar="RATE",
        help=(
            "also report the stimulus at which the wrong-decision rate reaches "
            "RATE (0 < RATE < 0.5), flagged extrapolated when RATE is below "
            "what the sample count resolves"
        ),
    )
    parser.add_argument(
        "--threshold",
        type=float,
        default=None,
        help=(
            "derive each record's outcome from its numeric `value` against "
            "this threshold instead of reading a given `outcome`"
        ),
    )
    parser.add_argument(
        "--outcome-when",
        dest="outcome_when",
        choices=["above", "below"],
        default="above",
        help="with --threshold: decided high when value is above (default) or below it",
    )
    _add_format_arg(parser)
    parser.set_defaults(func=yield_threshold_cmd.run)


def add_yield_campaign_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``yield-campaign`` verb for launching Monte Carlo yield campaigns.

    Launches and manages a Monte Carlo yield campaign directly from a spec,
    dispatching via `klt sim`'s own --backend/--hosts sharding and
    analysing the result with `klt yield`'s unmodified Phase 1 pipeline
    (issue #906, Phase 2a of epic #710). See docs/cli/yield.md's 'Campaign
    orchestration' section.
    """
    yield_campaign_parser = subparsers.add_parser(
        "yield-campaign",
        help=(
            "launch + analyse a Monte Carlo yield campaign from a spec "
            "(needs the klt-yield-native extension)"
        ),
        description=(
            "Launch and manage a Monte Carlo yield campaign directly, "
            "rather than requiring a pre-run `klt sim` report -- issue #906, "
            "Phase 2a of the statistical/yield epic #710. A campaign spec is "
            "a `klt sim` request document with a mandatory `monte_carlo` "
            "block; seeds are derived deterministically when omitted so the "
            "same spec re-run reproduces the same sample set, dispatch "
            "reuses `klt sim`'s own `--backend`/`--hosts` (Epic #375's "
            "shard/merge engine, including a real EC2 fleet for `backend: "
            '"remote"` + `hosts > 1`), and the resulting `klt sim` report '
            "is analysed by `klt yield`'s own unmodified Phase 1 pipeline -- "
            "see docs/cli/yield.md's 'Campaign orchestration' section. "
            "That pipeline requires the klt_yield_native Rust extension "
            "(install it with `pip install 'klayout-tools[yield]'`, as for "
            "`klt yield`) -- see "
            "docs/cli/yield.md#building-the-native-extension."
        ),
    )
    yield_campaign_parser.add_argument(
        "spec", help="path to a campaign spec JSON file; see docs/cli/yield.md"
    )
    yield_campaign_parser.add_argument(
        "-o",
        "--out-dir",
        dest="out_dir",
        default=None,
        help=(
            "directory to write the dispatched `klt sim` request, its "
            "report, and artifacts into (default: a `.klt/yield-campaign/` "
            "directory next to the spec file)"
        ),
    )
    yield_campaign_parser.add_argument(
        "--backend",
        default=None,
        help=(
            "execution backend for the campaign's `klt sim` dispatch "
            "(default: local, or the spec's own `backend` field); see "
            "docs/cli/sim.md"
        ),
    )
    yield_campaign_parser.add_argument(
        "--hosts",
        dest="hosts",
        type=int,
        default=None,
        help=(
            "shard the campaign's corner/Monte-Carlo-sample grid across "
            "this many hosts (default: 1, or the spec's own `remote.hosts` "
            "field); see docs/cli/sim.md's 'Fleet sharding' section"
        ),
    )
    yield_campaign_parser.add_argument(
        "--seed",
        type=int,
        default=None,
        help=(
            "override the campaign's Monte Carlo seed (default: the spec's "
            "own `monte_carlo.seed`, or one derived deterministically from "
            "the spec's own content)"
        ),
    )
    yield_campaign_parser.add_argument(
        "--confidence",
        type=float,
        default=None,
        help=(
            "two-sided confidence level for every reported interval, "
            "strictly between 0 and 1 (default: 0.95, or the spec's own "
            "'confidence' field)"
        ),
    )
    yield_campaign_parser.add_argument(
        "--target-ci-halfwidth",
        dest="target_ci_halfwidth",
        type=float,
        default=None,
        help=(
            "half-width, in absolute yield, the sample-size verdict is "
            "measured against (default: 0.01, or the spec's own "
            "'target_ci_halfwidth' field)"
        ),
    )
    yield_campaign_parser.add_argument(
        "--min-samples",
        dest="min_samples",
        type=int,
        default=None,
        help=(
            "minimum usable samples per measurement (default: 2, or the "
            "spec's own 'min_samples' field)"
        ),
    )
    yield_campaign_parser.add_argument(
        "--measurement",
        action="append",
        default=None,
        metavar="NAME",
        help=(
            "restrict the analysis to this measurement; repeatable, and "
            "comma-separated names are accepted"
        ),
    )
    _add_format_arg(yield_campaign_parser)
    yield_campaign_parser.set_defaults(func=yield_campaign_cmd.run)


def add_yield_sensitivity_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register the ``yield-sensitivity`` verb for parameter contribution ranking.

    Ranks a completed Monte Carlo campaign's device/process parameters by
    their contribution to an output metric's variance (issue #923, Phase 3
    of the statistical/yield epic #710). See docs/cli/yield-sensitivity.md.
    """
    yield_sensitivity_parser = subparsers.add_parser(
        "yield-sensitivity",
        help=(
            "campaign parameter draws + output values -> ranked "
            "contribution to the spread (needs the klt-yield-native extension)"
        ),
        description=(
            "Rank a completed Monte Carlo campaign's device/process "
            "parameters by their contribution to an output metric's "
            "variance -- issue #923, Phase 3 of the statistical/yield epic "
            "#710. Reads a sensitivity sample document (per-sample "
            "parameter draws paired with the resulting output value; see "
            "docs/cli/yield-sensitivity.md's 'Input' section), and emits a "
            "ranked list of parameters with a stated contribution metric "
            "(a standardized regression coefficient when the sample count "
            "supports it, else a Pearson-correlation fallback -- never a "
            "full Sobol/variance-based decomposition, a deliberate "
            "simplification the report itself states). A distinct "
            "top-level verb from `klt yield`, mirroring `klt "
            "yield-campaign`/`klt gen-compose`'s own precedent for a "
            "second analysis mode of existing data. Statistics run in the "
            "klt_yield_native Rust extension (native/yield/, the same "
            "crate `klt yield` uses, installed the same way: `pip install "
            "'klayout-tools[yield]'` for the prebuilt wheel on Linux "
            "x86_64 / macOS arm64, else build from a checkout -- see "
            "docs/cli/yield.md#building-the-native-extension)."
        ),
    )
    yield_sensitivity_parser.add_argument(
        "samples",
        help=(
            "path to a sensitivity sample document ({'measurements': "
            "[{'name', 'samples': [{'parameters': {name: value, ...}, "
            "'output': value}, ...]}, ...]}) -- see "
            "docs/cli/yield-sensitivity.md"
        ),
    )
    yield_sensitivity_parser.add_argument(
        "--measurement",
        action="append",
        default=None,
        metavar="NAME",
        help=(
            "restrict the analysis to this measurement; repeatable, and "
            "comma-separated names are accepted. A named measurement "
            "absent from the document is an error rather than a silent skip"
        ),
    )
    _add_format_arg(yield_sensitivity_parser)
    yield_sensitivity_parser.set_defaults(func=yield_sensitivity_cmd.run)
