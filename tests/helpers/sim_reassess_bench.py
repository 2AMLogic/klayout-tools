"""Shared bench for the ``klt sim-reassess`` tests (issue #11395).

One stubbed ngspice whose log a test chooses per corner, the request builders,
and the two-step discipline every grading test follows: archive a run under
the default ``on_unreached`` policy (``error``), then re-grade that archive
offline under ``"null"`` and compare against a fresh run that declared
``"null"`` from the start -- the grade oracle.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim

TCROSS = {
    "name": "tcross",
    "spice": ".meas tran tcross when v(mid)=5 cross=1",
}
OTHER = {"name": "other", "spice": ".meas tran other when v(mid)=7 cross=1"}

#: ngspice-47 narration of a cap-coupled node: stepping that recovered, a
#: completed transient, then the window miss, with a reached sibling.
PLAIN_LOG = (
    "Doing analysis at TEMP = 27.000000 and TNOM = 27.000000\n"
    "Error: measure tcross when(WHEN) : out of interval\n"
    " .meas tran tcross when v(mid)=5 cross=1 failed!\n"
    "other                =   1.500e-09\n"
)
STEPPING_LOG = (
    "Warning: singular matrix: check node mid\n"
    "Dynamic gmin stepping failed\n"
    "True gmin stepping failed\n"
    "Transient op finished successfully\n"
) + PLAIN_LOG
ABORT_TRAILER = "run simulation(s) aborted\n"


def opt_in(*measurements: dict) -> list[dict[str, Any]]:
    """The same measurements, each opted into ``on_unreached: "null"``."""
    return [{**m, "on_unreached": "null"} for m in measurements]


def only(opted: dict, *others: dict) -> list[dict[str, Any]]:
    """``opted`` opted into ``"null"`` and every other measurement as declared."""
    return [{**opted, "on_unreached": "null"}, *others]


def write_request(
    tmp_path: Path,
    measurements: list[dict],
    *,
    options: dict | None = None,
    corners: dict | None = None,
    engine: str | None = None,
    name: str = "request.json",
) -> Path:
    (tmp_path / "body.spice").write_text(
        "Vvdd vdd 0 DC 1.8\nV1 in 0 1\nR1 vdd out 1k\nC1 in mid 1p\nC2 mid 0 1p\n"
    )
    request: dict[str, Any] = {
        "netlist": "body.spice",
        "analysis": {"kind": "tran", "args": "0.1n 20n"},
        "corners": corners or {"supply_v": {"vvdd": [1.8]}},
        "measurements": measurements,
        "options": {"keep_artifacts": True, **(options or {})},
    }
    if engine is not None:
        request["engine"] = engine
    path = tmp_path / name
    path.write_text(json.dumps(request))
    return path


def stub_engine(
    monkeypatch, logs: str | dict[str, str], *, timeout_at: str | None = None
):
    """Fake ngspice: ``logs`` is one log text or ``{<vdd>: text}`` keyed by the
    corner's ``alter vvdd=<value>`` token; ``timeout_at`` names a corner that
    never returns."""

    def fake_run(cmd, capture_output, text, timeout, cwd=None, env=None):
        if "--version" in cmd:
            return fake_completed("** ngspice-47\n")
        if timeout_at is not None:
            deck = Path(cmd[2]).read_text()
            match = re.search(r"alter vvdd=([0-9.]+)", deck)
            if match and match.group(1) == timeout_at:
                raise subprocess.TimeoutExpired(cmd, timeout)
        log = Path(cmd[cmd.index("-o") + 1])
        if isinstance(logs, str):
            text = logs
        else:
            deck = Path(cmd[2]).read_text()
            match = re.search(r"alter vvdd=([0-9.]+)", deck)
            text = logs.get(match.group(1) if match else "", "")
        log.write_text(text)
        return fake_completed("** ngspice-47\n")

    monkeypatch.setattr(sim.subprocess, "run", fake_run)


def archive(tmp_path: Path, request: Path, name: str = "report.json") -> Path:
    """Run ``request`` locally and commit its report beside it."""
    report = sim.run_sim(str(request), backend="local")
    path = tmp_path / name
    path.write_text(json.dumps(report))
    return path


def oracle(tmp_path: Path, measurements: list[dict], **kwargs) -> dict[str, Any]:
    """The grade oracle: a fresh run that declared the policy from the start."""
    request = write_request(tmp_path, measurements, name="oracle.json", **kwargs)
    return sim.run_sim(str(request), backend="local")


def grade_view(report: dict[str, Any]) -> dict[str, Any]:
    """The verdict-bearing part of a report: counters, ``metrics``,
    ``diagnostic_counts``, coverage, the rollup, the ``not_reached`` count and
    each corner's status, measurements and diagnostics (in order) -- none of
    the run-scoped fields a re-grade cannot reproduce (runtimes, artifact
    paths, environment timing) and not the additive ``reassess`` block."""
    keys = (
        "status",
        "corner_count",
        "passed",
        "failed",
        "errored",
        "inconclusive",
        "metrics",
        "diagnostic_counts",
        "coverage",
        "measurements",
        "not_reached",
    )
    view = {key: report[key] for key in keys if key in report}
    view["corners"] = [
        {
            key: corner[key]
            for key in ("corner_id", "status", "measurements", "diagnostics")
        }
        for corner in report["corners"]
    ]
    return json.loads(json.dumps(view))
