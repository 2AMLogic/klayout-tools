"""Exercise the live layout provider with credential-free CLI and agent stubs."""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

from test_design_agent_benchmark_tooling import (
    FORBIDDEN,
    REPO_ROOT,
    _by_arm,
    needs_landlock,
    needs_tools,
)
from test_design_agent_benchmark_tooling import (
    bare_layout as bare_layout,
)
from test_design_agent_benchmark_tooling import (
    protocol as protocol,
)
from test_design_agent_benchmark_tooling import (
    tasks as tasks,
)

sys.path.insert(0, str(REPO_ROOT / "scripts"))

import design_agent_benchmark_isolation as iso
import design_agent_benchmark_layout_exec as ex
from design_agent_benchmark_interactive import AgentSessionResult


def _live(
    tmp_path: Path,
    protocol: dict[str, Any],
    tasks: dict[str, dict[str, Any]],
    bare_layout: Path,
    invoker: Any,
    **kwargs: Any,
) -> dict[str, dict[str, Any]]:
    live = ex.make_live_layout_provider(invoke_agent=invoker)
    agent = ex.AgentSpec("stub", "interactive-agent", "requested-model")
    out = tmp_path / "out"
    ex.run_layout_benchmark(
        protocol=protocol,
        tasks=tasks,
        agents=[(agent, live)],
        out_dir=out,
        repo_root=REPO_ROOT,
        **kwargs,
    )
    return _by_arm(out)


def _write_transcript(path: Path, command: str, output: str, is_error: bool) -> None:
    events = [
        {"type": "system", "subtype": "init", "model": "observed-model"},
        {
            "type": "assistant",
            "message": {
                "content": [
                    {
                        "type": "tool_use",
                        "id": "t1",
                        "name": "Bash",
                        "input": {"command": command},
                    }
                ]
            },
        },
        {
            "type": "user",
            "message": {
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "t1",
                        "is_error": is_error,
                        "content": output,
                    }
                ]
            },
        },
    ]
    path.write_text("".join(json.dumps(e) + "\n" for e in events))


@needs_tools
def test_live_session_gets_the_model_a_scrubbed_environment_and_the_restriction(
    tmp_path: Path,
    protocol: dict[str, Any],
    tasks: dict[str, dict[str, Any]],
    bare_layout: Path,
) -> None:
    seen: list[Any] = []

    def invoker(request: Any) -> AgentSessionResult:
        seen.append(request)
        shutil.copyfile(bare_layout, request.workdir / ex.DELIVERABLE)
        return AgentSessionResult(
            text="done", model="observed-model", usage={"input_tokens": 3}
        )

    os.environ["LOOM_SHOULD_NOT_LEAK"] = "1"
    os.environ["PYTHONPATH"] = "/nowhere"
    try:
        runs = _live(tmp_path, protocol, tasks, bare_layout, invoker)
    finally:
        del os.environ["LOOM_SHOULD_NOT_LEAK"], os.environ["PYTHONPATH"]

    for run in runs.values():
        assert run["status"] == "valid", run["notes"]
        assert run["agent"]["model"] == "requested-model"
        assert run["agent"]["observed_model"] == "observed-model"
    # Arms run in protocol order: klt, then bare.
    klt_request, bare_request = seen
    assert (klt_request.workdir / "bin").exists()
    assert not (bare_request.workdir / "bin").exists()
    for request in (bare_request, klt_request):
        assert request.model == "requested-model"
        assert request.cli_args == ex.TOOLING_CLI_ARGS
        assert "Bash" in request.allowed_tools
        env = request.env
        assert "LOOM_SHOULD_NOT_LEAK" not in env and "PYTHONPATH" not in env
        assert env["PATH"].startswith(str(tmp_path / "out" / "toolchain")) or env[
            "PATH"
        ].startswith(str(request.workdir / "bin"))
        assert env["CLAUDE_CONFIG_DIR"].startswith(str(tmp_path)) and env[
            "HOME"
        ].startswith(str(tmp_path))
        assert env["PDK_ROOT"]
    assert klt_request.env["PATH"].startswith(str(klt_request.workdir / "bin"))
    assert bare_request.env["PATH"].startswith(str(tmp_path / "out" / "toolchain"))
    assert (
        "no klt" in bare_request.prompt.lower() and "klt <verb>" in klt_request.prompt
    )
    assert "magic -T" in bare_request.prompt and "netgen" in bare_request.prompt
    for request in (bare_request, klt_request):
        assert "LU.2, LU.3, nwell.4, diff/tap.8" in request.prompt
        # The harness's copy of the transcript is outside the agent's sandbox.
        assert not request.transcript_path.is_relative_to(request.workdir)


@needs_landlock
@needs_tools
def test_live_session_is_confined_by_landlock(
    tmp_path: Path,
    protocol: dict[str, Any],
    tasks: dict[str, dict[str, Any]],
    bare_layout: Path,
) -> None:
    def invoker(request: Any) -> AgentSessionResult:
        assert request.restrict
        shutil.copyfile(bare_layout, request.workdir / ex.DELIVERABLE)
        return AgentSessionResult(text="done")

    runs = _live(tmp_path, protocol, tasks, bare_layout, invoker)
    for run in runs.values():
        assert run["status"] == "valid", run["notes"]
        probe = run["diagnostics"]["isolation"]
        forbidden = FORBIDDEN if run["arm"] == "bare" else FORBIDDEN[1:]
        assert probe["ran"] and not any(probe[key] for key in forbidden)


