"""ci.yml's `Tests (Python x.y)` jobs print the runner's peak memory (#10648).

A job whose hosted runner is lost keeps no log, so memory starvation can only
be tested by the peak on the jobs that finish. scripts/ci-pytest-memory.sh
measures it around pytest and must not change what the step reports.
"""

import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/ci-pytest-memory.sh"
MIB = 1024
REPORT = re.compile(
    r"Peak memory: (\d+) MiB of (\d+) MiB \((\d+)%\), "
    r"from (\d+) MiB before the command\. "
    r"Peak swap: (\d+) MiB of (\d+) MiB\."
)

pytestmark = pytest.mark.skipif(
    not Path("/proc/meminfo").exists(), reason="reads Linux's /proc/meminfo"
)


def meminfo(available, swap_free=4000):
    """A 16000 MiB runner with 4000 MiB of swap."""
    return (
        f"MemTotal:       {16000 * MIB} kB\n"
        f"MemFree:        {100 * MIB} kB\n"
        f"MemAvailable:   {available * MIB} kB\n"
        f"SwapTotal:      {4000 * MIB} kB\n"
        f"SwapFree:       {swap_free * MIB} kB\n"
    )


@pytest.fixture
def run(tmp_path):
    """Runs the real script against a fake meminfo file the command can rewrite."""
    source = tmp_path / "meminfo"
    source.write_text(meminfo(available=14000))

    def call(*command):
        return subprocess.run(
            ["bash", str(SCRIPT), *command],
            env={
                "PATH": "/usr/bin:/bin",
                "CI_MEMORY_MEMINFO": str(source),
                "CI_MEMORY_INTERVAL": "0.05",
            },
            capture_output=True,
            text=True,
            timeout=30,
        )

    call.meminfo = source
    return call


def figures(result):
    (match,) = REPORT.finditer(result.stdout)
    return tuple(int(group) for group in match.groups())


@pytest.mark.parametrize("status", [0, 1, 2, 5])
def test_the_commands_own_status_and_output_survive(run, status):
    result = run("sh", "-c", f"echo out; echo err >&2; exit {status}")
    assert result.returncode == status
    assert result.stderr == "err\n"
    first, report = result.stdout.splitlines()
    assert first == "out"
    assert REPORT.fullmatch(report)


def test_a_killed_command_fails_and_is_still_reported(run):
    result = run("sh", "-c", "kill -9 $$")
    assert result.returncode == 128 + 9
    assert figures(result)


def test_arguments_reach_the_command_unsplit(run):
    result = run("printf", "<%s>", "a b", "", "*")
    assert result.stdout.startswith("<a b><><*>")


def test_the_peak_is_kept_after_the_memory_is_freed(run, tmp_path):
    high, low = tmp_path / "high", tmp_path / "low"
    high.write_text(meminfo(available=4000, swap_free=3000))
    low.write_text(meminfo(available=15000))
    result = run(
        "sh",
        "-c",
        f"sleep 0.3; mv {high} {run.meminfo}; sleep 1; mv {low} {run.meminfo}",
    )
    assert figures(result) == (12000, 16000, 75, 2000, 1000, 4000)


def test_the_figures_come_from_the_real_machine_by_default():
    result = subprocess.run(
        ["bash", str(SCRIPT), "true"], capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0
    peak, total, _, before, _, _ = figures(result)
    (real,) = re.findall(r"MemTotal: +(\d+) kB", Path("/proc/meminfo").read_text())
    assert total == int(real) // MIB
    assert 0 < before <= peak < total


def test_a_process_the_command_leaves_behind_does_not_hold_the_step_open(run):
    result = run("sh", "-c", "sleep 60 >/dev/null 2>&1 & echo $!")
    subprocess.run(["kill", result.stdout.split()[0]], check=True)
    assert result.returncode == 0
    assert figures(result)


@pytest.mark.parametrize("content", [None, "", "MemTotal: 1024 kB\n"])
def test_unreadable_figures_warn_and_still_run_the_command(run, content):
    if content is None:
        run.meminfo.unlink()
    else:
        run.meminfo.write_text(content)
    result = run("sh", "-c", "echo ran; exit 3")
    assert result.returncode == 3
    assert "ran\n" in result.stdout
    assert "::warning::Peak memory was not measured" in result.stdout
    assert not REPORT.search(result.stdout)


def test_no_command_is_a_usage_error(run):
    result = run()
    assert result.returncode == 2
    assert "usage" in result.stderr


def test_the_test_matrix_runs_pytest_through_the_script():
    text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    steps = yaml.safe_load(text)["jobs"]["test"]["steps"]
    (step,) = [step for step in steps if step.get("name") == "pytest"]
    assert "if" not in step
    assert "continue-on-error" not in step
    # Last in the script and unpiped, so its status is the step's.
    command = step["run"].replace("\\\n", " ").strip().splitlines()[-1].split()
    assert command[:3] == ["scripts/ci-pytest-memory.sh", "uv", "run"]
    assert command[-2:] == ["pytest", '"${pytest_args[@]}"']
