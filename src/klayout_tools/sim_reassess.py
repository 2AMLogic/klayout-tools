"""``klt sim-reassess``: re-grade an archived ``klt sim`` report offline after a
measurement's ``on_unreached`` policy changed (issue #11395).

After a costly ngspice campaign an operator may decide that a ``.meas`` target
the completed analysis never reached should have been graded
``on_unreached: "null"`` (#3108) rather than ``error``. The archive already
holds the observations *and* the evidence the live eligibility check reads
-- with ``options.keep_artifacts`` each corner keeps its ``ngspice.log`` --
so the campaign need not run again. This reads the archived report, the
request that produced it and the names of the top-level ``spice`` cards to
re-grade, and returns a **derived report**: the source report with the
confirmed misses re-graded ``not_reached`` and every aggregate the source
carried (per-measurement rollup, coverage, corner counts, ``metrics``,
``diagnostic_counts``, ``not_reached``) recomputed by the helpers
:func:`klayout_tools.sim.run_sim` itself uses, plus an additive ``reassess``
block naming the source, the applied policy and each candidate's outcome.

Nothing is simulated: no solver, no fleet job, no PDK. The source report and
its artifacts are never written. The scope is the scalar ngspice request and
the opt-in direction; step-scoped cards, Xyce, Monte Carlo statistics, a
cross-corner ``derive`` entry and reversing a prior opt-in are refused by
name rather than graded approximately.

The per-corner re-grade is :mod:`klayout_tools.sim_reassess_corner`; see
``docs/cli/sim-reassess.md``.
"""

from __future__ import annotations

import copy
import gzip
import hashlib
import json
import os
from typing import Any

from . import env_provenance, env_provenance_repo, sim_derive, sim_report_rollup
from ._jsongz import GZIP_MAGIC, READ_ERRORS
from .sim_errors import SimError
from .sim_meas_lint import _meas_at_lint
from .sim_reassess_corner import REGRADED, RETAINED, regrade_corner
from .sim_reassess_evidence import declared_cards

#: ``schema_version`` of the additive ``reassess`` block.
SCHEMA_VERSION = 1

#: The one policy change this operation applies, per named card.
POLICY = "null"

#: Source-report counters echoed beside its ``status`` in ``source_report``.
_SOURCE_COUNTERS = ("status", "passed", "failed", "errored", "inconclusive")

#: What reading, decompressing and parsing one report can raise.
_LOAD_ERRORS: tuple[type[Exception], ...] = (*READ_ERRORS, ValueError, RecursionError)


def reassess_report(
    request_path: str, report_path: str, names: list[str]
) -> dict[str, Any]:
    """The derived report of ``report_path`` re-graded under
    ``on_unreached: "null"`` for ``names``.

    Raises :class:`SimError` -- never a partial grade -- when the request does
    not correspond to the report (another engine, another measurement list, a
    selected name missing from either), when the scope is outside what the
    archive can evidence, or when an input cannot be read. Candidates whose
    retained evidence is missing or inconclusive keep their archived grade
    and say why in ``reassess.candidates[]``. Never writes to either input.
    """
    analysis, specs, fail_on_diagnostic = _resolve_request(request_path)
    selected = _select(specs, names)
    source, content_hash = _read_report(report_path)
    _check_report(source, report_path)
    _check_identity(specs, source["measurements"], selected)

    report = copy.deepcopy(source)
    rows = []
    cards = declared_cards(specs)
    lint = _meas_at_lint(analysis, specs)
    for corner in report["corners"]:
        rows.extend(
            regrade_corner(
                corner,
                specs,
                selected,
                analysis_kind=str(analysis["kind"]),
                lint=lint,
                cards=cards,
                fail_on_diagnostic=fail_on_diagnostic,
                log_root=os.path.dirname(os.path.abspath(report_path)),
            )
        )
    _rollup(report, source, specs, selected)
    report["reassess"] = _block(
        request_path, report_path, report, source, content_hash, specs, selected, rows
    )
    return report


