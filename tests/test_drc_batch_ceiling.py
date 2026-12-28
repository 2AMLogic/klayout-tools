"""``klt drc --backend batch`` against the fleet's whole-job ceiling (issue
#9787): an over-ceiling ``--batch-timeout-s`` is refused before any upload or
launch -- ``klt drc`` always enforces, where ``klt extract`` warns by default
(``tests/test_extract_batch.py`` pins its cases) -- through the helper both
verbs share, ``sim_batch_job_timeout.check_single_unit_job_ceiling`` (issue
#8550). The messages are verbatim: they are the JSON contract. Split from
``test_drc_batch.py``, whose ``repo`` / ``fake`` fixtures this shares, so that
file stays under the 500-line ratchet.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from klayout_tools import drc_batch as db
from klayout_tools import sim_batch
from klayout_tools.cli import main
from klayout_tools.cli.parser import create_parser
from test_drc_batch import _argv, _run
from test_drc_batch import fake as fake
from test_drc_batch import repo as repo

_DOCS = Path(__file__).resolve().parent.parent / "docs" / "cli" / "drc.md"


def _refusal(bound: int, timeout: int, ceiling: int, source: str, largest: int) -> str:
    """The refusal's verbatim text for one ``(timeout, ceiling)`` pair."""
    return (
        "backend 'batch' refused before submission: drc job bound "
        f"{bound}s (--batch-timeout-s {timeout} + 120s overhead) exceeds the "
        f"fleet's whole-job ceiling of {ceiling}s (max_job_seconds from "
        f"{source}); a job still running at the ceiling is killed. Raise the "
        f"fleet's max_job_seconds (${sim_batch.MAX_JOB_SECONDS_ENV}), or lower "
        f"--batch-timeout-s to at most {largest} {db._NO_FALLBACK}"
    )


#: ``(--batch-timeout-s, $KLT_BATCH_MAX_JOB_SECONDS)`` and the refusal each
#: row draws. ``7000`` is the run reported in #9783; ``3481`` is the first
#: whole second above the largest timeout the default ceiling admits; the
#: last row shows the ceiling, its source and the limit follow the
#: configuration.
_REFUSALS = (
    ("7000", None, _refusal(7120, 7000, 3600, "default", 3480)),
    ("3481", None, _refusal(3601, 3481, 3600, "default", 3480)),
    ("5000", "600", _refusal(5120, 5000, 600, "env", 480)),
)


def _batch_argv(repo, *extra: str) -> list[str]:
    return _argv(
        repo / "layout" / "reference.gds",
        "--backend",
        "batch",
        "--format",
        "json",
        *extra,
    )


def _drc_parser() -> argparse.ArgumentParser:
    parser = create_parser()
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return action.choices["drc"]
    raise AssertionError("klt registers its verbs through add_subparsers")


@pytest.mark.parametrize(("timeout_s", "ceiling_env", "message"), _REFUSALS)
def test_timeout_above_ceiling_is_refused_by_default(
    repo, fake, capsys, monkeypatch, timeout_s, ceiling_env, message
) -> None:
    monkeypatch.setattr(
        "klayout_tools.cli.drc_cmd.run_drc",
        lambda *a, **k: pytest.fail("run_drc called on the batch path"),
    )
    if ceiling_env is not None:
        monkeypatch.setenv(sim_batch.MAX_JOB_SECONDS_ENV, ceiling_env)
    rc, error = _run(capsys, _batch_argv(repo, "--batch-timeout-s", timeout_s))
    assert rc == 1
    assert error["error"]["code"] == sim_batch.BATCH_JOB_CEILING_CODE
    assert error["error"]["message"] == message
    assert fake.calls == []
    assert fake.uploads == {}
    assert fake.runner_requests == []


def test_timeout_at_the_admissible_limit_submits(repo, fake, capsys) -> None:
    """3480 s plus the 120 s overhead is the 3600 s ceiling exactly, and a
    bound equal to the ceiling does not exceed it."""
    assert main(_batch_argv(repo, "--batch-timeout-s", "3480")) == 0
    captured = capsys.readouterr()
    assert "ceiling" not in captured.err
    job_ceiling = json.loads(captured.out)["environment"]["remote"]["job_ceiling"]
    assert job_ceiling["exceeds_ceiling"] is False
    assert job_ceiling["job_bound_s"] == 3600
    assert job_ceiling["check"] == "enforce"
    assert "warning" not in job_ceiling
    assert fake.job_json["timeout_seconds"] == 3600


def test_raised_ceiling_admits_a_longer_timeout_silently(
    repo, fake, capsys, monkeypatch
) -> None:
    monkeypatch.setenv(sim_batch.MAX_JOB_SECONDS_ENV, "7200")
    assert main(_batch_argv(repo, "--batch-timeout-s", "5000")) == 0
    captured = capsys.readouterr()
    assert "ceiling" not in captured.err
    job_ceiling = json.loads(captured.out)["environment"]["remote"]["job_ceiling"]
    assert job_ceiling["exceeds_ceiling"] is False
    assert job_ceiling["max_job_seconds"] == 7200
    assert job_ceiling["max_job_seconds_source"] == "env"
    assert job_ceiling["check"] == "enforce"
    assert "warning" not in job_ceiling
    assert fake.job_json["timeout_seconds"] == 5000 + int(
        sim_batch._BATCH_JOB_OVERHEAD_S
    )


def _prose(text: str) -> str:
    """Text with each run of whitespace folded to one space, so a wrapped
    docs line and an unwrapped help string compare the same."""
    return " ".join(text.split())


def test_help_and_docs_state_the_default_ceiling_and_overhead() -> None:
    """What a caller sizes ``--batch-timeout-s`` from, checked against the
    constants the refusal is computed from."""
    ceiling = sim_batch.DEFAULT_BATCH_MAX_JOB_SECONDS
    overhead = sim_batch._BATCH_JOB_OVERHEAD_S
    flag = next(
        action for action in _drc_parser()._actions if action.dest == "batch_timeout_s"
    )
    docs = _DOCS.read_text(encoding="utf-8")
    for text in _prose(flag.help), _prose(docs):
        assert f"{ceiling:g} s" in text
        assert f"{overhead:g} s" in text
        assert f"{ceiling - overhead:g} s" in text
        assert "follows the fleet's configuration" in text
        assert "batch_job_ceiling_exceeded" in text
    bullet = _prose(
        docs.partition("**Timeout and ceiling.**")[2].partition("\n- **")[0]
    )
    assert bullet.startswith("`--batch-timeout-s`")
    assert "warned about" not in bullet
    assert "job_ceiling_check" not in bullet
