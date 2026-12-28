"""Credential guidance from the shared Batch transport in the netlist CLI."""

from __future__ import annotations

import pytest

from helpers.netlist_batch_fakes import _make_fake, _make_repo
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch
from test_netlist_batch import _run_failing


@pytest.mark.parametrize("failure", ["/inputs --recursive", "launch --job"])
def test_credential_failure_gives_netlist_credential_guidance(
    tmp_path, monkeypatch, capsys, failure
):
    repo = _make_repo(tmp_path)
    fake = _make_fake(tmp_path, monkeypatch)
    fake.failures[failure] = fake_completed(
        returncode=255, stderr="Unable to locate credentials\nprivate-provider-stderr"
    )

    code, error = _run_failing(repo, tmp_path, capsys)

    assert code == 1
    assert error["code"] == sim_batch.BATCH_LAUNCH_CREDENTIALS_CODE
    assert "--resume" not in error["message"]
    assert "--max-concurrent-jobs" not in error["message"]
    assert "Verify the AWS profile and credentials" in error["message"]
    assert "private-provider-stderr" not in error["message"]
