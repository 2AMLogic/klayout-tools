"""`klt sim-merge` over summarised and capture-only ``klt sim`` reports
(issues #11820 and #3158).

The shard reports are built with `klt sim`'s own rollup and coverage builders
(no ngspice). The producer and the request option are covered in
``test_sim_coverage_summary``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import sim, sim_merge
from klayout_tools.coverage import work_id


def _shard(tmp_path: Path, name: str, processes: list[str], summarise: bool) -> dict:
    specs = [{"name": "vout", "limits": {"min": 0.95, "max": 1.2}}]
    values = {"tt": (1.0, "pass"), "ss": (0.9, "fail")}
    corners = [
        {
            "corner_id": f"{p}/{t}C",
            "status": values[p][1],
            "measurements": [
                {
                    "name": "vout",
                    "value": values[p][0],
                    "status": values[p][1],
                    "margin": None,
                }
            ],
            "diagnostics": [],
        }
        for p in processes
        for t in (-40, 125)
    ]
    rollup = sim._rollup_measurements(specs, corners)
    return {
        "schema_version": 1,
        "netlist": "body.spice",
        "environment": {},
        "corners": corners,
        "measurements": rollup,
        "coverage": sim._build_coverage(rollup, corners, summarise=summarise),
    }


def _merge(tmp_path: Path, shards: dict[str, dict]) -> dict:
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "shards": [
                    {"id": k, "corners": [c["corner_id"] for c in r["corners"]]}
                    for k, r in shards.items()
                ],
            }
        )
    )
    paths = []
    for k, r in shards.items():
        (tmp_path / f"{k}.report").write_text(json.dumps(r))
        paths.append(str(tmp_path / f"{k}.report"))
    return sim_merge.merge_reports(str(manifest), paths)


def test_merge_keeps_the_summarised_form_when_every_shard_has_it(tmp_path):
    merged = _merge(
        tmp_path,
        {
            "tt": _shard(tmp_path, "tt", ["tt"], True),
            "ss": _shard(tmp_path, "ss", ["ss"], True),
        },
    )
    assert "summary" in merged["coverage"]
    assert merged["coverage"]["checked"] == sorted(
        work_id("limit_group", "vout", key) for key in ("min", "max")
    )
    assert merged["coverage"]["summary"]["checked_units"] == 8
    assert merged["status"] == "fail"


def test_merge_of_a_mixed_set_falls_back_to_per_corner_rows(tmp_path):
    merged = _merge(
        tmp_path,
        {
            "tt": _shard(tmp_path, "tt", ["tt"], True),
            "ss": _shard(tmp_path, "ss", ["ss"], False),
        },
    )
    assert "summary" not in merged["coverage"]
    assert len(merged["coverage"]["checked"]) == 8
    assert merged["coverage"]["checked"] == sorted(
        work_id("limit", k, c["corner_id"], "vout", key)
        for k, c in enumerate(merged["corners"])
        for key in ("min", "max")
    )


def _capture_shard(processes: list[str], summarise: bool, **flags) -> dict:
    """A report of clean waveform captures: no measurements declared."""
    corners = [
        {
            "corner_id": f"{p}/{t}C",
            "status": "pass",
            "measurements": [],
            "diagnostics": [],
        }
        for p in processes
        for t in (-40, 125)
    ]
    flags.setdefault("capture_only", True)
    block = sim._build_coverage([], corners, summarise=summarise, **flags)
    return {
        "schema_version": 1,
        "netlist": "body.spice",
        "environment": {},
        "corners": corners,
        "measurements": [],
        "coverage": block,
        "status": sim.grade_corners(corners, [], block)["status"],
    }


@pytest.mark.parametrize("summarise", [False, True])
def test_merged_captures_grade_like_the_one_request_report(tmp_path, summarise):
    whole = _capture_shard(["tt", "ss"], summarise)
    merged = _merge(
        tmp_path,
        {p: _capture_shard([p], summarise) for p in ("tt", "ss")},
    )
    assert whole["status"] == "pass"
    assert merged["status"] == whole["status"]
    assert merged["coverage"] == whole["coverage"]
    assert merged["coverage"]["capture_only"] is True


def test_merge_refuses_shards_that_disagree_on_capture_only(tmp_path):
    shards = {
        "tt": _capture_shard(["tt"], True),
        "ss": _capture_shard(["ss"], True, capture_only=False),
    }
    with pytest.raises(
        sim_merge.MergeError, match="coverage.capture_only False differs from True"
    ) as refusal:
        _merge(tmp_path, shards)
    assert refusal.value.code == sim_merge.CODE_INCONSISTENT_SHARDS
