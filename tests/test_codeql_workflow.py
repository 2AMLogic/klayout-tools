"""CodeQL advanced setup: only the Rust leg is path-gated.

`.github/workflows/codeql.yml` replaces CodeQL default setup (issue #8488).
Default setup cannot path-filter, so it ran the Rust leg (455-500 s) on every
PR push and `main` push although 0 of the 40 most recent merged PRs touched a
Rust source. The workflow keeps the four ``Analyze (<language>)`` checks the
repository already had, runs three of them on every push as before, and runs
the Rust one only when the diff touches a Rust input -- or whenever the diff
cannot be had. It also drops ``ruby``, which the repository ships as a single
static deck file.

The gate is the workflow's own ``run:`` script, executed here against a
throwaway Git repository the way ``ci.yml``'s canary gate is exercised in
``tests/test_ci_canary_manifest.py``.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "codeql.yml"
WORKFLOW_FILE = ".github/workflows/codeql.yml"

#: Paths that must turn the Rust leg on.
RUST_INPUTS = (
    "native/wave/src/lib.rs",
    "native/wave/tests/tests.rs",
    "native/README.md",
    "examples/em/block_coupling/geode_driver/src/main.rs",
    "examples/em/block_coupling/geode_driver/Cargo.toml",
    "examples/em/block_coupling/geode_driver/Cargo.lock",
    WORKFLOW_FILE,
)
#: Paths that must leave it off.
OTHER_INPUTS = (
    "src/klayout_tools/lvs.py",
    "tests/test_lvs.py",
    "README.md",
    "site/src/App.tsx",
    "src/klayout_tools/decks/gf180mcu_3lm_prelude.rb",
    "examples/em/block_coupling/generate.py",
    ".github/workflows/ci.yml",
)

ALWAYS_ON_LANGUAGES = ["python", "javascript-typescript", "actions"]
ANALYZE_PERMISSIONS = {
    "security-events": "write",
    "contents": "read",
    "actions": "read",
}
_GATE_DIFF = re.compile(r'git diff --name-only "\$BASE" "\$HEAD" -- (.+?)\)"')


def _workflow() -> dict:
    # PyYAML reads the Actions key `on` as the boolean True.
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _gate_step() -> dict:
    (step,) = [
        step
        for step in _workflow()["jobs"]["changes"]["steps"]
        if step.get("id") == "filter"
    ]
    return step


def _rust_pathspecs() -> list[str]:
    match = _GATE_DIFF.search(_gate_step()["run"])
    assert match, "the gate must diff BASE..HEAD over its Rust pathspecs"
    return shlex.split(match.group(1))


def _steps_as_text(job: dict, language: str) -> str:
    """The job's steps as comparable text, its language token replaced."""
    return json.dumps(job["steps"], sort_keys=True).replace(language, "<language>")


def _git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.name", "Test")
    _git(tmp_path, "config", "user.email", "test@example.invalid")
    _git(tmp_path, "commit", "--allow-empty", "-qm", "base")
    return tmp_path


def _commit_file(repo: Path, path: str) -> str:
    changed = repo / path
    changed.parent.mkdir(parents=True, exist_ok=True)
    changed.write_text("// change\n")
    _git(repo, "add", "--", path)
    _git(repo, "commit", "-qm", "change")
    return _git(repo, "rev-parse", "HEAD")


def _rust_gate(repo: Path, base: str, head: str) -> str:
    """Run the workflow's own gate script; return its ``rust=true|false``."""
    step = _gate_step()
    # The script reads exactly two inputs; the event selection stays in the
    # YAML: the PR's base and head, else the pre-push commit and the SHA.
    wired = " ".join(step["env"].values())
    for token in (
        "github.event.pull_request.base.sha",
        "github.event.before",
        "github.event.pull_request.head.sha",
        "github.sha",
    ):
        assert token in wired
    output = repo / "github-output"
    env = dict(os.environ, BASE=base, HEAD=head, GITHUB_OUTPUT=str(output))
    # The runner executes `run:` steps with `bash -e` unless `shell:` says else.
    proc = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    return output.read_text().strip()


def test_runs_on_pull_requests_main_pushes_weekly_and_on_demand() -> None:
    workflow = _workflow()
    triggers = workflow.get("on", workflow.get(True))
    assert set(triggers) == {"pull_request", "push", "schedule", "workflow_dispatch"}
    # No `paths:` anywhere: three of the four legs must run on every push.
    assert triggers["pull_request"] in (None, {})
    assert triggers["push"] == {"branches": ["main"]}
    (schedule,) = triggers["schedule"]
    _minute, _hour, day_of_month, _month, weekday = schedule["cron"].split()
    assert day_of_month == "*"
    assert weekday in {"0", "1", "2", "3", "4", "5", "6", "7"}


