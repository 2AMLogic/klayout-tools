"""Tooling, prompt, and isolation audits for layout protocol 2.0.0."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

import design_agent_benchmark_external as ext
import design_agent_benchmark_isolation as iso
import design_agent_benchmark_layout as layout
from design_agent_benchmark_interactive import TRANSCRIPT_FILENAME, transcript_tool_uses
from design_agent_benchmark_layout_score import LayoutExecutorError
from design_agent_benchmark_layout_shim import POLICY_FILENAME, TOOL_LOG_FILENAME

if TYPE_CHECKING:
    from design_agent_benchmark_layout_exec import LayoutSession


_MAX_TEXT_BYTES = 1 << 20
_toolchains: dict[str, dict[str, Any]] = {}


def tooling_prompt(session: LayoutSession) -> str:
    """The 2.0.0 prompt. Both arms read the same text apart from the klt
    paragraph, so the only difference between them is what the sandbox holds.
    It names the PDK's own files because the agent cannot discover them: the
    repository, its docs and its skills are unreadable."""
    task = session.task
    paths = ext.pdk_tool_paths(session.pdk) if session.pdk else {}
    if session.arm == layout.KLT_ARM:
        toolkit = (
            "`klt <verb> ...` -- the full klt command line. `klt --help` lists\n"
            "the verbs and `klt <verb> --help` documents one; there is no other\n"
            "klt documentation in this sandbox.\n"
        )
    else:
        toolkit = "There is no klt here and no way to get it.\n"
    magic = (
        f"Magic: `magic -T {paths['tech']} -dnull -noconsole <script>.tcl`\n"
        "(the PDK's own .magicrc does not load here; always pass -T).\n"
        f"Netgen: `netgen -batch lvs ...` with the setup file {paths['setup']}.\n"
        if paths
        else ""
    )
    inputs = "\n".join(f"  - ./{name}" for name in session.inputs)
    return f"""You are producing an IC layout for the klayout-tools layout benchmark.

Task: {task["title"]} ({task["id"]}, PDK {task["pdk"]})
{task["description"]}
Inputs (read-only reference for what the layout must implement):
{inputs}

Deliverable: a GDS at ./{session.deliverable.name} whose single top cell is named
{session.cell_name!r}. It is scored on DRC, LVS against the task's netlist,
and drawn area (smaller is better) -- all re-run outside this sandbox.

Tools: a bash shell (coreutils, awk, sed), Python with the `klayout` package
(import klayout.db for pya), ngspice, and:
{magic}{toolkit}
Budget: {session.tool_call_budget} tool calls, {session.timeout_s:.0f} s.
Work only inside this directory.
"""


def _toolchain(out_dir: Path, repo_root: Path) -> dict[str, Any]:
    """The sessions' toolchain, built once per ledger directory."""
    key = str(out_dir.resolve())
    if key not in _toolchains:
        _toolchains[key] = iso.build_toolchain(out_dir / "toolchain", repo_root)
    return _toolchains[key]


