"""Run the installed Repo Skills Bash recipes against temporary Git repositories."""

import json
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOLING_BRANCH = "tooling/update-demo-1.2.3"

pytestmark = [
    pytest.mark.skipif(
        shutil.which(tool) is None, reason=f"Repo Skills requires {tool}"
    )
    for tool in ("bash", "git", "jq")
]


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True, timeout=15
    ).stdout.strip()


def recipe(runtime: str, reference: str, marker: str) -> str:
    path = ROOT / runtime / "skills/repo/references" / f"{reference}.md"
    blocks = re.findall(
        r"^[ \t]*```bash\n(.*?)^[ \t]*```$", path.read_text(), re.MULTILINE | re.DOTALL
    )
    (block,) = [block for block in blocks if marker in block]
    return block


def run_recipe(
    repo: Path, script: str, scratch: Path
) -> subprocess.CompletedProcess[str]:
    # Keep the published recipes' scratch paths private to this pytest case.
    script = script.replace(
        "/tmp/update-tools-", f"{shlex.quote(str(scratch))}/update-tools-"
    )
    return subprocess.run(
        ["bash", "-e", "-c", script],
        cwd=repo,
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("GIT_CONFIG_COUNT", raising=False)
    directory = tmp_path / "repo"
    directory.mkdir()
    git(directory, "init", "-b", "main")
    git(directory, "config", "user.name", "Repo Skills Test")
    git(directory, "config", "user.email", "test@example.invalid")
    git(directory, "commit", "--allow-empty", "-m", "initial")
    return directory


@pytest.mark.parametrize("runtime", [".claude", ".agents"])
@pytest.mark.parametrize(
    "returned_branch",
    ["feature/issue-44", f"feature/{TOOLING_BRANCH}", None],
    ids=[
        "existing-issue-worktree",
        "managed-tooling-worktree",
        "standalone-tooling-worktree",
    ],
)
def test_update_tools_force_branch(
    repo: Path, runtime: str, returned_branch: str | None
) -> None:
    git(repo, "remote", "add", "origin", str(repo))
    git(repo, "switch", "-c", "feature/current")
    original_head = git(repo, "rev-parse", "HEAD")
    (repo / ".loom/worktrees").mkdir(parents=True)
    issue = ""
    worktree = repo / ".loom/worktrees/tooling-update-demo-1.2.3"
    if returned_branch is not None:
        issue = "44"
        worktree = repo.parent / "reported worktree"
        git(repo, "worktree", "add", "-b", returned_branch, str(worktree), "main")
        helper = repo / ".loom/scripts/worktree.sh"
        helper.parent.mkdir()
        response = shlex.quote(json.dumps({"worktreePath": str(worktree)}))
        helper.write_text(f"#!/bin/sh\nprintf '%s\\n' {response}\n")
        helper.chmod(0o755)

    protection = recipe(runtime, "update-tools-update", "default_branch_requires_pr()")
    selection = recipe(runtime, "update-tools-update", "LAND_SHAPE=")
    landing = recipe(
        runtime, "update-tools-landing", 'if [ "$LAND_SHAPE" = "tooling" ]'
    )
    script = "\n".join(
        (
            f"FORCE_BRANCH=1\nISSUE_NUMBER={issue}",
            protection,
            selection,
            recipe(runtime, "update-tools-landing", "> /tmp/update-tools-pre.txt"),
            'echo updated > "$LAND/version.txt"',
            recipe(runtime, "update-tools-landing", "> /tmp/update-tools-post.txt"),
            'MSG="fixture update"',
            landing,
        )
    )
    result = run_recipe(
        repo,
        script.replace("<this-repo>", shlex.quote(str(repo)))
        .replace("<tool>", "demo")
        .replace("<new>", "1.2.3"),
        repo.parent,
    )

    assert git(repo, "rev-parse", "HEAD") == original_head
    if returned_branch == "feature/issue-44":
        assert result.returncode == 1, result.stdout + result.stderr
        assert returned_branch in result.stderr
        assert git(worktree, "rev-parse", "HEAD") == original_head
        assert git(worktree, "status", "--porcelain") == ""
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert git(worktree, "branch", "--show-current") == (
            returned_branch or TOOLING_BRANCH
        )
        assert git(worktree, "show", "HEAD:version.txt") == "updated"


def start_staged_update(land: Path, runtime: str, scratch: Path) -> Path:
    binding = recipe(runtime, "update-tools-update", 'RESYNC+=("--output"')
    script = "\n".join(
        (
            'LAND="$PWD"\nLAND_SHAPE=tooling',
            binding.replace("<tool-root>", ".loom"),
            'git worktree add --detach "$APPLY" HEAD >&2',
            'echo "$APPLY"',
        )
    )
    result = run_recipe(land, script, scratch)
    assert result.returncode == 0, result.stderr
    return Path(result.stdout.strip())


@pytest.fixture
def staged_update(repo: Path, runtime: str) -> tuple[Path, Path]:
    (repo / "payload").write_text("v1\n")
    git(repo, "add", "payload")
    git(repo, "commit", "-m", "install v1")
    land = repo.parent / "tooling"
    git(repo, "worktree", "add", "-b", TOOLING_BRANCH, str(land))
    return land, start_staged_update(land, runtime, repo.parent)


def land_update(
    land: Path, stage: Path, runtime: str
) -> subprocess.CompletedProcess[str]:
    script = "\n".join(
        (
            f'LAND="$PWD"\nLAND_SHAPE=tooling\nBRANCH={TOOLING_BRANCH}',
            f"APPLY={shlex.quote(str(stage))}",
            recipe(runtime, "update-tools-landing", "> /tmp/update-tools-pre.txt"),
            'echo v2 > "$APPLY/payload"\necho added > "$APPLY/new-file"',
            recipe(runtime, "update-tools-landing", "> /tmp/update-tools-post.txt"),
            # A refused git command must stop the published block even without errexit.
            'MSG="install v2"\nset +e',
            recipe(runtime, "update-tools-landing", 'if [ "$LAND_SHAPE" = "tooling" ]'),
        )
    )
    return run_recipe(land, script, land.parent)


@pytest.mark.parametrize("runtime", [".claude", ".agents"])
def test_staged_update_preserves_rejected_commit(
    repo: Path, runtime: str, staged_update: tuple[Path, Path]
) -> None:
    land, stage = staged_update
    old_head = git(land, "rev-parse", "HEAD")
    hook = repo / ".git/hooks/pre-commit"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)

    result = land_update(land, stage, runtime)
    assert result.returncode != 0, result.stdout + result.stderr
    assert str(stage) in result.stderr
    assert "Landed on" not in result.stdout
    assert git(land, "rev-parse", "HEAD") == old_head
    # A new invocation can allocate its own checkout while recovery is pending.
    assert start_staged_update(land, runtime, repo.parent) != stage
    assert git(stage, "rev-parse", "HEAD") == old_head
    assert git(stage, "show", ":payload") == "v2"
    assert git(stage, "show", ":new-file") == "added"


