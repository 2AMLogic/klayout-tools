"""Feed a search's legal candidates through routing and the project checks (#10005).

The second Phase 4 increment. A search keeps a bounded set of legal
placements (:mod:`macro_packing_candidates`), best first, with the geometry
oracle's verdict alone. :func:`select` tries them in turn through the
existing flow: ``klt gen-compose`` routes the case's ``connectivity[]`` at
the explicit coordinates (:func:`request_for`), every net must be drawn and
land on its pins (:func:`routing_verdict`), the written stream must place
each block where the candidate said (:func:`readback`), and the case's
declared project checks must pass on that stream (:func:`run_checks`). The
first candidate to clear every stage is the placement the flow retains; when
none does, every candidate is reported with the stage that rejected it.
Nothing here changes how compose places a column or an explicit request.

Unlike the verifier and its loaders this module needs ``klayout`` and
``klayout_tools``: it is the consumer of the flow a case declares in
``macro_packing_flow.py``, and it routes nothing on its own.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sysconfig
import time
from dataclasses import dataclass, field, replace
from fractions import Fraction
from pathlib import Path
from typing import Any

import klayout.db as kdb
import macro_packing_hierarchy as hierarchy
from macro_packing_candidates import Candidate
from macro_packing_case import Case
from verify_macro_packing import Placement, verify

from klayout_tools.gen_compose import GenComposeError, compose

#: The stages a candidate clears in turn, after the search's own geometry verdict.
STAGES = ("routing", "readback", "checks")
#: The native status with which each project check passes.
PASS_STATUS = {"drc": "clean", "lvs": "match"}
NM_PER_UM = 1000


@dataclass
class Attempt:
    """One candidate through the flow.

    ``stage`` is the stage that rejected it and ``verdict`` what that stage
    saw; ``None`` and ``"passed"`` when the candidate cleared every stage.
    ``detail`` is what was observed and ``files`` what was written.
    """

    index: int
    candidate: Candidate
    stage: str | None
    verdict: str
    detail: dict[str, Any]
    files: dict[str, Any] = field(default_factory=dict)
    elapsed_ns: int = 0
    #: The compose response of the routed stream, once compose has run.
    composition: dict | None = None

    @property
    def passed(self) -> bool:
        return self.stage is None

    def report(self) -> dict[str, Any]:
        """The attempt as a saved report carries it."""
        verdict = self.candidate.verification
        return {
            "index": self.index,
            "attempts_to_best": self.candidate.attempts,
            "variants": self.candidate.plan.selection,
            **hierarchy.explicit(self.candidate.plan.case, self.candidate.rows),
            "stage_reached": self.stage or STAGES[-1],
            "verdict": self.verdict,
            "failed": {"stage": self.stage, **self.detail} if self.stage else None,
            "open_fraction": verdict["open_fraction"],
            "target_met": verdict["target_met"],
            "elapsed_ns": self.elapsed_ns,
            **self.files,
        }


@dataclass
class Flow:
    """The candidates a case's flow tried, in the search's order."""

    attempts: list[Attempt]
    checks: tuple[str, ...]
    elapsed_ns: int = 0

    @property
    def selected(self) -> Attempt | None:
        return next((a for a in self.attempts if a.passed), None)

    def outcome(self, geometry: str) -> str:
        """The outcome to report beside the search's own ``geometry`` one."""
        if self.selected is not None:
            return "verified_routed" if self.checks else "routed_unchecked"
        return "route_rejected" if self.attempts else geometry


def nm(um: float) -> int:
    """A micrometre coordinate as the exact integer nanometres it replays to."""
    value = Fraction(str(um)) * NM_PER_UM
    if value.denominator != 1:
        raise ValueError(f"{um} um is not on the 1 nm grid")
    return value.numerator


