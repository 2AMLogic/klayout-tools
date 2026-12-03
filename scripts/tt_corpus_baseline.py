#!/usr/bin/env python3
"""Measure a pinned Tiny Tapeout sample using the Phase 1 cache and klt synthesize.

From the repository root, with the snapshot's klt, Yosys (bundled yosys-abc)
and sky130A open_pdks revision installed and klt/yosys on PATH:

    python scripts/tt_corpus_fetch.py --shuttle tt06 --pdk sky130A \
        --index-file tests/corpus/tt06_sky130_sample.json
    python scripts/tt_corpus_baseline.py --output tests/corpus/tt_sky130_baseline.json

Without --sample the four-design Phase 2 sample is measured and the report
has its published shape. --sample names another sample file in the same
schema; a sample that lists ``shuttles`` may carry a ``shuttle`` per project,
and its report lists the shuttles, the distribution of count and area over
the measured designs, and the exclusions by reason instead of one shuttle.
Rows with analog pins are excluded before synthesis. The wide sample is
drawn and ingested by scripts/tt_corpus_draw.py.

Both commands accept --cache-dir. The second reads only local inputs and uses
a fresh synthesis directory for each design. Compare its output across runs
with cmp. The shared pins apply to every row carrying an instance_count.

A design whose sample entry records a positive clock_hz is also timed, after
mapping and without touching the synthesis request: klt sta reads a
digest-checked copy of the mapped netlist under one ideal clock on clk at
that rate and needs OpenROAD on PATH. A constrained, finite worst setup slack
is recorded as worst_slack_ns; anything else, including a clock_hz of zero,
leaves a timing_exclusion_reason beside the area. The OpenROAD that produced
the admitted slacks is pinned beside the synthesis tools.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import re
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path
from typing import Any

import yaml
from tt_corpus_baseline_summary import (
    EXCLUSION_CATEGORIES as EXCLUSION_CATEGORIES,
)
from tt_corpus_baseline_summary import (
    distribution as distribution,
)
from tt_corpus_baseline_summary import (
    exclusion_category as exclusion_category,
)
from tt_corpus_baseline_summary import (
    exclusions_by_reason as exclusions_by_reason,
)
from tt_corpus_baseline_summary import (
    summarize,
)
from tt_corpus_triage import error_detail

SAMPLE = Path(__file__).resolve().parents[1] / "tests/corpus/tt06_sky130_sample.json"
PDK = "sky130A"
IDENTITY = ("macro", "repo", "commit")
LIBRARY = "sky130_fd_sc_hd"
CORNER = "tt_025C_1v80"
CLOCK_PORT = "clk"
STA_NETLIST = "unconstrained.v"
EXCLUSIONS = (
    OSError,
    KeyError,
    ValueError,
    TypeError,
    tarfile.TarError,
    EOFError,
    yaml.YAMLError,
    subprocess.TimeoutExpired,
)


def tool_builds() -> dict[str, str]:
    """Identify Yosys and the sibling ABC used by its default abc pass."""
    yosys = shutil.which("yosys")
    if not yosys:
        raise ValueError("yosys missing from PATH")
    abc = Path(yosys).resolve().with_name("yosys-abc")
    builds = {}
    for name, cmd in (("yosys", [yosys, "-V"]), ("abc", [str(abc), "-c", "version"])):
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        if proc.returncode or not proc.stdout.strip():
            raise ValueError(f"could not identify {name} build")
        builds[name] = proc.stdout.strip().splitlines()[-1]
    builds["abc"] = re.sub(r"\s*\(compiled [^)]*\)\s*$", "", builds["abc"]).strip()
    if not builds["abc"]:
        raise ValueError("could not identify abc build")
    return builds


def read_member(archive: tarfile.TarFile, name: str) -> bytes:
    member = archive.getmember(name)
    if not member.isfile():
        raise ValueError(f"expected regular archive member: {name}")
    stream = archive.extractfile(member)
    if stream is None:
        raise ValueError(f"unreadable archive member: {name}")
    with stream:
        return stream.read()


def project_inputs(metadata: bytes) -> tuple[str, list[Any]]:
    info = yaml.safe_load(metadata)
    project = info.get("project") if isinstance(info, dict) else None
    if not isinstance(project, dict):
        raise ValueError("info.yaml must contain a project mapping")
    top = project.get("top_module")
    if not isinstance(top, str) or not top.strip():
        raise ValueError("info.yaml must declare top_module")
    names = project.get("source_files")
    if not isinstance(names, list) or not names:
        raise ValueError("info.yaml must declare source_files")
    return top, names


def write_request(blob: Path, work: Path) -> str:
    """Read only the regular files named by the pinned project's info.yaml."""
    raw = blob.read_bytes()
    if hashlib.sha256(raw).hexdigest() != blob.name:
        raise ValueError("source archive sha256 mismatch")
    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
        infos = [
            name
            for name in archive.getnames()
            if re.fullmatch(r"[^/]+/info\.yaml", name)
        ]
        if len(infos) != 1:
            raise ValueError("expected one project info.yaml")
        info = infos[0]
        root = info.split("/")[0]
        top, names = project_inputs(read_member(archive, info))
        sources = []
        for name in names:
            if (
                not isinstance(name, str)
                or Path(name).is_absolute()
                or ".." in Path(name).parts
            ):
                raise ValueError(f"invalid source path: {name!r}")
            source = Path("src") / name
            try:
                contents = read_member(archive, f"{root}/{source.as_posix()}")
            except KeyError as exc:
                raise ValueError(
                    f"declared source missing from archive: {source.as_posix()}"
                ) from exc
            destination = work / source
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(contents)
            sources.append(source.as_posix())
    request = {
        "hdl_toplevel": top,
        "sources": sources,
        "pdk": {"cell_library": LIBRARY, "corner": CORNER},
    }
    (work / "request.json").write_text(json.dumps(request))
    return top