@pytest.mark.parametrize("runtime", [".claude", ".agents"])
def test_staged_update_preserves_checkout_hook_index(
    runtime: str, staged_update: tuple[Path, Path]
) -> None:
    land, stage = staged_update
    old_head = git(land, "rev-parse", "HEAD")
    # Simulate a post-checkout hook staging its own version of an updated path.
    (stage / "payload").write_text("hook version\n")
    git(stage, "add", "payload")

    result = land_update(land, stage, runtime)
    assert result.returncode != 0, result.stdout + result.stderr
    assert str(stage) in result.stderr
    assert "Landed on" not in result.stdout
    assert git(land, "rev-parse", "HEAD") == old_head
    assert git(stage, "rev-parse", "HEAD") == old_head
    assert git(stage, "show", ":payload") == "hook version"
    assert (stage / "payload").read_text() == "v2\n"


@pytest.mark.parametrize("runtime", [".claude", ".agents"])
@pytest.mark.parametrize("switch_during_commit", [False, True], ids=["early", "late"])
def test_staged_update_refuses_wrong_landing_branch(
    repo: Path,
    runtime: str,
    staged_update: tuple[Path, Path],
    switch_during_commit: bool,
) -> None:
    land, stage = staged_update
    old_head = git(land, "rev-parse", "HEAD")
    other_branch = "feature/other"
    if switch_during_commit:
        hook = repo / ".git/hooks/post-commit"
        hook.write_text(
            "#!/bin/sh\n"
            # Clear the staging checkout's Git environment before switching LAND.
            "unset $(git rev-parse --local-env-vars)\n"
            f"git -C {shlex.quote(str(land))} switch -c {other_branch}\n"
        )
        hook.chmod(0o755)
    else:
        git(land, "switch", "-c", other_branch)

    result = land_update(land, stage, runtime)
    assert result.returncode != 0, result.stdout + result.stderr
    assert str(stage) in result.stderr
    assert "Landed on" not in result.stdout
    assert git(land, "rev-parse", TOOLING_BRANCH) == old_head
    assert git(land, "branch", "--show-current") == other_branch
    if switch_during_commit:
        assert git(land, "rev-parse", "HEAD") == git(stage, "rev-parse", "HEAD")
        assert git(stage, "rev-parse", "HEAD^") == old_head
        assert git(stage, "show", "HEAD:payload") == "v2"
        assert git(stage, "show", "HEAD:new-file") == "added"
    else:
        assert git(land, "rev-parse", "HEAD") == old_head
        assert git(stage, "rev-parse", "HEAD") == old_head
        assert git(stage, "show", ":payload") == "v2"
        assert git(stage, "show", ":new-file") == "added"


