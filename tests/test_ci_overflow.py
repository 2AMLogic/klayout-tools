"""Which runner ci.yml's heavy jobs ask for.

Default: GitHub-hosted, always. The self-hosted overflow pool is used only when
the repository variables say so, and never for a fork's pull request.
"""

import json
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = sorted((ROOT / ".github/workflows").glob("*.y*ml"))
CI = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
OVERFLOW_JOBS = ["test", "native-extraction-cross-check"]
REPO = "2AMLogic/klayout-tools"
POOL = ["self-hosted", "ci-spot-public"]
HOSTED = "ubuntu-24.04"


def _context_lookup(match):
    return f"ctx({match[0]!r})"


def runs_on(job, event, variables=None, head=REPO, branch="topic"):
    """Evaluate the job's `runs-on` as GitHub would for one event."""
    pull = event.startswith("pull_request")
    context = {
        "github.event_name": event,
        "github.repository": REPO,
        "github.head_ref": branch if pull else "",
        "github.event.pull_request.head.repo.full_name": head if pull else None,
        **{f"vars.{name}": value for name, value in (variables or {}).items()},
    }
    text = CI["jobs"][job]["runs-on"].strip()
    assert text.startswith("${{") and text.endswith("}}")
    # Split off string literals so that only the operators are translated.
    parts = re.split(r"('[^']*')", text[3:-2])
    for i in range(0, len(parts), 2):
        part = parts[i].replace("&&", " and ").replace("||", " or ")
        parts[i] = re.sub(r"\b(?:github|vars)\.[\w.]+", _context_lookup, part)
    scope = {
        "ctx": context.get,
        "format": lambda template, *args: template.format(*args),
        "fromJSON": json.loads,
        "__builtins__": {},
    }
    return eval("(" + "".join(parts) + ")", scope)  # noqa: S307 - our own workflow file


ON = {"CI_OVERFLOW": "on", "CI_OVERFLOW_STATE": "aws"}
EVENTS = ["pull_request", "merge_group", "push", "schedule", "workflow_dispatch"]


@pytest.mark.parametrize("job", OVERFLOW_JOBS)
@pytest.mark.parametrize("event", EVENTS)
@pytest.mark.parametrize(
    "variables",
    [
        {},
        {"CI_OVERFLOW_STATE": "aws"},
        {"CI_OVERFLOW": "off", "CI_OVERFLOW_STATE": "aws"},
        {"CI_OVERFLOW": "on"},
        {"CI_OVERFLOW": "on", "CI_OVERFLOW_STATE": "hosted"},
        {"CI_OVERFLOW": "", "CI_OVERFLOW_STATE": ""},
        {"CI_OVERFLOW": "trial:", "CI_OVERFLOW_STATE": "aws"},
        {"CI_OVERFLOW_MERGE_GROUPS": "on"},
    ],
)
def test_every_job_is_hosted_unless_overflow_is_on_and_needed(job, event, variables):
    assert runs_on(job, event, variables) == HOSTED


@pytest.mark.parametrize("job", OVERFLOW_JOBS)
def test_overflow_takes_same_repo_pull_requests_and_pushes_only(job):
    assert {e: runs_on(job, e, ON) for e in EVENTS} == {
        "pull_request": POOL,
        "merge_group": HOSTED,
        "push": POOL,
        "schedule": HOSTED,
        "workflow_dispatch": HOSTED,
    }
    assert runs_on(job, "merge_group", {**ON, "CI_OVERFLOW_MERGE_GROUPS": "on"}) == POOL


@pytest.mark.parametrize("job", OVERFLOW_JOBS)
@pytest.mark.parametrize("head", ["someone/klayout-tools", None])
@pytest.mark.parametrize("variables", [ON, {"CI_OVERFLOW": "trial:topic"}])
def test_a_fork_pull_request_is_always_hosted(job, head, variables):
    every = {**variables, "CI_OVERFLOW_MERGE_GROUPS": "on"}
    assert runs_on(job, "pull_request", every, head=head) == HOSTED


@pytest.mark.parametrize("job", OVERFLOW_JOBS)
def test_a_trial_covers_one_branch(job):
    trial = {"CI_OVERFLOW": "trial:topic", "CI_OVERFLOW_STATE": "aws"}
    assert runs_on(job, "pull_request", trial) == POOL
    assert runs_on(job, "pull_request", trial, branch="other") == HOSTED
    assert runs_on(job, "push", trial) == HOSTED
    assert runs_on(job, "merge_group", trial) == HOSTED


def test_only_these_two_jobs_can_use_the_pool():
    using = set()
    for path in WORKFLOWS:
        jobs = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]
        for name, job in jobs.items():
            if re.search(r"self-hosted|ci-spot|vars\.", json.dumps(job.get("runs-on"))):
                using.add((path.name, name))
    assert using == {("ci.yml", name) for name in OVERFLOW_JOBS}


def test_ci_has_no_trigger_that_gives_fork_code_the_base_repositorys_context():
    # PyYAML reads the bare key `on` as True.
    assert not {"pull_request_target", "workflow_run"} & set(CI[True])


@pytest.mark.parametrize("job", OVERFLOW_JOBS)
def test_the_package_step_runs_on_the_pool_only(job):
    name = "Add the hosted-image packages this runner lacks"
    steps = [s for s in CI["jobs"][job]["steps"] if s.get("name") == name]
    assert [s["if"] for s in steps] == ["runner.environment == 'self-hosted'"]
