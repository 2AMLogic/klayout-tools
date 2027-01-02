"""Shared setup for the ``batch-service`` backend tests: a running fake
launch service wired into the environment, a guard that no subprocess is
run, and a small corner request."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from helpers.spot_launch_fake import running_worker, write_key
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_service_record import OPEN_REQUESTS_FILENAME

REPO = "example-org/example-oscillator"
ISSUE = "412"


@pytest.fixture
def worker(tmp_path, monkeypatch):
    with running_worker() as fake:
        monkeypatch.setenv("KLT_BATCH_SERVICE_URL", fake.url)
        monkeypatch.setenv("KLT_BATCH_SERVICE_KEY_FILE", str(write_key(tmp_path)))
        monkeypatch.setenv("LOOM_REPO", REPO)
        monkeypatch.setenv("LOOM_ISSUE", ISSUE)
        for name in ("KLT_SIM_BACKEND", "KLT_BATCH_CAPACITY_WAIT_S"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setattr(time, "sleep", lambda seconds: None)
        yield fake


@pytest.fixture(autouse=True)
def no_subprocess(monkeypatch):
    """The service backend runs no `aws` CLI and no launch script: any
    command handed to the subprocess runner fails the test."""
    calls: list[list[str]] = []

    def runner(argv, timeout_s):
        calls.append(list(argv))
        raise AssertionError(f"subprocess runner called: {argv[:3]}")

    monkeypatch.setattr(sb, "_run_subprocess", runner)
    yield calls
    assert calls == []


def write_request(tmp_path: Path, **overrides) -> Path:
    (tmp_path / "body.spice").write_text(
        ".param vdd=1.0\nVdd vdd 0 DC {vdd}\nR1 vdd out 1k\nC1 out 0 1n\n"
    )
    request = {
        "netlist": "body.spice",
        "analysis": {"kind": "tran", "args": "1n 1u"},
        "models": {"pdk": "sky130A"},
        "backend": "batch-service",
        "batch": {"poll_interval_s": 0.0},
    }
    request.update(overrides)
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    return path


def refused(path, outdir, **kwargs) -> sim.SimError:
    """The error a run into ``outdir`` ends with."""
    with pytest.raises(sim.SimError) as caught:
        sim.run_sim(str(path), artifacts_dir=str(outdir), **kwargs)
    return caught.value


def open_ids(outdir) -> list[str | None]:
    """The job ids ``outdir`` still records, one per job of each open run."""
    runs = json.loads((outdir / OPEN_REQUESTS_FILENAME).read_text())["open"]
    return [job["job_id"] for jobs in runs.values() for job in jobs]


def readied(worker) -> list[str]:
    """The job ids whose inputs were marked uploaded: what may be launched."""
    return [path.split("/")[3] for _, path, _ in worker.called("POST", "/ready")]