@pytest.mark.parametrize("runtime", [".claude", ".agents"])
@pytest.mark.parametrize("overlap", ["tracked", "autostash", "ignored"])
def test_staged_update_refuses_local_overlap(
    runtime: str, staged_update: tuple[Path, Path], overlap: str
) -> None:
    land, stage = staged_update
    old_head = git(land, "rev-parse", "HEAD")
    local_file = land / "payload"
    if overlap == "ignored":
        local_file = land / "new-file"
        (land / ".gitignore").write_text("/new-file\n")
        assert git(land, "check-ignore", "new-file") == "new-file"
    if overlap == "autostash":
        git(land, "config", "merge.autoStash", "true")
    local_file.write_text("local edit\n")

    result = land_update(land, stage, runtime)
    assert result.returncode != 0, result.stdout + result.stderr
    assert "Landed on" not in result.stdout
    assert str(stage) in result.stderr
    assert git(land, "rev-parse", "HEAD") == old_head
    assert local_file.read_text() == "local edit\n"
    assert git(land, "ls-files", "--unmerged") == ""
    assert git(land, "stash", "list") == ""
    assert git(stage, "rev-parse", "HEAD^") == old_head
    assert git(stage, "show", "HEAD:payload") == "v2"
    assert git(stage, "show", "HEAD:new-file") == "added"


@pytest.mark.parametrize("runtime", [".claude", ".agents"])
@pytest.mark.parametrize("hook_artifact", [False, True], ids=["clean", "dirty-cleanup"])
def test_staged_update_with_hidden_untracked_files(
    repo: Path, runtime: str, staged_update: tuple[Path, Path], hook_artifact: bool
) -> None:
    land, stage = staged_update
    old_head = git(land, "rev-parse", "HEAD")
    git(land, "config", "status.showUntrackedFiles", "no")
    if hook_artifact:
        hook = repo / ".git/hooks/post-commit"
        hook.write_text("#!/bin/sh\necho retained > hook-output\n")
        hook.chmod(0o755)

    result = land_update(land, stage, runtime)
    assert git(land, "rev-parse", "HEAD^") == old_head
    assert git(land, "show", "HEAD:payload") == "v2"
    if hook_artifact:
        assert result.returncode != 0, result.stdout + result.stderr
        assert "Landed on" not in result.stdout
        assert str(stage) in result.stderr
        assert (stage / "hook-output").read_text() == "retained\n"
    else:
        assert result.returncode == 0, result.stderr
        assert "Landed on" in result.stdout
        assert not stage.exists()
    assert git(land, "show", "HEAD:new-file") == "added"


