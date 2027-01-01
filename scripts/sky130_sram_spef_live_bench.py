#!/usr/bin/env python3
"""Bench, live on the Spot fleet, the `post_route_spef` extraction of the
#9312 shape before and after #9491 (#9372).

Issue #9372 found `parasitics_compute` to be 95% of a ~30 min
`klt place-and-route` with `post_route_spef` on a hand-mapped sky130 `top`
of 120 standard cells around one 1 kB SRAM, and PR #9491 windowed the two
per-fragment lookups most of that stage sampled in. Its evidence was a
synthetic net; the operator returned the issue for a live Spot run that
records the real speedup. This driver is that run. From the source root of a
`repo-script` job on the heavy image -- OpenROAD, a sky130A install or the
network to provision one -- it:

1. builds the shape (the netlist regenerated: 120 cells and `u_sram`) and
   routes it with the fixed wheel: the real `klt place-and-route` with
   `post_route_spef` and `post_route_sdf`, run in process so the pass's own
   `run_extract` call is narrated and timed (`_sky130_sram_spef_leg.py`);
2. runs the control wheel -- the same commit with #9491's change to its one
   module reversed -- over that routed design with `--resume`, so the stages
   are reused and only the merge and the pass run again;
3. checks that the two installed packages differ in that module alone and
   that both legs wrote one SPEF and one parasitics report, and records each
   leg's `parasitics_compute` against the other's and the issue's ~1,690 s
   baseline.

Exit 0 only when every check holds and the fixed leg's `parasitics_compute`
is at most half the control's and half the baseline. ``--route-only`` stops
after step 1's routing with the pass off, for a first look at a shape: exit 0
when it routed and merged, and no speedup claimed. The tarball carries
``dist/after/<wheel>`` and ``dist/control/<wheel>``; a fleet submit must pass
``--commit``, the commit the fixed wheel was built from. The record
(``out/sky130-sram-spef-live-run.json``) and the evidence beside it are kept
in ``docs/design/sky130-sram-spef-live-run.md``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _klt_wheel_venv import ensure_klt_venv, wheel_expected_klayout
from _sky130_sram_spef_checks import (
    HDL_TOPLEVEL,
    ISSUE,
    PDK_VARIANT,
    SCHEMA,
    build_request,
    build_top_netlist,
    canonical_sha256,
    instance_masters,
    json_envelope,
    portable,
    sha256_file,
    sha256_text,
    spef_body,
    spef_differences,
    spef_dnet_hashes,
    spef_summary,
    sram_views,
    wheel_identity,
    write_json,
)
from _sky130_sram_spef_job import (
    collect_evidence,
    image_identity,
    keep,
    klt_json,
    resolve_pdk_root,
    run_cmd,
    start_evidence,
    wheel_diff,
)
from _sky130_sram_spef_verdict import compare_legs, job_verdict

LEG_SCRIPT = Path(__file__).resolve().parent / "_sky130_sram_spef_leg.py"
WHEELS = ("after", "control")
#: Wall seconds each leg may take before it is killed: the after leg places
#: and routes first; the control leg re-merges and runs the unwindowed pass,
#: which the issue measured at 1,690 s on a loaded host and 44 min once.
LEG_TIMEOUT_S = {"after": 2400, "control": 3000}
#: Seconds kept back from every leg for the evidence and the record.
_RESERVE_S = 300
_VERSION_FIELDS = (
    "version",
    "git_commit",
    "git_tag",
    "dirty",
    "is_release",
    "klayout_version",
    "klayout_version_expected",
)
#: The flow's own outputs: the routed DEF and the merged GDS, then the pass's.
_STREAMS = ("top.def", "top.gds")
_PASS_OUTPUTS = ("top_route.spef", "top_route.sdf", "top_route_parasitics.spice")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--wheel-dir", type=Path, default=Path("dist"))
    parser.add_argument(
        "--pdk-root",
        type=Path,
        help="use this PDK root (the directory holding sky130A)",
    )
    parser.add_argument(
        "--work-dir", type=Path, default=Path(".klt/sky130-sram-spef-live-bench")
    )
    parser.add_argument(
        "--record", type=Path, default=Path("out/sky130-sram-spef-live-run.json")
    )
    parser.add_argument("--route-only", action="store_true")
    parser.add_argument(
        "--leg-timeout-s",
        type=float,
        default=0.0,
        help="override both legs' wall-time limits (0: each leg's default)",
    )
    parser.add_argument("--job-budget-s", type=float, default=6600)
    return parser.parse_args(argv)


def _wheel(directory: Path) -> dict[str, Any]:
    """The one wheel under ``directory``: its path, hash and build identity."""
    wheels = sorted(directory.glob("*.whl"))
    if len(wheels) != 1:
        raise RuntimeError(
            f"expected exactly one wheel under {directory}, found {len(wheels)}"
        )
    wheel = wheels[0]
    return {
        "path": str(wheel),
        "sha256": sha256_file(wheel),
        "build": wheel_identity(wheel),
        "klayout_pin": wheel_expected_klayout(wheel),
    }


def _check_identity(record: dict[str, Any]) -> None:
    """The fixed wheel must be built from the commit the job was submitted
    for, so the image's own baked ``klt`` is never the one benched. On the
    fleet (the runner always exports ``RS_SRC_SHA256``) that commit is
    required: a submit without ``--commit`` reaches the job as an empty
    ``RS_COMMIT`` and would otherwise skip this check."""
    commit = (record["wheels"]["after"].get("version") or {}).get("git_commit")
    submitted = record["job"]["rs_commit"]
    if record["job"].get("rs_src_sha256") and not submitted:
        raise RuntimeError(
            "the job was submitted without --commit, so RS_COMMIT is empty and "
            f"the running klt (built from {commit}) cannot be checked; resubmit "
            "with --commit <the commit the fixed wheel was built from>"
        )
    if submitted and commit != submitted:
        raise RuntimeError(
            f"running klt is built from {commit}, not the submitted commit {submitted}"
        )


def _install(work: Path, record: dict[str, Any]) -> dict[str, Path]:
    """A venv per wheel, each wheel's ``klt version`` recorded."""
    pythons: dict[str, Path] = {}
    for label in WHEELS:
        python = ensure_klt_venv(
            Path(record["wheels"][label]["path"]),
            work / f".venv-{label}",
            record["venv_log"],
        )
        _, payload = klt_json(python.parent / "klt", ["version"], cwd=work)
        record["wheels"][label]["version"] = {
            name: payload.get(name) for name in _VERSION_FIELDS
        }
        pythons[label] = python
    return pythons


