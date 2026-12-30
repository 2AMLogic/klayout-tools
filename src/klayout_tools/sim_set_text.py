"""Text-mode rendering of a ``klt sim --batch-set`` entry and of the aggregate
(split out of :mod:`klayout_tools.sim_set_member` to keep that module under
the file-size ceiling)."""

from __future__ import annotations

from typing import Any

from .sim_batch_staged import _escaped


def shard_text_lines(entry: dict[str, Any]) -> list[str]:
    """Text-mode per-shard summary lines for one request entry."""
    return [
        f"    shard {_escaped(sh['job_id'])}: {_escaped(sh['last_state'])}  "
        f"interrupted_observations={sh['interrupted_observations']}"
        + (f" ({_escaped(sh['error']['message'])})" if "error" in sh else "")
        for sh in entry.get("shards") or ()
    ]


def print_set_text(report: dict) -> None:
    if report.get("dry_run"):
        print("dry run: every member passed preflight; nothing was submitted")
    print(
        f"status: {report['status']}  requests: {report['request_count']}  "
        f"submitted: {report['submitted']}  refused: {report['refused']}  "
        f"max_in_flight: {report['max_in_flight']}"
    )
    for entry in report["requests"]:
        line = f"  {_escaped(entry['request'])}  [{entry['status']}]"
        if entry["job_ids"]:
            line += f"  job={_escaped(','.join(entry['job_ids']))}"
        error = entry["error"]
        if error:
            code, message = error["code"] or "error", error["message"]
            line += f"  {_escaped(code)}: {_escaped(message)}"
        if refused := entry.get("refused_codes"):
            line += f"  refused_codes={_escaped(','.join(refused))}"
        if entry.get("interrupted_retries"):
            line += f"  interrupted_retries={entry['interrupted_retries']}"
        if entry.get("capacity_retries"):
            line += f"  capacity_retries={entry['capacity_retries']}"
        print("\n".join([line, *shard_text_lines(entry)]))
        if plan := entry.get("plan"):
            print(f"    {plan['unit_count']} unit(s) in {plan['shard_count']} shard(s)")
            for warning in plan["warnings"]:
                print(f"    warning: {_escaped(warning)}")
