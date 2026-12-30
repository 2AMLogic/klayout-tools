"""``helpers.librelane_step_cases.error_envelope`` without the corpus or a PDK
(issue #12211).

The rows of ``test_librelane_step_layouts.py`` that use the helper skip where
the LibreLane corpus is not fetched, which includes PR CI, so what it accepts
and refuses on stderr is guarded here.
"""

from __future__ import annotations

import json

import pytest

from helpers import librelane_step_cases as cases

ERROR = {"command": "place-and-route", "message": "line 33: empty statement"}
ENVELOPE = json.dumps({"schema_version": 1, "error": ERROR}, indent=2) + "\n"
PROGRESS = (
    "klt place-and-route post-route: def_read started (0s total)\n"
    "klt place-and-route post-route: def_read finished in 0.1s (0s total)\n"
)


@pytest.mark.parametrize(
    "stderr", [ENVELOPE, PROGRESS + ENVELOPE], ids=["alone", "after-progress"]
)
def test_error_envelope_reads_the_trailing_object(stderr):
    run = cases.KltRun(1, None, stderr)
    assert cases.error_envelope(run, "place-and-route") == ERROR


@pytest.mark.parametrize(
    "code, payload, stderr",
    [
        (0, None, PROGRESS + ENVELOPE),
        (3, None, PROGRESS + ENVELOPE),
        (1, {"status": "ok"}, PROGRESS + ENVELOPE),
        (1, None, "Traceback (most recent call last):\n" + ENVELOPE),
        (1, None, ""),
        (1, None, PROGRESS),
        (1, None, PROGRESS + ENVELOPE + PROGRESS),
        (1, None, PROGRESS + ENVELOPE[:-3]),
    ],
    ids=[
        "exit-0",
        "exit-3",
        "stdout",
        "traceback",
        "empty-stderr",
        "progress-only",
        "envelope-not-last",
        "truncated-envelope",
    ],
)
def test_error_envelope_refuses_what_is_not_one(code, payload, stderr):
    run = cases.KltRun(code, payload, stderr)
    with pytest.raises((AssertionError, json.JSONDecodeError)):
        cases.error_envelope(run, "place-and-route")
