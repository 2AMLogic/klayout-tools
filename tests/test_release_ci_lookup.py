"""The "Is a release PR already open?" lookup reads every page, or fails closed.

``gh pr list`` answers with the first 30 open PRs unless told otherwise, and
the release PR can sit past them: on 2026-11-30 ``release/v0.10.0`` was 62nd
of 72 open PRs, the Release workflow counted zero and went on to build a
second release branch (#8416). The step now counts through
``scripts/release_ci.py count-release-prs``, which lists every page.

``tests/fixtures/release_open_pulls.json`` is a live capture (2026-12-05) of
the repo's open PRs, reduced to number and head, plus the record of #6962.
The capture holds no release PR (#6962 merged on 2026-12-03), so it is the
all-non-release control. A listing with a release PR is built from it by
placing #6962 at a chosen position among repeated copies of the captured PRs;
those placements, the fork-owned head and every failure below are
constructed, not captured. ``FakeGh`` stands in for ``gh`` in front of the
real ``GhForge`` transport and prints what a real ``gh`` prints (one compact
JSON object a line), so nothing here needs a network, a token or a release
dispatch.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from _release_ci_stub import REPO_ROOT, ForgeError, GhForge, StubForge, rc

WORKFLOW_TEXT = (REPO_ROOT / ".github/workflows/release.yml").read_text()
WORKFLOW = yaml.safe_load(WORKFLOW_TEXT)
PREPARE_JOB = "Open the release PR when a release is due"
EXISTING_STEP = "Is a release PR already open?"
RELEASE_HEAD = "release/v0.10.0"
LISTING = "repos/acme/widgets/pulls?state=open&per_page=100"
HTTP_502 = "gh: Server Error (HTTP 502)"
CURL_22 = "curl: (22) The requested URL returned error: 502"

CAPTURE = json.loads((REPO_ROOT / "tests/fixtures/release_open_pulls.json").read_text())
NON_RELEASE = CAPTURE["open_pulls"]
RELEASE_PR = CAPTURE["release_pr"]

_SCRIPT = """#!/usr/bin/env python3
import json
import sys
from urllib.parse import parse_qs

WORLD = json.loads(@@WORLD@@)

args = sys.argv[1:]
with open(WORLD["calls"], "a") as log:
    log.write(json.dumps(args) + "\\n")
if not args or args[0] != "api":
    sys.exit("fake gh: only `gh api` is implemented")
if WORLD["raw_output"] is not None:
    print(WORLD["raw_output"])
    sys.exit(0)
paginate = "--paginate" in args
if "--jq" not in args:
    sys.exit("fake gh: expected a --jq filter")
if args[args.index("--jq") + 1] != ".[] | {ref: .head.ref}":
    sys.exit("fake gh: unexpected --jq filter " + args[args.index("--jq") + 1])
path = next(a for a in args[1:] if a.startswith("repos/"))
_, _, rest = path[len("repos/"):].split("/", 2)
resource, _, query = rest.partition("?")
params = parse_qs(query)
if resource != "pulls" or params.get("state") != ["open"]:
    sys.exit("fake gh: unexpected request " + path)
size = WORLD["page_size"] or min(int(params.get("per_page", ["30"])[0]), 100)
pulls = WORLD["pulls"]
pages = [pulls[i:i + size] for i in range(0, len(pulls), size)] or [[]]
if pulls and len(pulls) % size == 0:
    pages.append([])
for number, page in enumerate(pages if paginate else pages[:1], 1):
    if number == WORLD["fail_at_page"]:
        print(WORLD["fail_message"], file=sys.stderr)
        sys.exit(WORLD["fail_exit"])
    for pull in page:
        ref = {"ref": pull["head"].get("ref")}
        print(json.dumps(ref, sort_keys=True, separators=(",", ":")))
