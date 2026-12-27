"""Report grading for ``klt eval``: the pure, engine-free half (issue #8265).

:func:`klayout_tools.eval.run_eval` scores a candidate against a descriptor.
This module holds the part of that job which never touches the filesystem,
never substitutes ``${name}`` candidate values and never calls another
verb's runner, so ``eval.py`` can stay the orchestrator over the ``_invoke_*``
adapters alone:

* :class:`EvalError` -- the one error type ``klt eval`` raises, defined here
  because the validators below raise it; ``eval.py`` re-exports it, so
  ``from klayout_tools.eval import EvalError`` keeps resolving for the CLI,
  the benchmark and the tests;
* the per-check default status derivations (:func:`status_drc` through
  :func:`status_place_and_route`, registered in :data:`DEFAULT_STATUS_FNS`),
  :func:`extract_metric` and :func:`derive_status`;
* the descriptor-section validators and evaluators -- :func:`parse_eval_sections`,
  :func:`evaluate_gates`, :func:`evaluate_objective` and
  :func:`evaluate_metrics` -- which reach a check's report only through the
  :data:`RunCheck` callback ``eval.py`` hands them.

The module uses :func:`klayout_tools.drc.drc_exit_code` and the place-and-route
LEF rule identity through existing group edges in ``import-boundaries.json``.

**These outputs are the JSON contract** (``docs/cli/eval.md``): every
``gates[]`` entry's ``check``/``name``/``status``/``exit_code``/``count``, the
``objective`` block, the ``metrics`` keys, every :class:`EvalError` message
and the order sections are validated and run in (descriptor, candidate,
gates, objective, metrics) must stay exactly what ``eval.py`` produced before
the split.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .drc import drc_exit_code
from .place_and_route_lef_warnings import lef_rule_id

#: ``run_check(check, raw_args, label)`` -- ``eval.py``'s per-run check runner
#: (``_run_cached_check``): validates ``check`` against ``_INVOKE_FNS``,
#: substitutes the candidate into ``raw_args``, caches by ``(check, args)``
#: and invokes the verb adapter. The evaluators below never import it; they
#: receive it, which is what keeps this module a leaf below ``eval`` rather
#: than half of an import cycle.
RunCheck = Callable[[Any, Any, str], dict[str, Any]]


class EvalError(Exception):
    """Raised for anything that prevents a trustworthy envelope from being
    produced at all: a malformed/missing descriptor or candidate, an unknown
    check name, an unresolvable candidate path, or an underlying `klt`
    subcommand's own "failed to run" error. Never raised for a check that ran
    successfully and reported a failing verdict -- that is a ``gates[]``
    entry with ``status: "fail"``, not an error (see :mod:`klayout_tools.eval`'s
    module docstring)."""


# ---------------------------------------------------------------------------
# per-check default status derivation -- mirrors each check's own `*_cmd.py`
# exit-code logic exactly, so a cited `exit_code` matches what `klt <check>`
# itself would have returned for the same report.
# ---------------------------------------------------------------------------


def status_drc(report: dict[str, Any]) -> tuple[str, int, Any]:
    """`klt drc`'s four outcomes (issue #2110), mirroring `drc_cmd.py`'s own
    exit status exactly rather than re-deriving a 0/3 split locally.

    An `eval` gate asks "may this candidate proceed?", so only the verb's
    *unconditional* success clears it: `"clean"` passes, and `"violations"`,
    `"not_checked"` and `"clean_partial"` all gate as `fail`. Their
    `exit_code` values stay the ones `klt drc` itself would have returned for
    the same report (3, 4 and 0 respectively, per the common rollup table in
    `docs/coverage-contract.md`) -- `exit_code` is documented as exactly that
    (`docs/cli/eval.md`), and quoting `3` for a run that skipped requested
    work would tell a human debugging a `valid: false` run that the layout
    has a violation it does not have.
    """
    status = "pass" if report["status"] == "clean" else "fail"
    return status, drc_exit_code(report), report.get("violation_count")


def status_lvs(report: dict[str, Any]) -> tuple[str, int, Any]:
    """`klt lvs`'s three-outcome split (issue #1370), mirroring
    :func:`status_sim`'s: `"match"` -> `pass`/`0`, `"inconclusive"` ->
    `fail`/`4`, anything else -> `fail`/`3`.

    `"inconclusive"` gates as `fail` for the same reason `klt sim`'s
    `"error"` does -- an `eval` gate is a "may this candidate proceed?"
    question, and a compare that could not be performed has not cleared it.
    But it carries **exit code `4`**, not `3`, because `exit_code` is
    documented as "the exit code the cited check would itself have returned
    for this report" (`docs/cli/eval.md`), and `klt lvs` itself now exits `4`
    there. Reporting `3` would tell a human debugging a `valid: false` run
    that the design differs, when in fact the comparison never ran.
    """
    if report["status"] == "match":
        return "pass", 0, report.get("mismatch_count")
    if report["status"] == "inconclusive":
        return "fail", 4, report.get("mismatch_count")
    return "fail", 3, report.get("mismatch_count")


def status_sim(report: dict[str, Any]) -> tuple[str, int, Any]:
    """``klt sim``'s outcome split, mirrored into an `eval` gate:
    ``"pass"`` -> ``pass``/``0``, ``"error"``/``"inconclusive"`` ->
    ``fail``/``4``, anything else -> ``fail``/``3``.

    ``"inconclusive"`` (issues #2492 + #2493 -- a corner whose solve emitted
    a diagnostic code the request's ``options.fail_on_diagnostic`` declared
    untrustworthy, or a measurement outside its declared
    ``options.node_voltage_bounds``/``measurements[].plausible_range``) gates
    as ``fail`` like every non-``"pass"`` status: an `eval` gate asks "may
    this candidate proceed?", and a run that will not vouch for its own
    numbers has not cleared it. But it carries **exit code 4**, not ``3``,
    for the same reason ``"error"`` does and the same reason
    :func:`status_lvs` reports ``4`` for its own ``"inconclusive"``:
    ``exit_code`` is documented as "the exit code the cited check would
    itself have returned for this report" (``docs/cli/eval.md``), and
    ``klt sim`` itself exits ``4`` there. Reporting ``3`` would tell a human
    debugging a ``valid: false`` run that the design missed a limit, when in
    fact the numbers were either never graded against ``limits`` at all or
    graded off a solve nobody trusts.

    The headline ``count`` on that exit-``4`` branch is the number of corners
    that produced no trustworthy result -- ``errored`` **plus**
    ``inconclusive``. A run whose only untrustworthy corners are
    inconclusive ones has ``errored == 0``, so citing ``errored`` alone would
    report a failing exit-``4`` gate with a headline count of zero -- exactly
    the silent miscount the parallel ``inconclusive`` field exists to
    prevent. ``.get`` keeps this readable against a report predating either
    field.
    """
    if report["status"] == "pass":
        return "pass", 0, 0
    if report["status"] in ("error", "inconclusive"):
        return (
            "fail",
            4,
            (report.get("errored") or 0) + (report.get("inconclusive") or 0),
        )
    return "fail", 3, report.get("failed")


def status_op_sanity(report: dict[str, Any]) -> tuple[str, int, Any]:
    """``klt sim --op-lint``'s own three-outcome split (issue #1718),
    mirroring :func:`status_sim`'s: an analysis that never produced a
    trustworthy operating point (``status: "error"``) gates as ``fail`` with
    exit ``4``; a run with at least one ``error``-severity finding gates as
    ``fail`` with exit ``3``; anything else passes.

    **Warnings alone do not fail the gate.** ``triode``/``bulk_not_tied``/
    ``floating_node`` are legitimate in real topologies (a switch, a
    deep-nwell device, a deliberately-undriven test node), so failing on
    them would make the gate unusable as a default. A descriptor that wants
    the stricter reading declares ``threshold: {"metric": "finding_count",
    "max": 0}`` on the gate, which overrides this derivation entirely (see
    :func:`derive_status`).

    ``count`` cites ``finding_count`` (every finding), not ``error_count``,
    so the headline number in ``gates[]`` matches what a human reading the
    lint's own output sees.
    """
    if report["status"] == "error":
        return "fail", 4, report.get("finding_count")
    if report.get("error_count", 0) > 0:
        return "fail", 3, report.get("finding_count")
    return "pass", 0, report.get("finding_count")


def status_functional_verification(report: dict[str, Any]) -> tuple[str, int, Any]:
    """`klt functional-verification`'s own two-outcome split (Epic #391 Phase
    3): `status: "pass"` -> exit 0 -> `valid: true`, `status: "fail"` -> exit
    3 -> `valid: false`. A run that never produced a `results.xml` raises
    `FunctionalVerificationError` upstream and surfaces as this verb's own
    exit 1 (never reaching `valid`), per that contract's section 8."""
    status = "pass" if report["status"] == "pass" else "fail"
    return status, (0 if status == "pass" else 3), report.get("failed_count")


