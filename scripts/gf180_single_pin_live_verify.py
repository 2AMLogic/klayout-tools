#!/usr/bin/env python3
"""Live-verify, on a real gf180mcu install, that a routed block carrying
unrouted single-pin DEF net markers composes after the #9197 producer fix.

#9197 moved the 2 dbu marker `klt place-and-route` draws for an unrouted
single-pin DEF net (#1488) onto even source-dbu edges, because `klt
gen-compose` coarsens a gf180mcu block from its DEF's 0.0005 um onto the
family's required 0.001 um stream dbu only when every coordinate halves
exactly (gf180-trng#1075). Its regression tests run on a sky130 fixture;
this driver is the live half (issue #9202): run from the source root of a
Spot `repo-script` job whose image carries OpenROAD and a gf180mcuD install,
it re-merges the reported reproducer -- the `ring` block of
2AMLogic/gf180-trng, `layout/digital/trng_top` -- under a `klt` wheel built
from the commit under test and records the three acceptance boxes of #9202:

1. every 2 x 2 dbu shape carrying the DEF net-name property (property 1) on
   the merged GDS's top cell has even edges, one per marker the merge reports;
2. `klt gen-compose` no longer refuses the block over a marker; a refusal
   naming any other shape is reported with its layer and coordinate;
3. `klt extract --def-net-names` still gives each single-pin net its DEF name.

A control composes the *committed* stream, whose six markers are known to
be odd-edged, and must still be refused over the required dbu -- or the
composer under test is not the enforcing one and a pass proves nothing.

The tarball carries, beside this tree, ``dist/<wheel>`` and the
reproducer's inputs under ``inputs/gf180-trng/``; every input is re-hashed
against its pin before anything is installed, and the running ``klt`` must
report the submitted commit. Exit 0 only when every box holds for the
`from-def` leg and the control was refused; ``--with-route`` adds a bounded
fresh route of the same netlist whose odd-edged marker fails the run. The
record (``out/gf180-single-pin-live-run.json``) and the re-run commands are
kept in ``docs/design/gf180-single-pin-markers-live-run.md``.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _gf180_single_pin_checks import (
    ABSTRACT_CELLS,
    BLOCK_ID,
    DECK,
    GF180_TRNG_COMMIT,
    GF180_TRNG_REPO,
    HDL_TOPLEVEL,
    INPUTS,
    ISSUE,
    MERGE_FIELDS,
    PDK_VARIANT,
    PNR_REQUEST,
    SCHEMA,
    _portable,
    _rel,
    _scrub,
    check_klt_identity,
    compose_request,
    def_single_pin_nets,
    evaluate_leg,
    is_dbu_refusal,
    markers_taken_exactly,
    parse_refusal,
    refusal_names_a_marker,
    scan_single_pin_markers,
    sha256_file,
    verify_inputs,
    wheel_expected_klayout,
    write_json,
)
from _gf180_single_pin_job import (
    collect_evidence,
    ensure_klt_venv,
    ensure_pdk,
    keep,
    parse_args,
    run_klt,
)

_VENV_READY_ENV = "GF180_SINGLE_PIN_VERIFY_VENV_READY"


def _compose(
    klt: str, work: Path, name: str, gds_path: Path, keep_as: str
) -> dict[str, Any]:
    """Step 3 of the body over one stream: compose the block for gf180mcu and
    keep the refusal verbatim when it is refused."""
    output = work / f"{name}_composed.gds"
    cell_name = f"fp_{name}"
    request_path = work / f"{name}_compose_request.json"
    write_json(request_path, compose_request(gds_path, output, cell_name))
    keep(request_path, f"{keep_as}/compose_request.json")
    result = run_klt(
        klt,
        ["gen-compose", str(request_path)],
        cwd=work,
        save=work / f"{name}_gen_compose.json",
    )
    keep(output, f"{keep_as}/composed.gds")
    keep(work / f"{name}_gen_compose.json", f"{keep_as}/gen_compose.json")
    payload = result.pop("payload") or {}
    refusal = parse_refusal(_scrub((result["error"] or {}).get("message")))
    refusal["is_dbu_refusal"] = is_dbu_refusal(refusal)
    return {
        "request": compose_request(
            Path(_rel(str(gds_path)) or ""), Path(_rel(str(output)) or ""), cell_name
        ),
        "exit_code": result["exit_code"],
        "timeout": result["timeout"],
        "wall_s": result["wall_s"],
        "refusal": refusal,
        "dbu_um": payload.get("dbu_um"),
        "gds_path": _rel(payload.get("gds_path")),
        "rescale_warnings": _portable(
            [
                warning
                for warning in payload.get("warnings", [])
                if "rescaled" in warning
            ]
        ),
        "stderr_tail": _scrub(result["stderr_tail"]) if result["exit_code"] else "",
    }


def _extract(
    klt: str, work: Path, name: str, gds_path: Path, keep_as: str
) -> dict[str, Any]:
    """Step 4 of the body: `klt extract --def-net-names`, shaped as the
    reproducer's own extraction (gf180-trng ``layout/digital/lvs.py``)."""
    result = run_klt(
        klt,
        [
            "extract",
            str(gds_path),
            "--deck",
            DECK,
            "--top",
            HDL_TOPLEVEL,
            "--abstract-cells",
            ABSTRACT_CELLS,
            "--def-net-names",
            "--pdk",
            PDK_VARIANT,
            "-o",
            str(work / f"{name}.spice"),
        ],
        cwd=work,
        save=work / f"{name}_extract.json",
    )
    keep(work / f"{name}.spice", f"{keep_as}/extracted.spice")
    keep(work / f"{name}_extract.json", f"{keep_as}/extract.json")
    payload = result.pop("payload") or {}
    provenance = payload.get("provenance") or {}
    return {
        "exit_code": result["exit_code"],
        "timeout": result["timeout"],
        "wall_s": result["wall_s"],
        "error": _portable(result["error"]),
        "status": payload.get("status"),
        "net_count": payload.get("net_count"),
        "pin_count": payload.get("pin_count"),
        "nets": [
            {"name": net.get("name"), "pin": net.get("pin")}
            for net in payload.get("nets", [])
        ],
        "provenance": _portable(
            {
                key: provenance.get(key)
                for key in ("klt_version", "klt_git_commit", "klayout_version", "pdk")
            }
        ),
        "stderr_tail": _scrub(result["stderr_tail"]) if result["exit_code"] else "",
    }


