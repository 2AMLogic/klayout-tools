"""Interrupts of split deck lists, of a launch withdrawn before admission and
a launcher whose child holds its output open (issue #11158), on the fake
fleet of ``helpers.batch_launch_harness``.
"""

from __future__ import annotations

import json
import os
import signal
import time
from pathlib import Path

import pytest

from helpers import batch_launch_harness as harness
from helpers.batch_aws_shim import uploaded_jobs
from helpers.batch_launch_harness import (
    _CLIENT,
    GRACE_S,
    _assert_launchers_end,
    _assert_no_later_launch,
    _Client,
    _launchers_up,
    _run,
)
from klayout_tools import sim_batch_launch_process as launch_process
from klayout_tools import sim_batch_launch_supervisor as supervisor
from test_sim_batch import _error_envelope

pytestmark = pytest.mark.skipif(os.name != "posix", reason="process groups")

fleet = harness.fleet  # its fixture

#: A launcher whose child inherits both capture streams and outlives it.
_HOLDER = """#!/usr/bin/env bash
echo "out $3"
sleep 300 &
echo $$ $! > "$FAKE_DIR/pids.$3"
[ "$FAKE_MODE" = holder-failed ] && exit 3
exit 0
"""

#: Holds the supervisor, before it can admit anything, until the lifeline cuts.
_PAUSED_SUPERVISOR = """
import os, runpy, select, sys
if sys.argv[5:7] == ["launch", "--job"]:  # not an input upload
    open(os.path.join(os.environ["FAKE_DIR"], "paused"), "w").close()
    select.select([int(sys.argv[1])], [], [], 60)
runpy.run_path({real!r}, run_name="__main__")
"""


def _deck_request(fleet, count: int) -> str:
    decks = []
    for i in range(count):
        (fleet.root / f"d{i}.spice").write_text("Vdd vdd 0 DC 1\nR1 vdd 0 1k\n.end\n")
        decks.append({"id": f"d{i}", "deck": f"d{i}.spice"})
    request = json.loads((fleet.root / "request.json").read_text())
    for key in ("netlist", "analysis"):
        del request[key]
    path = fleet.root / "decks.json"
    path.write_text(json.dumps({**request, "decks": decks}))
    return str(path)


@pytest.mark.parametrize("window", ["capacity backoff", "report-only"])
@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
@pytest.mark.parametrize("earlier_receipt", [False, True])
def test_interrupt_with_no_paid_launch_outstanding(
    fleet, window, signum, earlier_receipt
):
    out_dir = fleet.root / "out"
    out_dir.mkdir()
    receipt = out_dir / "batch-receipt.json"
    earlier = json.dumps({"job_id": "earlier-job", "state": None}, indent=2) + "\n"
    if earlier_receipt:
        receipt.write_text(earlier)
    args = ["-o", str(out_dir), "--format", "json"]
    if window == "capacity backoff":
        client = _Client(
            fleet, [fleet.request(), *args, "--wait-for-capacity", "600"], mode="refuse"
        )
        client.running_until(
            lambda: "waiting for capacity" in client.stderr.read_text(), "a refusal"
        )
    else:
        request = fleet.request(batch={"max_launch_attempts": 2})
        client = _Client(fleet, [request, *args])
        _launchers_up(client, fleet, 1)

    client.process.send_signal(signum)
    code, _, err = client.finish()

    [job_id] = fleet.launches()
    assert code == 1 and "Traceback" not in err, err
    error = _error_envelope(err)["error"]
    assert error["code"] == "batch_client_interrupted"
    for message in (err.partition("\n{")[0], error["message"]):
        assert "no launch is outstanding" in message.lower()
        assert "may or may not have launched" not in message
        assert job_id in message and signum.name in message
    if earlier_receipt:
        assert receipt.read_text() == earlier
    else:
        assert not receipt.exists()
    _assert_no_later_launch(fleet, [job_id])


@pytest.mark.parametrize("submit_only", [False, True])
@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_interrupted_split_deck_list_launches_nothing_more(fleet, signum, submit_only):
    fleet.request()
    out_dir = fleet.root / "out"
    args = [_deck_request(fleet, 4), "--backend", "batch", "-o", str(out_dir)]
    args += ["--max-units-per-job", "1", "--format", "json"]
    client = _Client(fleet, [*args, *(["--submit-only"] if submit_only else [])])
    # Two spawn slots: the other two slices are queued behind the launchers.
    _launchers_up(client, fleet, 2)
    client.process.send_signal(signum)
    code, out, err = client.finish()

    launched = fleet.launches()
    assert code != 0 and len(launched) == 2, err
    assert "Traceback" not in err
    assert "batch_client_interrupted" in out + err
    for job_id in launched:
        assert job_id in out + err
    if not submit_only:
        report = json.loads(out)
        assert report["environment"]["remote"]["interrupted"] is True
        assert len(report["units"]) == 4
    _assert_launchers_end(fleet)
    _assert_no_later_launch(fleet, launched)
    shard_map = json.loads((out_dir / "batch-shards.json").read_text())
    states = sorted(shard["state"] for shard in shard_map["shards"])
    assert states.count("launching") == 2 and "launched" not in states
    if submit_only:
        _assert_repeat_submit_explains_recovery(
            fleet, client_args=[*args, "--submit-only"], first_output=out + err
        )