# --------------------------------------------------------------------------- #
# Inputs
# --------------------------------------------------------------------------- #


def _resolve_request(
    request_path: str,
) -> tuple[dict[str, Any], list[dict[str, Any]], tuple[str, ...]]:
    """``(analysis, measurements_spec, fail_on_diagnostic)`` of the request,
    resolved the way :func:`klayout_tools.sim.run_sim` resolves it, after the
    scope refusals."""
    from . import sim, sim_commands

    request = sim.load_request(request_path)
    if sim_commands.COMMANDS_FIELD in request or "decks" in request:
        raise SimError(
            "klt sim-reassess takes a corner request (netlist + analysis): "
            "deck-list and command-list requests carry no .meas policy"
        )
    if request.get("analysis_steps") is not None:
        raise SimError(
            "an analysis_steps[] request is not supported: step-scoped .meas "
            "cards (analysis_steps[].measurements[]) are outside klt sim-reassess"
        )
    if request.get("monte_carlo") is not None:
        raise SimError(
            "a monte_carlo request is not supported: klt sim-reassess re-grades "
            "a deterministic corner grid and does not re-derive sample statistics"
        )
    if request.get("engine", "ngspice") != "ngspice":
        raise SimError(
            "klt sim-reassess reads ngspice .meas evidence only: engine "
            f"{request.get('engine')!r} is not supported"
        )
    analysis, specs = sim._resolve_analysis_and_measurements(request)
    if any(sim_derive.is_derive(spec) for spec in specs):
        raise SimError(
            "a request with a 'derive' measurement is not supported: the "
            "cross-corner figure is not re-derived offline"
        )
    options = request.get("options") or {}
    sim._resolve_plausible_ranges(specs, options)
    return (
        analysis,
        specs,
        sim._validate_fail_on_diagnostic(options.get("fail_on_diagnostic")),
    )


def _select(specs: list[dict[str, Any]], names: list[str]) -> list[str]:
    """The selected names, validated against the request: each names one
    top-level ``spice`` card (names that differ only by case are already
    refused by the request's own validation, as ngspice folds them)."""
    seen = set()
    declared = ", ".join(str(s["name"]) for s in specs) or "none"
    for name in names:
        if name in seen:
            raise SimError(f"--on-unreached-null names measurement {name!r} twice")
        seen.add(name)
        cards = [spec for spec in specs if spec["name"] == name]
        if not cards:
            raise SimError(
                f"--on-unreached-null names {name!r}, which is not a measurement "
                f"of this request (it declares: {declared})"
            )
        if cards[0].get("spice") is None:
            raise SimError(
                f"--on-unreached-null names {name!r}, which is not a .meas card: "
                "on_unreached applies to a spice measurement only"
            )
    return list(names)


def _read_report(path: str) -> tuple[dict[str, Any], str]:
    """``(document, content_hash)`` of the archived report, plain or gzipped;
    the bytes are read once so the hash names exactly what was re-graded."""
    try:
        with open(path, "rb") as handle:
            raw = handle.read()
    except FileNotFoundError:
        raise SimError(f"file not found: {path}") from None
    except OSError as exc:
        raise SimError(f"could not read report '{path}': {exc.strerror}") from exc
    try:
        data = gzip.decompress(raw) if raw.startswith(GZIP_MAGIC) else raw
        doc = json.loads(data)
    except _LOAD_ERRORS as exc:
        raise SimError(f"report '{path}' is not valid JSON: {exc}") from exc
    if not isinstance(doc, dict):
        raise SimError(f"report must be a JSON object: {path}")
    return doc, "sha256:" + hashlib.sha256(raw).hexdigest()