"""


class FakeGh:
    """A ``gh`` executable that answers ``gh api`` from a stored PR list.

    It serves the pull-request listing the way GitHub does: ``per_page`` items
    a page (30 unless ``page_size`` says fewer), one page per request unless
    ``--paginate`` is given, and an empty page after a full last one. Each PR
    is printed the way a real ``gh`` prints an object filter: one compact JSON
    object a line. ``fail_at_page`` fails that 1-based request after the pages
    before it were printed, which is what a real ``gh`` does when a later page
    errors. ``raw_output`` replaces the listing with literal text. Every
    call's arguments are appended to ``calls()``.
    """

    def __init__(
        self,
        tmp_path: Path,
        pulls: list[dict],
        *,
        page_size: int | None = None,
        fail_at_page: int | None = None,
        fail_exit: int = 1,
        fail_message: str = HTTP_502,
        raw_output: str | None = None,
    ) -> None:
        home = Path(tempfile.mkdtemp(dir=tmp_path))
        self._calls = home / "calls.jsonl"
        world = {
            "calls": str(self._calls),
            "pulls": pulls,
            "page_size": page_size,
            "fail_at_page": fail_at_page,
            "fail_exit": fail_exit,
            "fail_message": fail_message,
            "raw_output": raw_output,
        }
        bin_dir = home / "bin"
        bin_dir.mkdir()
        path = bin_dir / "gh"
        path.write_text(_SCRIPT.replace("@@WORLD@@", json.dumps(json.dumps(world))))
        path.chmod(0o755)
        self.path = str(path)

    def calls(self) -> list[list[str]]:
        if not self._calls.exists():
            return []
        return [json.loads(line) for line in self._calls.read_text().splitlines()]


def _steps() -> list[dict]:
    job = next(j for j in WORKFLOW["jobs"].values() if j.get("name") == PREPARE_JOB)
    return job["steps"]


def _step(name: str) -> dict:
    return next(s for s in _steps() if s.get("name") == name)


def _listing(release_at: int | None, total: int) -> list[dict]:
    """``total`` open PRs, the captured release PR at 1-based ``release_at``."""
    pulls = [NON_RELEASE[i % len(NON_RELEASE)] for i in range(total)]
    if release_at is not None:
        pulls[release_at - 1] = RELEASE_PR
    return pulls


def _heads(fake: FakeGh) -> list[str]:
    return GhForge("acme/widgets", gh=fake.path).open_pull_heads()


def _run_step(fake: FakeGh) -> SimpleNamespace:
    """Run the workflow step's script as Actions does, under ``bash -e``."""
    script = Path(fake.path).parent.parent / "step.sh"
    script.write_text(_step(EXISTING_STEP)["run"])
    output = script.with_name("output.txt")
    output.touch()
    env = {
        **os.environ,
        "PATH": f"{Path(fake.path).parent}{os.pathsep}{os.environ['PATH']}",
        "GITHUB_REPOSITORY": "acme/widgets",
        "GITHUB_OUTPUT": str(output),
    }
    proc = subprocess.run(
        ["bash", "-e", str(script)],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    return SimpleNamespace(
        returncode=proc.returncode,
        stdout=proc.stdout,
        stderr=proc.stderr,
        output=output.read_text(),
    )


# --------------------------------------------------------------------------
# Workflow wiring
# --------------------------------------------------------------------------


def test_existing_pr_step_counts_through_the_helper() -> None:
    step = _step(EXISTING_STEP)
    assert "release_ci.py count-release-prs" in step["run"]
    assert 'echo "open=$open" >> "$GITHUB_OUTPUT"' in step["run"]
    assert "gh pr list" not in WORKFLOW_TEXT
    names = [s.get("name") for s in _steps()]
    assert names.index(EXISTING_STEP) < names.index("Gate on native extras")
    assert names.index(EXISTING_STEP) < names.index(
        "Push the release branch and open the PR"
    )
    gate = _step("Gate on native extras")["if"]
    assert "steps.existing.outputs.open == '0'" in gate


# --------------------------------------------------------------------------
# Counting
# --------------------------------------------------------------------------


def test_count_is_the_release_branch_prefix_over_every_head() -> None:
    heads = [
        RELEASE_HEAD,
        "feature/issue-8416",
        "release/vX",
        "fix/release/v1",
        "release/notes",
        "release",
        "",
        None,
        "Release/v1.0",
        RELEASE_HEAD,
    ]
    assert rc.count_release_branches(heads) == 3
    assert rc.count_release_branches(iter(heads)) == 3
    assert rc.count_release_branches([]) == 0


# --------------------------------------------------------------------------
# Transport: the real GhForge against a replaying gh
# --------------------------------------------------------------------------


@pytest.mark.parametrize("page_size", [30, 100])
@pytest.mark.parametrize("position", [1, 63, 100, 101, 250])
def test_lookup_reads_every_page_wherever_the_release_pr_sits(
    tmp_path: Path, page_size: int, position: int
) -> None:
    fake = FakeGh(tmp_path, _listing(position, 250), page_size=page_size)
    heads = _heads(fake)
    assert len(heads) == 250 and heads.count(RELEASE_HEAD) == 1
    [argv] = fake.calls()
    assert "--paginate" in argv
    assert LISTING in argv


def test_a_full_last_page_followed_by_an_empty_one_counts_once(tmp_path: Path) -> None:
    assert (
        _heads(FakeGh(tmp_path, _listing(100, 100), page_size=100)).count(RELEASE_HEAD)
        == 1
    )
    assert RELEASE_HEAD not in _heads(FakeGh(tmp_path, _listing(None, 200)))


def test_the_captured_open_prs_hold_no_release_pr(tmp_path: Path) -> None:
    assert rc.count_release_branches(_heads(FakeGh(tmp_path, NON_RELEASE))) == 0


def test_the_bytes_a_real_gh_printed_are_read_as_captured(tmp_path: Path) -> None:
    heads = _heads(FakeGh(tmp_path, [], raw_output=CAPTURE["gh_output"]))
    assert heads == [pull["head"]["ref"] for pull in NON_RELEASE]


def test_the_fake_gh_prints_what_the_real_gh_printed(tmp_path: Path) -> None:
    """The transport's own arguments, over the captured PRs: the captured bytes."""
    fake = FakeGh(tmp_path, NON_RELEASE)
    _heads(fake)
    [argv] = fake.calls()
    printed = subprocess.run(
        [fake.path, *argv], capture_output=True, text=True, check=True
    ).stdout
    assert printed == CAPTURE["gh_output"]


def test_a_fork_owned_release_head_counts_like_a_same_repo_one(tmp_path: Path) -> None:
    forked = {
        **RELEASE_PR,
        "head": {"label": "someone-else:release/vX", "ref": "release/vX"},
    }
    assert (
        rc.count_release_branches(_heads(FakeGh(tmp_path, [*NON_RELEASE[:5], forked])))
        == 1
    )


@pytest.mark.parametrize("exit_code, message", [(1, HTTP_502), (22, CURL_22)])
@pytest.mark.parametrize("fail_at_page", [1, 3])
def test_a_listing_that_fails_or_stops_early_is_an_error_not_a_count(
    tmp_path: Path, exit_code: int, message: str, fail_at_page: int
) -> None:
    fake = FakeGh(
        tmp_path,
        _listing(63, 90),
        page_size=30,
        fail_at_page=fail_at_page,
        fail_exit=exit_code,
        fail_message=message,
    )
    with pytest.raises(ForgeError) as raised:
        _heads(fake)
    assert message in str(raised.value)
    assert raised.value.status == (502 if exit_code == 1 else None)


@pytest.mark.parametrize(
    "pulls, raw_output",
    [([], "not json"), ([{"number": 1, "head": {}}], None)],
)
def test_a_response_that_is_not_a_list_of_head_refs_is_an_error(
    tmp_path: Path, pulls: list[dict], raw_output: str | None
) -> None:
    with pytest.raises(ForgeError):
        _heads(FakeGh(tmp_path, pulls, raw_output=raw_output))


# --------------------------------------------------------------------------
# Command
# --------------------------------------------------------------------------


def test_count_command_prints_the_count_and_nothing_else(capsys) -> None:
    forge = StubForge()
    forge.pull_heads = [p["head"]["ref"] for p in _listing(63, 80)]
    code = rc.main(
        ["count-release-prs", "--repo", "acme/widgets"], forge_factory=lambda _r: forge
    )
    assert code == 0
    assert capsys.readouterr().out == "1\n"
    assert forge.calls == ["open_pull_heads"]


def test_count_command_prints_no_count_and_exits_one_when_the_listing_fails(
    capsys,
) -> None:
    forge = StubForge()
    forge.pull_heads = ForgeError(HTTP_502, status=502)
    code = rc.main(
        ["count-release-prs", "--repo", "acme/widgets"], forge_factory=lambda _r: forge
    )
    assert code == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert "acme/widgets" in err and HTTP_502 in err


# --------------------------------------------------------------------------
# The workflow step, end to end
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "page_size, position, total",
    [(30, 1, 250), (30, 63, 250), (100, 100, 100), (100, 250, 250)],
)
def test_step_writes_one_for_a_release_pr_on_any_page(
    tmp_path: Path, page_size: int, position: int, total: int
) -> None:
    fake = FakeGh(tmp_path, _listing(position, total), page_size=page_size)
    run = _run_step(fake)
    assert run.returncode == 0
    assert run.output == "open=1\n"
    assert run.stdout == "A release PR is already open; nothing to do.\n"


def test_step_reports_a_genuine_empty_result(tmp_path: Path) -> None:
    run = _run_step(FakeGh(tmp_path, NON_RELEASE))
    assert run.returncode == 0
    assert run.output == "open=0\n"
    assert run.stdout == ""


@pytest.mark.parametrize("exit_code, message", [(1, HTTP_502), (22, CURL_22)])
@pytest.mark.parametrize("fail_at_page", [1, 3])
def test_a_failed_listing_fails_the_step_before_any_count_is_written(
    tmp_path: Path, exit_code: int, message: str, fail_at_page: int
) -> None:
    fake = FakeGh(
        tmp_path,
        _listing(63, 90),
        page_size=30,
        fail_at_page=fail_at_page,
        fail_exit=exit_code,
        fail_message=message,
    )
    run = _run_step(fake)
    assert run.returncode != 0
    assert run.output == ""
    assert "open=" not in run.stdout
    assert message in run.stderr and "acme/widgets" in run.stderr
