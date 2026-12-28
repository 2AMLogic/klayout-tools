"""Opt-in reroute-and-verify compaction for the shared composition path
(issue #11307).

``klt gen-compose`` and ``klt layout-plan execute`` both end in
:func:`klayout_tools.gen_compose.compose`. With ``options.compact: true`` each
entry point routes that call through :func:`compact_composition` instead:

* The **baseline** -- the request as written, down the entry point's own
  ordinary path (layer suggestion, and for a layout plan the verified
  partial-route fallback) -- is composed at a staged output and verified by
  :func:`layout_verdict`. A baseline that does not verify is an error:
  compaction accepts a candidate only by comparison with a layout known to be
  good.
* :func:`klayout_tools.placement_compaction.solve_compaction` proposes
  smaller placements under the declared constraints
  (:class:`~klayout_tools.verified_compaction_problem.SolverInputs`). Each
  candidate is recomposed and rerouted at its origins through the same path
  and verified the same way; only a strictly smaller verified candidate is
  retained.
* A candidate that fails verification backs the channel reductions off: every
  channel pair's floor moves from its minimum toward the baseline gap by a
  grid-aligned fraction chosen by a bounded binary search (at most
  :data:`MAX_SEARCH_STEPS` solves). The best verified result is kept
  throughout.
* The winner -- a strictly smaller verified candidate, or the verified
  baseline -- is published to ``options.output`` once, and the response gains
  a ``compaction`` block with the before/after areas and the economy
  critical paths (issue #11305) of the published layout.

Channel demand is a heuristic floor (see
:func:`~klayout_tools.verified_compaction_problem.channel_demand`).
Verification, never the floor, decides what is published.
"""

from __future__ import annotations

import copy
import json
import os
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from typing import Any

from ._c_stdout import replaced_path, require_distinct_output
from ._layout import load_layout, resolve_top_cell
from ._paths import resolve_relative
from .drc import DrcError, run_drc
from .drc_unmodeled_families import only_unmodeled_families_skipped
from .economy import EconomyError, economy_report
from .gen import pdk_family
from .gen_compose_base import GenComposeError
from .gen_compose_layer_suggest import ComposeTrial
from .gen_compose_output import check_output_path
from .lvs import LvsError, run_lvs
from .placement_compaction import ALREADY_TIGHT, COMPACTED, NO_CANDIDATE
from .verified_compaction_problem import CompactionInputs, SolverInputs

#: Solver runs one compaction may spend on the channel back-off, the
#: minimum-floors attempt included.
MAX_SEARCH_STEPS = 4

#: ``compaction.reason`` when every candidate failed verification or was not
#: smaller than the baseline.
REJECTED = "rejected"

#: Below this a back-off fraction has reached the baseline gaps.
_DONE = 1e-9


@dataclass(frozen=True)
class Verdict:
    """Whether one composed layout may be published, and why not."""

    ok: bool
    reasons: tuple[str, ...]


def layout_verdict(
    gds_path: str,
    deck: str,
    reference: dict[str, Any],
    *,
    lvs: Callable[[str], dict[str, Any]] | None = None,
    drc: Callable[[str, str], dict[str, Any]] | None = None,
) -> Verdict:
    """Verify one composed stream: LVS ``match`` against ``reference`` with the
    device bodies verified, and no violation under the curated ``deck``.

    A thick-oxide or MiM device makes every curated run of its layout
    ``clean_partial`` (the deck's unmodeled families), so that verdict is
    accepted when nothing else was skipped (#10032). ``lvs``/``drc`` default
    to :func:`klayout_tools.lvs.run_lvs` / :func:`klayout_tools.drc.run_drc`
    through this module's names, looked up per call.
    """
    reasons: list[str] = []
    try:
        comparison = (lvs or run_lvs)(
            json.dumps(
                {"layout": {"file": gds_path, "deck": deck}, "reference": reference}
            )
        )
        if comparison["status"] != "match":
            reasons.append(f"LVS status is {comparison['status']}, not match")
        elif comparison["body_verification"]["status"] == "unverified":
            reasons.append("LVS left device bodies unverified")
        report = (drc or run_drc)(gds_path, deck)
    except (DrcError, LvsError) as exc:
        return Verdict(False, (f"{type(exc).__name__}: {exc}",))
    if not only_unmodeled_families_skipped(report):
        reasons.append(
            f"curated DRC reports {report['violation_count']} violation(s) "
            f"under deck '{deck}'"
        )
    return Verdict(not reasons, tuple(reasons))