def rebuild(case: Case, entry: dict) -> Candidate:
    """A saved report's ``candidates[]`` entry as the candidate it describes.

    A search report and a flow report carry the same ``variants`` and
    explicit ``placement``. A row names its rectangle exactly when the
    search's witness would: only a size two declared rectangles share needs
    the ``variant`` column.
    """
    plan = next(
        (p for p in hierarchy.plans(case) if p.selection == entry["variants"]), None
    )
    if plan is None:
        raise ValueError(
            "saved placement selects variants unavailable in the current case"
        )
    rows = sorted(
        (
            Placement(
                block,
                nm(target["x"]),
                nm(target["y"]),
                plan.variants[block].width,
                plan.variants[block].height,
            )
            for block, target in entry["placement"]["target_bbox_um"].items()
        ),
        key=lambda row: row.id,
    )
    named = hierarchy._witness_rows(case, plan, rows)
    verdict = verify(case, named)
    if not verdict["geometry_legal"]:
        raise ValueError(
            f"saved placement is illegal in the current case: {verdict['violations']}"
        )
    return Candidate(named, verdict, entry["attempts_to_best"], plan)


def port_locations(case: Case, candidate: Candidate) -> list[dict[str, Any]]:
    """Where every routed connection's port lands, in the composed frame.

    The case's nets are read as its top-level pins are: each port at its
    oriented offset from its rectangle's placed lower-left corner.
    """
    nets = replace(
        candidate.plan.case,
        pins=tuple((net.name, b, p) for net in case.connectivity for b, p in net.pins),
    )
    return hierarchy.pin_locations(nets, candidate.plan, candidate.rows)


def request_for(
    case: Case,
    candidate: Candidate,
    output: Path,
    *,
    case_dir: Path,
    pdk_root: Path | None = None,
) -> dict[str, Any]:
    """The ``klt gen-compose`` request that routes ``candidate``.

    It is the replay request of Phase 2 with the case's nets and router: the
    selected layout per child, the explicit coordinates and the top-level
    pins are exactly what the geometry search reported.
    """
    replay = hierarchy.explicit(candidate.plan.case, candidate.rows)
    request = hierarchy.compose_request(
        case,
        candidate.plan,
        replay,
        case_dir=case_dir,
        output=output,
        cell_name=case.case_id,
    )
    request["connectivity"] = [
        {"net": net.name, "pins": [{"block": b, "port": p} for b, p in net.pins]}
        for net in case.connectivity
    ]
    request["routing"] = dict(case.router or {})
    if pdk_root is not None:
        request["pdk"] = {**(request.get("pdk") or {}), "root": str(pdk_root)}
    return request


def _declared(nets: dict, case: Case) -> bool:
    """Whether the response carries exactly the case's nets, pin for pin."""
    expected = {net.name: net.pins for net in case.connectivity}
    return {
        name: tuple((p["block"], p["port"]) for p in net["pins"])
        for name, net in nets.items()
    } == expected


def routing_verdict(case: Case, composition: dict) -> tuple[str, dict[str, Any]]:
    """``("passed", nets)`` or the routing verdict that rejects the candidate.

    Every declared net must be reported routed, drawn and landed on the pins
    of its blocks; a net that is unrouted, or drawn but not landed on a
    block, fails pin entry.
    """
    nets = {net["net"]: net for net in composition["nets"]}
    declared = [net.name for net in case.connectivity]
    unrouted = sorted(n for n in declared if nets.get(n, {}).get("status") != "routed")
    unlanded = sorted(
        n
        for n in declared
        if n not in unrouted
        and (
            nets[n].get("routed") is not True
            or nets[n].get("landed_on_block") is not True
        )
    )
    summary = [_net_summary(net) for net in composition["nets"]]
    detail = {"nets": summary, "unrouted_nets": unrouted, "unlanded_nets": unlanded}
    if not _declared(nets, case):
        return "incomplete", detail
    if unrouted:
        return "unrouted", detail
    return ("not_landed" if unlanded else "passed"), detail


def _net_summary(net: dict) -> dict[str, Any]:
    """What the router said of one net, with the reason a rejected leg gave."""
    reasons = [leg["reason"] for leg in net.get("legs", []) if leg.get("reason")] or [
        net.get("reason")
    ]
    return {
        **{key: net.get(key) for key in ("net", "status", "routed", "landed_on_block")},
        "reason": next((r for r in reasons if r), None),
    }