def status_place_and_route(report: dict[str, Any]) -> tuple[str, int, Any]:
    """`klt place-and-route`'s exit split (issue #6905): `ok` and `ok_partial`
    -> pass/0, else fail/1.

    `ok_partial` (issue #10982: OpenROAD skipped a technology-LEF rule) passes,
    unlike `klt drc`'s `clean_partial`: every gf180mcu run reports it. The gate
    entry still lists the rules (:func:`skipped_lef_rules`).
    """
    passed = report["status"] in ("ok", "ok_partial")
    return ("pass", 0, None) if passed else ("fail", 1, None)


def skipped_lef_rules(report: dict[str, Any]) -> list[dict[str, Any]]:
    """The technology-LEF rules a `klt place-and-route` report discloses as
    skipped, each listed once; a `pdk.rebuild_corners` report's are collected
    from its `corner_runs[]`."""
    rules: dict[str, dict[str, Any]] = {}
    for run in (report, *report.get("corner_runs", ())):
        for rule in run.get("lef_rule_coverage", {}).get("skipped_rules", ()):
            rules.setdefault(lef_rule_id(rule), rule)
    return list(rules.values())


# Excludes "layout-metrics"/"synthesize": no "ran but found a problem" outcome
# (see ``eval.py``'s module docstring), so their gates must declare `threshold`.
DEFAULT_STATUS_FNS: dict[str, Callable[[dict[str, Any]], tuple[str, int, Any]]] = {
    "drc": status_drc,
    "lvs": status_lvs,
    "sim": status_sim,
    "op-sanity": status_op_sanity,
    "functional-verification": status_functional_verification,
    "place-and-route": status_place_and_route,
}