def _assert_repeat_submit_explains_recovery(fleet, client_args, first_output):
    """Both the interrupted submit and its repeat say a ``launching`` shard is
    not retried and name every such job (issue #12192); the repeat launches
    the eligible shards alone."""
    map_path = fleet.root / "out" / "batch-shards.json"

    def rows(*states: str) -> list[str]:
        shards = json.loads(map_path.read_text())["shards"]
        return [shard["job_id"] for shard in shards if shard["state"] in states]

    launched = fleet.launches()
    unconfirmed, eligible = rows("launching"), rows("pending", "submitted")
    status, out, err = _Client(fleet, client_args, mode="ok").finish()

    assert status == 1, err
    assert fleet.launches()[: len(launched)] == launched
    assert sorted(fleet.launches()[len(launched) :]) == sorted(eligible)
    assert rows("launching") == unconfirmed and rows("launched") == eligible
    error = json.loads(err[err.index("{\n") :])["error"]
    assert error["code"] == "batch_launch_unknown"
    assert error["job_id"] == unconfirmed[0]
    for text in (first_output, error["message"]):
        assert "launches nothing for a launching row" in text
        assert f"Unconfirmed job(s): {', '.join(unconfirmed)}." in text
        assert str(map_path) in text
        assert all(f"--cancel {job}" in text for job in unconfirmed)
        assert "--resume in place of" in text


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_a_stop_ends_the_capacity_retry_backoff_of_a_split_deck_list(
    fleet, monkeypatch, signum
):
    slow = "import klayout_tools.sim_set as s; s.CAPACITY_RETRY_BACKOFF_S = 600\n"
    code = _CLIENT.replace("from klayout_tools.cli", f"{slow}from klayout_tools.cli")
    monkeypatch.setattr(harness, "_CLIENT", code)
    fleet.request()
    args = [_deck_request(fleet, 2), "--backend", "batch", "-o", str(fleet.root / "o")]
    args += ["--max-units-per-job", "1", "--capacity-retries", "1", "--format", "json"]
    client = _Client(fleet, args, mode="refuse")
    client.running_until(
        lambda: client.stderr.read_text().count("shard left submitted") == 2,
        "both shards refused",
    )
    client.process.send_signal(signum)
    status, out, err = client.finish()

    assert status != 0 and len(fleet.launches()) == 2, err
    assert "Traceback" not in err and "capacity retry pass 1" not in err
    report = json.loads(out)
    assert report["environment"]["remote"]["interrupted"] is True
    assert len(report["units"]) == 2


def test_a_launch_withdrawn_before_admission_is_retried_by_a_repeat_submit(
    fleet, monkeypatch
):
    paused = fleet.root / "paused_supervisor.py"
    paused.write_text(_PAUSED_SUPERVISOR.format(real=launch_process._SUPERVISOR))
    # One shard at a time: the second is still queued when the signal arrives.
    swap = (
        f"sim_batch_launch_process._SUPERVISOR = {str(paused)!r}\n"
        "import os; os.environ['KLT_BATCH_MAX_LAUNCHES'] = '1'"
    )
    code = _CLIENT.replace("from klayout_tools.cli", f"{swap}\nfrom klayout_tools.cli")
    request = fleet.request(corners={"temperature_c": [-40, 125]}, remote={"hosts": 2})
    out_dir = fleet.root / "out"
    args = [request, "--submit-only", "-o", str(out_dir), "--format", "json"]

    with monkeypatch.context() as patched:
        patched.setattr(harness, "_CLIENT", code)
        client = _Client(fleet, args)
    client.running_until((fleet.root / "paused").exists, "the paused supervisor")
    client.process.send_signal(signal.SIGTERM)
    status, out, err = client.finish()

    def shards() -> list[tuple[str, str]]:
        document = json.loads((out_dir / "batch-shards.json").read_text())
        return [(shard["job_id"], shard["state"]) for shard in document["shards"]]

    assert status == 1 and fleet.launches() == [], err
    assert "its launcher was not started" in out + err
    job_ids = [job_id for job_id, _state in shards()]
    assert [state for _job, state in shards()] == ["submitted", "pending"]

    # A row whose launch writes were lost reads the same, so the repeat needs
    # the fleet inventory to show that no instance holds the job.
    inventory = fleet.root / "inventory.json"
    hidden = inventory.rename(fleet.root / "inventory.hidden")
    status, out, err = _Client(fleet, args, mode="ok").finish()

    assert status == 1 and fleet.launches() == [], err
    assert "batch_job_status_unreadable" in out + err
    assert shards() == [(job_ids[0], "submitted"), (job_ids[1], "pending")]
    assert uploaded_jobs(fleet.root) == job_ids[:1]

    hidden.rename(inventory)
    status, out, err = _Client(fleet, args, mode="ok").finish()

    assert status == 0, err
    # This client has the default launch limit, so both shards launch at once
    # and either launcher may record itself first: each exactly once, any order.
    assert sorted(fleet.launches()) == sorted(job_ids)
    assert shards() == [(job_id, "launched") for job_id in job_ids]
    # The first shard's upload was read back and launched, not replaced.
    assert sorted(uploaded_jobs(fleet.root)) == sorted(job_ids)


@pytest.mark.parametrize("mode, code", [("holder", 0), ("holder-failed", 3)])
def test_a_child_holding_the_output_open_does_not_hold_up_the_launch(
    fleet, monkeypatch, mode, code
):
    monkeypatch.setattr(launch_process, "TERM_GRACE_S", GRACE_S)
    Path(fleet.script).write_text(_HOLDER)
    started = time.monotonic()
    result = _run(fleet, mode)
    assert time.monotonic() - started < supervisor._LINGER_S + GRACE_S + 10
    assert (result.returncode, result.stdout) == (code, "out job-1\n")
    _assert_launchers_end(fleet)