def lvs_reference(netlist: dict[str, Any], request_dir: str | None) -> dict[str, Any]:
    """``klt lvs``'s ``reference`` object for a plan-shaped netlist spec
    (``{path, top, form, deck, device_map}``): ``path`` resolved against
    ``request_dir``, unset keys dropped."""
    reference = {k: v for k, v in netlist.items() if k != "path" and v is not None}
    reference["netlist"] = resolve_relative(netlist["path"], request_dir or os.getcwd())
    return reference


def family_mfg_grid_um(family: str) -> float:
    """The coarsest ``check="ongrid"`` grid (um) declared by ``family``'s
    curated deck over any layer, or ``0.0`` when the family has no deck or no
    ongrid rule -- the same deck rule ``klt drc`` checks (issue #4202)."""
    from .decks import UnknownDeckError, get_deck

    try:
        rules = get_deck(family)
    except UnknownDeckError:
        return 0.0
    return max(
        (rule.grid_um for rule in rules if rule.check == "ongrid" and rule.grid_um),
        default=0.0,
    )


def compaction_requested(options: Any, error: type[Exception]) -> bool:
    """``options.compact`` as a boolean; a non-boolean value is ``error``.

    ``None`` (no ``options`` object) leaves the request's own validation to
    report it, so this returns ``False``.
    """
    if not isinstance(options, dict):
        return False
    compact = options.get("compact")
    if compact is None:
        return False
    if not isinstance(compact, bool):
        raise error("request.options.compact must be a boolean when given")
    return compact