@pytest.mark.parametrize("runtime", [".claude", ".agents"])
@pytest.mark.parametrize("dry_run_status", [1, 2], ids=["refusal", "drift"])
def test_resync_local_modification_check(
    tmp_path: Path, runtime: str, dry_run_status: int
) -> None:
    resync = tmp_path / ".loom/scripts/resync-installed.sh"
    resync.parent.mkdir(parents=True)
    output = (
        'echo "resync refused" >&2'
        if dry_run_status == 1
        else 'printf "  would update roles/guide.md\\n'
        "  would sync .claude/commands/repo/docs.md\\n"
        "  would sync CLAUDE.md\\n"
        '  would sync AGENTS.md\\n"'
    )
    resync.write_text(
        f'#!/bin/sh\n[ "$1" = --dry-run ] || exit 99\n{output}\nexit {dry_run_status}\n'
    )
    resync.chmod(0o755)

    check = recipe(runtime, "update-tools-update", "update-tools-would-update.txt")
    script = (
        'set +e\nLAND="$PWD"\nRESYNC=("$LAND/.loom/scripts/resync-installed.sh")\n'
        + check
    )
    result = run_recipe(tmp_path, script, tmp_path)
    paths = tmp_path / "update-tools-would-update.txt"
    if dry_run_status == 1:
        assert result.returncode != 0
        assert "resync refused" in result.stderr
        assert not paths.exists()
    else:
        assert result.returncode == 0, result.stderr
        assert paths.read_text().splitlines() == [
            "roles/guide.md",
            ".claude/commands/repo/docs.md",
        ]


@pytest.mark.parametrize("runtime", [".claude", ".agents"])
@pytest.mark.parametrize("linked", [False, True], ids=["main", "linked"])
def test_antigravity_handoff_preflight(repo: Path, runtime: str, linked: bool) -> None:
    for relative in (
        ".gitignore",
        ".agents/hooks.json",
        ".claude/skills/repo/hooks/guard-agy-bridge.sh",
        ".claude/skills/repo/hooks/session-start-handoff.sh",
    ):
        destination = repo / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / relative, destination)

    git(repo, "add", ".gitignore", ".agents/hooks.json", ".claude/skills/repo/hooks")
    git(repo, "commit", "-m", "install handoff hooks")
    checkout = repo
    if linked:
        checkout = repo.parent / "topic worktree"
        git(repo, "worktree", "add", "-b", "topic", str(checkout))

    preflight = recipe(runtime, "handoff-runtimes", "AGY_CMDS=")
    note = "Local session context"
    write_note = (
        f'printf "%s\\n" {shlex.quote(note)}'
        ' > "${NOTE_ROOT:-$PWD}/.claude/handoff.md"'
    )
    result = run_recipe(checkout, f"{preflight}\n{write_note}", repo.parent)
    assert result.returncode == 0, result.stdout + result.stderr

    read_handoff = """
        session_start=$(jq -r '."repo-skills-handoff".SessionStart[0].command' \
            .agents/hooks.json)
        jq -cn --arg cwd "$PWD" '{cwd:$cwd, hookEventName:"SessionStart"}' |
            (cd .agents && LOOM_ROLE= REPO_HANDOFF_SIBLING_ROOT= "$session_start")
    """
    before_cleanup = run_recipe(checkout, read_handoff, repo.parent)
    assert before_cleanup.returncode == 0, before_cleanup.stderr
    assert note in before_cleanup.stdout
    assert git(checkout, "status", "--porcelain", "--", ".claude/handoff.md") == ""

    if linked:
        git(repo, "worktree", "remove", str(checkout))

    after_cleanup = run_recipe(repo, read_handoff, repo.parent)
    assert after_cleanup.returncode == 0, after_cleanup.stderr
    assert note in after_cleanup.stdout
    assert (repo / ".claude/handoff.md").read_text() == f"{note}\n"
