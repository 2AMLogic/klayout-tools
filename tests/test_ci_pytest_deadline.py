"""scripts/ci-pytest-memory.sh ends a command that overruns CI_PYTEST_DEADLINE (#11632).

Three `Tests (Python ...)` jobs lost their hosted runner mid-pytest with no
log. A deadline below the job's timeout-minutes turns the next stall into an
ordinary red step that names the tests still running and the memory, disk and
load at the time, provided the runner is alive to print them.
"""

import json
import os
import re
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "ci-pytest-memory.sh"
TESTS = ROOT / "tests"
DEADLINE_STATUS = 124
PEAK = re.compile(
    r"Peak memory: \d+ MiB of \d+ MiB \(\d+%\), from \d+ MiB before the command\. "
    r"Peak swap: \d+ MiB of \d+ MiB\."
)
FIGURES = re.compile(
    r"memory \d+ of \d+ MiB \(peak \d+ MiB\), swap \d+ of \d+ MiB; "
    r"disk \S+ \d+/\d+ MiB used \(\d+%\)(?:, \S+ \d+/\d+ MiB used \(\d+%\))*; "
    r"load [\d.]+ [\d.]+ [\d.]+ of \d+ CPUs"
)

pytestmark = pytest.mark.skipif(
    not Path("/proc/meminfo").exists(), reason="reads Linux's /proc"
)


