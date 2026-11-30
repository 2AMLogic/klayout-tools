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
from collections import Counter
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

import yaml
from tt_corpus_triage import error_detail

SAMPLE = Path(__file__).resolve().parents[1] / "tests/corpus/tt06_sky130_sample.json"
PDK = "sky130A"
IDENTITY = ("macro", "repo", "commit")
# A reason is filed under the first category whose prefix it starts with.
EXCLUSION_CATEGORIES: tuple[tuple[str, str], ...] = (
    ("analog pins declared", "analog pins declared"),
    ("source fetch failed", "pinned archive unavailable"),
    ("no readable license", "no readable license"),
    ("no license at the pinned commit", "no readable license"),
    ("missing Phase 1 manifest", "manifest not ingested"),
    ("manifest identity", "manifest mismatch"),
    ("expected one project info.yaml", "no project info.yaml"),
    ("info.yaml must contain a project mapping", "invalid project metadata"),
    ("info.yaml must declare top_module", "no top module in project metadata"),
    ("info.yaml must declare source_files", "no source files in project metadata"),
    ("declared source missing from archive", "declared source missing from archive"),
    ("incomplete area_um2", "mapped cell without Liberty area"),
    ("klt synthesize exit", "synthesis failed"),
)
LIBRARY = "sky130_fd_sc_hd"
CORNER = "tt_025C_1v80"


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


def measure(
    cache: Path, shuttle: str, project: dict, row: dict
) -> tuple[int, float, dict]:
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
    return report["instance_count"], measured_area(report), report_pins(report)


def distribution(values: list[float]) -> dict[str, float | int] | None:
    """Min, quartiles, median and max of the measured values.

    A quartile at probability p is read at position p x (N - 1) of the sorted
    values, interpolated linearly over the decimal values as they are
    published, so the result is the number a reader computes from the file
    and carries no binary rounding noise. ``None`` when nothing was measured.
    """
    ordered = sorted(values)
    if not ordered:
        return None

    def quantile(p: Fraction) -> float:
        position = p * (len(ordered) - 1)
        low = math.floor(position)
        high = low + (position > low)
        weight = position - low
        lower, upper = Decimal(repr(ordered[low])), Decimal(repr(ordered[high]))
        return float(lower + (upper - lower) * weight.numerator / weight.denominator)

    return {
        "n": len(ordered),
        "min": ordered[0],
        "q1": quantile(Fraction(1, 4)),
        "median": quantile(Fraction(1, 2)),
        "q3": quantile(Fraction(3, 4)),
        "max": ordered[-1],
    }


def exclusion_category(reason: str) -> str:
    for prefix, category in EXCLUSION_CATEGORIES:
        if reason.startswith(prefix):
            return category
    return "other"


def exclusions_by_reason(rows: list[dict]) -> dict[str, int]:
    counts = Counter(
        exclusion_category(row["exclusion_reason"])
        for row in rows
        if "exclusion_reason" in row
    )
    return dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))


def summarize(sample: dict, rows: list[dict], pins: dict | None) -> dict:
    """The report: the published Phase 2 shape, or the wide shape for a sample
    that lists ``shuttles``."""
    measured = sum("instance_count" in row for row in rows)
    if "shuttles" not in sample:
        return {
            "schema_version": 1,
            "shuttle": sample["id"],
            "total": len(rows),
            "measured": measured,
            "excluded": len(rows) - measured,
            "pins": pins,
            "designs": rows,
        }
    proven = [row for row in rows if "instance_count" in row]
    return {
        "schema_version": 1,
        "shuttles": list(
            dict.fromkeys(row.get("shuttle", sample["id"]) for row in rows)
        ),
        "total": len(rows),
        "measured": measured,
        "excluded": len(rows) - measured,
        "distribution": {
            "instance_count": distribution([row["instance_count"] for row in proven]),
            "area_um2": distribution([row["area_um2"] for row in proven]),
        },
        "exclusions_by_reason": exclusions_by_reason(rows),
        "pins": pins,
        "designs": rows,
    }


def run(cache: Path, sample_path: Path = SAMPLE) -> dict:
    sample = json.loads(sample_path.read_text())
    rows = []
    pins = None
    for project in sample["projects"]:
        row = {**project, "license": None}
        rows.append(row)
        try:
            count, area, current = measure(
                cache, project.get("shuttle", sample["id"]), project, row
            )
            if pins is not None and current != pins:
                changed = ", ".join(key for key in current if current[key] != pins[key])
                raise ValueError(
                    f"synthesis pins differ from the first measured design: {changed}"
                )
            pins = current
            row.update(instance_count=count, area_um2=area)
        except (
            OSError,
            KeyError,
            ValueError,
            TypeError,
            tarfile.TarError,
            EOFError,
            yaml.YAMLError,
            subprocess.TimeoutExpired,
        ) as exc:
            row["exclusion_reason"] = str(exc)
    return summarize(sample, rows, pins)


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