def compose_compacted(
    request: dict[str, Any],
    request_dir: str | None = None,
    *,
    interface_labels: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """The ``klt gen-compose`` entry: ``options.compact: true``.

    The reference netlist is the request's top-level ``netlist`` object (the
    ``klt lvs`` reference shape), read only on opt-in and required then. Each
    block's clearance comes from its own generator report; a ``blocks[].abuts``
    pair is held at its baseline offset.
    """
    from .gen_compose import (  # deferred: gen_compose imports this module
        _parse_drc_hints,
        compose,
        load_generator_report_arg,
    )

    error = GenComposeError
    netlist = request.get("netlist")
    if not isinstance(netlist, dict) or not (
        isinstance(netlist.get("path"), str) and netlist["path"]
    ):
        raise error(
            "request.options.compact: true requires request.netlist -- the "
            "reference netlist ({path, top, form, deck, device_map}, the klt lvs "
            "reference shape) the baseline and every candidate must match"
        )
    plain = copy.deepcopy(request)
    plain.pop("netlist", None)
    plain["options"].pop("compact", None)
    clearance_um: dict[str, float] = {}
    rigid: list[tuple[str, str]] = []
    for block in plain.get("blocks") or []:
        # A malformed block is the baseline's own error to report, verbatim.
        if not isinstance(block, dict) or not isinstance(block.get("id"), str):
            continue
        if isinstance(block.get("cell"), dict):
            clearance_um[block["id"]] = 0.0
        else:
            report = load_generator_report_arg(
                block.get("generator_report"), request_dir
            )
            _, min_spacing, foreign = _parse_drc_hints(report.get("drc_hints"))
            clearance_um[block["id"]] = min_spacing if foreign is None else foreign
        abuts = block.get("abuts")
        if not isinstance(abuts, list):
            abuts = []
        rigid.extend((block["id"], other) for other in abuts if isinstance(other, str))
    inputs = CompactionInputs(clearance_um=clearance_um, rigid_pairs=tuple(rigid))
    return compact_composition(
        plain,
        request_dir,
        partial(compose, interface_labels=interface_labels),
        inputs=inputs,
        reference=lvs_reference(netlist, request_dir),
        error=error,
    )


def _output_path(options: dict[str, Any]) -> str:
    cell_name = options.get("cell_name") or "gen_compose_0"
    return options.get("output") or f"{cell_name}.gds"


def _block_streams(request: dict[str, Any], request_dir: str | None) -> dict[str, Any]:
    """``check_output_path``'s ``blocks`` mapping, read from the request: each
    block's stream as the composer takes it."""
    from .gen_compose import load_generator_report_arg

    base = request_dir or os.getcwd()
    streams: dict[str, Any] = {}
    for index, block in enumerate(request.get("blocks") or []):
        if not isinstance(block, dict):
            continue
        block_id = block.get("id")
        label = block_id if isinstance(block_id, str) else str(index)
        if isinstance(block.get("cell"), dict):
            spelled = block["cell"].get("gds_path")
            path = resolve_relative(spelled, base) if isinstance(spelled, str) else None
        else:
            path = load_generator_report_arg(
                block.get("generator_report"), request_dir
            ).get("gds_path")
        if isinstance(path, str):
            streams[label] = {"gds_path": path}
    return streams


def _area(report: dict[str, Any]) -> float:
    """Measure the routed stream, including geometry outside placed blocks."""
    layout = load_layout(report["gds_path"], GenComposeError)
    top = resolve_top_cell(layout, report["cell_name"], GenComposeError)
    return top.bbox().area() * layout.dbu**2


def _report_verdict(
    report: dict[str, Any], deck: str, reference: dict[str, Any]
) -> Verdict:
    unrouted = report["unrouted_nets"]
    if unrouted:
        shown = ", ".join(repr(net) for net in unrouted[:5])
        more = " ..." if len(unrouted) > 5 else ""
        return Verdict(False, (f"{len(unrouted)} unrouted net(s): {shown}{more}",))
    return layout_verdict(report["gds_path"], deck, reference)


def _critical_paths(report: dict[str, Any], error: type[Exception]) -> dict[str, Any]:
    """The economy attribution of one composed stream (issue #11305)."""
    try:
        return economy_report(
            report["gds_path"], top=report["cell_name"], critical_paths=True
        )["critical_paths"]
    except EconomyError as exc:
        raise error(
            f"options.compact: critical-path attribution failed: {exc}"
        ) from exc


def _next_fraction(
    fraction: float, low: float | None, high: float | None
) -> float | None:
    """The next back-off fraction, or ``None`` when the search is done.

    ``low`` is the most aggressive fraction whose candidates were rejected,
    ``high`` the most aggressive one that verified (or left nothing smaller):
    bisect between them; while nothing has, back off toward the baseline; the
    minimum floors verifying leaves nothing more aggressive to try.
    """
    if low is not None and high is not None:
        return (low + high) / 2
    if high is None:
        return None if fraction >= 1.0 - _DONE else (fraction + 1.0) / 2
    return None


def _baseline_problem(verdict: Verdict, request: dict[str, Any]) -> str:
    """Why a baseline that does not verify ends the compaction."""
    hint = (
        "; request.routing is absent or disabled, so nothing was routed"
        if not request.get("routing")
        else ""
    )
    return (
        "options.compact: the baseline composition does not verify, so no smaller "
        "candidate can be accepted -- " + "; ".join(verdict.reasons) + hint
    )


class _Search:
    """The bounded candidate search over one verified baseline.

    ``run`` alternates solver proposals with verification; ``best`` is the
    smallest verified report, the baseline until a candidate beats it.
    """

    def __init__(
        self,
        request: dict[str, Any],
        staged: dict[str, Any],
        baseline: dict[str, Any],
        compose_trial: ComposeTrial,
        request_dir: str | None,
        deck: str,
        reference: dict[str, Any],
        inputs: CompactionInputs,
        error: type[Exception],
    ) -> None:
        self.staged, self.compose_trial, self.request_dir = (
            staged,
            compose_trial,
            request_dir,
        )
        self.deck, self.reference, self.error = deck, reference, error
        self.order = [block["id"] for block in baseline["blocks"]]
        strategy = (request.get("placement") or {}).get("strategy")
        # An array's one block is its own pitch: nothing smaller is proposed.
        self.problem = (
            SolverInputs(request, baseline, inputs)
            if len(self.order) > 1 and strategy != "array"
            else None
        )
        self.grid_um = family_mfg_grid_um(deck)
        self.before_area = _area(baseline)
        self.best, self.best_area = baseline, self.before_area
        self.considered = self.rejected = self.steps = 0
        self.rejections: list[str] = []
        self.status, self.reason, self.detail = NO_CANDIDATE, ALREADY_TIGHT, ""

    def run(self) -> None:
        """Try the minimum channel floors, then back off by bisection."""
        if self.problem is None:
            return
        fraction: float = 0.0
        low: float | None = None
        high: float | None = None
        for _ in range(MAX_SEARCH_STEPS):
            self.steps += 1
            try:
                result = self.problem.solve(fraction, self.grid_um)
            except (ValueError, RuntimeError) as exc:
                raise self.error(f"options.compact: {exc}") from exc
            if result.status == NO_CANDIDATE and self.steps == 1:
                self.status, self.reason, self.detail = (
                    NO_CANDIDATE,
                    result.reason,
                    result.detail,
                )
                return
            if result.status == NO_CANDIDATE or self.try_candidates(result, fraction):
                high = fraction
            else:
                low, self.reason = fraction, REJECTED
            following = _next_fraction(fraction, low, high)
            if following is None:
                return
            fraction = following

    def try_candidates(self, result: Any, fraction: float) -> bool:
        """Recompose and verify ``result``'s candidates smallest first, keeping
        the best; whether any of them verified."""
        verified = False
        for candidate in result.candidates:
            self.considered += 1
            trial = copy.deepcopy(self.staged)
            trial["placement"] = {
                "strategy": "explicit",
                "order": self.order,
                "origins_um": candidate.origins,
            }
            parent, filename = os.path.split(self.staged["options"]["output"])
            try:
                trial_dir = tempfile.mkdtemp(dir=parent)
            except OSError as exc:
                raise self.error(f"cannot stage candidate: {exc}") from exc
            trial["options"]["output"] = os.path.join(trial_dir, filename)
            try:
                report = self.compose_trial(trial, self.request_dir)
                verdict = _report_verdict(report, self.deck, self.reference)
                if verdict.ok:
                    area = _area(report)
                    if area >= self.before_area:
                        verdict = Verdict(False, ("routed area did not decrease",))
                    elif area < self.best_area:
                        self.best, self.best_area = report, area
            except GenComposeError as exc:
                verdict = Verdict(False, (f"composition failed: {exc}",))
            if not verdict.ok:
                self.rejected += 1
                self.rejections.append(
                    f"candidate {self.considered} at back-off {fraction:g}: "
                    + "; ".join(verdict.reasons)
                )
                continue
            verified = True
        return verified


def compact_composition(
    request: dict[str, Any],
    request_dir: str | None,
    compose_trial: ComposeTrial,
    *,
    inputs: CompactionInputs,
    reference: dict[str, Any],
    error: type[Exception],
) -> dict[str, Any]:
    """Recompose each placement through the caller's ordinary composition path.
    Publish the smallest verified stream atomically, keeping the baseline on ties.
    """
    options = request.get("options") or {}
    output = _output_path(options)
    check_output_path(output, _block_streams(request, request_dir))
    if "netlist" in reference:
        require_distinct_output(
            reference["netlist"],
            output,
            error,
            "options.output must differ from the reference netlist",
        )
    target = replaced_path(output)
    try:
        staging = tempfile.TemporaryDirectory(
            dir=os.path.dirname(target), prefix="klt-compact-"
        )
    except OSError as exc:
        raise error(f"options.compact: cannot stage {output}: {exc}") from exc
    with staging as scratch:
        staged = copy.deepcopy(request)
        staged["options"] = {
            **options,
            "output": os.path.join(scratch, os.path.basename(output)),
        }
        baseline = compose_trial(staged, request_dir)
        deck = pdk_family(baseline["pdk"]["variant"])
        verdict = _report_verdict(baseline, deck, reference)
        if not verdict.ok:
            raise error(_baseline_problem(verdict, request))
        search = _Search(
            request,
            staged,
            baseline,
            compose_trial,
            request_dir,
            deck,
            reference,
            inputs,
            error,
        )
        search.run()
        if search.best is not baseline:
            search.status, search.reason, search.detail = COMPACTED, "", ""
        paths = _critical_paths(search.best, error) or {}
        try:
            os.replace(search.best["gds_path"], target)
        except OSError as exc:
            raise error(f"options.compact: cannot publish {output}: {exc}") from exc
        return {
            **search.best,
            "gds_path": output,
            "compaction": {
                "status": search.status,
                "reason": search.reason,
                "detail": search.detail,
                "area_before_um2": search.before_area,
                "area_after_um2": search.best_area,
                "area_reduction_fraction": 1.0 - search.best_area / search.before_area
                if search.before_area
                else 0.0,
                "critical_path_x": paths.get("critical_path_x"),
                "critical_path_y": paths.get("critical_path_y"),
                "candidates_considered": search.considered,
                "candidates_rejected": search.rejected,
                "rejections": search.rejections,
                "search_steps": search.steps,
            },
        }