def synthesize(work: Path, top: str) -> dict[str, Any]:
    cmd = ["klt", "synthesize", "request.json", "--pdk", PDK, "--format", "json"]
    proc = subprocess.run(cmd, cwd=work, capture_output=True, text=True)
    try:
        report = json.loads(proc.stdout)
    except json.JSONDecodeError:
        # klt writes its structured error envelope to stderr.
        reason = (
            error_detail(proc.stderr).replace(str(work) + "/", "") or "no JSON report"
        )
        raise ValueError(f"klt synthesize exit {proc.returncode}: {reason}") from None
    if not isinstance(report, dict):
        raise ValueError("synthesis report must be a JSON object")
    # A completed mapping with structural findings exits 3 and still has a count.
    if proc.returncode not in (0, 3) or report.get("status") != "ok":
        reason = report.get("reason") or report.get("status") or "incomplete mapping"
        raise ValueError(f"klt synthesize exit {proc.returncode}: {reason}")
    if report.get("hdl_toplevel") != top:
        raise ValueError("synthesis report has a different top module")
    count = report.get("instance_count")
    if type(count) is not int or count < 0:
        raise ValueError("missing or invalid whole-design instance_count")
    return report


def measured_area(report: dict) -> float:
    """Whole-design mapped area, excluding reports with unpriced cells."""
    missing = report.get("cells_without_area")
    if missing:
        raise ValueError(f"incomplete area_um2: cells_without_area={missing}")
    summary = report.get("warnings", {})
    if not isinstance(summary, dict) or not isinstance(
        summary.get("by_category", {}), dict
    ):
        raise ValueError("invalid synthesis warning summary for area_um2")
    warnings = summary.get("by_category", {})
    for category in ("macro_area_excluded", "cells_without_liberty_area"):
        if warnings.get(category):
            raise ValueError(f"incomplete area_um2: {category}")
    area = report.get("area_um2")
    if (
        type(area) not in (float, int)
        or area < 0
        or (isinstance(area, float) and not math.isfinite(area))
    ):
        raise ValueError("missing or invalid whole-design area_um2")
    return area


