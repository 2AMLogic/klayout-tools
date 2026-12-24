"""Policy enforcement and tool-call logging for the sandbox klt shim."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

TOOL_LOG_FILENAME = "tool-calls.jsonl"
POLICY_FILENAME = "tool-policy.json"


#: Shim exit codes. 126 is the protocol's ``tool_recording`` refusal code; 125
#: marks a call past the tool-call budget.
EXIT_REFUSED = 126
EXIT_OVER_BUDGET = 125

#: Tool classes whose calls write geometry -- the artifact's only legal origin.
WRITE_CLASSES = ("draw", "generate")


def _verb_of(argv: list[str]) -> str | None:
    """The subcommand: the first non-option argument. Option values are not
    skipped on purpose -- an ambiguous command line resolves to an unknown
    verb, which is refused (fail closed)."""
    return next((arg for arg in argv if not arg.startswith("-")), None)


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sandbox_gds_hashes(sandbox: Path) -> list[str]:
    """Hashes of every stream under the sandbox (the shim's own ``bin`` aside)."""
    return sorted(
        {
            _sha256_file(path)
            for path in sandbox.rglob("*")
            if path.is_file()
            and path.suffix.lower() in (".gds", ".oas")
            and "bin" not in path.relative_to(sandbox).parts[:1]
        }
    )


def _default_klt_runner(argv: list[str]) -> int:
    from klayout_tools.cli import main as klt_main

    try:
        return int(klt_main(argv) or 0)
    except SystemExit as exc:  # argparse usage errors exit instead of returning
        return exc.code if isinstance(exc.code, int) else 2


def _read_log(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _append_jsonl(path: Path, record: dict[str, Any]) -> None:
    """Append one fsync'd JSON line, serialised across processes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, sort_keys=True) + "\n"
    with path.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        handle.write(line)
        handle.flush()
        os.fsync(handle.fileno())


def run_policed_tool(
    policy: dict[str, Any],
    argv: list[str],
    runner: Callable[[list[str]], int] = _default_klt_runner,
) -> int:
    """Apply the arm's tool policy to one ``klt`` invocation and record it.

    ``policy`` is the run's ``tool-policy.json``: ``phase``, ``allowed_classes``,
    ``class_of`` (verb -> class), ``log_path``, ``budget`` and ``sandbox``. A
    verb outside the allowed classes is refused with exit 126 *and recorded*; a
    verb in no class is refused and logged as ``unclassified`` (the run record's
    ``tool_calls`` only carries classified verbs); a call past the budget is
    refused with 125 and flagged. Everything else runs and is recorded with its
    real exit code. Calls with no verb (``--version``) pass through unrecorded.
    """
    verb = _verb_of(argv)
    if verb is None:
        return runner(argv)
    if verb == "help" and policy.get("help_is_free"):
        return runner([*(a for a in argv if a != "help"), "--help"])
    log = Path(policy["log_path"])
    calls = [r for r in _read_log(log) if r["event"] == "call"]
    cls = policy["class_of"].get(verb)
    if cls is None:
        _append_jsonl(log, {"event": "unclassified", "verb": verb})
        print(f"klt: verb {verb!r} is not available in this benchmark", flush=True)
        return EXIT_REFUSED
    if len(calls) >= policy["budget"]:
        _append_jsonl(log, {"event": "budget_exceeded", "verb": verb})
        print("klt: tool-call budget exhausted", flush=True)
        return EXIT_OVER_BUDGET
    record = {
        "event": "call",
        "seq": len(calls) + 1,
        "phase": policy["phase"],
        "verb": verb,
        "class": cls,
    }
    if cls not in policy["allowed_classes"]:
        print(
            f"klt: {verb!r} ({cls}) is not allowed in phase {policy['phase']!r}",
            flush=True,
        )
        _append_jsonl(log, {**record, "exit_code": EXIT_REFUSED})
        return EXIT_REFUSED
    code = runner(argv)
    outputs = (
        _sandbox_gds_hashes(Path(policy["sandbox"])) if cls in WRITE_CLASSES else []
    )
    _append_jsonl(log, {**record, "exit_code": code, "outputs": outputs})
    return code


def shim_main(argv: list[str], policy_path: str) -> int:
    """Entry point of the sandbox ``bin/klt`` shim when a policy is attached."""
    return run_policed_tool(json.loads(Path(policy_path).read_text()), argv)
