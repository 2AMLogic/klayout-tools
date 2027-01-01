"""Shared setup for the ``batch-service`` backend tests: a running fake
launch service wired into the environment, a guard that no subprocess is
run, and a small corner request."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from helpers.spot_launch_fake import running_worker, write_key
from klayout_tools import sim_batch as sb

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
