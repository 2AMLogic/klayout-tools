"""``--refresh-instance-time`` refused by name before any fleet call (issue
#12613): without ``--resume``, off ``batch``, beside a flag that launches or
reports something else, on a list request, and for a run that is not complete.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_complete
from klayout_tools.cli import main
from klayout_tools.sim_errors import SimError
from test_sim_batch import _launches
from test_sim_batch_errored_retry_run import _sweep
from test_sim_batch_resume_harvest_run import _harvest_run_fixture

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

_FLAG = "--refresh-instance-time"
_CODE = "batch_refresh_incomplete_run"


@pytest.mark.parametrize(
    ("flags", "message"),
    [
        ([], f"{_FLAG} only applies with --resume"),
        (
            ["--resume", "--backend", "local"],
            f"{_FLAG} applies only to the batch backend (got 'local')",
        ),
        (["--resume", "--attach", "klt-sim-none"], "does not apply with --attach"),
        (["--resume", "--submit-only"], "does not apply with --submit-only"),
        (["--resume", "--dry-run"], "does not apply with --dry-run"),
        (["--resume", "--retry-errored"], "does not apply with --retry-errored"),
        (["--resume"], "holds no completed run"),
    ],
)
def test_misuse_is_refused_before_anything_is_written(
    tmp_path, monkeypatch, capsys, flags, message
):
    sweep = _sweep(tmp_path, monkeypatch)
    argv = ["sim", str(sweep.path), "-o", str(sweep.local), "--format", "json"]

    assert main([*argv, _FLAG, *flags]) == 1

    assert message in json.loads(capsys.readouterr().err)["error"]["message"]
    assert not sweep.fleet.argvs_matching("launch")
    assert not sweep.local.exists()


@pytest.mark.parametrize("mode", ["decks", "commands"])
def test_a_list_request_is_refused(tmp_path, capsys, mode):
    (tmp_path / "d.spice").write_text("* d\n")
    unit = (
        {"id": "u", "deck": "d.spice"}
        if mode == "decks"
        else {"id": "u", "argv": ["echo", "ok"]}
    )
    path = tmp_path / "request.json"
    path.write_text(json.dumps({"backend": "batch", mode: [unit]}))

    assert main(["sim", str(path), "--resume", _FLAG, "--format", "json"]) == 1

    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert f"{_FLAG} only applies to corner requests" in message


def test_a_request_set_is_a_usage_error(tmp_path, capsys):
    path = str(tmp_path / "request.json")

    assert main(["sim", "--batch-set", path, "--resume", _FLAG]) == 2

    assert f"--batch-set cannot be combined with {_FLAG}" in capsys.readouterr().err


def test_an_unfinished_run_is_neither_harvested_nor_launched(tmp_path, monkeypatch):
    runner, run, _, artifacts = _harvest_run_fixture(
        tmp_path, monkeypatch, fail_second_shard=True
    )
    run()
    manifest = artifacts / sb.BATCH_SHARDS_FILENAME
    calls, before = len(runner.calls), manifest.read_bytes()

    with pytest.raises(SimError, match="holds no completed run") as err:
        run(resume=True, refresh_instance_time=True)

    assert err.value.code == _CODE
    assert len(runner.calls) == calls and manifest.read_bytes() == before


def test_a_record_with_a_reopened_unit_is_refused(tmp_path, monkeypatch):
    """``--retry-errored`` took a unit out and its retry has not finished: a
    resume would launch it."""
    runner, run, _, artifacts = _harvest_run_fixture(
        tmp_path, monkeypatch, fail_second_shard=False
    )
    run()
    record = artifacts / sim_batch_complete.COMPLETE_FILENAME
    document = json.loads(record.read_text())
    reopened = document["corners"].pop()["corner_id"]
    document["retry_attempts"] = {reopened: 1}
    record.write_text(json.dumps(document))
    calls, launches = len(runner.calls), len(_launches(runner))

    with pytest.raises(SimError, match="leaves units outstanding") as err:
        run(resume=True, refresh_instance_time=True)

    assert err.value.code == _CODE
    assert (len(runner.calls), len(_launches(runner))) == (calls, launches)