def placed_rows(composition: dict, gds: Path) -> list[Placement]:
    """The blocks' instance boxes in the written stream, in nm, by block ID.

    Every instance under the top cell is one block, placed by translation
    alone; its bounding box is read back whatever the cell's own origin.
    """
    ids = {b["placed_cell_name"]: b["id"] for b in composition["blocks"]}
    layout = kdb.Layout()
    layout.read(str(gds))
    (top,) = layout.top_cells()

    def to_nm(value: int) -> int:
        scaled = value * layout.dbu * NM_PER_UM
        if abs(scaled - round(scaled)) > 1e-6:
            raise ValueError("the stream is not on the 1 nm grid")
        return round(scaled)

    rows = []
    for inst in top.each_inst():
        if inst.is_regular_array() or inst.cplx_trans.is_complex() or inst.trans.rot:
            raise ValueError("expected one translation-only instance per block")
        box = inst.bbox()
        rows.append(
            Placement(
                ids[inst.cell.name],
                to_nm(box.left),
                to_nm(box.bottom),
                to_nm(box.width()),
                to_nm(box.height()),
            )
        )
    return sorted(rows, key=lambda row: row.id)


def readback(
    case: Case, composition: dict, gds: Path, candidate: Candidate
) -> tuple[str, dict[str, Any]]:
    """``"passed"`` when the stream places the candidate's blocks.

    The rows read from the stream must be the candidate's own coordinates,
    at the rectangles it named, and pass the geometry oracle there; the
    oracle is never asked to trust the search's report.
    """
    named = {c.id: c.variant for c in candidate.rows}
    rows = [
        replace(row, variant=named[row.id]) for row in placed_rows(composition, gds)
    ]
    geometry = verify(case, rows)
    written = {(r.id, r.x, r.y, r.width, r.height) for r in rows}
    claimed = {(r.id, r.x, r.y, r.width, r.height) for r in candidate.rows}
    if written != claimed:
        return "mismatch", {"written": sorted(written ^ claimed)}
    if not geometry["geometry_legal"]:
        return "illegal", {"violations": geometry["violations"]}
    return "passed", {"geometry": geometry}


def save(path: Path, doc: Any) -> None:
    path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


