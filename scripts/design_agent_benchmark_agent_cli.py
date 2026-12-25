"""Launch the interactive benchmark CLI and read its stream-json transcript."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any, TextIO

if TYPE_CHECKING:
    from design_agent_benchmark_interactive import AgentSessionRequest


#: Accept file edits in the sandbox and apply the request's tool allow-list.
INTERACTIVE_PERMISSION_MODE = "acceptEdits"


def _iter_stream_events(line: str) -> dict[str, Any] | None:
    try:
        event = json.loads(line)
    except json.JSONDecodeError:
        return None
    return event if isinstance(event, dict) else None


_PROGRAM_WORDS = frozenset(("$", "(", "{", "sudo", "env", "exec", "nohup", "time"))


def transcript_tool_uses(path: Path) -> list[dict[str, Any]]:
    """Every tool use of a finished session, from its ``agent-transcript.jsonl``:
    ``{"name", "command", "programs", "is_error", "output"}``. ``command`` is
    the Bash tool's command line (``""`` for other tools) and ``programs`` the
    program names it runs; ``is_error``/``output`` come from the paired result.
    The transcript is the only record a session without a tool shim leaves
    (protocol 2.0.0), so it is what the bare arm's audit reads."""
    uses: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for raw in path.read_text().splitlines() if path.is_file() else []:
        event = _iter_stream_events(raw)
        if not event:
            continue
        content = (event.get("message") or {}).get("content") or []
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                command = (block.get("input") or {}).get("command")
                command = command if isinstance(command, str) else ""
                uses[block["id"]] = {
                    "name": str(block.get("name")),
                    "command": command,
                    "programs": _program_of(command),
                    "is_error": None,
                    "output": "",
                }
                order.append(block["id"])
            elif (
                block.get("type") == "tool_result" and block.get("tool_use_id") in uses
            ):
                use = uses[block["tool_use_id"]]
                use["is_error"] = bool(block.get("is_error"))
                body = block.get("content")
                if isinstance(body, list):
                    body = " ".join(
                        part.get("text", "") for part in body if isinstance(part, dict)
                    )
                use["output"] = body if isinstance(body, str) else ""
    return [uses[tool_id] for tool_id in order]


def transcript_model(path: Path) -> str | None:
    """The model the CLI's ``init`` event reported, read back from a
    transcript -- for a session that failed before it could return one."""
    for raw in path.read_text().splitlines() if path.is_file() else []:
        event = _iter_stream_events(raw)
        if (
            event
            and event.get("type") == "system"
            and isinstance(event.get("model"), str)
        ):
            return event["model"]
    return None


def _program_of(command: str) -> list[str]:
    """The program names a shell command runs, in order (``cd x && klt y`` ->
    ``["cd", "klt"]``), skipping variable assignments."""
    programs: list[str] = []
    for segment in re.split(r"\s*(?:&&|\|\||;|\||\n)\s*", command):
        words = segment.split()
        while words and (re.match(r"^\w+=", words[0]) or words[0] in _PROGRAM_WORDS):
            words = words[1:]
        if words:
            programs.append(re.sub(r"^[\$({]+", "", words[0]).rsplit("/", 1)[-1])
    return programs


def _start_interactive_agent(
    request: AgentSessionRequest, stderr_file: TextIO
) -> subprocess.Popen[str]:
    """Launch the streaming CLI with the requested sandbox and environment."""
    from design_agent_benchmark import AGENT_CLI_ENV, AgentInvocationError

    cli = request.cli or os.environ.get(AGENT_CLI_ENV, "claude")
    cmd = [
        cli,
        "-p",
        request.prompt,
        "--output-format",
        "stream-json",
        "--verbose",
        "--permission-mode",
        INTERACTIVE_PERMISSION_MODE,
        "--allowedTools",
        *request.allowed_tools,
        *(("--model", request.model) if request.model else ()),
        *request.cli_args,
    ]
    if request.env is None:
        env = dict(os.environ)
        env["PATH"] = os.pathsep.join(
            [str((request.workdir / "bin").resolve()), env.get("PATH", "")]
        )
    else:
        # An isolated session gets exactly the environment it was given.
        env = dict(request.env)

    def restrict() -> None:
        from design_agent_benchmark_isolation import apply_landlock

        apply_landlock(
            [p for p, mode in request.restrict if mode == "ro"],
            [p for p, mode in request.restrict if mode == "rw"],
            [p for p, mode in request.restrict if mode == "ls"],
        )

    try:
        return subprocess.Popen(  # -- caller-controlled agent CLI
            cmd,
            cwd=str(request.workdir),
            env=env,
            stdout=subprocess.PIPE,
            stderr=stderr_file,
            text=True,
            bufsize=1,
            preexec_fn=restrict if request.restrict else None,
        )
    except FileNotFoundError as exc:
        raise AgentInvocationError(
            f"agent CLI {cli!r} not found on PATH -- install it, or point "
            f"{AGENT_CLI_ENV} at a stub for testing"
        ) from exc


def _token_counts(raw: Any) -> dict[str, int]:
    return {
        key: value
        for key, value in (raw if isinstance(raw, dict) else {}).items()
        if key.endswith("_tokens") and type(value) is int
    }


def transcript_usage(path: Path) -> dict[str, int] | None:
    """What a session that failed had used: its ``result`` event's counters if
    it got that far, else the sum over the messages streamed so far (a lower
    bound), with its tool calls and turns."""
    result: dict[str, int] = {}
    messages: dict[str, dict[str, int]] = {}
    tool_calls = turns = 0
    for raw in path.read_text().splitlines() if path.is_file() else []:
        event = _iter_stream_events(raw) or {}
        if event.get("type") == "result":
            result = _token_counts(event.get("usage")) or result
        elif event.get("type") == "assistant":
            turns += 1
            message = event.get("message") or {}
            # One message arrives as several events that repeat its usage.
            messages[str(message.get("id") or turns)] = _token_counts(
                message.get("usage")
            )
            tool_calls += sum(
                isinstance(block, dict) and block.get("type") == "tool_use"
                for block in message.get("content") or []
            )
    if not turns and not result:
        return None
    total: dict[str, int] = {}
    for counts in messages.values():
        for key, value in counts.items():
            total[key] = total.get(key, 0) + value
    return {**(result or total), "tool_calls": tool_calls, "turns": turns}