def alive(pid):
    """False once the process is gone, or is a zombie waiting to be reaped."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except FileNotFoundError:
        return False
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


def environment(**variables):
    """A bare environment with CI_MEMORY_* and CI_PYTEST_DEADLINE overrides."""
    env = {"PATH": os.environ["PATH"], "CI_MEMORY_INTERVAL": "0.05"}
    env.update({key: str(value) for key, value in variables.items()})
    return env


def run(*command, **variables):
    """Runs the real script to its end."""
    return subprocess.run(
        ["bash", str(SCRIPT), *command],
        env=environment(**variables),
        capture_output=True,
        text=True,
        timeout=90,
    )


@pytest.fixture
def suite(tmp_path):
    """A suite of one quick test and one that hangs, in a sleep and a child."""
    (tmp_path / "test_quick.py").write_text("def test_quick():\n    pass\n")
    pids = tmp_path / "pids"
    (tmp_path / "test_hang.py").write_text(
        textwrap.dedent(
            f"""
            import os, subprocess, time

            def test_hangs():
                child = subprocess.Popen(["sleep", "60"])
                open({str(pids)!r}, "w").write(f"{{os.getpid()}} {{child.pid}}")
                time.sleep(60)
            """
        )
    )
    return tmp_path, pids


def pytest_under(path, *options, deadline):
    return run(
        sys.executable,
        "-m",
        "pytest",
        "-p",
        "_running_tests",
        "-p",
        "no:cacheprovider",
        "--rootdir",
        path,
        "-q",
        *options,
        path,
        PYTHONPATH=str(TESTS),
        CI_PYTEST_DEADLINE=deadline,
    )


@pytest.mark.parametrize("options", [["-n", "2", "--dist=loadfile"], []])
def test_an_overrun_is_killed_and_reported_with_what_was_running(suite, options):
    directory, pids = suite
    before = time.monotonic()
    result = pytest_under(str(directory), *options, deadline=10)
    # Long before the 60 s sleep ends: the deadline, not the hang, ended it.
    assert time.monotonic() - before < 40
    assert result.returncode == DEADLINE_STATUS
    process = r"gw\d" if options else "main"
    annotation = re.search(r"::error::(.*)", result.stdout)
    assert annotation
    assert "deadline of 10s" in annotation.group(1)
    still_running = annotation.group(1).split("still running: ")[1].rstrip(".")
    assert re.search(
        rf"\b{process} test_hang\.py::test_hangs \(since [^)]+\)", still_running
    )
    assert "test_quick" not in still_running
    # Each pytest process once: the hung worker, the others idle.
    names = [entry.split()[0] for entry in still_running.split("; ")]
    assert names == (["gw0", "gw1", "main"] if options else ["main"])
    assert FIGURES.search(result.stdout)
    assert PEAK.search(result.stdout)
    assert re.search(rf"Threads of {process} \(pid \d+\)", result.stdout)
    assert re.search(r"in test_hangs", result.stdout)
    # The worker and the sleep it started are gone, so the step can end.
    worker, child = map(int, pids.read_text().split())
    assert not alive(worker)
    assert not alive(child)


def test_a_command_that_ends_in_time_keeps_its_own_status():
    result = run("sh", "-c", "sleep 0.3; echo out; exit 3", CI_PYTEST_DEADLINE=60)
    assert result.returncode == 3
    assert len(result.stdout.splitlines()) == 2
    assert result.stdout.startswith("out\nPeak memory: ")


def test_progress_lines_carry_the_figures_while_the_command_runs(tmp_path):
    # How many lines a sleep of fixed length gets depends on where the
    # whole-second ticks of $SECONDS fall and on how late a loaded machine
    # starts the monitor. So the command runs until two lines have been read.
    seen = tmp_path / "seen"
    until_seen = 'until [ -e "$1" ]; do sleep 0.05; done'
    lines, progress = [], []
    with subprocess.Popen(
        ["bash", str(SCRIPT), "sh", "-c", until_seen, "sh", str(seen)],
        env=environment(CI_PYTEST_DEADLINE=60, CI_MEMORY_EVERY=1),
        stdout=subprocess.PIPE,
        text=True,
    ) as wrapper:
        # If the lines never come, the deadline ends the command and this loop.
        for line in wrapper.stdout:
            lines.append(line.rstrip("\n"))
            if line.startswith("Progress "):
                progress.append(lines[-1])
                if len(progress) == 2:
                    seen.touch()
    assert wrapper.returncode == 0
    assert len(progress) >= 2
    seconds = []
    for line in progress:
        match = re.fullmatch(r"Progress (\d+)s: .+", line)
        assert match
        assert FIGURES.search(line)
        seconds.append(int(match.group(1)))
    # At most one line each CI_MEMORY_EVERY, however many readings were taken.
    assert seconds == sorted(set(seconds))
    assert PEAK.fullmatch(lines[-1])


def test_the_matrix_deadlines_allow_for_the_full_suite_and_cold_setup():
    text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    job = yaml.safe_load(text)["jobs"]["test"]
    (step,) = [step for step in job["steps"] if step.get("name") == "pytest"]

    def per_shape(expression):
        match = re.fullmatch(
            r"\$\{\{ matrix\.shards > 1 && (\d+) \|\| (\d+) \}\}", expression
        )
        assert match, expression
        return tuple(map(int, match.groups()))

    sharded, unsharded = per_shape(step["env"]["CI_PYTEST_DEADLINE"])
    assert sharded < unsharded
    # Run 52445055641 reached 88% in 80 minutes, or about 91 minutes in full.
    assert 91 * 60 <= 0.75 * unsharded

    sharded_job, unsharded_job = per_shape(job["timeout-minutes"])
    cold_setup_seconds = 26 * 60  # run 44079621959
    assert cold_setup_seconds + sharded < sharded_job * 60
    assert cold_setup_seconds + unsharded < unsharded_job * 60

    # The slowest sharded leg's median pytest step on 2026-12-30 (#12288): PR
    # runs, 3.11 shard 1/2, 90 runs. A runner 1.5x slower still finishes.
    assert 1.5 * 2128 < sharded

    # No merge group runs an unsharded leg, so these rows never get rolling
    # history: the committed ceiling is what judges the daily run. Cold
    # rebuilds are not counted against it, so only warm setup is.
    warm_setup_seconds = 160  # run 52341990138: 4751 s job, 4592 s pytest
    budget = json.loads((ROOT / ".github/ci-wall-clock-budget.json").read_text())
    rows = {
        name: seconds
        for name, seconds in budget["jobs"].items()
        if re.fullmatch(r"Tests \(Python 3\.\d+\)", name)
    }
    assert rows
    for name, seconds in rows.items():
        assert unsharded + warm_setup_seconds <= seconds < unsharded_job * 60, name

    # Only pull requests run 3.12 in halves, so these rows have no rolling
    # history either.
    pr_only = {
        name: seconds
        for name, seconds in budget["jobs"].items()
        if re.fullmatch(r"Tests \(Python 3\.12, shard \d/2\)", name)
    }
    assert len(pr_only) == 2
    for name, seconds in pr_only.items():
        assert sharded + warm_setup_seconds <= seconds < sharded_job * 60, name
