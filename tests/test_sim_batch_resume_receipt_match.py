"""Which submit receipts a sharded `--resume` follows (issue #10663): the
guards of `sim_batch_resume_receipt.follow_receipt_job` and the comparison of
the receipt's request with the resumed one. The end-to-end behavior is in
test_sim_batch_resume_receipt_fleet.py.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools import sim, sim_batch_reattach, sim_batch_receipt
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_failure import BATCH_REPORT_INVALID_CODE
from klayout_tools.sim_batch_launch_seen import JobStillAtWork
from klayout_tools.sim_batch_netlist import BatchNetlist
from klayout_tools.sim_batch_resume_receipt import follow_receipt_job, runs_units_of
from klayout_tools.sim_batch_transport import BATCH_OUTPUTS_MISSING_CODE
from test_sim_batch import _batch_request, _config, _measurements_spec, _write_body

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


def _matching_receipt(tmp_path) -> dict:
    """Write a submit receipt naming a job that covers the one-unit request
    in ``tmp_path``; the ``follow_receipt_job`` arguments that match it."""
    _write_body(tmp_path)
    request = _batch_request(tmp_path, corners={"temperature_c": [27]})
    netlist = tmp_path / "body.spice"
    points = sim.expand_corners(request["corners"], [])
    snapshot = BatchNetlist.capture(request, str(netlist))
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / sb.BATCH_RECEIPT_FILENAME).write_text(
        json.dumps(
            sim_batch_receipt.new_receipt(
                _config(tmp_path),
                "klt-sim-unit",
                request,
                points,
                snapshot.sha256,
                snapshot.closure_key(),
            )
        )
    )
    return dict(
        artifacts_dir=str(artifacts),
        request=request,
        corner_points=points,
        netlist_path=str(netlist),
        batch_netlist=snapshot,
        config=_config(tmp_path),
        timeout_s=30.0,
        keep_artifacts=False,
        want_waveforms=False,
        measurements_spec=_measurements_spec(),
        request_dir=None,
        resume=True,
        attach_only=False,
    )


def _spy_receipt_reads(monkeypatch):
    """Count the helper's reads of the submit receipt."""
    reads = []
    real = sim_batch_receipt._read_receipt

    def spy(artifacts_dir):
        reads.append(artifacts_dir)
        return real(artifacts_dir)

    monkeypatch.setattr(sim_batch_receipt, "_read_receipt", spy)
    return reads


@pytest.mark.parametrize(
    "guard",
    [
        {"resume": False, "attach_only": False},
        {"resume": True, "attach_only": True},
    ],
    ids=["fresh-run", "attach-map"],
)
def test_a_fresh_run_and_an_attach_never_read_the_receipt(tmp_path, monkeypatch, guard):
    reads = _spy_receipt_reads(monkeypatch)
    kwargs = _matching_receipt(tmp_path) | guard

    assert follow_receipt_job(**kwargs) == (None, None)
    assert reads == []


def test_a_retained_shard_map_is_consulted_before_the_receipt(tmp_path, monkeypatch):
    """A map on disk is the record the shard path already follows, so the
    receipt beside it -- here one that matches -- is not even read."""
    reads = _spy_receipt_reads(monkeypatch)
    kwargs = _matching_receipt(tmp_path)
    (tmp_path / "artifacts" / sb.BATCH_SHARDS_FILENAME).write_text("{}")

    assert follow_receipt_job(**kwargs) == (None, None)
    assert reads == []


@pytest.fixture
def no_attach(monkeypatch):
    """Fail when a mismatched receipt reaches attachment."""
    monkeypatch.setattr(
        sb, "_run_batch_job", lambda **kwargs: pytest.fail("attached to the job")
    )


@pytest.mark.usefixtures("no_attach")
def test_another_requests_receipt_is_not_followed(tmp_path):
    kwargs = _matching_receipt(tmp_path)
    receipt = tmp_path / "artifacts" / sb.BATCH_RECEIPT_FILENAME
    document = json.loads(receipt.read_text())
    document["units_request_sha256"] = "0" * 64
    receipt.write_text(json.dumps(document))

    assert follow_receipt_job(**kwargs) == (None, None)