def extract_metric(report: dict[str, Any], key: str, check: str) -> Any:
    """Dotted-path extraction (``"measurements.0.worst_case.value"``-style,
    dict keys and list indices) of a metric out of a check's report."""
    value: Any = report
    for part in key.split("."):
        if isinstance(value, list):
            try:
                index = int(part)
            except ValueError as exc:
                raise EvalError(
                    f"metric path '{key}' expects a list index at '{part}' "
                    f"(in the '{check}' report)"
                ) from exc
            try:
                value = value[index]
            except IndexError as exc:
                raise EvalError(
                    f"metric path '{key}' index {index} out of range "
                    f"(in the '{check}' report)"
                ) from exc
        elif isinstance(value, dict):
            if part not in value:
                raise EvalError(
                    f"metric path '{key}' has no field '{part}' in the '{check}' report"
                )
            value = value[part]
        else:
            raise EvalError(
                f"metric path '{key}' cannot descend into '{part}' -- the "
                f"'{check}' report value at that point is not an object/list"
            )
    return value


def derive_status(
    check: str, report: dict[str, Any], gate: dict[str, Any]
) -> tuple[str, int, Any]:
    """Pass/fail + cited exit code + an optional headline count for one gate.

    A ``threshold`` on the gate (``{"metric": ..., "min"/"max"/"equals": ...}``)
    always overrides a check's own default status derivation -- required for
    ``layout-metrics`` (no built-in gate semantics), optional for
    ``drc``/``lvs``/``sim`` (e.g. gating on a violation-count ceiling instead
    of "any violation fails"). The exit code cited for a threshold-derived
    gate is always ``0`` -- the underlying check itself ran and reported
    successfully; the fail/pass split comes from the threshold comparison,
    not from that check's own exit-code vocabulary.
    """
    threshold = gate.get("threshold")
    if threshold is not None:
        if not isinstance(threshold, dict) or "metric" not in threshold:
            name = gate.get("name", check)
            raise EvalError(
                f"gate '{name}' threshold must be an object with a 'metric' field"
            )
        if not any(key in threshold for key in ("min", "max", "equals")):
            name = gate.get("name", check)
            raise EvalError(
                f"gate '{name}' threshold needs at least one of 'min'/'max'/'equals'"
            )
        value = extract_metric(report, threshold["metric"], check)
        ok = True
        if threshold.get("min") is not None:
            ok = ok and value >= threshold["min"]
        if threshold.get("max") is not None:
            ok = ok and value <= threshold["max"]
        if threshold.get("equals") is not None:
            ok = ok and value == threshold["equals"]
        return ("pass" if ok else "fail"), 0, value

    status_fn = DEFAULT_STATUS_FNS.get(check)
    if status_fn is None:
        name = gate.get("name", check)
        raise EvalError(
            f"gate '{name}': check '{check}' has no built-in gate pass/fail "
            "semantics -- declare a 'threshold' on this gate"
        )
    return status_fn(report)


# ---------------------------------------------------------------------------
# descriptor sections: validation, then evaluation. Each evaluator reaches a
# check's report only through `run_check`, so nothing here knows how a check
# is dispatched, substituted or cached.
# ---------------------------------------------------------------------------


