"""The mirror *switch* on a stalled package fetch in
`scripts/ci-apt-install.sh` (issue #8869): the configured mirror answered
its index probe and `apt-get update` succeeded, yet every `install` stalled
on it, because the wrapper had chosen its mirror once, before the retry loop.

These tests reproduce the real runner's `mirror+file:` layout with a fake
`apt-get` whose package fetch depends on which mirror the list names, and
record -- per apt-get call and per probe -- which mirror was used, so a test
can assert the source the successful retry ran against. The fakes and the
runner are shared with `tests/test_ci_apt_install.py` through
`helpers/ci_apt_install_fakes.py`.
"""

from __future__ import annotations

import re
import subprocess
import time
from pathlib import Path
from typing import NamedTuple

import pytest

from helpers.ci_apt_install_fakes import MIRROR_LOG, PROBE_LOG, _lines, _run

_AZURE = "azure.archive.ubuntu.com"
_ARCHIVE = "archive.ubuntu.com"

# The script's default budget, small enough for a test but with the deadline
# kept well above its caps: one full-cap stall then leaves most of the
# budget for the switch -- a probe plus a fresh `update` -- and the install
# after it, as the real 90s stall left 150s of the 250s. The margin also
# absorbs a loaded runner: the wrapper counts its budget in whole seconds.
_SWITCH_BUDGET = {
    "CI_APT_DEADLINE": "20",
    "CI_APT_PER_CMD_TIMEOUT": "3",
    "CI_APT_UPDATE_TIMEOUT": "1",
    "CI_APT_MIRROR_PROBE_TIMEOUT": "1",
}


class _RunnerRun(NamedTuple):
    proc: subprocess.CompletedProcess
    mirror_list: Path
    # "<verb> <mirror url>" for every apt-get call, and the host of every
    # reachability probe, both in order.
    apt_calls: list[str]
    probes: list[str]


def _run_on_runner_layout(
    tmp_path: Path, *packages: str, mirror: str = _AZURE, **extra_env: str
) -> _RunnerRun:
    """Run the wrapper against the real `ubuntu-24.04` runner layout (issue
    #1224), pointed at `mirror`."""
    sources = tmp_path / "ubuntu.sources"
    sources.write_text(
        "Types: deb\n"
        "URIs: mirror+file:/etc/apt/apt-mirrors.txt\n"
        "Suites: noble noble-updates noble-security\n"
        "Components: main universe\n"
    )
    mirror_list = tmp_path / "apt-mirrors.txt"
    mirror_list.write_text(f"http://{mirror}/ubuntu/\n")
    proc, _ = _run(
        tmp_path,
        *packages,
        CI_APT_SOURCE_FILES=str(sources),
        CI_APT_MIRROR_LIST_FILES=str(mirror_list),
        **extra_env,
    )
    return _RunnerRun(
        proc,
        mirror_list,
        _lines(tmp_path / MIRROR_LOG),
        _lines(tmp_path / PROBE_LOG),
    )


def _url(mirror: str) -> str:
    return f"http://{mirror}/ubuntu/"


@pytest.mark.parametrize("stalled", [_AZURE, _ARCHIVE], ids=["azure", "archive"])
def test_switches_to_the_alternate_mirror_when_a_package_fetch_stalls(
    tmp_path: Path, stalled: str
):
    """The issue #8869 incident, with the default budget's deadlines shrunk.
    The configured mirror's *index* answers the reachability probe, so
    `sanitize_sources` leaves the sources on it; `update` succeeds and the
    `install` stalls until its cap kills it. The wrapper used to retry that
    same mirror for every attempt until the budget was gone (three installs
    with caps 90s / 90s / 54s: `failed to install ngspice after 3
    attempt(s) in 251s`).

    It must instead switch once to the other candidate, refresh the index
    there -- the index in hand came from the mirror that just failed -- and
    install, all inside the existing deadline. Neither mirror is assumed
    healthy (issue #1665), so the same holds with the roles swapped."""
    alternate = _ARCHIVE if stalled == _AZURE else _AZURE
    deadline = int(_SWITCH_BUDGET["CI_APT_DEADLINE"])
    started = time.monotonic()
    run = _run_on_runner_layout(
        tmp_path,
        "ngspice",
        mirror=stalled,
        mode="stalled_mirror_install",
        FAKE_CURL_MODE="all_ok",
        FAKE_APT_STALLED_MIRRORS=stalled,
        **_SWITCH_BUDGET,
    )
    elapsed = time.monotonic() - started
    out = run.proc.stdout + run.proc.stderr
    assert run.proc.returncode == 0, out
    assert run.apt_calls == [
        f"update {_url(stalled)}",
        f"install {_url(stalled)}",
        f"update {_url(alternate)}",
        f"install {_url(alternate)}",
    ], out
    assert f"switching {stalled} -> {alternate}" in run.proc.stdout, out
    assert run.mirror_list.read_text() == f"{_url(alternate)}\n"
    assert elapsed < deadline, f"the switch did not fit the deadline ({elapsed:.1f}s)"
    # The stalled mirror is not re-probed -- its index answering is the trap
    # this switch exists to see past -- and the alternate is probed once.
    assert run.probes == [stalled, alternate], out