def _check_report(report: dict[str, Any], path: str) -> None:
    """The report is a scalar ngspice corner sweep the archive can evidence."""
    if report.get("mode") is not None:
        raise SimError(
            f"report '{path}' is a mode {report['mode']!r} document, not a klt sim "
            "corner-sweep report"
        )
    corners = report.get("corners")
    if (
        not isinstance(corners, list)
        or not corners
        or not all(
            isinstance(c, dict) and isinstance(c.get("corner_id"), str) for c in corners
        )
    ):
        raise SimError(
            f"report '{path}' has no corners[] to reassess -- is it a klt sim "
            "corner-sweep report?"
        )
    rollup = report.get("measurements")
    if not isinstance(rollup, list) or not all(
        isinstance(e, dict) and isinstance(e.get("name"), str) for e in rollup
    ):
        raise SimError(f"report '{path}' has no measurements[] rollup of named entries")
    environment = report.get("environment")
    engine = environment.get("engine") if isinstance(environment, dict) else None
    if engine != "ngspice":
        raise SimError(
            f"report '{path}' was produced by engine {engine!r}: klt sim-reassess "
            "reads ngspice .meas evidence only, and the request names engine 'ngspice'"
        )
    _refuse_grid_wide(report, path, corners, rollup)


def _refuse_grid_wide(
    report: dict[str, Any],
    path: str,
    corners: list[dict[str, Any]],
    rollup: list[dict[str, Any]],
) -> None:
    """Figures reduced over the whole grid are not re-derived offline."""
    if (report.get("environment") or {}).get("monte_carlo") is not None or any(
        c.get("monte_carlo") is not None for c in corners
    ):
        raise SimError(
            f"report '{path}' is a Monte Carlo report: sample statistics are "
            "outside klt sim-reassess"
        )
    if any("step" in e or "derived_from" in e for e in rollup) or any(
        c.get("steps") for c in corners
    ):
        raise SimError(
            f"report '{path}' grades an analysis_steps[] request: step-scoped "
            ".meas cards are outside klt sim-reassess"
        )
    if any("derive" in e for e in rollup):
        raise SimError(
            f"report '{path}' carries a cross-corner derive measurement, which "
            "klt sim-reassess does not re-derive"
        )


def _check_identity(
    specs: list[dict[str, Any]], rollup: list[dict[str, Any]], selected: list[str]
) -> None:
    """The request is the one that produced the report: every selected name
    is rolled up once, and the report's rollup is the request's own per-corner
    measurements, in order."""
    request_names = [str(spec["name"]) for spec in specs]
    report_names = [e["name"] for e in rollup]
    duplicates = sorted({n for n in report_names if report_names.count(n) > 1})
    if duplicates:
        raise SimError(
            "ambiguous measurement identity: the report rolls up "
            f"{', '.join(repr(n) for n in duplicates)} more than once"
        )
    for name in selected:
        if name not in report_names:
            raise SimError(
                f"--on-unreached-null names {name!r}, which is missing from the "
                "report (it rolled up: " + ", ".join(report_names) + ")"
            )
    if report_names != request_names:
        raise SimError(
            "the request does not correspond to the report: the request declares "
            f"measurements [{', '.join(request_names)}] but the report rolled up "
            f"[{', '.join(report_names)}]"
        )

    for spec, entry in zip(specs, rollup, strict=True):
        for field in ("unit", "limits", "plausible_range", "spec_row", "case"):
            if spec.get(field) != entry.get(field):
                raise SimError(
                    f"measurement {spec['name']!r}: request {field} "
                    f"{spec.get(field)!r} differs from the archived value "
                    f"{entry.get(field)!r}"
                )


# --------------------------------------------------------------------------- #
# The derived report
# --------------------------------------------------------------------------- #


