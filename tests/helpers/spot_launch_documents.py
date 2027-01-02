"""The documents the fake launch service serves: the vendored contract files
under ``tests/fixtures/spot_launch/``, and builders for the parts a test
varies. :mod:`helpers.spot_launch_fake` scripts them."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "spot_launch"


def fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / "fixtures" / f"{name}.json").read_text())


def schema(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / "schema" / f"{name}.json").read_text())


def job_status(state: str = "done", **overrides: Any) -> dict[str, Any]:
    """The mirrored job status: the two fields the contract admits."""
    document: dict[str, Any] = {"state": state, "updated_at": "2027-01-06T12:13:55Z"}
    document.update(overrides)
    return document


def attempt(
    state: str, end_reason: str | None = None, *, n: int = 1, paid: bool = True
) -> dict[str, Any]:
    """One entry of a request's ``attempts``. An unpaid one names no instance:
    its launch was refused, or proved never to have been sent."""
    entry = fixture("request-done-after-reclaim")["attempts"][n - 1]
    over = state in ("released", "rejected")
    entry.update(
        n=n,
        state=state,
        end_reason=end_reason,
        refusal_class="capacity" if state == "rejected" else None,
        instance_ids=entry["instance_ids"] if paid else [],
        started_at=entry["started_at"] if paid else None,
        ended_at=entry["ended_at"] if over else None,
        cost_usd_micros=(entry["cost_usd_micros"] if paid else 0) if over else None,
    )
    return entry


def sim_report(
    corner_ids: tuple[str, ...] = ("default/novdd/27C",), status: str = "pass"
) -> str:
    """A minimal ``klt sim --format json`` report, as the job leaves it in
    its ``report.json`` output."""
    corners = [
        {
            "corner_id": corner_id,
            "process": None,
            "supply_v": {},
            "temperature_c": int(corner_id.split("/")[-1].removesuffix("C")),
            "status": status,
            "runtime_s": 1.0,
            "measurements": [],
            "diagnostics": [],
            "artifacts": {"log": None, "raw": None, "waveform": None, "deck": None},
            "monte_carlo": None,
        }
        for corner_id in corner_ids
    ]
    return json.dumps(
        {
            "schema_version": 2,
            "status": status,
            "corner_count": len(corners),
            "passed": len(corners) if status == "pass" else 0,
            "failed": len(corners) if status == "fail" else 0,
            "errored": 0,
            "environment": {"engine": "ngspice", "engine_version": "46"},
            "measurements": [],
            "corners": corners,
        }
    )
