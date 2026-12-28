"""scripts/ci-pytest-memory.sh ends a command that overruns CI_PYTEST_DEADLINE (#11632).

Three `Tests (Python ...)` jobs lost their hosted runner mid-pytest with no
log. A deadline below the job's timeout-minutes turns the next stall into an
ordinary red step that names the tests still running and the memory, disk and
load at the time, provided the runner is alive to print them.
"""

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


def run(*command, **variables):
    """Runs the real script with CI_MEMORY_* and CI_PYTEST_DEADLINE overrides."""
    env = {"PATH": os.environ["PATH"], "CI_MEMORY_INTERVAL": "0.05"}
    env.update({key: str(value) for key, value in variables.items()})
    return subprocess.run(
        ["bash", str(SCRIPT), *command],
        env=env,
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


def test_progress_lines_carry_the_figures_while_the_command_runs():
    result = run("sleep", "2.5", CI_PYTEST_DEADLINE=60, CI_MEMORY_EVERY=1)
    assert result.returncode == 0
    lines = result.stdout.splitlines()
    progress = [line for line in lines if line.startswith("Progress ")]
    assert len(progress) == 2
    for line in progress:
        assert re.fullmatch(r"Progress \d+s: .+", line)
        assert FIGURES.search(line)
    assert PEAK.fullmatch(lines[-1])


def test_the_matrix_deadline_is_below_the_jobs_timeout_and_sized_per_shape():
    text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    job = yaml.safe_load(text)["jobs"]["test"]
    (step,) = [step for step in job["steps"] if step.get("name") == "pytest"]
    _, sharded, unsharded = map(
        int, re.findall(r"\d+", step["env"]["CI_PYTEST_DEADLINE"])
    )
    assert sharded < unsharded < job["timeout-minutes"] * 60