def _verify_stream(
    klt: str, work: Path, name: str, gds_path: Path, keep_as: str
) -> dict[str, Any]:
    """Steps 2-4 of the body over one merged stream: scan the markers,
    compose, and extract."""
    leg_dir = work / name
    leg_dir.mkdir(parents=True, exist_ok=True)
    keep(gds_path, f"{keep_as}/{Path(gds_path).name}")
    scan = scan_single_pin_markers(gds_path, HDL_TOPLEVEL)
    compose = _compose(klt, leg_dir, "block", gds_path, keep_as)
    compose["refusal"]["names_a_marker"] = refusal_names_a_marker(
        compose["refusal"], scan["markers"]
    )
    step: dict[str, Any] = {"scan": scan, "compose": compose}
    if compose["exit_code"] == 0:
        step["composed_markers"] = markers_taken_exactly(
            scan["markers"],
            leg_dir / "block_composed.gds",
            f"{BLOCK_ID}__{HDL_TOPLEVEL}",
        )
    step["extract"] = _extract(klt, leg_dir, "block", gds_path, keep_as)
    return step


def _leg(
    klt: str,
    work: Path,
    name: str,
    request: dict[str, Any],
    args: list[str],
    timeout: float | None,
) -> dict[str, Any]:
    """One place-and-route leg: produce the merged GDS, then verify it."""
    leg_dir = work / name
    leg_dir.mkdir(parents=True, exist_ok=True)
    request_path = leg_dir / "request.json"
    write_json(request_path, request)
    keep(request_path, f"{name}/request.json")
    result = run_klt(
        klt,
        ["place-and-route", str(request_path), *args],
        cwd=leg_dir,
        timeout=timeout,
        save=leg_dir / "place_and_route.json",
    )
    keep(leg_dir / "place_and_route.json", f"{name}/place_and_route.json")
    payload = result.pop("payload") or {}
    for key in ("def_path", "verilog_path"):
        keep(
            payload.get(key),
            f"{name}/{Path(payload[key]).name}" if payload.get(key) else "",
        )
    leg: dict[str, Any] = {
        "request": dict(
            {key: request[key] for key in request if key != "outputs"},
            netlist=_rel(request["netlist"]),
        ),
        "args": [_rel(arg) for arg in args],
        "merge": {
            "exit_code": result["exit_code"],
            "timeout": result["timeout"],
            "wall_s": result["wall_s"],
            "error": _portable(result["error"]),
            "stderr_tail": _scrub(result["stderr_tail"]) if result["exit_code"] else "",
            "payload": _portable(
                {key: payload[key] for key in MERGE_FIELDS if key in payload}
            ),
            "def_path": _rel(payload.get("def_path")),
            "gds_path": _rel(payload.get("gds_path")),
        },
    }
    # The raw absolute path is what the later steps open; the record keeps
    # the shipped-relative spelling above.
    gds_path = payload.get("gds_path")
    if result["exit_code"] == 0 and gds_path and Path(gds_path).is_file():
        leg.update(_verify_stream(klt, work, f"{name}_verify", Path(gds_path), name))
        leg["outcome"] = "merged"
    else:
        leg["outcome"] = "timeout" if result["timeout"] else "not_merged"
    return leg


