"""A functional regression executed and scored by a caller-supplied runner."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any, NamedTuple

from ._artifact_envelope import RepoRoot, hashed_output_envelope, path_envelope
from ._digest import sha256_file_required
from ._engine_proc import run_in_group
from ._jsonnum import is_finite_number, is_int
from .functional_verification_base import FunctionalVerificationError
from .request_paths import resolve_readable_files, resolve_request_path


class ScoringCommand(NamedTuple):
    argv: list[str]
    cwd: str
    timeout_s: float
    inputs: list[str]

    def input_echo(self, repo_root: RepoRoot) -> list[dict[str, Any]]:
        return [
            {
                **path_envelope(path, repo_root=repo_root),
                "sha256": sha256_file_required(path),
            }
            for path in self.inputs
        ]


def resolve_command(
    doc: dict[str, Any], request_dir: str, pdk_variant: str | None, pdk_root: str | None
) -> ScoringCommand | None:
    bench = doc["testbench"]
    if not isinstance(bench, dict) or "command" not in bench:
        return None
    if set(bench) != {"command"}:
        raise FunctionalVerificationError(
            "testbench.command cannot be combined with other testbench fields"
        )
    for field in ("engine", "parameters", "env", "requires_tools", "pdk"):
        if field in doc:
            raise FunctionalVerificationError(
                f"testbench.command cannot apply request.{field}"
            )
    if pdk_variant is not None or pdk_root is not None:
        raise FunctionalVerificationError(
            "testbench.command cannot apply --pdk or --pdk-root"
        )
    if doc.get("options", {}) != {}:
        raise FunctionalVerificationError(
            "testbench.command cannot apply simulation options"
        )

    return _parse_command(bench["command"], request_dir)


def _parse_command(spec: Any, request_dir: str) -> ScoringCommand:
    if not isinstance(spec, dict) or spec.keys() - {
        "argv",
        "cwd",
        "timeout_s",
        "inputs",
    }:
        raise FunctionalVerificationError(
            "testbench.command accepts argv, inputs, cwd, and timeout_s"
        )
    argv = spec.get("argv")
    if (
        not isinstance(argv, list)
        or not argv
        or not all(isinstance(arg, str) and "\x00" not in arg for arg in argv)
        or not argv[0]
    ):
        raise FunctionalVerificationError(
            "testbench.command.argv must name an executable and string arguments"
        )
    cwd = spec.get("cwd", ".")
    if not isinstance(cwd, str) or not cwd:
        raise FunctionalVerificationError(
            "testbench.command.cwd must be a non-empty path"
        )
    given_cwd = cwd
    try:
        cwd = resolve_request_path(
            cwd, request_dir, FunctionalVerificationError, "testbench.command.cwd"
        )
    except FunctionalVerificationError as exc:
        exc.carried = (given_cwd,)
        raise
    if not os.path.isdir(cwd):
        raise FunctionalVerificationError(
            f"testbench.command.cwd is not a directory: {cwd}", carried=(cwd,)
        )
    timeout = spec.get("timeout_s", 600)
    if not is_finite_number(timeout) or timeout <= 0:
        raise FunctionalVerificationError(
            "testbench.command.timeout_s must be positive and finite"
        )
    inputs = spec.get("inputs")
    if (
        not isinstance(inputs, list)
        or not inputs
        or not all(isinstance(p, str) and p for p in inputs)
    ):
        raise FunctionalVerificationError(
            "testbench.command.inputs must be a non-empty array of file paths"
        )
    try:
        files = resolve_readable_files(
            inputs,
            request_dir,
            FunctionalVerificationError,
            field="testbench.command.inputs",
            noun="command input",
        )
    except FunctionalVerificationError as exc:
        exc.carried = tuple(inputs)
        raise
    return ScoringCommand(argv, cwd, timeout, files)


def _validated_summary(summary: Any) -> dict[str, Any]:
    if not isinstance(summary, dict) or not isinstance(summary.get("tests"), list):
        raise FunctionalVerificationError("command summary must contain a tests array")
    tests = []
    counts = {"passed_count": 0, "failed_count": 0, "skipped_count": 0}
    for entry in summary["tests"]:
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("name"), str)
            or not entry["name"].strip()
        ):
            raise FunctionalVerificationError(
                "command summary test must have a non-empty name"
            )
        status = entry.get("status")
        if status not in ("passed", "failed", "skipped"):
            raise FunctionalVerificationError(
                "command summary test status must be passed, failed or skipped"
            )
        counts[f"{status}_count"] += 1
        tests.append({"name": entry["name"], "status": status})
    counts["test_count"] = len(tests)
    for key, count in counts.items():
        if not is_int(summary.get(key)) or summary[key] != count:
            raise FunctionalVerificationError(
                f"command summary {key} must be an integer matching the tests"
            )
    if not counts["passed_count"] and not counts["failed_count"]:
        raise FunctionalVerificationError("command summary has no executed tests")
    return {"tests": tests, **counts}


def run_command(
    command: ScoringCommand,
    top: str,
    output_dir: str,
    repo_root: RepoRoot,
) -> dict[str, Any]:
    from .functional_verification import SCHEMA_VERSION, _Report

    try:
        inputs = command.input_echo(repo_root)
        os.makedirs(output_dir, exist_ok=True)
        # Each invocation gets an absent summary path, including concurrent runs
        # into the same outdir. Preserve both raw artifacts for inspection.
        directory = Path(tempfile.mkdtemp(prefix="command-", dir=output_dir))
        summary_path = directory / "summary.json"
        log_path = str(directory / "runner.log")
        with open(log_path, "wb") as log:
            result = run_in_group(
                command.argv,
                cwd=command.cwd,
                timeout=command.timeout_s,
                env={**os.environ, "KLT_FV_SUMMARY": str(summary_path)},
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        if not summary_path.is_file():
            raise FunctionalVerificationError(
                f"testbench.command expected a regular summary file at {summary_path}"
            )
        summary = _validated_summary(
            json.loads(summary_path.read_text(encoding="utf-8"))
        )
    except subprocess.TimeoutExpired as exc:
        raise FunctionalVerificationError(
            f"testbench.command timed out after {command.timeout_s:g}s"
        ) from exc
    except (OSError, ValueError, RecursionError) as exc:
        raise FunctionalVerificationError(
            f"Could not run testbench.command or read its summary: {exc}"
        ) from exc

    passed = result.returncode == 0 and summary["failed_count"] == 0
    report = _Report(
        {
            "schema_version": SCHEMA_VERSION,
            "engine": "command",
            "hdl_toplevel": top,
            "testbench": command.argv[0],
            "status": "pass" if passed else "fail",
            **summary,
            "coverage": None,
            "trace": None,
            "environment": {
                "engine": "command",
                "engine_version": None,
                "sdf": None,
                "command": {
                    "argv": command.argv,
                    "exit_code": result.returncode,
                    "inputs": inputs,
                },
                # An output: it follows the request's checkout (#9460), and is
                # located relative to the request's directory when withheld.
                "test_log": hashed_output_envelope(log_path, checkout=repo_root),
            },
        }
    )
    report.local_paths = {"test_log": log_path}
    return report
