"""Issue #11718: `place-and-route --check --rerun` vs a committed batch report.

Every fleet job has its own id, timing and placement, so a rerun that compared
them could never report ``match``. These tests pin what is dropped from the
diff and what is still compared, for the single-unit block and the
multi-corner ``fleet[]``.

The end-to-end cases run the real batch path twice over
`test_place_and_route_batch`'s fake transport: no fleet, no OpenROAD.
"""

# ruff: noqa: F811  (the `fake` fixture is imported from the sibling test module)

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from klayout_tools import _provenance, evidence_canonicalize
from klayout_tools.place_and_route import run_place_and_route
from klayout_tools.place_and_route_rerun import rerun_place_and_route_report
from test_place_and_route_batch import _FakeRunner, _run, fake  # noqa: F401
from test_place_and_route_batch_single import _single
from test_place_and_route_corners import CORNERS

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

# One job's values, and another job's: none of these is a design fact.
_PER_JOB: dict[str, tuple[Any, Any]] = {
    "job_id": ("job-a", "job-b"),
    "elapsed_seconds": (41, 977),
    "region": ("us-east-1", "eu-west-1"),
    "instance_type": ("c7i.large", "m7i.xlarge"),
    "lifecycle": ("spot", "on-demand"),
    "spot": (True, False),
    "client_klt_version": ("0.10.13", "0.10.14"),
    "runner_compatibility_warning": ("client is 0.10.13", "client is 0.10.14"),
}

_COMPARED: dict[str, tuple[Any, Any]] = {
    "provider": ("aws-batch-fleet", "other"),
    "image_profile": ("heavy", "heavylong"),
    "runner_klt_version": ("0.10.9", "0.11.0"),
    "runner_compatibility": ("match", "mismatch"),
    "concurrency": (1, 2),
    "physical_cores": (4, 8),
}

_SHAPES = ("single", "fleet")


def _remote() -> dict[str, Any]:
    both = {**_PER_JOB, **_COMPARED}
    return {key: first for key, (first, _second) in both.items()}


def _report(shape: str) -> dict[str, Any]:
    report: dict[str, Any] = {
        "schema_version": 1,
        "status": "ok",
        "worst_setup_slack_ns": 1490,
        "environment": {"backend": "batch", "remote": _remote()},
    }
    if shape == "fleet":
        report["environment"]["remote"] = {
            "provider": "aws-batch-fleet",
            "fleet": [{"corner": "tt", **_remote()}],
        }
        report["corner_runs"] = [{"corner": "tt", "status": "ok", "job_id": "job-a"}]
    return report


def _block(report: dict[str, Any], shape: str) -> tuple[dict[str, Any], str]:
    """The per-job block of ``report`` and its dotted ``drift[]`` prefix."""
    remote = report["environment"]["remote"]
    if shape == "single":
        return remote, "environment.remote"
    return remote["fleet"][0], "environment.remote.fleet.0"


def _rerun(committed: dict[str, Any], fresh: dict[str, Any]) -> dict[str, Any]:
    return evidence_canonicalize.rerun_result_for(
        "place-and-route", "committed.json", committed=committed, fresh=fresh
    )


@pytest.mark.parametrize("key", _PER_JOB)
@pytest.mark.parametrize("shape", _SHAPES)
def test_a_per_job_value_alone_is_not_drift(shape, key):
    committed, fresh = _report(shape), _report(shape)
    _block(fresh, shape)[0][key] = _PER_JOB[key][1]
    raw = copy.deepcopy(fresh)

    result = _rerun(committed, fresh)

    assert (result["status"], result["drift"]) == ("match", [])
    # Only the comparison view drops the field; `fresh` keeps everything.
    assert result["fresh"] == raw
    canonical = evidence_canonicalize.canonicalize
    assert canonical(committed, "place-and-route") == canonical(
        fresh, "place-and-route"
    )


@pytest.mark.parametrize("key", _COMPARED)
@pytest.mark.parametrize("shape", _SHAPES)
def test_tool_and_launch_identity_still_drifts(shape, key):
    committed, fresh = _report(shape), _report(shape)
    block, prefix = _block(fresh, shape)
    block[key] = _COMPARED[key][1]

    result = _rerun(committed, fresh)

    assert result["status"] == "drifted"
    assert [entry["field"] for entry in result["drift"]] == [f"{prefix}.{key}"]


def test_corner_job_id_is_not_drift_but_design_facts_are():
    committed, fresh = _report("fleet"), _report("fleet")
    fresh["corner_runs"][0]["job_id"] = "job-b"
    assert _rerun(committed, fresh)["status"] == "match"

    fresh["worst_setup_slack_ns"] = 1200
    fresh["corner_runs"][0]["status"] = "failed"
    result = _rerun(committed, fresh)

    assert sorted(entry["field"] for entry in result["drift"]) == [
        "corner_runs.0.status",
        "worst_setup_slack_ns",
    ]


def test_excluded_names_elsewhere_in_the_report_are_still_compared():
    committed, fresh = _report("single"), _report("single")
    committed["power"] = {"region": "core"}
    fresh["power"] = {"region": "die"}

    assert [e["field"] for e in _rerun(committed, fresh)["drift"]] == ["power.region"]


def _status(instance_type: str, spot: bool, region: str, elapsed: int) -> str:
    return json.dumps(
        {
            "state": "done",
            "exit_code": "0",
            "instance_type": instance_type,
            "lifecycle": "spot" if spot else "on-demand",
            "spot": spot,
            "region": region,
            "concurrency": 1,
            "physical_cores": 4,
            "elapsed_seconds": elapsed,
        }
    )


@pytest.mark.parametrize("shape", _SHAPES)
def test_batch_rerun_of_a_batch_report_matches(fake: _FakeRunner, monkeypatch, shape):
    """The committed side and the rerun differ in job ids, placement, timing
    and a client version far enough from the runner's to warn."""

    def on(client: str, status: str) -> None:
        monkeypatch.setattr(_provenance, "klt_version", lambda: client)
        fake.status = dict.fromkeys(CORNERS, status)

    on("0.8.0", _status("c7i.large", True, "us-east-1", 41))
    if shape == "single":
        committed = run_place_and_route(_single(fake), backend="batch")
    else:
        committed = _run(fake)
    committed_path = Path(fake.request_path).parent / "committed.json"
    committed_path.write_text(json.dumps(committed), encoding="utf-8")
    first_jobs = set(fake.launched)

    on("0.9.0", _status("m7i.xlarge", False, "eu-west-1", 977))
    result = rerun_place_and_route_report(
        str(committed_path), fake.request_path, backend="batch"
    )

    assert (result["status"], result["drift"]) == ("match", [])
    assert set(fake.launched) - first_jobs
    before, _ = _block(committed, shape)
    after, _ = _block(result["fresh"], shape)
    for key in ("job_id", "instance_type", "runner_compatibility_warning"):
        assert before[key] != after[key]
