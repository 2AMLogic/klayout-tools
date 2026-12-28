"""The first corner of a budgeted sweep is never reported ``budget_exceeded``
(issue #10724).

``options.wall_clock_budget_s`` is checked once per dispatch slot, so a budget
smaller than one corner's own runtime still attempts the first corner. The
window opens before the sweep's own setup, though -- expanding the corners,
hashing the netlist closure, opening a resume checkpoint -- and both local
schedulers applied the deadline to the first slot too. A setup that outlasted
the budget, as on a loaded CI runner, therefore reported every corner
``budget_exceeded`` and ``--resume`` could never advance under a short budget.

Split from ``test_sim.py`` to stay under the per-file size ratchet.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path

import pytest

from helpers.subprocess_fakes import _STUB_VERSION_BANNER, fake_completed
from klayout_tools import sim

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

BUDGET_S = 0.05
#: Several times the budget, so a delayed setup has passed the deadline
#: before the first corner is due whatever the host's clock granularity.
SETUP_DELAY_S = 0.3
#: Longer than the budget, so the deadline has also passed once a corner that
#: did start has finished.
CORNER_S = 0.1

_BODY = ".param vdd=1.0\nVdd vdd 0 DC {vdd}\nR1 vdd out 1k\nC1 out 0 1n\n"


def _write_request(tmp_path: Path, **request) -> Path:
    (tmp_path / "body.spice").write_text(_BODY)
    path = tmp_path / "request.json"
    path.write_text(
        json.dumps(
            {
                "netlist": "body.spice",
                "analysis": {"kind": "tran", "args": "1n 1u"},
                **request,
            }
        )
    )
    return path


def _stub_sleeping_ngspice(monkeypatch, run_calls: list[float]) -> None:
    """Stand in for each corner's ``ngspice`` run: record the deck's
    ``.temp`` and sleep ``CORNER_S`` before completing cleanly. Any other
    subprocess still runs, so provenance probes are unaffected."""

    real_run = subprocess.run

    def fake_run(cmd, capture_output, text, timeout, cwd=None, env=None, **kw):
        if "--version" in cmd:
            return fake_completed(_STUB_VERSION_BANNER)
        if "-o" not in cmd:
            kw.update(capture_output=capture_output, text=text, timeout=timeout)
            return real_run(cmd, cwd=cwd, env=env, **kw)
        deck_text = Path(cmd[2]).read_text()
        run_calls.append(float(re.search(r"\.temp\s+(-?[\d.]+)", deck_text).group(1)))
        time.sleep(CORNER_S)
        Path(cmd[cmd.index("-o") + 1]).write_text("")
        return fake_completed("** ngspice-99\n")

    monkeypatch.setattr(sim.subprocess, "run", fake_run)


def _delay_setup(monkeypatch) -> None:
    """Make the sweep's setup outlast its budget. The resume checkpoint is
    opened after the budget window and before any corner is dispatched, with
    or without ``resume``."""

    real_open = sim._open_resume_checkpoint

    def slow_open(*args, **kwargs):
        time.sleep(SETUP_DELAY_S)
        return real_open(*args, **kwargs)

    monkeypatch.setattr(sim, "_open_resume_checkpoint", slow_open)


def _unrun_codes(corner) -> list[str]:
    return [diag["code"] for diag in corner["diagnostics"]]


@pytest.mark.parametrize("backend", ["local", "local-parallel"])
def test_first_corner_runs_when_setup_outlasts_the_budget(
    tmp_path, monkeypatch, backend
):
    """``local`` ignores ``max_workers``; for ``local-parallel`` two slots
    leave one free beside the corner the spared slot starts, and the deadline
    must refuse that one."""
    request = _write_request(
        tmp_path,
        backend=backend,
        corners={"temperature_c": [10, 20, 30]},
        options={"wall_clock_budget_s": BUDGET_S, "max_workers": 2},
    )
    run_calls: list[float] = []
    _stub_sleeping_ngspice(monkeypatch, run_calls)
    _delay_setup(monkeypatch)

    report = sim.run_sim(str(request))

    assert run_calls == [10]
    assert [c["status"] for c in report["corners"]] == ["pass", "error", "error"]
    assert [_unrun_codes(c) for c in report["corners"][1:]] == [
        ["budget_exceeded"],
        ["budget_exceeded"],
    ]
    budget = report["environment"]["budget"]
    assert budget["wall_clock_budget_s"] == BUDGET_S
    assert budget["exceeded"] is True
    assert budget["corners_skipped"] == 2


@pytest.mark.usefixtures("stub_sim_build")
@pytest.mark.parametrize("backend", ["local", "local-parallel"])
def test_resume_advances_one_corner_per_run_when_setup_outlasts_the_budget(
    tmp_path, monkeypatch, backend
):
    """``resume`` hands the schedulers only the corners still to run, so the
    corner the budget spares is the first outstanding one."""
    request = _write_request(
        tmp_path,
        backend=backend,
        corners={"temperature_c": [10, 20, 30]},
        options={"resume": True, "wall_clock_budget_s": BUDGET_S},
    )
    run_calls: list[float] = []
    _stub_sleeping_ngspice(monkeypatch, run_calls)
    _delay_setup(monkeypatch)

    first = sim.run_sim(str(request))
    assert run_calls == [10]
    assert first["environment"]["resume"]["resumed_corners"] == 0
    assert first["environment"]["resume"]["checkpoint_retained"] is True

    second = sim.run_sim(str(request))
    assert run_calls == [10, 20]
    assert second["environment"]["resume"]["resumed_corners"] == 1
    assert second["environment"]["resume"]["checkpoint_retained"] is True

    third = sim.run_sim(str(request))
    assert run_calls == [10, 20, 30]
    assert [c["status"] for c in third["corners"]] == ["pass", "pass", "pass"]
    assert third["environment"]["budget"]["corners_skipped"] == 0
    assert third["environment"]["resume"]["resumed_corners"] == 2
    assert third["environment"]["resume"]["checkpoint_retained"] is False


def test_each_local_shard_starts_its_own_first_corner(tmp_path, monkeypatch):
    """``hosts > 1`` on a local backend runs one scheduler per shard, and
    each spares its own first corner."""
    request = _write_request(
        tmp_path,
        corners={"temperature_c": [10, 20, 30]},
        options={"wall_clock_budget_s": BUDGET_S},
    )
    run_calls: list[float] = []
    _stub_sleeping_ngspice(monkeypatch, run_calls)
    _delay_setup(monkeypatch)

    report = sim.run_sim(str(request), hosts=2)

    assert sorted(run_calls) == [10, 30]
    assert [c["status"] for c in report["corners"]] == ["pass", "error", "pass"]
    assert report["environment"]["budget"]["corners_skipped"] == 1


@pytest.mark.parametrize("backend", ["local", "local-parallel"])
def test_an_exited_launcher_still_starts_no_corner(tmp_path, monkeypatch, backend):
    """Only the deadline spares the first slot: the orphan check still
    refuses it. ``os.getppid`` answers with the real parent for the sweep's
    own capture alone and with another parent for every later check, the
    launcher having exited in between."""
    request = _write_request(
        tmp_path,
        backend=backend,
        corners={"temperature_c": [10, 20]},
        options={"wall_clock_budget_s": BUDGET_S},
    )
    run_calls: list[float] = []
    _stub_sleeping_ngspice(monkeypatch, run_calls)
    _delay_setup(monkeypatch)
    real_getppid = os.getppid
    calls = {"n": 0}

    def launcher_gone():
        calls["n"] += 1
        parent = real_getppid()
        return parent if calls["n"] == 1 else parent + 999_999

    monkeypatch.setattr(os, "getppid", launcher_gone)

    report = sim.run_sim(str(request))

    assert run_calls == []
    assert [c["status"] for c in report["corners"]] == ["error", "error"]
    assert [_unrun_codes(c) for c in report["corners"]] == [["orphaned"], ["orphaned"]]
    assert report["environment"]["orphaned"] is True
    assert report["environment"]["budget"]["corners_skipped"] == 2
