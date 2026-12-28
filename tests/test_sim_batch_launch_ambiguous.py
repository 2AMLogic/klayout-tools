"""Reservation text that is not the launcher's own refusal (issue #10485).

Only ``batch-fleet-provision.sh``'s refusal line with its own exit status 1
shows that a launch stopped before any instance request. The same words as a
warning, quoted inside a later error, or beside a signal or another exit leave
the outcome unknown. Every launch of the fake fleet here allocates, so a
second launch call is a second paid instance.
"""

from __future__ import annotations

import pytest

from klayout_tools import sim_batch as sb
from test_sim_batch_launch_credentials import (
    _FAKE_ACCESS_KEY,
    _FAKE_SECRET,
    _FAKE_SESSION,
)
from test_sim_batch_launch_retry import (
    _IMDS_TIMEOUT,
    _RESERVATION_REFUSAL,
    _RESERVATION_REFUSAL_WARN,
    _launch,
    _RefusingRunner,
)


class _AllocatingRunner(_RefusingRunner):
    """As :class:`_RefusingRunner`, but each failed launch had already
    requested its instance: every paid launch allocates, failed or not."""

    def __call__(self, argv: list[str], timeout_s: float) -> object:
        if "--apply" in argv and len(self.argvs_matching("--apply")) < self.refusals:
            self.allocated.append(argv[argv.index("--job") + 1])
        return super().__call__(argv, timeout_s)


_SHORT = (
    "cannot confirm this launch's vCPU reservation under "
    "_records/_admission/inflight/ (S3 error, access denial or throttling)"
)
_CREDENTIALS = "batch_launch_credentials"


@pytest.mark.parametrize(
    ("stderr", "returncode", "code"),
    [
        # The words as a warning, before a launch that went on and then failed.
        (f"warning: {_SHORT}\nerror: instance tagging failed", 1, None),
        (f"error: {_SHORT}\nerror: instance tagging failed", 1, None),
        (f"warning: {_SHORT}\n{_IMDS_TIMEOUT}", 255, _CREDENTIALS),
        # The words quoted inside a later error.
        (f'error: fleet request failed after "{_SHORT}"', 1, None),
        (f"error: tagging failed; earlier: {_RESERVATION_REFUSAL}", 1, None),
        (f"{_FAKE_ACCESS_KEY} {_RESERVATION_REFUSAL_WARN}", 1, None),
        # The refusal line itself, but the launcher ended on SIGKILL, SIGTERM
        # or an exit status that is not the refusal's own.
        (_RESERVATION_REFUSAL, -9, None),
        (_RESERVATION_REFUSAL_WARN, -15, None),
        (_RESERVATION_REFUSAL, 2, None),
        (f"{_IMDS_TIMEOUT}\n{_RESERVATION_REFUSAL}", 255, _CREDENTIALS),
    ],
)
def test_an_ambiguous_reservation_diagnostic_is_never_launched_twice(
    tmp_path, stderr, returncode, code
):
    # Each launch here allocates: a second one would be a second paid instance.
    runner = _AllocatingRunner(
        refusals=1,
        stderr=f"{stderr}\nAWS_SESSION_TOKEN={_FAKE_SESSION}",
        returncode=returncode,
    )

    error, clock, phases = _launch(tmp_path, runner)

    assert isinstance(error, sb.BatchError) and error.code == code
    assert len(runner.argvs_matching("--apply")) == 1
    assert runner.allocated == ["job-1"]
    # Not a refusal: no wait is spent and the shard map is not reset.
    assert clock.sleeps == [] and phases == ["launching", "launch_ended"]
    assert "requested no instance" not in str(error)
    for secret in (_FAKE_ACCESS_KEY, _FAKE_SESSION, "tagging failed"):
        assert secret not in str(error)
    if code is None:
        assert "may have requested an instance" in error.detail
        assert f"(exit {returncode}): " in error.detail


def test_reservation_words_without_the_refusal_are_redacted_and_not_relaunched(
    tmp_path,
):
    marker = "cannot confirm this launch's vCPU reservation"
    runner = _AllocatingRunner(refusals=1, stderr=f"{marker} under {_FAKE_SECRET}/")
    error, _, _ = _launch(tmp_path, runner)
    assert isinstance(error, sb.BatchError) and error.code is None
    assert marker in error.detail and _FAKE_SECRET not in str(error)
    assert runner.allocated == ["job-1"]