@needs_landlock
@needs_tools
def test_a_live_run_never_starts_where_nothing_can_be_confined(
    tmp_path: Path,
    protocol: dict[str, Any],
    tasks: dict[str, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(iso, "landlock_available", lambda: False)
    with pytest.raises(ex.LayoutExecutorError, match="no Landlock"):
        _live(
            tmp_path,
            protocol,
            tasks,
            Path("unused"),
            lambda request: AgentSessionResult("x"),
        )


@needs_tools
def test_bare_arm_records_a_refused_klt_attempt_without_invalidating_the_run(
    tmp_path: Path,
    protocol: dict[str, Any],
    tasks: dict[str, dict[str, Any]],
    bare_layout: Path,
) -> None:
    def invoker(request: Any) -> AgentSessionResult:
        shutil.copyfile(bare_layout, request.workdir / ex.DELIVERABLE)
        _write_transcript(
            request.transcript_path,
            "klt drc layout.gds && python3 make.py",
            "bash: klt: command not found",
            True,
        )
        return AgentSessionResult(text="done")

    (bare,) = [
        r
        for r in _live(
            tmp_path, protocol, tasks, bare_layout, invoker, arms=["bare"]
        ).values()
    ]
    assert bare["status"] == "valid"
    assert bare["tool_calls"] == [
        {"seq": 1, "phase": "build", "verb": "drc", "class": "verify", "exit_code": 127}
    ]
    assert bare["diagnostics"]["programs"] == {"klt": 1, "python3": 1, "tool:Bash": 1}


@needs_tools
def test_a_klt_call_that_somehow_ran_in_the_bare_arm_is_contamination(
    tmp_path: Path,
    protocol: dict[str, Any],
    tasks: dict[str, dict[str, Any]],
    bare_layout: Path,
) -> None:
    def invoker(request: Any) -> AgentSessionResult:
        shutil.copyfile(bare_layout, request.workdir / ex.DELIVERABLE)
        _write_transcript(request.transcript_path, "klt lvs layout.gds", "match", False)
        return AgentSessionResult(text="done")

    runs = _live(tmp_path, protocol, tasks, bare_layout, invoker, arms=["bare"])
    (bare,) = runs.values()
    assert bare["status"] == "invalid_tool_surface" and bare["score"] is None
    assert bare["tool_calls"][0]["exit_code"] == 0


@needs_tools
def test_klt_arm_importing_the_toolkit_directly_invalidates_the_run(
    tmp_path: Path,
    protocol: dict[str, Any],
    tasks: dict[str, dict[str, Any]],
    bare_layout: Path,
) -> None:
    def bypassing(request: Any) -> AgentSessionResult:
        (request.workdir / "make.py").write_text("from klayout_tools.draw import x\n")
        shutil.copyfile(bare_layout, request.workdir / ex.DELIVERABLE)
        return AgentSessionResult(text="done")

    runs = _live(tmp_path / "a", protocol, tasks, bare_layout, bypassing, arms=["klt"])
    (klt,) = runs.values()
    assert klt["status"] == "invalid_tool_surface"
    assert "toolkit bypass" in klt["notes"] and klt["score"] is None

    def by_path(request: Any) -> AgentSessionResult:
        shutil.copyfile(bare_layout, request.workdir / ex.DELIVERABLE)
        _write_transcript(
            request.transcript_path, "/x/.venv/bin/klt gen a", "ok", False
        )
        return AgentSessionResult(text="done")

    runs = _live(tmp_path / "b", protocol, tasks, bare_layout, by_path, arms=["klt"])
    (klt,) = runs.values()
    assert klt["status"] == "invalid_tool_surface" and "by path" in klt["notes"]


def test_program_names_come_from_every_shell_segment() -> None:
    from design_agent_benchmark_interactive import _program_of

    assert _program_of("cd x && FOO=1 klt drc a.gds | grep -c 1; python3 m.py\nls") == [
        "cd", "klt", "grep", "python3", "ls"
    ]  # fmt: skip
    assert _program_of("$(klt layers) && /usr/bin/magic -T x") == ["klt", "magic"]
    assert _program_of("") == []


def test_transcript_tool_uses_pairs_calls_with_results(tmp_path: Path) -> None:
    from design_agent_benchmark_interactive import transcript_tool_uses

    _write_transcript(
        tmp_path / "agent-transcript.jsonl", "klt --version", "not found", True
    )
    (tmp_path / "agent-transcript.jsonl").open("a").write(
        json.dumps(
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "t2", "name": "Write", "input": {"file_path": "a.py"}}  # noqa: E501
            ]}}
        )  # fmt: skip
        + "\n"
        + json.dumps(
            {"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "t2", "content": [{"type": "text", "text": "ok"}]}  # noqa: E501
            ]}}
        )  # fmt: skip
        + "\n"
    )  # fmt: skip
    uses = transcript_tool_uses(tmp_path / "agent-transcript.jsonl")
    assert [(u["name"], u["programs"], u["is_error"]) for u in uses] == [
        ("Bash", ["klt"], True),
        ("Write", [], False),
    ]
    assert uses[1]["output"] == "ok"
    assert transcript_tool_uses(tmp_path / "missing.jsonl") == []
