"""``klt drc --backend batch`` against the fleet's whole-job ceiling: the
check ``klt extract`` shares (``tests/test_extract_batch.py`` pins the same
three cases there), deduplicated into
``sim_batch_job_timeout.check_single_unit_job_ceiling`` for both verbs
(issue #8550). The messages are verbatim: they are the JSON contract. Split
from ``test_drc_batch.py``, whose ``repo`` / ``fake`` fixtures this shares,
so that file stays under the 500-line ratchet.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools import drc, sim_batch
from klayout_tools import drc_batch as db
from klayout_tools.cli import main
from test_drc_batch import _argv, _run
from test_drc_batch import fake as fake
from test_drc_batch import repo as repo

#: The real assessment for ``--batch-timeout-s 5000`` against the default
#: 3600 s ceiling: the bound is the timeout plus the batch overhead, and the
#: message names the flag to lower.
_OVER_CEILING_WARNING = (
    "klt drc: warning: drc job bound 5120s (--batch-timeout-s 5000 + 120s overhead) "
    "exceeds the fleet's whole-job ceiling of 3600s (max_job_seconds from "
    "default); a job still running at the ceiling is killed. Raise the fleet's "
    f"max_job_seconds (${sim_batch.MAX_JOB_SECONDS_ENV}), or lower "
    "--batch-timeout-s to at most 3480"
)
_OVER_CEILING_MESSAGE = (
    _OVER_CEILING_WARNING.replace(
        "klt drc: warning: ", "backend 'batch' refused before submission: "
    )
    + f" {db._NO_FALLBACK}"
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


def test_timeout_above_ceiling_warns_by_default_and_is_not_capped(
    repo, fake, capsys
) -> None:
    """A library call: ``_ExecutingRunner`` runs the uploaded job's ``klt drc
    request.json --format json`` in this process, and that nested invocation
    re-arms the warning deferral, dropping the buffered line; a real runner
    is another host, where the CLI flushes it ahead of the report."""
    request = {
        "schema": drc.REQUEST_SCHEMA,
        "file": str(repo / "layout" / "reference.gds"),
        "deck": "sky130",
        "pdk": "sky130A",
    }
    report = db.run_drc_batch(request, str(repo), timeout_s=5000.0)
    captured = capsys.readouterr()
    assert _OVER_CEILING_WARNING in captured.err.splitlines()
    assert report["environment"]["remote"]["job_ceiling"]["exceeds_ceiling"] is True
    assert fake.job_json["timeout_seconds"] == 5000 + int(
        sim_batch._BATCH_JOB_OVERHEAD_S
    )


def test_timeout_above_ceiling_is_refused_when_enforced(
    repo, fake, capsys, monkeypatch
) -> None:
    monkeypatch.setattr(sim_batch, "_resolve_job_ceiling_check", lambda spec: "enforce")
    monkeypatch.setattr(
        "klayout_tools.cli.drc_cmd.run_drc",
        lambda *a, **k: pytest.fail("run_drc called on the batch path"),
    )
    rc, error = _run(capsys, _batch_argv(repo, "--batch-timeout-s", "5000"))
    assert rc == 1
    assert error["error"]["code"] == sim_batch.BATCH_JOB_CEILING_CODE
    assert error["error"]["message"] == _OVER_CEILING_MESSAGE
    assert fake.aws_calls() == []


def test_raised_ceiling_admits_a_longer_timeout_silently(
    repo, fake, capsys, monkeypatch
) -> None:
    monkeypatch.setenv(sim_batch.MAX_JOB_SECONDS_ENV, "7200")
    assert main(_batch_argv(repo, "--batch-timeout-s", "5000")) == 0
    captured = capsys.readouterr()
    assert "ceiling" not in captured.err
    job_ceiling = json.loads(captured.out)["environment"]["remote"]["job_ceiling"]
    assert job_ceiling["exceeds_ceiling"] is False
    assert "warning" not in job_ceiling