def _rollup(
    report: dict[str, Any],
    source: dict[str, Any],
    specs: list[dict[str, Any]],
    selected: list[str],
) -> None:
    """Recompute every aggregate the source report carries over the re-graded
    corners with the helpers ``run_sim``/``klt sim-merge`` use."""
    from . import sim, sim_batch_corner_recovery

    corners = report["corners"]
    measurements = sim_report_rollup.rollup_measurements(specs, corners, None)
    _carry_plots(measurements, source.get("measurements") or [])
    coverage = sim_report_rollup.build_coverage(
        measurements,
        corners,
        capture_only=(source.get("coverage") or {}).get("capture_only") is True,
    )
    graded = sim_report_rollup.grade_corners(corners, measurements, coverage)
    remote = (report.get("environment") or {}).get("remote")
    report.update(
        {
            "status": (
                "error"
                if sim_batch_corner_recovery.recovered_timeout(remote)
                else graded["status"]
            ),
            "corner_count": len(corners),
            "passed": graded["passed"],
            "failed": graded["failed"],
            "errored": graded["errored"],
            "inconclusive": graded["inconclusive"],
            "diagnostic_counts": sim_report_rollup.diagnostic_counts(corners),
            "metrics": sim_report_rollup.corner_metrics(len(corners), graded),
            "coverage": coverage,
            "measurements": measurements,
        }
    )
    sim._attach_not_reached_count(report, _with_policy(specs, selected), corners)


def _with_policy(
    specs: list[dict[str, Any]], selected: list[str]
) -> list[dict[str, Any]]:
    """The spec list as the reassessed request declares it: each selected
    card opted in, every other entry untouched."""
    return [
        {**spec, "on_unreached": POLICY} if spec["name"] in selected else spec
        for spec in specs
    ]


def _carry_plots(
    measurements: list[dict[str, Any]], source: list[dict[str, Any]]
) -> None:
    """Keep each source rollup entry's additive ``plot`` (written after the
    rollup by a ``--plot`` run) on the recomputed entry of the same name."""
    plots = {e["name"]: e["plot"] for e in source if "plot" in e}
    for entry in measurements:
        if entry["name"] in plots:
            entry["plot"] = copy.deepcopy(plots[entry["name"]])


def _block(
    request_path: str,
    report_path: str,
    report: dict[str, Any],
    source: dict[str, Any],
    content_hash: str,
    specs: list[dict[str, Any]],
    selected: list[str],
    rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """The additive ``reassess`` block: source identity, the policy by
    measurement with the rollup status it produced, and every candidate."""
    root = env_provenance_repo.checkout_root_for(report_path)
    return {
        "schema_version": SCHEMA_VERSION,
        "source_report": {
            "path": env_provenance.repo_relative_path(report_path, repo_root=root),
            "content_hash": content_hash,
            **{key: source.get(key) for key in _SOURCE_COUNTERS},
        },
        "request": {
            "path": env_provenance.repo_relative_path(request_path, repo_root=root)
        },
        "policy": {"on_unreached": {name: POLICY for name in selected}},
        "measurements": [
            _policy_row(spec, source, report, rows)
            for spec in specs
            if spec["name"] in selected
        ],
        "regraded": sum(1 for r in rows if r["outcome"] == REGRADED),
        "retained": sum(1 for r in rows if r["outcome"] == RETAINED),
        "candidates": rows,
    }


def _policy_row(
    spec: dict[str, Any],
    source: dict[str, Any],
    report: dict[str, Any],
    rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """One selected measurement: the policy applied, what the request itself
    declares, its rollup status before and after, and its candidate counts."""
    name = spec["name"]
    own = [r for r in rows if r["measurement"] == name]
    regraded = sum(1 for r in own if r["outcome"] == REGRADED)
    return {
        "name": name,
        "on_unreached": POLICY,
        "request_on_unreached": spec.get("on_unreached"),
        "status": {
            "from": _rollup_status(source, name),
            "to": _rollup_status(report, name),
        },
        "candidates": len(own),
        "regraded": regraded,
        "retained": len(own) - regraded,
    }


def _rollup_status(report: dict[str, Any], name: str) -> Any:
    return next(
        (e.get("status") for e in report["measurements"] if e["name"] == name), None
    )