def _parse_objective(objective_spec: Any) -> tuple[dict[str, Any], str]:
    """Validate the descriptor's ``objective`` and return it with its
    ``polarity`` (``"minimize"`` unless declared otherwise)."""
    if not isinstance(objective_spec, dict):
        raise EvalError("descriptor must declare an 'objective' object")
    if "check" not in objective_spec or "metric" not in objective_spec:
        raise EvalError("descriptor 'objective' must declare 'check' and 'metric'")
    polarity = objective_spec.get("polarity", "minimize")
    if polarity not in ("minimize", "maximize"):
        raise EvalError(
            f"objective 'polarity' must be 'minimize' or 'maximize', got {polarity!r}"
        )
    return objective_spec, polarity


def parse_eval_sections(
    descriptor: dict[str, Any], candidate_data: Any
) -> tuple[list[Any], dict[str, Any], str, list[Any], dict[str, Any]]:
    """Validate the candidate object and the descriptor's ``gates`` /
    ``objective`` / ``metrics`` sections, in that order, and return
    ``(gates_spec, objective_spec, polarity, metrics_spec, candidate)``.

    ``candidate_data`` is ``None`` when `klt eval` was given no candidate,
    which means an empty ``${name}`` substitution map. The descriptor itself
    has already been checked to be a JSON object by the caller.
    """
    if candidate_data is not None and not isinstance(candidate_data, dict):
        raise EvalError("candidate must be a JSON object")

    gates_spec = descriptor.get("gates")
    if not isinstance(gates_spec, list) or not gates_spec:
        raise EvalError("descriptor must declare a non-empty 'gates' list")
    objective_spec, polarity = _parse_objective(descriptor.get("objective"))
    metrics_spec = descriptor.get("metrics", [])
    if not isinstance(metrics_spec, list):
        raise EvalError("descriptor 'metrics' must be a list")
    candidate = candidate_data if isinstance(candidate_data, dict) else {}
    return gates_spec, objective_spec, polarity, metrics_spec, candidate


def evaluate_gates(
    gates_spec: list[Any], run_check: RunCheck
) -> tuple[list[dict[str, Any]], bool]:
    """Run and grade every ``gates[]`` entry in descriptor order; return the
    envelope's ``gates`` list and whether all of them passed (``valid``)."""
    gates: list[dict[str, Any]] = []
    all_pass = True
    for idx, gate in enumerate(gates_spec):
        if not isinstance(gate, dict) or "check" not in gate:
            raise EvalError(f"gates[{idx}] must be an object with a 'check' field")
        check = gate["check"]
        name = gate["name"] if "name" in gate else check
        report = run_check(check, gate.get("args"), f"gates[{idx}]")
        status, exit_code, count = derive_status(check, report, gate)
        entry: dict[str, Any] = {
            "check": check,
            "name": name,
            "status": status,
            "exit_code": exit_code,
        }
        if count is not None:
            entry["count"] = count
        if check == "place-and-route" and (skipped := skipped_lef_rules(report)):
            entry["skipped_rules"] = skipped
        gates.append(entry)
        if status != "pass":
            all_pass = False
    return gates, all_pass


def evaluate_objective(
    objective_spec: dict[str, Any], polarity: str, run_check: RunCheck
) -> dict[str, Any]:
    """Run the objective's check and extract its scalar; return the
    envelope's ``objective`` block (``name`` defaults to the metric path)."""
    check = objective_spec["check"]
    report = run_check(check, objective_spec.get("args"), "objective")
    return {
        "name": objective_spec.get("name", objective_spec["metric"]),
        "value": extract_metric(report, objective_spec["metric"], check),
        "polarity": polarity,
    }


def evaluate_metrics(metrics_spec: list[Any], run_check: RunCheck) -> dict[str, Any]:
    """Run every ``metrics[]`` entry's check and collect its value -- the
    metric at ``metric`` when declared, else the whole report -- keyed by
    ``name`` (defaulting to ``check``)."""
    metrics: dict[str, Any] = {}
    for idx, entry_spec in enumerate(metrics_spec):
        if not isinstance(entry_spec, dict) or "check" not in entry_spec:
            raise EvalError(f"metrics[{idx}] must be an object with a 'check' field")
        check = entry_spec["check"]
        name = entry_spec["name"] if "name" in entry_spec else check
        report = run_check(check, entry_spec.get("args"), f"metrics[{idx}]")
        if "metric" in entry_spec:
            metrics[name] = extract_metric(report, entry_spec["metric"], check)
        else:
            metrics[name] = report
    return metrics