@pytest.mark.usefixtures("no_attach")
def test_a_receipt_without_a_units_digest_is_not_followed(tmp_path, monkeypatch):
    """The shard path cannot tell a whole grid from an equal-sized slice, so
    a unit count alone does not identify the job (#7208). Its results are never
    reused; only a finished job lets the shards be submitted."""
    kwargs = _matching_receipt(tmp_path)
    receipt = tmp_path / "artifacts" / sb.BATCH_RECEIPT_FILENAME
    document = json.loads(receipt.read_text())
    del document["units_sha256"]
    receipt.write_text(json.dumps(document))
    monkeypatch.setattr(sb, "_read_status", lambda *a: {"state": "done"})

    result, replaced = follow_receipt_job(**kwargs)

    assert result is None and replaced[0] == "klt-sim-unit"


def test_the_followed_job_gets_the_short_grace_and_the_closure_note(
    tmp_path, monkeypatch
):
    """The one-job path's re-attach policy: the prior run already waited out
    the interrupted grace, and a receipt that recorded the include closure
    vouches for it."""
    seen = []

    def collected(**kwargs):
        seen.append((kwargs["config"].interrupted_grace_s, kwargs["attach"]))
        return [{"diagnostics": []}], "46", {"job_id": kwargs["job_id"]}

    monkeypatch.setattr(sb, "_run_batch_job", collected)
    kwargs = _matching_receipt(tmp_path)
    assert kwargs["config"].interrupted_grace_s > sb._RESUME_INTERRUPTED_GRACE_S

    result, replaced = follow_receipt_job(**kwargs)

    assert replaced is None and result is not None
    _, _, environment = result
    assert seen == [(sb._RESUME_INTERRUPTED_GRACE_S, True)]
    assert environment["fleet"][0]["netlist_closure_verified_by"] == "receipt"


@pytest.mark.parametrize(
    ("submitted", "followed"),
    [
        ({}, True),
        ({"remote": {"hosts": 1}}, True),
        ({"batch": {"capacity_wait_s": 600}}, True),
        ({"batch": {"bucket": "b"}}, False),
        ({"options": {"timeout_s": 7}}, False),
    ],
    ids=["no-grouping", "one-host", "submission-only", "other-batch", "timeout"],
)
def test_a_receipt_predating_the_grouping_digest_is_matched_by_its_request(
    submitted, followed
):
    """An older receipt records only the submitted request's digest."""
    request = {"netlist": "body.spice"}
    receipt = {
        "netlist_sha256": "0" * 64,
        "request_sha256": sim_batch_receipt.receipt_request_sha256(
            {**request, **submitted}
        ),
    }
    raised = {**request, "remote": {"hosts": 2}, "batch": {"max_units_per_job": 1}}

    assert runs_units_of(receipt, raised) is followed


def test_a_client_interrupt_while_following_is_the_one_job_paths_sim_error(
    tmp_path, monkeypatch
):
    from klayout_tools.sim_batch_contract import BatchClientInterrupted

    def interrupt(**kwargs):
        raise BatchClientInterrupted(
            "client terminated by SIGINT", job_id="x", signum=2
        )

    monkeypatch.setattr(sb, "_run_batch_job", interrupt)

    with pytest.raises(sim.SimError) as raised:
        follow_receipt_job(**_matching_receipt(tmp_path))
    assert raised.value.code == sb.BATCH_INTERRUPTED_CODE


@pytest.mark.parametrize(
    "code",
    [sb.BATCH_UNKNOWN_JOB_CODE, BATCH_OUTPUTS_MISSING_CODE, BATCH_REPORT_INVALID_CODE],
)
def test_a_job_still_at_work_is_kept_whatever_the_failure_code(code):
    """Each code permits a replacement on its own; a job last seen at work
    (issue #10670) must still not get one."""

    def reattach(kind):
        def attach():
            raise kind("re-attach failed", code=code)

        return sim_batch_reattach._try_reattach_job(attach, job_id="job-1")

    assert reattach(sb.BatchError) is None
    with pytest.raises(JobStillAtWork):
        reattach(JobStillAtWork)