def _resolve_klt(
    args: argparse.Namespace, record: dict[str, Any], work: Path, argv: list[str]
) -> str:
    """The pinned ``klt``: the shipped wheel in a venv this process re-executes
    into (so `klayout.db` for the scans is the wheel's own engine), or
    ``--klt`` as given. Records the wheel's hash and the version envelope."""
    if args.klt:
        klt = shutil.which(args.klt) or args.klt
        record["klt"] = {"source": "provided", "path": _rel(klt)}
    else:
        wheels = sorted(args.wheel_dir.glob("*.whl"))
        if len(wheels) != 1:
            raise RuntimeError(
                f"expected exactly one wheel under {args.wheel_dir}, "
                f"found {len(wheels)}"
            )
        wheel = wheels[0]
        record["klt"] = {
            "source": "wheel",
            "wheel": _rel(str(wheel)),
            "wheel_sha256": sha256_file(wheel),
            "klayout_pin": wheel_expected_klayout(wheel),
        }
        venv = work / ".klt-venv"
        saved = venv.parent / "gf180-install-log.json"
        if saved.is_file():
            previous = json.loads(saved.read_text())
            record["venv_log"] = previous.get("venv_log", [])
            record["pdk_log"] = previous.get("pdk_log", [])
            record["pdk"] = previous.get("pdk", {})
            record["pdk_root"] = record["pdk_root"] or previous.get("pdk", {}).get(
                "store"
            )
        if not os.environ.get(_VENV_READY_ENV):
            python = ensure_klt_venv(wheel, venv, record["venv_log"])
            if not args.pdk_root:
                record["pdk"] = {
                    "store": str(ensure_pdk(python, record.setdefault("pdk_log", [])))
                }
            # The install logs belong to this life; the re-exec starts a
            # fresh record, so they are left beside the venv for it to pick up.
            write_json(venv.parent / "gf180-install-log.json", record)
            os.environ[_VENV_READY_ENV] = "1"
            os.environ["PATH"] = (
                f"{python.parent}{os.pathsep}{os.environ.get('PATH', '')}"
            )
            os.execv(str(python), [str(python), os.path.abspath(__file__), *argv])
        klt = shutil.which("klt") or str(venv / "bin" / "klt")
    version = run_klt(klt, ["version"], cwd=work)
    payload = version.pop("payload") or {}
    record["klt"]["version"] = {
        key: payload.get(key)
        for key in (
            "version",
            "git_commit",
            "git_tag",
            "dirty",
            "is_release",
            "klayout_version",
            "klayout_version_expected",
        )
    }
    return klt


def _resolve_pdk(klt: str, work: Path, record: dict[str, Any]) -> dict[str, Any]:
    """Point ``PDK_ROOT`` (layer 1 of ``klt pdk``'s search order) at the
    shipped or provisioned install and record what ``klt`` resolves there."""
    root = record.get("pdk_root")
    if root is None:
        raise RuntimeError(
            "no PDK install: pass --pdk-root or ship a wheel to provision one"
        )
    os.environ["PDK_ROOT"] = str(root)
    found = run_klt(klt, ["pdk", "find", "--pdk", PDK_VARIANT], cwd=work)
    payload = found.pop("payload") or {}
    if found["exit_code"] != 0 or not payload:
        raise RuntimeError(f"klt pdk find --pdk {PDK_VARIANT} failed: {found['error']}")
    record["pdk"].update(
        {
            key: payload.get(key)
            for key in ("variant", "version", "commit", "resolved_via", "layout")
        }
    )
    return record["pdk"]