def test_an_unavailable_alternate_leaves_the_configured_sources_as_they_were(
    tmp_path: Path,
):
    """The switch is conditional on the alternate answering a reachability
    probe, the same invariant as the startup rewrite (issue #1665): apt is
    never pointed at a mirror that has not been verified. With the alternate
    down, a persistently failing install keeps retrying the configured
    mirror -- reusing its successful `update` -- and still exits non-zero
    inside the budget."""
    deadline = int(_SWITCH_BUDGET["CI_APT_DEADLINE"])
    started = time.monotonic()
    run = _run_on_runner_layout(
        tmp_path,
        "ngspice",
        mode="stalled_mirror_install",
        FAKE_APT_STALL_SECONDS="0",
        FAKE_CURL_MODE="flaky_only",
        CI_APT_MAX_ATTEMPTS="3",
        **_SWITCH_BUDGET,
    )
    elapsed = time.monotonic() - started
    out = run.proc.stdout + run.proc.stderr
    assert run.probes == [_AZURE, _ARCHIVE], out
    assert (
        f"alternate mirror {_ARCHIVE} did not answer a reachability probe -- "
        f"keeping {_AZURE} for the retry"
    ) in run.proc.stdout, out
    assert run.proc.returncode != 0
    assert run.apt_calls == [
        f"update {_url(_AZURE)}",
        f"install {_url(_AZURE)}",
        f"install {_url(_AZURE)}",
        f"install {_url(_AZURE)}",
    ], out
    assert run.mirror_list.read_text() == f"{_url(_AZURE)}\n"
    assert "rewriting" not in run.proc.stdout, out
    assert "after 3 attempt(s)" in run.proc.stderr, out
    assert elapsed < deadline, f"the run overshot its deadline ({elapsed:.1f}s)"


def test_the_switch_is_attempted_at_most_once_per_run(tmp_path: Path):
    """A stall on the alternate as well must not ping-pong between the two:
    every later attempt stays on the mirror switched to, with no further
    probe, and the run still fails non-zero after the configured attempts."""
    run = _run_on_runner_layout(
        tmp_path,
        "ngspice",
        mode="stalled_mirror_install",
        FAKE_APT_STALL_SECONDS="0",
        # The fetch stalls on whichever of the two mirrors the list names.
        FAKE_APT_STALLED_MIRRORS=f"{_AZURE} {_ARCHIVE}",
        FAKE_CURL_MODE="all_ok",
        CI_APT_MAX_ATTEMPTS="3",
        **_SWITCH_BUDGET,
    )
    out = run.proc.stdout + run.proc.stderr
    assert run.probes == [_AZURE, _ARCHIVE], out
    assert run.proc.returncode != 0
    assert run.apt_calls == [
        f"update {_url(_AZURE)}",
        f"install {_url(_AZURE)}",
        f"update {_url(_ARCHIVE)}",
        f"install {_url(_ARCHIVE)}",
        f"install {_url(_ARCHIVE)}",
    ], out
    assert run.mirror_list.read_text() == f"{_url(_ARCHIVE)}\n"
    assert "after 3 attempt(s)" in run.proc.stderr, out


def test_the_switch_is_skipped_once_the_budget_cannot_afford_it(tmp_path: Path):
    """The switch costs a probe and the index refresh it makes necessary,
    both paid from the remaining budget. With the default 5s probe, a switch
    needs more than 10s left. After attempt 1's stall about 9s remain here:
    the loop retries on that (it needs more than the backoff plus 5s), but
    the switch cannot be followed through, so the sources must stay put and
    the retry is spent on the configured mirror instead."""
    deadline = 10
    started = time.monotonic()
    run = _run_on_runner_layout(
        tmp_path,
        "ngspice",
        mode="stalled_mirror_install",
        FAKE_CURL_MODE="all_ok",
        CI_APT_DEADLINE=str(deadline),
        CI_APT_PER_CMD_TIMEOUT="1",
        CI_APT_UPDATE_TIMEOUT="1",
        CI_APT_MAX_ATTEMPTS="3",
    )
    elapsed = time.monotonic() - started
    out = run.proc.stdout + run.proc.stderr
    assert re.search(
        r"not enough budget left for a mirror switch \(\ds of 10s", run.proc.stdout
    ), out
    assert run.probes == [_AZURE], out
    assert run.proc.returncode != 0
    assert "after 3 attempt(s)" in run.proc.stderr, out
    assert len(run.apt_calls) == 4, out
    assert {call.split()[1] for call in run.apt_calls} == {_url(_AZURE)}, out
    assert run.mirror_list.read_text() == f"{_url(_AZURE)}\n"
    assert elapsed < deadline, f"the run overshot its deadline ({elapsed:.1f}s)"


def test_a_healthy_first_attempt_probes_nothing_beyond_the_startup_probe(
    tmp_path: Path,
):
    run = _run_on_runner_layout(tmp_path, "ngspice", FAKE_CURL_MODE="all_ok")
    out = run.proc.stdout + run.proc.stderr
    assert run.proc.returncode == 0, out
    assert run.apt_calls == [f"update {_url(_AZURE)}", f"install {_url(_AZURE)}"], out
    assert run.probes == [_AZURE], out
    assert run.mirror_list.read_text() == f"{_url(_AZURE)}\n"


def test_a_missing_package_fails_before_any_mirror_switch_is_attempted(
    tmp_path: Path,
):
    """A packaging error is deterministic (issue #1219): it is reported at
    once, before the loop gets to the switch, and the sources are untouched."""
    run = _run_on_runner_layout(
        tmp_path,
        "definitely-not-a-real-package",
        mode="missing_package",
        FAKE_CURL_MODE="all_ok",
        CI_APT_MAX_ATTEMPTS="4",
    )
    out = run.proc.stdout + run.proc.stderr
    assert run.proc.returncode != 0
    assert "packaging error" in run.proc.stdout, out
    assert run.apt_calls == [
        f"update {_url(_AZURE)}",
        f"install {_url(_AZURE)}",
    ], out
    assert run.probes == [_AZURE], out
    assert run.mirror_list.read_text() == f"{_url(_AZURE)}\n"