def report_pins(report: dict[str, Any]) -> dict[str, Any]:
    prov = report["provenance"]
    pdk = prov["pdk"]
    deck = prov["deck"]
    if pdk["name"] != PDK or not pdk["version"]:
        raise ValueError("missing or unexpected PDK identity")
    if deck["name"] != f"{LIBRARY}__{CORNER}" or not re.fullmatch(
        r"sha256:[a-f0-9]{64}", deck["content_hash"]
    ):
        raise ValueError("missing or unexpected Liberty identity")
    builds = tool_builds()
    if not prov["klt_version"] or builds["yosys"].split()[:2] != [
        "Yosys",
        report["engine_version"],
    ]:
        raise ValueError("missing or inconsistent synthesis tool identity")
    return {
        **builds,
        "klt_version": prov["klt_version"],
        "klt_git_commit": prov.get("klt_git_commit"),
        "pdk": {"name": pdk["name"], "version": pdk["version"]},
        "deck": {"name": deck["name"], "content_hash": deck["content_hash"]},
    }


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def clock_period_ns(clock_hz: object) -> float | None:
    """Period in ns of the indexed clock, or None when no positive rate is recorded."""
    if isinstance(clock_hz, bool) or not isinstance(clock_hz, (int, float)):
        return None
    if not math.isfinite(clock_hz) or clock_hz <= 0:
        return None
    return 1e9 / clock_hz


def mapped_netlist(work: Path, report: dict, top: str) -> Path:
    """The mapped netlist a synthesis report describes, after hashing it."""
    run_id = report.get("run_id")
    if not isinstance(run_id, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", run_id
    ):
        raise ValueError("invalid synthesis run_id")
    netlist = work / ".klt" / "synthesize" / run_id / f"{top}_synth.v"
    if sha256(netlist) != report.get("netlist_sha256"):
        raise ValueError("mapped netlist differs from its synthesis report")
    return netlist


def time_netlist(
    netlist: Path, digest: str, top: str, period_ns: float, sta_dir: Path
) -> dict:
    """Time a digest-checked private copy of a mapped netlist with klt sta.

    sta_dir must not exist; the copy, the request and klt's own artifacts stay
    there. klt sta runs with cwd=sta_dir because a container-wrapped OpenROAD
    mounts only the working directory.
    """
    sta_dir.mkdir()
    copy = sta_dir / STA_NETLIST
    shutil.copyfile(netlist, copy)
    if sha256(copy) != digest:
        raise ValueError("timing netlist differs from its synthesis digest")
    request = {
        "verilog": STA_NETLIST,
        "hdl_toplevel": top,
        "pdk": {"cell_library": LIBRARY, "corner": CORNER},
        "constraints": {"clocks": [{"port": CLOCK_PORT, "period_ns": period_ns}]},
    }
    (sta_dir / "request.json").write_text(json.dumps(request))
    cmd = ["klt", "sta", "request.json", "--pdk", PDK, "--format", "json"]
    proc = subprocess.run(cmd, cwd=sta_dir, capture_output=True, text=True)
    try:
        sta_report = json.loads(proc.stdout)
    except json.JSONDecodeError:
        reason = (
            error_detail(proc.stderr).replace(str(sta_dir) + "/", "")
            or "no JSON report"
        )
        raise ValueError(f"klt sta exit {proc.returncode}: {reason}") from None
    if not isinstance(sta_report, dict):
        raise ValueError("klt sta report must be a JSON object")
    return sta_report


def check_sta_identity(sta_report: dict, top: str, digest: str, pins: dict) -> None:
    """Whether one klt sta report timed ``digest`` under the synthesis pins."""
    if sta_report.get("status") != "ok":
        raise ValueError(f"klt sta status: {sta_report.get('status') or 'missing'}")
    if sta_report.get("hdl_toplevel") != top:
        raise ValueError("klt sta report has a different top module")
    if sta_report.get("geometry_source") != "netlist_estimate":
        raise ValueError("klt sta did not estimate timing from the netlist")
    prov = sta_report["provenance"]
    if prov["input"] != {"content_hash": "sha256:" + digest, "role": "netlist"}:
        raise ValueError("klt sta timed a different netlist")
    for key, label in (("pdk", "PDK"), ("deck", "Liberty")):
        block = prov.get(key)
        if not isinstance(block, dict) or any(
            block.get(k) != v for k, v in pins[key].items()
        ):
            raise ValueError(f"klt sta used a different {label}")
    if prov["klt_version"] != pins["klt_version"]:
        raise ValueError("klt sta ran under a different klt")
    warnings = sta_report["liberty_warnings"]["count"]
    if warnings != 0:
        raise ValueError(f"liberty model warnings: {warnings}")