def _pdk(
    python: Path, args: argparse.Namespace, record: dict[str, Any]
) -> dict[str, Path]:
    """Point ``PDK_ROOT`` at the image's, the given or a provisioned sky130A
    install, record what ``klt`` resolves there, and return the SRAM's views
    -- each re-hashed, since they are what the request names."""
    root, via = resolve_pdk_root(
        python, explicit=args.pdk_root, log=record.setdefault("pdk_log", [])
    )
    os.environ["PDK_ROOT"] = str(root)
    code, found = klt_json(
        python.parent / "klt", ["pdk", "find", "--pdk", PDK_VARIANT], cwd=Path.cwd()
    )
    if code != 0 or not found:
        raise RuntimeError(f"klt pdk find --pdk {PDK_VARIANT} failed: {found}")
    record["pdk"] = {
        key: found.get(key)
        for key in ("variant", "version", "commit", "layout", "resolved_via", "install")
    }
    record["pdk_root"] = {"path": str(root), "resolved_via": via}
    libs_ref = Path(
        (found.get("assets") or {}).get("libs_ref")
        or Path(root) / PDK_VARIANT / "libs.ref"
    )
    views = sram_views(libs_ref)
    record["sram"] = {
        name: {
            "path": str(path),
            "sha256": sha256_file(path),
            "size": path.stat().st_size,
        }
        for name, path in views.items()
    }
    return views


def _leg_files(
    flow_dir: Path, leg_dir: Path, keep_as: str, *, stream: bool
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Hash what a leg wrote -- the flow's streams and the pass's outputs --
    and ship the pass's outputs (the streams too, under ``stream``: once,
    since the control leg re-merges the same DEF). The SPEF is hashed twice:
    whole, and its body below the build-stamped header. Returns the hashes
    and the SPEF's summary."""
    files: dict[str, Any] = {}
    for name in (*_STREAMS, *_PASS_OUTPUTS):
        path = flow_dir / name
        if path.is_file():
            files[name] = sha256_file(path)
    for name in _PASS_OUTPUTS + (_STREAMS if stream else ()):
        keep(flow_dir / name, f"{keep_as}/{name}")
    summary: dict[str, Any] | None = None
    spef = flow_dir / "top_route.spef"
    if spef.is_file():
        text = spef.read_text(errors="replace")
        files["spef_body"] = sha256_text(spef_body(text))
        summary = spef_summary(text)
        write_json(leg_dir / "spef_dnets.json", spef_dnet_hashes(text))
    parasitics = leg_dir / "parasitics.json"
    if parasitics.is_file():
        try:
            files["parasitics"] = canonical_sha256(json.loads(parasitics.read_text()))
        except ValueError:  # a report killed mid-write is no report
            files["parasitics"] = None
    return files, summary


