"""Compare kept corner decks without changing their local replay paths (#12435)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from ._digest import normalize_sha256
from ._report_verify import get_path, load_committed_report, resolve_committed_path
from .sim_artifact_paths import report_entries
from .sim_batch_fleet_rollups import job_records
from .sim_batch_kept_artifacts import _INCLUDE, _include_path, _read
from .sim_closure_paths import entry_path
from .sim_errors import SimError


def _load(path: str, corner_id: str) -> tuple[str, dict[str, Any]]:
    report = load_committed_report(path, SimError)
    matches = [
        c
        for c in report_entries(report.get("corners"))
        if c.get("corner_id") == corner_id
    ]
    if len(matches) != 1:
        raise SimError(f"{path}: expected exactly one corner with id {corner_id!r}")
    corner = matches[0]
    name = get_path(corner, ("artifacts", "deck"))
    if not isinstance(name, str) or not name:
        raise SimError(f"{path}: no kept deck for corner {corner_id!r}")
    outdir = corner.get("outdir", report.get("outdir"))
    base = resolve_committed_path(outdir, report_path=path) or os.path.dirname(path)
    deck = Path(base) / name
    text = _read(deck) if os.path.isfile(deck) else None
    if not text:
        raise SimError(f"{path}: cannot read a nonempty deck for corner {corner_id!r}")
    return text, _inputs(report, path, corner.get("job_id"))


def _inputs(report: dict[str, Any], path: str, job_id: str | None) -> dict[str, Any]:
    closure = get_path(report, ("environment", "netlist_closure"))
    if not isinstance(closure, list) or not closure:
        raise SimError(f"{path}: missing environment.netlist_closure")
    for index, entry in enumerate(closure):
        key = "runner_sha256" if index and get_path(entry, ("target",)) else "sha256"
        if normalize_sha256(get_path(entry, (key,))) is None:
            raise SimError(f"{path}: missing or invalid netlist_closure[{index}].{key}")
    env = report["environment"]
    if env.get("netlist_sha256") != closure[0]["sha256"]:
        raise SimError(f"{path}: netlist_sha256 disagrees with netlist_closure[0]")
    # A split report keeps the worker digests on the job that ran this corner.
    remote = env.get("remote")
    if isinstance(get_path(remote, ("fleet",)), list):
        remote = next(
            (job for job in job_records(remote) if job and job.get("job_id") == job_id),
            None,
        )
    return {
        "netlist_closure": closure,
        "models_lib_sha256": env.get("models_lib_sha256"),
        "runner_netlist_closure": get_path(remote, ("runner_netlist_closure",)),
        "runner_models_lib_sha256": get_path(remote, ("runner_models_lib_sha256",)),
    }


def _around_netlist(
    text: str, inputs: dict[str, Any], path: str
) -> tuple[str, str, str] | None:
    """Split only at the generated include of this checkout's top netlist.

    Compare both sides verbatim. The argument includes any quotes added by
    collection for spaces. No sentinel string can collide with a real deck.
    """
    match = _INCLUDE.search(text)
    if match is None:
        return None
    top = inputs["netlist_closure"][0]
    if _include_path(match) != entry_path(top, report_path=path, root=None):
        return None
    return text[: match.start("arg")], top["path"], text[match.end("arg") :]


def compare_decks(left: str, right: str, *, corner_id: str) -> dict[str, Any]:
    """Compare a retained corner and its recorded inputs, without running a job."""
    a, inputs_a = _load(left, corner_id)
    b, inputs_b = _load(right, corner_id)
    inputs_match = inputs_a == inputs_b
    deck = "identical"
    if a != b:
        parts = _around_netlist(a, inputs_a, left)
        if parts is not None and parts == _around_netlist(b, inputs_b, right):
            deck = "checkout_path_only"
        else:
            deck = "different"
    return {
        "schema_version": 1,
        "mode": "compare_decks",
        "corner_id": corner_id,
        "status": "match" if inputs_match and deck != "different" else "different",
        "deck": deck,
        "inputs_match": inputs_match,
    }