def test_three_languages_always_run_and_ruby_is_dropped() -> None:
    workflow = _workflow()
    analyze = workflow["jobs"]["analyze"]
    assert analyze["name"] == "Analyze (${{ matrix.language }})"
    assert analyze["strategy"]["matrix"]["language"] == ALWAYS_ON_LANGUAGES
    # Default setup also analysed ruby: one static deck file here (#7946 flake).
    assert "ruby" not in yaml.safe_dump(workflow)


def test_rust_leg_is_a_separate_skippable_job() -> None:
    workflow = _workflow()
    rust = workflow["jobs"]["analyze-rust"]
    assert rust["name"] == "Analyze (rust)"
    assert "changes" in rust["needs"]
    assert rust["if"] == "needs.changes.outputs.rust == 'true'"
    # Gating steps instead would report a job that analysed nothing as passed.
    assert all("if" not in step for step in rust["steps"])
    assert workflow["jobs"]["changes"]["outputs"] == {
        "rust": "${{ steps.filter.outputs.rust }}"
    }
    (checkout_step,) = [
        step for step in workflow["jobs"]["changes"]["steps"] if "uses" in step
    ]
    # Without history the base commit of the diff is not in the clone.
    assert checkout_step["with"]["fetch-depth"] == 0


def test_analysis_legs_differ_only_by_language() -> None:
    workflow = _workflow()
    analyze = workflow["jobs"]["analyze"]
    rust = workflow["jobs"]["analyze-rust"]
    for key in ("runs-on", "timeout-minutes"):
        assert analyze[key] == rust[key]
    assert analyze["permissions"] == rust["permissions"] == ANALYZE_PERMISSIONS
    assert _steps_as_text(analyze, "${{ matrix.language }}") == _steps_as_text(
        rust, "rust"
    )


@pytest.mark.parametrize("job_id", ["analyze", "analyze-rust"])
def test_analysis_legs_use_no_build_extraction(job_id: str) -> None:
    job = _workflow()["jobs"][job_id]
    (init,) = [
        step
        for step in job["steps"]
        if step["uses"].startswith("github/codeql-action/init@")
    ]
    (analyze,) = [
        step
        for step in job["steps"]
        if step["uses"].startswith("github/codeql-action/analyze@")
    ]
    # Default setup built every database without a build; keep that, so no
    # Rust toolchain or Cargo build is needed here.
    assert init["with"]["build-mode"] == "none"
    # The category is the identity Code scanning matches analyses on.
    assert analyze["with"]["category"] == "/language:" + init["with"]["languages"]


def test_actions_are_pinned_to_full_commit_shas() -> None:
    uses = [
        step["uses"]
        for job in _workflow()["jobs"].values()
        for step in job["steps"]
        if "uses" in step
    ]
    assert uses
    for ref in uses:
        _action, _sep, sha = ref.partition("@")
        assert re.fullmatch(r"[0-9a-f]{40}", sha), ref


def test_only_superseded_pull_request_runs_are_cancelled() -> None:
    concurrency = _workflow()["concurrency"]
    group = concurrency["group"]
    assert "github.event.pull_request.number" in group
    assert "github.ref" in group
    # The weekly run is keyed per run, so a main push cannot supersede it.
    assert "github.run_id" in group
    assert (
        concurrency["cancel-in-progress"]
        == "${{ github.event_name == 'pull_request' }}"
    )


@pytest.mark.parametrize(
    ("path", "must_run"),
    [(path, True) for path in RUST_INPUTS] + [(path, False) for path in OTHER_INPUTS],
)
def test_rust_leg_follows_the_diff(checkout: Path, path: str, must_run: bool) -> None:
    base = _git(checkout, "rev-parse", "HEAD")
    head = _commit_file(checkout, path)
    expected = "rust=true" if must_run else "rust=false"
    assert _rust_gate(checkout, base, head) == expected


@pytest.mark.parametrize(
    ("base", "why"),
    [
        ("", "the schedule and workflow_dispatch payloads carry no `before`"),
        ("0" * 40, "a new branch's `before` is all zeros"),
        ("1" * 40, "a force-push dropped `before` from the history"),
    ],
)
def test_unknown_base_runs_the_rust_leg(checkout: Path, base: str, why: str) -> None:
    head = _git(checkout, "rev-parse", "HEAD")
    assert _rust_gate(checkout, base, head) == "rust=true", why


def test_a_diff_that_cannot_be_produced_runs_the_rust_leg(checkout: Path) -> None:
    base = _git(checkout, "rev-parse", "HEAD")
    assert _rust_gate(checkout, base, "f" * 40) == "rust=true"


def test_gate_paths_cover_every_rust_file_the_repository_tracks() -> None:
    """A crate outside the gate's paths would only reach the weekly run."""
    gate_paths = set(_git(ROOT, "ls-files", "--", *_rust_pathspecs()).splitlines())
    tracked = _git(
        ROOT,
        "ls-files",
        "--",
        "*.rs",
        "Cargo.toml",
        "Cargo.lock",
        "**/Cargo.toml",
        "**/Cargo.lock",
    ).splitlines()
    assert len(tracked) > 10
    assert set(tracked) <= gate_paths