def _isolate(
    arm: str,
    out_dir: Path,
    run_dir: Path,
    sandbox: Path,
    repo_root: Path,
    task: dict[str, Any],
    *,
    live: bool,
    pdk: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Protocol 2.0.0's wall for one run: the toolchain, the Landlock roots
    (the klt arm adds the ``klayout_tools`` package its shim needs) and the
    recorded probe. A paid session never runs where the kernel has no
    Landlock; a stub one just records that nothing was confined."""
    from design_agent_benchmark import AGENT_CLI_ENV

    klt_arm = arm == layout.KLT_ARM
    try:
        spec = iso.isolation_spec(
            run_dir,
            sandbox,
            _toolchain(out_dir, repo_root),
            cli=os.environ.get(AGENT_CLI_ENV, "claude"),
            extra_read_only=[
                *(iso.klt_shim_roots(repo_root) if klt_arm else []),
                *([run_dir / POLICY_FILENAME] if klt_arm else []),
                *([Path(pdk["root"])] if pdk and pdk.get("root") else []),
            ],
            extra_read_write=(run_dir / TOOL_LOG_FILENAME,) if klt_arm else (),
            list_only=[_klt_package_dir().parent] if klt_arm else [],
            pdk_root=Path(pdk["root"]) if pdk and pdk.get("root") else None,
            probe_paths={
                "klt_absolute": iso.HOST_KLT,
                "reference": str(repo_root / task["reference_layout"]["path"]),
                "recipe": str(repo_root / task["generator_recipe"]["path"]),
                "package": str(_klt_package_dir()),
                "skills": str(repo_root / ".claude" / "skills"),
                "user_config": str(Path.home() / ".claude"),
            },
        )
        if not iso.landlock_available() and live:
            raise iso.IsolationError(
                "this kernel has no Landlock: a live session cannot be confined"
            )
        probe = iso.probe_isolation(spec)
    except iso.IsolationError as exc:
        raise LayoutExecutorError(f"cannot isolate {arm!r} run: {exc}") from exc
    return {
        "spec": spec,
        "probe": probe,
        "failures": iso.probe_failures(
            probe, arm, layout.KLT_ARM, iso.host_klt_in_venv()
        ),
    }


def _klt_package_dir() -> Path:
    import klayout_tools

    return Path(klayout_tools.__file__).resolve().parent


_KLT_ATTEMPT_RE = re.compile(r"(^|[\s;&|(`$])klt\s+(\S*)")


def _bare_tool_calls(
    session: LayoutSession, protocol: dict[str, Any]
) -> list[dict[str, Any]]:
    """The bare arm's ``klt`` attempts, from the transcript: every Bash command
    that tries ``klt``. It cannot run, so each is recorded with the
    environment's refusal code unless its result shows that it did run -- which
    the validator then treats as contamination."""
    class_of = session.policy["class_of"]
    calls: list[dict[str, Any]] = []
    for use in transcript_tool_uses(session.workdir / TRANSCRIPT_FILENAME):
        if use["name"] != "Bash":
            continue
        for match in _KLT_ATTEMPT_RE.finditer(use["command"]):
            verb = match.group(2)
            ran = not use["is_error"] and "not found" not in use["output"].lower()
            name = verb if verb in class_of else "klt"
            calls.append(
                {
                    "seq": len(calls) + 1,
                    "phase": session.phase,
                    "verb": name,
                    "class": class_of[name],
                    "exit_code": 0 if ran else int(layout.refusal_exit_code(protocol)),
                }
            )
    return calls


def _program_counts(workdir: Path) -> dict[str, int]:
    """How often the session ran each program and agent tool, from the
    transcript. Evidence for the report, not part of the score."""
    counts: dict[str, int] = {}
    for use in transcript_tool_uses(workdir / TRANSCRIPT_FILENAME):
        key = f"tool:{use['name']}"
        counts[key] = counts.get(key, 0) + 1
        for program in use["programs"]:
            counts[program] = counts.get(program, 0) + 1
    return dict(sorted(counts.items()))


def _toolkit_bypass_problem(workdir: Path, transcript: Path | None) -> str | None:
    """The klt arm's one residual channel: ``klayout_tools`` is readable there
    because the shim needs it, so a session could import it instead of calling
    ``klt``. Any import in a command or in a text file it wrote voids the run."""
    needles = ("import klayout_tools", "from klayout_tools", "-m klayout_tools")
    commands = [
        use["command"]
        for use in transcript_tool_uses(transcript or workdir / TRANSCRIPT_FILENAME)
    ]
    if any(needle in command for command in commands for needle in needles):
        return "toolkit bypass: klayout_tools imported in a shell command"
    # Any klt other than the shim on PATH (the venv's own entry script is
    # readable in the klt arm) runs unrecorded.
    if any(re.search(r"[\w./-]+/bin/klt\b", command) for command in commands):
        return "toolkit bypass: klt called by path instead of through the shim"
    for path in sorted(workdir.rglob("*")):
        if not path.is_file() or path.stat().st_size > _MAX_TEXT_BYTES:
            continue
        try:
            text = path.read_text(errors="ignore")
        except OSError:
            continue
        if any(needle in text for needle in needles):
            return (
                f"toolkit bypass: klayout_tools imported in {path.relative_to(workdir)}"
            )
    return None
