"""`scripts/min_area_repair_bench.py` (issue #10927): the benchmark behind
`min_area_repair`'s batched patches runs end to end on a tiny layer, and the
record it published is whole and clean.
"""

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "min_area_repair_bench.py"
RESULTS = ROOT / "benchmarks" / "min-area-repair" / "results.json"

pytest.importorskip("klayout.db")


def _run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_tiny_layer_times_both_algorithms_and_the_slope_between_counts():
    completed = _run(
        "--shapes",
        "900",
        "2500",
        "--violations",
        "5",
        "25",
        "--repeat",
        "1",
        "--json",
    )

    assert completed.returncode == 0, completed.stderr
    record = json.loads(completed.stdout)
    assert record["repeat"] == 1
    assert [
        (point["shapes"], point["violations"], point["patches"])
        for point in record["points"]
    ] == [(900, 5, 5), (900, 25, 25), (2500, 5, 5), (2500, 25, 25)]
    for point in record["points"]:
        # The pass and the loop it replaced drew the same patches, and
        # nothing is left violating.
        assert point["patches_agree"] and point["clean"]
        assert point["pass_seconds"] > 0 and point["reference_seconds"] > 0
    assert [
        (slope["shapes"], slope["from_violations"], slope["to_violations"])
        for slope in record["marginal_ms_per_violation"]
    ] == [(900, 5, 25), (2500, 5, 25)]


def test_table_on_stdout_and_a_refused_count():
    completed = _run("--shapes", "400", "--violations", "4", "--repeat", "1")

    assert completed.returncode == 0, completed.stderr
    # One row per point, then the slope table's heading (no slope with one
    # violation count).
    assert re.search(r"^\s+400\s+4\s+[\d.]+s\s+[\d.]+s$", completed.stdout, re.M)
    assert completed.stdout.count("marginal ms per violation") == 1

    refused = _run("--violations", "0")
    assert refused.returncode == 2
    assert "at least 1" in refused.stderr


def test_published_record_is_whole_and_clean():
    record = json.loads(RESULTS.read_text(encoding="utf-8"))

    assert record["klayout"] and record["repeat"] >= 3
    assert [(point["shapes"], point["violations"]) for point in record["points"]] == [
        (shapes, violations)
        for shapes in (20_000, 80_000, 320_000)
        for violations in (200, 2_000)
    ]
    for point in record["points"]:
        assert point["patches"] == point["violations"]
        assert point["patches_agree"] and point["clean"]
    slopes = record["marginal_ms_per_violation"]
    assert [slope["shapes"] for slope in slopes] == [20_000, 80_000, 320_000]
    # The cost per violation of the loop the pass replaced grows with the
    # layer; the pass's does not.
    reference = [slope["reference_ms_per_violation"] for slope in slopes]
    assert reference[0] < reference[1] < reference[2]
    assert all(slope["pass_ms_per_violation"] < reference[0] for slope in slopes)