def _leg(
    python: Path, name: str, request: Path, work: Path, *, timeout: float, resume: bool
) -> dict[str, Any]:
    """One leg in its venv's interpreter, then its record: the outcome, the
    captured extraction, the response's fields (paths made portable) and the
    hashes of what it wrote. A leg that wrote no ``leg.json`` -- killed, or
    dead before its own handler -- is recorded from what the runner saw."""
    leg_dir = work / "legs" / name
    flow_dir = work / "route" / "flow"
    # The legs share the routed design. Each must write its own pass outputs.
    for output in _PASS_OUTPUTS:
        (flow_dir / output).unlink(missing_ok=True)
    result = run_cmd(
        [
            str(python),
            str(LEG_SCRIPT),
            "--request",
            str(request),
            "--output-dir",
            str(leg_dir),
            *(["--resume"] if resume else []),
        ],
        cwd=Path.cwd(),
        timeout=timeout,
        stdout=leg_dir / "stdout.log",
        stderr=leg_dir / "stderr.log",
    )
    for part in ("leg.json", "response.json", "error.json", "stderr.log"):
        keep(leg_dir / part, f"{name}/{part}")
    saved = leg_dir / "leg.json"
    leg = json_envelope(saved.read_text()) if saved.is_file() else {}
    outcome = "timeout" if result["timeout"] else "failed"
    if leg.get("exit_code") == 0 and not result["timeout"]:
        outcome = "completed"
    log = leg_dir / "stderr.log"
    files, summary = _leg_files(flow_dir, leg_dir, name, stream=not resume)
    return {
        "outcome": outcome,
        "exit_code": leg.get("exit_code", result["exit_code"]),
        "timeout": result["timeout"],
        "wall_s": result["wall_s"],
        "resume_requested": resume,
        "klt": leg.get("klt"),
        "extraction": leg.get("extraction"),
        "response": portable(leg.get("response")),
        "warning_count": leg.get("warning_count"),
        "error": portable(leg.get("error")),
        "stderr_tail": log.read_text(errors="replace")[-2000:] if log.is_file() else "",
        "files": files,
        "spef": summary,
    }


def _routed(leg: dict[str, Any]) -> bool:
    return (
        leg.get("outcome") == "completed"
        and (leg.get("response") or {}).get("stage_reached") == "route"
    )


def _dnet_hashes(work: Path, name: str) -> dict[str, str]:
    path = work / "legs" / name / "spef_dnets.json"
    return json_envelope(path.read_text()) if path.is_file() else {}


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    started = time.monotonic()
    work = args.work_dir.resolve()
    work.mkdir(parents=True, exist_ok=True)
    start_evidence(work / "evidence")
    record: dict[str, Any] = {
        "schema": SCHEMA,
        "issue": ISSUE,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "route_only": args.route_only,
        "job": {
            "rs_commit": os.environ.get("RS_COMMIT") or None,
            "rs_src_sha256": os.environ.get("RS_SRC_SHA256") or None,
            "python": sys.version.split()[0],
            "arguments": {key: str(value) for key, value in vars(args).items()},
        },
        "wheels": {},
        "legs": {},
        "venv_log": [],
        "pdk_log": [],
    }
    failure: str | None = None

    def save() -> None:
        """The record, with the evidence copied beside it: written between the
        legs as well as at the end, so a control leg that dies leaves the
        after leg's result and files on disk."""
        record["verdict"] = job_verdict(record, failure=failure)
        record["wall_s"] = round(time.monotonic() - started, 1)
        record["evidence"] = collect_evidence(args.record.parent)
        write_json(args.record, record)

    def leg_timeout(label: str) -> float:
        left = args.job_budget_s - (time.monotonic() - started) - _RESERVE_S
        return min(args.leg_timeout_s or LEG_TIMEOUT_S[label], left)

    try:
        record["job"]["image"] = image_identity()
        for label in WHEELS:
            record["wheels"][label] = _wheel(args.wheel_dir / label)
        pythons = _install(work, record)
        _check_identity(record)
        record["wheel_diff"] = wheel_diff(work / ".venv-after", work / ".venv-control")
        views = _pdk(pythons["after"], args, record)

        route = work / "route"
        route.mkdir(parents=True, exist_ok=True)
        text = build_top_netlist()
        netlist = route / f"{HDL_TOPLEVEL}.v"
        netlist.write_text(text)
        keep(netlist, "inputs/top.v")
        record["netlist"] = {
            "sha256": sha256_text(text),
            "masters": instance_masters(text),
        }
        request_path = route / "request.json"
        request = build_request(
            netlist, views, outputs_dir=route / "flow", spef=not args.route_only
        )
        write_json(request_path, request)
        keep(request_path, "inputs/request.json")
        record["request"] = portable(request)

        after = _leg(
            pythons["after"],
            "after",
            request_path,
            work,
            timeout=leg_timeout("after"),
            resume=False,
        )
        record["legs"]["after"] = after
        save()
        if args.route_only:
            record["legs"]["control"] = {"outcome": "not_requested"}
        elif _routed(after):
            record["legs"]["control"] = _leg(
                pythons["control"],
                "control",
                request_path,
                work,
                timeout=leg_timeout("control"),
                resume=True,
            )
        else:
            record["legs"]["control"] = {
                "outcome": "skipped",
                "reason": "the after leg did not route",
            }
        record["comparison"] = compare_legs(after, record["legs"]["control"])
        record["comparison"]["differing_dnet_blocks"] = spef_differences(
            _dnet_hashes(work, "after"), _dnet_hashes(work, "control")
        )
    except Exception as exc:  # the record must say what stopped the run
        failure = f"{type(exc).__name__}: {exc}"
        record["failure"] = failure
        record["failure_traceback_tail"] = traceback.format_exc()[-4000:]

    save()
    print(json.dumps({"record": str(args.record), **record["verdict"]}, indent=2))
    if failure:
        print(failure, file=sys.stderr)
    return record["verdict"]["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
