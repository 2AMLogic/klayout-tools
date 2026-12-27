"""What protects a paid layout-benchmark session (issue #10783): the size gate
before it, its result kept until the scorer has read it, and -- so a run is
never bought twice (#10847) -- the directory held by one command at a time."""

from __future__ import annotations

import errno
import fcntl
import json
import os
import shutil
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import design_agent_benchmark_layout as layout
from design_agent_benchmark_layout_score import LayoutExecutorError
from design_agent_benchmark_layout_shim import POLICY_FILENAME

if TYPE_CHECKING:
    from design_agent_benchmark_layout_exec import LayoutSubmission

SESSION_FILENAME = "session.json"
SUBMITTED_FILENAME = "submitted.gds"
LOCK_FILENAME = "sweep.lock"


@contextmanager
def sweep_lock(out_dir: Path) -> Iterator[None]:
    """Hold ``out_dir`` for one whole command, so that two of them never share
    it: a second sweep beside a live session would record that run as
    ``interrupted`` and buy it again. The hold is an ``flock`` on a file that
    is never removed, so it dies with the command that took it and the next
    one resumes; a busy directory is refused at once."""
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / LOCK_FILENAME).open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in (errno.EAGAIN, errno.EWOULDBLOCK):
                raise
            raise LayoutExecutorError(
                f"{out_dir} is in use by another run-layout command "
                f"(it holds {LOCK_FILENAME}); wait for it to finish"
            ) from exc
        yield


def require_approval(
    protocol: dict[str, Any],
    tasks: dict[str, Any],
    live: list[Any],
    arms: list[str],
    replicates: int,
    approved: bool,
) -> None:
    """A live run above its protocol's own ``live_smoke`` size waits for an
    explicit approval, whatever the protocol; a live 2.0.0 run also names its
    model."""
    if not live:
        return
    if layout.protocol_major(protocol) == 2 and any(not agent.model for agent in live):
        raise LayoutExecutorError("a live 2.0.0 run needs --model")
    smoke = protocol["budget"]["ci"]["live_smoke"]
    sizes = {"tasks": len(tasks), "arms": len(arms), "replicates": replicates}
    over = [f"{k} {v} > {smoke[k]}" for k, v in sizes.items() if v > smoke[k]]
    if len(live) > 1:
        over.append(f"agents {len(live)} > 1")
    if over and not approved:
        raise LayoutExecutorError(
            f"this live run is larger than the smoke trial ({', '.join(over)}); "
            "pass --approve-full-run once the operator has approved it"
        )


def _copy_regular_file(source: Path, target: Path) -> str | None:
    """Copy the deliverable only when it is a regular file. The harness reads
    with its own rights, so a link would hand it a file the session itself
    cannot read, such as the reference layout. Returns why it was refused."""
    try:
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        return f"./{source.name} is a link or cannot be read: {exc.strerror}"
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return f"./{source.name} is not a regular file"
        with os.fdopen(fd, "rb", closefd=False) as handle, target.open("wb") as out:
            shutil.copyfileobj(handle, out)
    finally:
        os.close(fd)
    return None


def is_held(out_dir: Path, run_id: str) -> bool:
    return (out_dir / "runs" / run_id / SESSION_FILENAME).is_file()


def hold(
    run_dir: Path,
    submission: LayoutSubmission,
    probe: dict[str, Any] | None,
    runtime_s: float,
) -> LayoutSubmission:
    """Take the harness's own copy of the layout and write down what the
    session returned, before anything is scored."""
    rejected = None
    if submission.gds is not None:
        target = run_dir / SUBMITTED_FILENAME
        rejected = _copy_regular_file(submission.gds, target)
        submission = replace(
            submission, gds=None if rejected else target, rejected=rejected
        )
    state = {
        "has_gds": submission.gds is not None,
        "rejected": rejected,
        "usage": submission.usage,
        "notes": submission.notes,
        "model": submission.model,
        "probe": probe,
        "runtime_s": runtime_s,
    }
    partial = run_dir / f"{SESSION_FILENAME}.partial"
    partial.write_text(json.dumps(state, sort_keys=True))
    os.replace(partial, run_dir / SESSION_FILENAME)
    return submission


def _score_held(
    out_dir: Path,
    protocol: dict[str, Any],
    task: dict[str, Any],
    identity: dict[str, Any],
    repo_root: Path,
) -> dict[str, Any]:
    import design_agent_benchmark_layout_exec as ex

    run_id, arm = identity["run_id"], identity["arm"]
    run_dir = out_dir / "runs" / run_id
    state = json.loads((run_dir / SESSION_FILENAME).read_text())
    agent = ex.AgentSpec(
        **{k: identity["agent"][k] for k in ("id", "provider", "model")}
    )
    seed_from = identity["seed_from"]
    runs = {r["run_id"]: r for r in ex.load_runs(out_dir)}
    seed_run = runs.get(seed_from["run_id"]) if seed_from else None
    attempt = int(run_id.rsplit(".a", 1)[1])
    plan = ex._Plan(
        protocol, task, arm, agent, identity["replicate"], attempt, seed_from
    )
    policy = json.loads((run_dir / POLICY_FILENAME).read_text())
    per_run = protocol["budget"]["per_run"]
    session = ex.LayoutSession(
        task=task,
        arm=arm,
        phase=policy["phase"],
        allowed_classes=tuple(policy["allowed_classes"]),
        workdir=run_dir / "sandbox",
        repo_root=repo_root,
        policy=policy,
        cell_name=task["reference_layout"]["cell_name"],
        inputs=(),
        seed_gds=None,
        timeout_s=per_run["agent_timeout_s"],
        tool_call_budget=policy["budget"],
        isolation=None
        if state["probe"] is None
        else {"probe": state["probe"], "failures": []},
    )
    submission = ex.LayoutSubmission(
        gds=run_dir / SUBMITTED_FILENAME if state["has_gds"] else None,
        usage=state["usage"],
        notes=state["notes"],
        model=state["model"],
        transcript=session.transcript,
        rejected=state["rejected"],
    )
    record = ex._finish_run(plan, session, submission, run_dir, repo_root, seed_run)
    record["runtime_s"] = round(state["runtime_s"], 3)
    return ex._commit(out_dir, protocol, task, record)


def score_held(
    out_dir: Path,
    protocol: dict[str, Any],
    tasks: dict[str, dict[str, Any]],
    repo_root: Path,
) -> tuple[list[str], dict[str, tuple[str, str, str, int]]]:
    """Score every held session that has no record yet. Returns the run ids
    recorded now, and ``{run_id: (task, arm, agent, replicate)}`` for those
    that still cannot be scored: they stay held and are not run again."""
    import design_agent_benchmark_layout_exec as ex

    done = {r["run_id"] for r in ex.load_runs(out_dir)}
    scored: list[str] = []
    pending: dict[str, tuple[str, str, str, int]] = {}
    for entry in ex._read_log_lenient(out_dir / ex.JOURNAL_FILENAME):
        identity = entry.get("identity") if entry.get("event") == "start" else None
        if not identity or identity["run_id"] in done:
            continue
        run_id = identity["run_id"]
        if not is_held(out_dir, run_id):
            continue
        task = tasks.get(identity["task_id"])
        try:
            if task is None:
                raise LayoutExecutorError("its task is not selected")
            _score_held(out_dir, protocol, task, identity, repo_root)
            scored.append(run_id)
            done.add(run_id)
        except LayoutExecutorError:
            pending[run_id] = (
                identity["task_id"],
                identity["arm"],
                identity["agent"]["id"],
                identity["replicate"],
            )
    return scored, pending
