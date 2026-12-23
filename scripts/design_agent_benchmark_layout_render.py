"""Render layout benchmark reports as stable JSON or Markdown."""

from __future__ import annotations

import json
from typing import Any


def to_json(report: dict[str, Any]) -> str:
    """Stable serialization: same ledgers, same bytes."""
    return json.dumps(report, indent=2, sort_keys=True) + "\n"


def _fmt(value: Any) -> str:
    return "-" if value is None else str(value)


def _tokens_cell(cost: dict) -> str:
    """``in/out``, plus the cache counters when the runs reported them."""
    if cost["input_tokens"] is None:
        return "-"
    cell = f"{cost['input_tokens']}/{cost['output_tokens']}"
    cache = [cost[f"cache_{kind}_input_tokens"] for kind in ("creation", "read")]
    if any(value is not None for value in cache):
        cell += f" (+{_fmt(cache[0])}/{_fmt(cache[1])})"
    return cell


def to_markdown(report: dict[str, Any]) -> str:
    prov = report["provenance"]
    protocols = ", ".join(f"`{p}`" for p in prov["protocol_sha256"]) or "-"
    lines = [
        f"# Layout-flow benchmark report (protocol {report['protocol_version']})",
        "",
        f"Score: `{report['score']['primary']}` ({report['score']['direction']}), "
        f"relative to `{report['score']['relative_to']}`.",
        f"Task-set fingerprint: `{prov['task_set_fingerprint']}`; "
        f"protocol sha256: {protocols}.",
    ]
    if prov["mixed_fingerprints"]:
        lines.append("**WARNING: ledgers mix protocol/task fingerprints.**")
    versions = "; ".join(f"{k} {', '.join(v)}" for k, v in prov["versions"].items())
    lines += [
        f"Versions: {versions or 'not recorded'}.",
        f"Window: {_fmt(prov['first_started_at'])} .. "
        f"{_fmt(prov['last_finished_at'])}.",
        "",
        "## Per-task / per-arm",
        "",
        "| task | agent | arm | runs | valid | pass rate | "
        "tokens in/out (+cache w/r) | time s | best um2 | mean um2 | "
        "klt verbs | failures |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for t in report["tables"]:
        failures = ", ".join(f"{k}={v}" for k, v in t["failures"].items()) or "-"
        cost = t["cost"]
        tokens = _tokens_cell(cost)
        verbs = ", ".join(f"{v}={n}" for v, n in t["klt_verbs"].items()) or "-"
        lines.append(
            f"| {t['task_id']} | {t['agent_id']} | {t['arm']} | {t['runs']} | "
            f"{t['valid_runs']} | {t['pass_rate']} | {tokens} | "
            f"{_fmt(cost['runtime_s_total'])} | {_fmt(t['area_um2']['best'])} | "
            f"{_fmt(t['area_um2']['mean'])} | {verbs} | {failures} |"
        )
    lines += [
        "",
        f"## Geometric-mean area ratio vs `{report['score']['relative_to']}`",
        "",
        "| arm | agent | geomean | comparable | excluded | attempted |",
        "|---|---|---|---|---|---|",
    ]
    for c in report["comparisons"]:
        d = c["denominator"]
        lines.append(
            f"| {c['arm']} | {c['agent_id']} | {_fmt(c['geomean_ratio'])} | "
            f"{d['comparable_pairs']} | {d['excluded_pairs']} | "
            f"{d['attempted_pairs']} |"
        )
    sim = report["score"]["sim_margin"]
    if not sim["reported"]:
        lines += ["", f"`sim_margin` not reported: {sim['prerequisite']}."]
    if not report["integrity"]["valid"]:
        lines += ["", "**Integrity errors:**"]
        lines += [f"- {e}" for e in report["integrity"]["errors"]]
        lines += [
            f"- rejected record {r['run_id']}: {'; '.join(r['errors'])}"
            for r in report["integrity"]["rejected_records"]
        ]
    lines += [
        "",
        report["methodology"]["note"] + " " + report["methodology"]["citation"] + ".",
        "",
    ]
    return "\n".join(lines)
