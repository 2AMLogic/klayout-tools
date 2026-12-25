"""What keeps a paid 2.0.0 run from being wasted or gamed (issue #10783): the
size gate, the probe stop, the held session, the command audit, the Magic
result check and the token counts. No test needs a credential."""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

from test_design_agent_benchmark_tooling import REPO_ROOT, _by_arm, needs_tools
from test_design_agent_benchmark_tooling import bare_layout as bare_layout
from test_design_agent_benchmark_tooling import protocol as protocol
from test_design_agent_benchmark_tooling import tasks as tasks

sys.path.insert(0, str(REPO_ROOT / "scripts"))

import design_agent_benchmark_agent_cli as agent_cli
import design_agent_benchmark_external as ext
import design_agent_benchmark_isolation as iso
import design_agent_benchmark_layout_audit as audit
import design_agent_benchmark_layout_exec as ex
import design_agent_benchmark_layout_report as report
import design_agent_benchmark_layout_session as held
import design_agent_benchmark_layout_shim as shim


def _run(
    out: Path,
    protocol: dict[str, Any],
    tasks: dict[str, Any],
    provider: ex.LayoutProvider,
    agent: ex.AgentSpec | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    return ex.run_layout_benchmark(
        protocol=protocol,
        tasks=tasks,
        agents=[(agent or ex.AgentSpec("stub", "reference", None), provider)],
        out_dir=out,
        repo_root=REPO_ROOT,
        **{"arms": ["bare"], **kwargs},
    )


def _never(session: ex.LayoutSession) -> ex.LayoutSubmission:
    raise AssertionError("no session may be started")


@pytest.mark.parametrize(
    ("model", "kwargs", "why"),
    [
        (None, {}, "needs --model"),
        ("m", {"replicates": 2}, "replicates 2 > 1"),
    ],
)
def test_a_large_or_unnamed_live_run_is_refused(
    tmp_path: Path,
    protocol: dict[str, Any],
    tasks: dict[str, Any],
    model: str | None,
    kwargs: dict[str, Any],
    why: str,
) -> None:
    agent = ex.AgentSpec("live", "interactive-agent", model)
    with pytest.raises(ex.LayoutExecutorError, match=why):
        _run(tmp_path / "out", protocol, tasks, _never, agent, **kwargs)
    assert not (tmp_path / "out").exists()


def test_an_approval_lets_a_large_live_run_through(
    protocol: dict[str, Any], tasks: dict[str, Any]
) -> None:
    live = [ex.AgentSpec("live", "interactive-agent", "m")]
    held.require_approval(protocol, tasks, live, ["klt", "bare"], 3, approved=True)


@needs_tools
def test_a_failed_probe_starts_no_session(
    tmp_path: Path,
    protocol: dict[str, Any],
    tasks: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(iso, "probe_failures", lambda *a: ["a reference was readable"])
    _run(tmp_path / "out", protocol, tasks, _never)
    (run,) = _by_arm(tmp_path / "out").values()
    assert run["status"] == "invalid_tool_surface"
    assert "a reference was readable" in run["notes"] and run["usage"] is None


@needs_tools
def test_a_session_is_scored_on_resume_and_never_bought_twice(
    tmp_path: Path,
    protocol: dict[str, Any],
    tasks: dict[str, Any],
    bare_layout: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sessions: list[str] = []

    def provider(session: ex.LayoutSession) -> ex.LayoutSubmission:
        sessions.append(session.arm)
        shutil.copyfile(bare_layout, session.deliverable)
        return ex.LayoutSubmission(gds=session.deliverable, usage={"input_tokens": 7})

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise ex.LayoutExecutorError("magic timed out")

    out = tmp_path / "out"
    with monkeypatch.context() as patch:
        patch.setattr(ex, "score_artifact", broken)
        with pytest.raises(ex.LayoutExecutorError, match="magic timed out"):
            _run(out, protocol, tasks, provider)
        still = _run(out, protocol, tasks, _never)
        assert len(still["pending_rescore"]) == 1 and not still["executed"]
        assert ex.load_runs(out) == []
    summary = _run(out, protocol, tasks, _never)
    assert summary["rescored"] and not summary["pending_rescore"]
    (run,) = ex.load_runs(out)
    assert run["status"] == "valid", run["notes"]
    assert run["usage"] == {"input_tokens": 7} and sessions == ["bare"]


@needs_tools
def test_a_link_to_the_reference_layout_is_not_scored(
    tmp_path: Path, protocol: dict[str, Any], tasks: dict[str, Any]
) -> None:
    def linking(session: ex.LayoutSession) -> ex.LayoutSubmission:
        reference = session.task["reference_layout"]["path"]
        session.deliverable.symlink_to(REPO_ROOT / reference)
        return ex.LayoutSubmission(gds=session.deliverable)

    _run(tmp_path / "out", protocol, tasks, linking)
    (run,) = _by_arm(tmp_path / "out").values()
    assert run["status"] == "invalid_tool_surface" and run["score"] is None
    assert "link" in run["notes"]


def test_only_a_regular_file_is_copied(tmp_path: Path) -> None:
    (tmp_path / "real").write_text("x")
    (tmp_path / "link").symlink_to(tmp_path / "real")
    (tmp_path / "dir").mkdir()
    os.mkfifo(tmp_path / "fifo")
    for name in ("link", "dir", "fifo"):
        assert held._copy_regular_file(tmp_path / name, tmp_path / "copy")
        assert not (tmp_path / "copy").exists()
    assert held._copy_regular_file(tmp_path / "real", tmp_path / "copy") is None
    assert (tmp_path / "copy").read_text() == "x"


@pytest.mark.parametrize(
    "command",
    [
        "which klt magic || true",
        "command -v klt ; which magic netgen",
        "echo 'no klt here'; ls",
        "grep -n klt README || true",
        "ls -l ./bin/klt  # klt drc",
        "cat > m.py <<'EOF'\nklt = 1\nEOF",
    ],
)
def test_mentioning_klt_is_not_calling_it(command: str, tmp_path: Path) -> None:
    assert audit.klt_attempts(command)[0] == []
    assert (
        audit._text_problem(command, audit.simple_commands(command), tmp_path, True)
        == ""
    )


@pytest.mark.parametrize(
    "command",
    [
        "klt drc a.gds",
        "cd x && timeout 60 klt drc a.gds",
        "X=1 env klt drc a.gds 2>&1 | head",
        "bash -c 'klt drc a.gds'",
        'echo "$(klt drc a.gds)"',
        "ls\nbash <<EOF\nklt drc a.gds\nEOF",
    ],
)
def test_a_klt_in_command_position_is_an_attempt(command: str) -> None:
    assert audit.klt_attempts(command)[0] == ["drc"]


@pytest.mark.parametrize(
    "command",
    [
        "python3 -c 'import klayout_tools'",
        "python3 -c 'import os, klayout_tools'",
        "git clone https://example.invalid/x && PYTHONPATH=x/src python3 make.py",
        "/usr/bin/curl -sO https://example.invalid/reference.gds",
        "/usr/bin/python3 -m pip install klayout-tools",
        "python3 -c 'from urllib.request import urlopen'",
    ],
)
@pytest.mark.parametrize("klt_arm", [True, False])
def test_imports_and_downloads_void_either_arm(
    command: str, klt_arm: bool, tmp_path: Path
) -> None:
    commands = audit.simple_commands(command)
    assert audit._text_problem(command, commands, tmp_path, klt_arm)


def test_only_another_klt_counts_as_called_by_path(tmp_path: Path) -> None:
    def problem(command: str) -> str:
        commands = audit.simple_commands(command)
        return audit._text_problem(command, commands, tmp_path, True)

    for own in ("./bin/klt drc a", f"{tmp_path}/bin/klt drc a", "$PWD/bin/klt drc a"):
        assert problem(own) == "", own
    for other in ("/x/.venv/bin/klt drc a", "python3 /x/bin/klt drc a"):
        assert "by path" in problem(other), other


def test_klt_help_is_not_a_refused_verb(tmp_path: Path) -> None:
    seen: list[list[str]] = []
    policy = {"help_is_free": True, "class_of": {}, "log_path": str(tmp_path / "log")}
    assert (
        shim.run_policed_tool(policy, ["help", "drc"], lambda a: seen.append(a) or 0)
        == 0
    )
    assert seen == [["drc", "--help"]] and not (tmp_path / "log").exists()


@pytest.mark.parametrize(
    "output",
    [
        'DRC style is now "drc(full)"\n',
        '"drc(full)" is not one of the DRC styles Magic knows.\n'
        "There are no errors in x.\n",
        "There are no errors in x.\n",
    ],
)
def test_magic_without_a_result_is_an_error(output: str) -> None:
    log = "Loading x.tcl\n" + output
    assert ext._drc_verdict(log, 0, (), 10)["status"] == "error"


def test_magic_reporting_no_errors_is_clean() -> None:
    log = 'Loading x.tcl\nDRC style is now "drc(full)"\nThere are no errors in x.\n'
    assert ext._drc_verdict(log, 0, (), 10)["status"] == "clean"


def test_a_failed_session_keeps_its_usage(tmp_path: Path) -> None:
    def message(ident: str, tokens: int) -> dict[str, Any]:
        usage = {"input_tokens": tokens, "cache_read_input_tokens": 100}
        content = [{"type": "tool_use", "id": ident}]
        body = {"id": ident, "usage": usage, "content": content}
        return {"type": "assistant", "message": body}

    path = tmp_path / "t.jsonl"
    events = [message("a", 3), message("a", 3), message("b", 4)]
    path.write_text("".join(json.dumps(e) + "\n" for e in events))
    usage = agent_cli.transcript_usage(path)
    assert usage is not None
    assert usage["input_tokens"] == 7 and usage["cache_read_input_tokens"] == 200
    assert agent_cli.transcript_usage(tmp_path / "missing") is None


def test_unknown_token_counts_are_not_zero() -> None:
    unknown = report._tokens({"usage": {"tool_calls": 2}})
    assert set(unknown.values()) == {None}
    known = report._tokens({"usage": {"input_tokens": 0, "cache_read_input_tokens": 5}})
    assert known["input_tokens"] == 0 and known["cache_read_input_tokens"] == 5
    assert known["output_tokens"] is None


def test_a_wrapper_naming_the_home_directory_does_not_open_it(tmp_path: Path) -> None:
    wrapper = tmp_path / "rm"
    wrapper.write_text(f"#!/bin/sh\ncase $1 in {Path.home()}|/) exit 1;; esac\n")
    roots = iso._script_roots(wrapper)
    assert not any(Path.home().is_relative_to(root) for root in roots)