def digest(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def run_check(
    kind: str, spec: dict, *, gds: Path, out: Path, pdk_root: Path | None = None
) -> dict[str, Any]:
    """One project check through the ``klt`` CLI on the routed stream.

    Its native report is kept beside the stream under ``<kind>.json``; the
    verdict is ``pass`` at the check's passing status, ``fail`` at any other
    status, and ``error`` when the CLI gave none.
    """
    out, gds = out.resolve(), gds.resolve()
    if kind == "lvs":
        request = out / "lvs-request.json"
        save(
            request,
            {
                "schema": "klt.lvs.request/1",
                "layout": {
                    "file": os.path.relpath(gds, out),
                    "deck": spec["deck"],
                    "top": spec["top"],
                },
                "reference": {"netlist": str(spec["reference"]), "top": spec["top"]},
            },
        )
        args = [str(request)]
    else:
        args = [str(gds), "--deck", spec["deck"], "--top", spec["top"]]
    klt = Path(sysconfig.get_path("scripts")) / "klt"
    env = {**os.environ, "PDK_ROOT": str(pdk_root.resolve())} if pdk_root else None
    proc = subprocess.run(
        [klt, kind, *args, "--format", "json"],
        cwd=out,
        capture_output=True,
        text=True,
        env=env,
    )
    try:
        native = json.loads(proc.stdout or proc.stderr)
    except ValueError:
        native = {"error": (proc.stderr or proc.stdout)[-2000:]}
    save(out / f"{kind}.json", native)
    status = native.get("status")
    verdict = "pass" if status == PASS_STATUS[kind] else ("fail" if status else "error")
    return {
        "verdict": verdict,
        "status": status,
        "report": f"{kind}.json",
        "exit_code": proc.returncode,
        "layout_sha256": digest(gds),
    }


def run_checks(
    case: Case,
    composition: dict,
    out: Path,
    *,
    case_dir: Path,
    pdk_root: Path | None = None,
) -> dict:
    """Every check the case declares, on the stream compose wrote in ``out``."""
    gds, top = Path(composition["gds_path"]), composition["cell_name"]
    return {
        kind: run_check(
            kind,
            _resolved(kind, spec, top, case_dir),
            gds=gds,
            out=out,
            pdk_root=pdk_root,
        )
        for kind, spec in case.checks.items()
    }


def _resolved(kind: str, spec: dict, top: str, case_dir: Path) -> dict:
    """A check's declaration with its cell and, for LVS, its netlist resolved."""
    resolved = {**spec, "top": spec.get("top") or top}
    if kind == "lvs":
        resolved["reference"] = (case_dir / spec["reference"]).resolve()
    return resolved


def through(
    case: Case,
    candidate: Candidate,
    index: int,
    out: Path,
    *,
    case_dir: Path,
    pdk_root: Path | None = None,
    checks: Any = run_checks,
) -> Attempt:
    """One candidate through every stage until one rejects it."""
    out.mkdir(parents=True, exist_ok=True)
    start, gds = time.monotonic_ns(), out / "routed.gds"
    files: dict[str, Any] = {"dir": out.name}
    composition: dict = {}

    def done(stage: str | None, verdict: str, detail: dict) -> Attempt:
        spent = time.monotonic_ns() - start
        return Attempt(
            index,
            candidate,
            stage,
            verdict,
            detail,
            files,
            spent,
            composition or None,
        )

    try:
        request = request_for(
            case, candidate, gds, case_dir=case_dir, pdk_root=pdk_root
        )
        save(out / "request.json", request)
        # A relative layout path resolves against the manifest's directory.
        composition.update(compose(request, request_dir=str(case_dir)))
    except (GenComposeError, ValueError, OSError, KeyError) as exc:
        return done("routing", "error", {"error": str(exc)})
    save(out / "compose.json", composition)
    files["output"] = f"{out.name}/routed.gds"
    verdict, detail = routing_verdict(case, composition)
    if verdict != "passed":
        return done("routing", verdict, detail)
    nets_summary = detail["nets"]
    save(
        out / "route.json",
        {"status": "complete", **detail, "output_sha256": digest(gds)},
    )
    verdict, detail = readback(case, composition, gds, candidate)
    if verdict != "passed":
        return done("readback", verdict, detail)
    results = checks(case, composition, out, case_dir=case_dir, pdk_root=pdk_root)
    files["checks"] = {name: f"{out.name}/{r['report']}" for name, r in results.items()}
    failed = {
        name: r["status"] for name, r in results.items() if r["verdict"] != "pass"
    }
    if failed:
        return done("checks", "check_failed", {"checks": failed})
    detail = {
        "route": {"status": "complete", "nets": nets_summary, "unrouted_nets": []},
        "geometry": detail["geometry"],
        "checks": {name: r["status"] for name, r in results.items()},
    }
    return done(None, "passed", detail)


def select(
    case: Case,
    candidates: list[tuple[tuple, Candidate]],
    out: Path,
    *,
    case_dir: Path,
    pdk_root: Path | None = None,
    checks: Any = run_checks,
    exhaust: bool = False,
) -> Flow:
    """Try ``candidates`` best first and keep the first that clears every stage.

    With ``exhaust`` every candidate is tried, for the record; the retained
    placement is still the first to pass.
    """
    start = time.monotonic_ns()
    attempts = []
    for index, (_, candidate) in enumerate(candidates):
        attempt = through(
            case,
            candidate,
            index,
            out / f"candidate-{index}",
            case_dir=case_dir,
            pdk_root=pdk_root,
            checks=checks,
        )
        attempts.append(attempt)
        if attempt.passed and not exhaust:
            break
    return Flow(attempts, tuple(case.checks), time.monotonic_ns() - start)
