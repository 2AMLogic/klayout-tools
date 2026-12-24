"""What keeps one ``run-layout`` sweep from paying for a session nobody asked
for (issue #10847): an ``--out-dir`` held by one command at a time, and a size
gate on every live run, whatever its protocol. Every provider is a stub, so no
test needs a credential, Magic, Netgen or Landlock.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from test_design_agent_benchmark_layout_exec import (
    AGENT,
    REPO_ROOT,
    TASK_ID,
    _sweep,
    stub_provider,
)
from test_design_agent_benchmark_layout_exec import protocol as protocol
from test_design_agent_benchmark_layout_exec import tasks as tasks

sys.path.insert(0, str(REPO_ROOT / "scripts"))

import design_agent_benchmark as dab
import design_agent_benchmark_layout_exec as ex
import design_agent_benchmark_layout_session as held

BUSY = "in use by another run-layout command"


def _ledgers(out: Path) -> dict[str, bytes | None]:
    """Both ledgers, byte for byte; ``None`` where one does not exist yet."""
    return {
        name: (out / name).read_bytes() if (out / name).is_file() else None
        for name in (ex.RUNS_FILENAME, ex.JOURNAL_FILENAME)
    }


def test_a_second_sweep_on_a_busy_out_dir_starts_no_session_and_touches_no_ledger(
    tmp_path: Path, protocol: dict[str, Any], tasks: dict[str, dict[str, Any]]
) -> None:
    """A first command is mid-session: its run is journaled, not finished, and
    it still holds the directory. A second command must neither write that run
    off as ``interrupted`` nor buy it again; once the first is gone, the same
    call resumes."""
    out = tmp_path / "out"
    unfinished = ex._Plan(protocol, tasks[TASK_ID], "gen-only", AGENT, 1, 1, None)
    ex._append_jsonl(
        out / ex.JOURNAL_FILENAME,
        {"event": "start", "identity": unfinished.base_record()},
    )
    before = _ledgers(out)
    sessions: list[str] = []

    def provider(session: ex.LayoutSession) -> ex.LayoutSubmission:
        sessions.append(session.arm)
        return stub_provider(session)

    with held.sweep_lock(out):
        with pytest.raises(ex.LayoutExecutorError, match=BUSY):
            _sweep(tmp_path, protocol, tasks, provider, arms=["gen-only"])
    assert sessions == []
    assert _ledgers(out) == before

    summary = _sweep(tmp_path, protocol, tasks, provider, arms=["gen-only"])
    assert summary["reconciled_interrupted"] == [unfinished.run_id]
    assert [r["status"] for r in ex.load_runs(out)] == ["interrupted", "valid"]
    assert sessions == ["gen-only"]


def test_run_layout_cli_exits_non_zero_on_a_busy_out_dir(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out"
    with held.sweep_lock(out):
        code = dab.main(["run-layout", "--out-dir", str(out), "--task", TASK_ID])
    assert code == 1
    assert f"run-layout: {out} is {BUSY}" in capsys.readouterr().err
    assert [p.name for p in out.iterdir()] == [held.LOCK_FILENAME]


def test_a_killed_command_releases_its_out_dir(
    tmp_path: Path, protocol: dict[str, Any], tasks: dict[str, dict[str, Any]]
) -> None:
    """The lock is held by another process, which is then killed without any
    cleanup: the directory is refused while it lives and free once it is gone."""
    out = tmp_path / "out"
    out.mkdir()
    holder = (
        "import fcntl, sys, time\n"
        "handle = open(sys.argv[1], 'a')\n"
        "fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
        "print('held', flush=True)\n"
        "time.sleep(60)\n"
    )
    with subprocess.Popen(
        [sys.executable, "-c", holder, str(out / held.LOCK_FILENAME)],
        stdout=subprocess.PIPE,
        text=True,
    ) as other:
        try:
            assert other.stdout is not None and other.stdout.readline() == "held\n"
            with pytest.raises(ex.LayoutExecutorError, match=BUSY):
                _sweep(tmp_path, protocol, tasks, arms=["gen-only"])
        finally:
            other.kill()
    summary = _sweep(tmp_path, protocol, tasks, arms=["gen-only"])
    assert [r["status"] for r in summary["executed"]] == ["valid"]


@pytest.fixture
def live(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The CLI's live provider, stubbed: it records each arm it is asked to
    run and returns no layout, so a started session is never scored."""
    sessions: list[str] = []

    def provider(session: ex.LayoutSession) -> ex.LayoutSubmission:
        sessions.append(session.arm)
        return ex.LayoutSubmission(gds=None)

    monkeypatch.setattr(ex, "make_live_layout_provider", lambda: provider)
    return sessions


def test_the_ci_live_smoke_command_is_accepted_without_a_model_or_an_approval(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], live: list[str]
) -> None:
    out = tmp_path / "out"
    code = dab.main(
        [
            "run-layout",
            "--provider",
            "interactive-agent",
            "--task",
            "nfet-unit",
            "--replicates",
            "1",
            "--out-dir",
            str(out),
        ]
    )
    assert code == 0 and capsys.readouterr().err == ""
    assert live == ["draw-only", "gen-only"]
    assert [r["status"] for r in ex.load_runs(out)] == [
        "agent_error",
        "agent_error",
        "not_run_no_seed",
    ]


@pytest.mark.parametrize(
    "extra",
    [["--replicates", "2"], ["--task", "pfet-unit"]],
    ids=["two replicates", "two tasks"],
)
def test_a_live_run_above_the_smoke_size_needs_an_approval(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    live: list[str],
    extra: list[str],
) -> None:
    out = tmp_path / "out"
    argv = [
        "run-layout",
        "--provider",
        "interactive-agent",
        "--task",
        TASK_ID,
        "--out-dir",
        str(out),
        *extra,
    ]
    assert dab.main(argv) == 1
    assert "--approve-full-run" in capsys.readouterr().err
    assert live == [] and not out.exists()

    assert dab.main([*argv, "--approve-full-run"]) == 0
    assert live == ["draw-only", "gen-only"] * 2
    assert len(ex.load_runs(out)) == 6


def test_two_live_agents_are_over_the_smoke_size(
    protocol: dict[str, Any], tasks: dict[str, dict[str, Any]]
) -> None:
    pair = [ex.AgentSpec(name, "interactive-agent", None) for name in ("a", "b")]
    with pytest.raises(ex.LayoutExecutorError, match="agents 2 > 1"):
        held.require_approval(protocol, tasks, pair, ["draw-only"], 1, approved=False)