def admitted_slack(
    sta_report: dict, top: str, digest: str, pins: dict, openroad: str | None
) -> tuple[float, str]:
    """The worst setup slack of one constrained klt sta report, and its OpenROAD.

    openroad is the version every admitted report must carry; None accepts any.
    A negative slack is a real violation and is returned like a positive one.
    """
    check_sta_identity(sta_report, top, digest, pins)
    engine_version = sta_report.get("engine_version")
    if sta_report.get("engine") != "openroad" or not engine_version:
        raise ValueError("missing OpenROAD identity")
    if openroad is not None and engine_version != openroad:
        raise ValueError("klt sta ran under a different OpenROAD")
    if sta_report.get("timing_status") != "constrained":
        raise ValueError("unconstrained timing")
    slack = sta_report.get("worst_slack_ns")
    if type(slack) not in (float, int) or not math.isfinite(slack):
        raise ValueError("missing or non-finite worst_slack_ns")
    return float(slack), engine_version


def measure(
    cache: Path, shuttle: str, project: dict, row: dict, openroad: str | None = None
) -> tuple[int, float, dict, dict]:
    manifest_path = cache / "manifests" / shuttle / (project["macro"] + ".json")
    if not manifest_path.is_file():
        raise ValueError("missing Phase 1 manifest")
    manifest = json.loads(manifest_path.read_text())
    expected = {
        **{key: project[key] for key in IDENTITY},
        "shuttle": shuttle,
        "pdk": PDK,
    }
    if any(manifest[key] != value for key, value in expected.items()):
        raise ValueError("manifest identity does not match the pinned sample")
    row["license"] = manifest["license"]
    if manifest["excluded"]:
        raise ValueError(manifest["exclusion_reason"] or "excluded at ingest")
    if not row["license"]["spdx"]:
        raise ValueError("no license at the pinned commit")
    if project.get("analog_pins"):
        raise ValueError(f"analog pins declared: {project['analog_pins']}")
    digest = manifest["artifacts"]["sources"]["sha256"]
    if not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("invalid source archive sha256")
    row["source_sha256"] = digest
    blob = cache / "blobs" / digest
    if not blob.is_file():
        raise ValueError("missing Phase 1 source archive")
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        top = write_request(blob, work)
        report = synthesize(work, top)
        measured = (
            report["instance_count"],
            measured_area(report),
            report_pins(report),
        )
        period = clock_period_ns(project.get("clock_hz"))
        if period is None:
            return (
                *measured,
                {"timing_exclusion_reason": "no positive indexed clock_hz"},
            )
        try:
            sta_report = time_netlist(
                mapped_netlist(work, report, top),
                report["netlist_sha256"],
                top,
                period,
                work / "sta",
            )
            slack, version = admitted_slack(
                sta_report, top, report["netlist_sha256"], measured[2], openroad
            )
        except EXCLUSIONS as exc:
            return (*measured, {"timing_exclusion_reason": str(exc)})
        return (*measured, {"worst_slack_ns": slack, "openroad": version})


def run(cache: Path, sample_path: Path = SAMPLE) -> dict:
    sample = json.loads(sample_path.read_text())
    rows = []
    pins = None
    openroad = None
    for project in sample["projects"]:
        row = {**project, "license": None}
        rows.append(row)
        try:
            count, area, current, timing = measure(
                cache, project.get("shuttle", sample["id"]), project, row, openroad
            )
            if pins is not None and current != pins:
                changed = ", ".join(key for key in current if current[key] != pins[key])
                raise ValueError(
                    f"synthesis pins differ from the first measured design: {changed}"
                )
            pins = current
            row.update(instance_count=count, area_um2=area)
        except EXCLUSIONS as exc:
            row["exclusion_reason"] = str(exc)
            continue
        version = timing.pop("openroad", None)
        if version is not None:
            openroad = version
        if "shuttles" not in sample:
            row.update(timing)
    return summarize(sample, rows, pins, openroad)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cache-dir", type=Path, default=Path(".cache/tt-corpus"))
    parser.add_argument(
        "--sample",
        type=Path,
        default=SAMPLE,
        help="sample file to measure (default: the Phase 2 tt06 sample)",
    )
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    args.output.write_text(
        json.dumps(run(args.cache_dir, args.sample), indent=2) + "\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
