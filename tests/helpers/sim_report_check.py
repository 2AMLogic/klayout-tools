"""Fixtures for checking simulator reports against a local netlist closure."""

from __future__ import annotations

import hashlib
import json

import pytest

from klayout_tools.sim_staging import _normalized_netlist_text


def _raw(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _identity(paths) -> str:
    digest = hashlib.sha256()
    for p in paths:
        digest.update(_normalized_netlist_text(p.read_text()).encode())
        digest.update(b"\0")
    return f"sha256:{digest.hexdigest()}"


@pytest.fixture
def tree(tmp_path):
    (tmp_path / ".git").mkdir()
    top = tmp_path / "top.cir"
    inc = tmp_path / "models_a.spice"
    inc.write_text(".model d d\n")
    top.write_text(".include models_a.spice\nr1 n1 0 1k\n")
    return tmp_path, top, inc


def _write(tmp_path, top, inc, **env_over):
    paths = [top, inc]
    env = {
        "netlist_closure": [
            {"path": p.name, "scope": "repo", "sha256": _raw(p)} for p in paths
        ],
        "netlist_identity": _identity(paths),
    }
    env.update(env_over)
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"environment": env}))
    return str(report)


def _edit_report(report, mutate):
    data = json.loads(open(report).read())
    mutate(data["environment"])
    open(report, "w").write(json.dumps(data))


_WORKER_STAMP_FIELD = "environment.remote.worker_environment.pdk.stamp_sha256"

_STAMPED_PROVENANCE = {
    "pdk": {"name": "sky130A", "source": "pdk_root", "version": "open_pdks 1a2b3c4d"}
}


def _record(report, **blocks):
    """Add top-level blocks (``provenance``, ...) to a written report."""
    data = json.loads(open(report).read())
    data.update(blocks)
    open(report, "w").write(json.dumps(data))


def _worker_stamped(digest="ab"):
    return {
        "capture": "ok",
        "pdk": {
            "variant": "sky130A",
            "stamp_scheme": "sources-sha256",
            "stamp_sha256": digest * 32,
        },
    }
