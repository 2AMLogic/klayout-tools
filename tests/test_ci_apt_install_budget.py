"""Tests for the retry budget reported by scripts/ci-apt-install.sh."""

from __future__ import annotations

from pathlib import Path

import pytest

from helpers.ci_apt_install_fakes import _run


@pytest.mark.parametrize(
    ("deadline", "install_cap", "max_attempts", "reuse", "switch", "expected_warning"),
    [
        (250, 90, 4, 2, 1, None),  # Default budget.
        (305, 90, 4, 2, 2, None),  # Both paths fit before probe time.
        (380, 150, 4, 2, 1, None),  # Yosys budget.
        (
            270,
            150,
            4,
            1,
            1,
            "WARNING: two full-length attempts need 365s with index reuse "
            "and 425s with a mirror switch, before probe time",
        ),  # Pre-#2662 Yosys budget.
        (270, 150, 1, 1, 1, None),  # Single attempt, by design.
    ],
    ids=[
        "default-budget",
        "switch-fits",
        "yosys-budget",
        "underfunded-retry",
        "single-attempt",
    ],
)
def test_attempt_budget_distinguishes_index_reuse_from_switch(
    tmp_path: Path,
    deadline: int,
    install_cap: int,
    max_attempts: int,
    reuse: int,
    switch: int,
    expected_warning: str | None,
):
    """The startup warning flags a retry loop that is nominal only, so it is
    judged on the index-reuse path -- the retry every transient failure gets
    (issue #2662). No budget this repo configures fits two attempts on the
    mirror-switch path, so gating on that count warned on every run (issue
    #8895). Each row states its expected warning instead of deriving it from
    a count, so the table cannot just restate the gate."""
    proc, _ = _run(
        tmp_path,
        "cmake",
        CI_APT_DEADLINE=str(deadline),
        CI_APT_PER_CMD_TIMEOUT=str(install_cap),
        CI_APT_BACKOFF="5",
        CI_APT_MAX_ATTEMPTS=str(max_attempts),
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert f"{reuse} with index reuse, {switch} with a mirror switch" in proc.stdout
    budget_warnings = [
        line for line in proc.stdout.splitlines() if "two full-length attempts" in line
    ]
    assert budget_warnings == (
        [] if expected_warning is None else [f"ci-apt-install: {expected_warning}"]
    )
