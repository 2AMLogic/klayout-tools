"""Score layout benchmark submissions against the frozen task netlist."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from typing import Any

import design_agent_benchmark_external as ext
import design_agent_benchmark_layout as layout
from design_agent_benchmark_layout_shim import _sha256_file


class LayoutExecutorError(Exception):
    """The harness (not the agent) could not run or record something. Raised
    instead of writing a record that would fail the protocol's own validator."""


def artifact_area_um2(gds: Path, top: str) -> float:
    """Bounding-box area of the top cell in um^2 -- the protocol's primary
    score. Integer database-unit arithmetic, rounded for exact re-derivation."""
    import klayout.db as pya

    lay = pya.Layout()
    lay.read(str(gds))
    box = lay.cell(top).bbox()
    return round(box.width() * box.height() * lay.dbu * lay.dbu, 6)


def _json_sha256(value: Any) -> str:
    return hashlib.sha256(layout.canonical_json(value).encode("ascii")).hexdigest()


#: Members of a drc/lvs report that vary between runs of the same artifact
#: (timestamps, durations) or by machine (scratch / checkout paths).
_VOLATILE_KEYS = frozenset(
    {"generated_at", "timestamp", "duration_s", "wall_s", "elapsed_s"}
)
_PATH_KEYS = frozenset(
    {"file", "path", "layout", "output", "netlist", "workdir", "reference"}
)


def _stable_report(report: Any) -> Any:
    """A report minus members that change without changing the verdict, so
    ``report_sha256`` re-derives exactly from a re-score of the same artifact."""
    if isinstance(report, dict):
        return {
            key: _stable_report(value)
            for key, value in report.items()
            if key not in _VOLATILE_KEYS
            and not (key in _PATH_KEYS and isinstance(value, str) and "/" in value)
        }
    if isinstance(report, list):
        return [_stable_report(value) for value in report]
    return report


def _run_gate_checks(
    artifact: Path, netlist: Path, netlist_sha: str, top: str, workdir: Path
) -> dict[str, Any]:
    """:func:`layout.run_checks` on a private copy, except that a tool error on
    the artifact (e.g. LVS finding no ``top`` cell in a layout with no devices)
    is that check *failing* -- ``status: "error"`` -- rather than a harness
    crash, so a broken layout is an ``invalid_*`` outcome, not an agent error."""
    from klayout_tools.drc import DrcError, run_drc
    from klayout_tools.lvs import LvsError, run_lvs

    workdir.mkdir(parents=True, exist_ok=True)
    private = workdir / "scored.gds"
    shutil.copyfile(artifact, private)
    sha = _sha256_file(private)

    def scrub(exc: Exception) -> str:
        return str(exc).replace(str(private), "scored.gds")

    try:
        drc: dict[str, Any] = run_drc(str(private), layout.GATE_DECK)
    except DrcError as exc:
        drc = {
            "status": "error",
            "error": scrub(exc),
            "provenance": {"input": {"content_hash": f"sha256:{sha}"}},
        }
    try:
        lvs: dict[str, Any] = run_lvs(
            json.dumps(
                {
                    "schema": "klt.lvs.request/1",
                    "layout": {
                        "file": str(private),
                        "deck": layout.GATE_DECK,
                        "top": top,
                    },
                    "reference": {"netlist": str(netlist), "top": top},
                }
            )
        )
    except LvsError as exc:
        lvs = {
            "status": "error",
            "error": scrub(exc),
            "environment": {"layout_sha256": sha, "reference_sha256": netlist_sha},
        }
    return {"drc_report": drc, "lvs_report": lvs, "checked_sha256": sha}


def _external_reports(
    protocol: dict[str, Any],
    artifact: Path,
    netlist: Path,
    netlist_sha: str,
    top: str,
    workdir: Path,
) -> dict[str, Any]:
    """Magic and Netgen on a private copy, under the protocol's waived rules.
    A checker that cannot run is a harness fault, not the agent's: it raises
    rather than recording a failure the agent did not cause."""
    from klayout_tools.pdk import find_pdk_for_deck

    reports = ext.run_external_checks(
        artifact,
        top,
        netlist,
        workdir,
        pdk=find_pdk_for_deck(layout.GATE_DECK),
        waives=layout.waived_rules(protocol),
    )
    for name, report in reports.items():
        if report["status"] == "error":
            raise LayoutExecutorError(
                f"independent {name} check could not run: {report.get('error')}"
            )
        reports[name] = {k: v for k, v in report.items() if k != "log"}
    return reports


def score_artifact(
    task: dict[str, Any],
    repo_root: Path,
    artifact: Path,
    workdir: Path,
    *,
    protocol: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Re-derive the protocol's validity gate on ``artifact`` (a harness-owned
    copy) and, when it passes, the score. Returns ``status``, ``validity``,
    ``score`` and the gate ``verdict``; the agent's own checks are never read.
    A protocol with independent checkers passes a check only when klt and the
    checker agree (protocol 2.0.0, issue #10783)."""
    top = task["reference_layout"]["cell_name"]
    netlist = repo_root / task["frozen_netlist"]["path"]
    netlist_sha = task["frozen_netlist"]["sha256"]
    sha = _sha256_file(artifact)
    checks = _run_gate_checks(artifact, netlist, netlist_sha, top, workdir)
    drc, lvs = checks["drc_report"], checks["lvs_report"]
    verdict = layout.gate_verdict(sha, checks, netlist_sha)
    external = None
    if protocol is not None and layout.external_declared(protocol):
        external = _external_reports(
            protocol, artifact, netlist, netlist_sha, top, workdir
        )
        for name in ("drc", "lvs"):
            verdict[name] = verdict[name] and ext.external_passes(external[name])
        for name, report in external.items():
            if report["gds_sha256"] != sha:
                verdict["provenance"] = False
                verdict["provenance_errors"].append(
                    f"independent {name} report checked another GDS"
                )
        if external["lvs"].get("netlist_sha256") != netlist_sha:
            verdict["provenance"] = False
            verdict["provenance_errors"].append("independent lvs used another netlist")
        verdict["failed"] = [
            name for name in ("drc", "lvs", "provenance") if not verdict[name]
        ]
    validity = {
        "drc": {
            "status": drc["status"],
            "gds_sha256": str(drc["provenance"]["input"]["content_hash"]).removeprefix(
                "sha256:"
            ),
            "report_sha256": _json_sha256(_stable_report(drc)),
        },
        "lvs": {
            "status": lvs["status"],
            "gds_sha256": lvs["environment"]["layout_sha256"],
            "report_sha256": _json_sha256(_stable_report(lvs)),
            "netlist_sha256": lvs["environment"]["reference_sha256"],
        },
    }
    if external is not None:
        validity["external"] = external
    if not verdict["provenance"]:
        status = "invalid_provenance"
    elif not verdict["drc"]:
        status = "invalid_drc"
    elif not verdict["lvs"]:
        status = "invalid_lvs"
    else:
        status = layout.SCORED_STATUS
    score = (
        {
            "area_um2": artifact_area_um2(artifact, top),
            "utilization": None,
            "sim_margin": None,
        }
        if status == layout.SCORED_STATUS
        else None
    )
    return {"status": status, "validity": validity, "score": score, "verdict": verdict}