def _maybe_route_leg(
    args: argparse.Namespace,
    started: float,
    record: dict[str, Any],
    netlist: str,
    klt: str,
    work: Path,
) -> None:
    """The supplementary fresh route: step 1 of the body as a full
    `target_stage: route` run, within the time left before the job's cap."""
    if not shutil.which("openroad"):
        record["legs"]["route"] = {
            "outcome": "skipped",
            "reason": "openroad not on PATH",
        }
        return
    budget = args.job_budget_s - (time.monotonic() - started) - 900
    timeout = min(args.route_timeout_s, budget)
    if timeout < 600:
        record["legs"]["route"] = {
            "outcome": "skipped",
            "reason": f"only {timeout:.0f}s left before the job budget",
        }
        return
    request = dict(
        PNR_REQUEST, netlist=netlist, outputs={"dir": str(work / "route" / ".klt")}
    )
    route = _leg(klt, work, "route", request, ["--pdk", PDK_VARIANT], timeout)
    if route["outcome"] == "merged":
        route["acceptance"] = evaluate_leg(route, record["expected_single_pin_nets"])
    record["legs"]["route"] = route


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    argv = list(sys.argv[1:]) if argv is None else list(argv)
    started = time.monotonic()
    work = args.work_dir.resolve()
    work.mkdir(parents=True, exist_ok=True)
    record: dict[str, Any] = {
        "pdk_root": args.pdk_root and str(args.pdk_root.expanduser().resolve()),
        "pdk": {},
        "pdk_log": [],
        "schema": SCHEMA,
        "issue": ISSUE,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "job": {
            "rs_commit": os.environ.get("RS_COMMIT") or None,
            "rs_src_sha256": os.environ.get("RS_SRC_SHA256") or None,
            "python": sys.version.split()[0],
            "arguments": {key: str(value) for key, value in vars(args).items()},
        },
        "block": {
            "repo": GF180_TRNG_REPO,
            "commit": GF180_TRNG_COMMIT,
            "id": BLOCK_ID,
            "hdl_toplevel": HDL_TOPLEVEL,
        },
        "legs": {},
        "venv_log": [],
    }
    failure: str | None = None
    control_refused = False
    try:
        record["block"]["inputs"] = verify_inputs(args.inputs_dir, INPUTS)
        def_text = (args.inputs_dir / "layout/digital/trng_top.def").read_text(
            errors="replace"
        )
        record["expected_single_pin_nets"] = sorted(def_single_pin_nets(def_text))
        klt = _resolve_klt(args, record, work, argv)
        _resolve_pdk(klt, work, record)
        check_klt_identity(record)

        netlist = str((args.inputs_dir / "design/trng_top/trng_top.synth.v").resolve())
        def_path = str((args.inputs_dir / "layout/digital/trng_top.def").resolve())
        from_def_request = dict(
            PNR_REQUEST,
            netlist=netlist,
            outputs={"dir": str(work / "from_def" / ".klt")},
        )
        leg = _leg(
            klt,
            work,
            "from_def",
            from_def_request,
            ["--from-def", def_path, "--pdk", PDK_VARIANT],
            None,
        )
        leg["acceptance"] = evaluate_leg(leg, record["expected_single_pin_nets"])
        record["legs"]["from_def"] = leg

        committed = (args.inputs_dir / "layout/digital/trng_top.gds").resolve()
        control_dir = work / "control"
        control_dir.mkdir(parents=True, exist_ok=True)
        control_scan = scan_single_pin_markers(committed, HDL_TOPLEVEL)
        control_compose = _compose(klt, control_dir, "committed", committed, "control")
        control_compose["refusal"]["names_a_marker"] = refusal_names_a_marker(
            control_compose["refusal"], control_scan["markers"]
        )
        control_refused = is_dbu_refusal(control_compose["refusal"])
        record["control"] = {"scan": control_scan, "compose": control_compose}

        if args.with_route:
            _maybe_route_leg(args, started, record, netlist, klt, work)
        else:
            record["legs"]["route"] = {"outcome": "not_requested"}
    except Exception as exc:  # the record must say what stopped the run
        failure = f"{type(exc).__name__}: {exc}"
        record["failure"] = failure
        record["failure_traceback_tail"] = traceback.format_exc()[-4000:]

    from_def = (record["legs"].get("from_def") or {}).get("acceptance") or {}
    route_boxes = (record["legs"].get("route") or {}).get("acceptance") or {}
    primary_passed = bool(from_def) and from_def["all_passed"]
    route_marker_failure = (
        bool(route_boxes) and not route_boxes["markers_even_edged"]["passed"]
    )
    passed = (
        primary_passed
        and control_refused
        and not route_marker_failure
        and failure is None
    )
    record["verdict"] = {
        "from_def_all_boxes_passed": primary_passed,
        "control_refused": control_refused,
        "route_odd_edged_marker": route_marker_failure,
        "exit_code": 0 if passed else 1,
    }
    record["wall_s"] = round(time.monotonic() - started, 1)
    record["evidence"] = collect_evidence(args.record.parent)
    write_json(args.record, record)
    print(json.dumps({"record": str(args.record), **record["verdict"]}, indent=2))
    if failure:
        print(failure, file=sys.stderr)
    return record["verdict"]["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
