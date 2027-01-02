"""Uploads and downloads of ``klt sim --backend batch-service``: a presigned
URL that expired, or that the store refuses, is replaced by asking the
service again -- including when sending the inputs takes longer than one
URL lives."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta

import pytest

from helpers import spot_launch_client
from helpers.spot_launch_client import write_request
from helpers.spot_launch_fake import KEY, URL_LIFETIME_S, fixture
from klayout_tools import sim
from klayout_tools.sim_batch_service_admission import Admission
from klayout_tools.sim_batch_service_errors import ServiceError
from klayout_tools.sim_batch_service_http import (
    ServiceClient,
    load_settings,
    post_file,
)
from klayout_tools.sim_batch_service_transfer import (
    StagedInput,
    Transfers,
    expired,
    output_destination,
)

NOW = datetime(2027, 1, 6, 12, 0, 0, tzinfo=UTC)

# The fake launch service, and the guard that no subprocess is run.
worker = spot_launch_client.worker
no_subprocess = spot_launch_client.no_subprocess


def test_expired_reads_the_margin_and_distrusts_what_it_cannot_read():
    assert not expired("2027-01-06T12:15:00Z", NOW)
    assert expired("2027-01-06T12:00:20Z", NOW)  # inside the 30 s margin
    assert expired("2027-01-06T11:59:00Z", NOW)
    assert expired("2027-01-06T12:15:00", NOW)  # no zone: not trusted
    assert expired("soon", NOW) and expired(None, NOW)


@pytest.mark.parametrize("path", ["../x", "/etc/x", "a//b", "a/./b", "", "a\\b"])
def test_an_output_name_that_leaves_the_directory_is_refused(tmp_path, path):
    with pytest.raises(ServiceError) as caught:
        output_destination(str(tmp_path), path)
    assert caught.value.code == "batch_service_bad_response"


def staged_request(worker, tmp_path, sizes=(1832, 412)):
    """A request accepted by the fake, with local files for its inputs."""
    body = fixture("request-create-sim")
    inputs = []
    for declared, size in zip(body["inputs"], sizes, strict=True):
        content = (declared["path"].encode() * size)[:size]
        local = tmp_path / declared["path"].replace("/", "_")
        local.write_bytes(content)
        digest = hashlib.sha256(content).hexdigest()
        declared.update(bytes=size, sha256=digest)
        inputs.append(StagedInput(declared["path"], str(local), size, digest))
    worker.create(body)
    return body, inputs


def admission(body):
    return Admission.current(ServiceClient(load_settings()), body["job_id"])


def finished_request(worker):
    body = fixture("request-create-sim")
    worker.create(body)
    worker.requests[body["job_id"]].document = fixture("request-done-after-reclaim")
    return admission(body)


def test_inputs_that_take_longer_than_one_url_lives_still_upload(worker, tmp_path):
    """Each upload here takes longer than a URL's whole lifetime, so the
    second input's first URL is dead by the time it is reached: the client
    asks again and uploads with the new one."""
    clock = [NOW]
    worker.now = lambda: clock[0]
    body, inputs = staged_request(worker, tmp_path)
    posts = []

    def slow_post(url, fields, source, size):
        posts.append(fields["x-amz-signature"])
        post_file(url, fields, source, size)
        clock[0] += timedelta(seconds=URL_LIFETIME_S + 60)

    transfers = Transfers(
        admission(body),
        interval_s=0.0,
        now=lambda: clock[0],
        post=slow_post,
    )

    transfers.upload_inputs(inputs, transfers.read())
    document = transfers.ready(inputs)

    assert document["state"] == "queued"
    stored = worker.requests[body["job_id"]]
    assert sorted(stored.uploaded) == ["deck/tb.sp", "manifest.json"]
    # One URL generation per input: the first was never reused after it died.
    assert len(set(posts)) == 2 and stored.generation == 2


def test_an_upload_url_that_is_already_expired_is_never_posted_to(worker, tmp_path):
    worker.first_upload_lifetime_s = -1
    body, inputs = staged_request(worker, tmp_path)
    transfers = Transfers(admission(body), interval_s=0)

    transfers.upload_inputs(inputs, transfers.read())

    assert worker.requests[body["job_id"]].generation == 2
    # Two inputs, two posts: none was spent on the dead generation.
    assert len(worker.transfer_headers) == 2


def test_a_refused_upload_is_reported_and_waits_for_the_next_set(worker, tmp_path):
    """The refused set is still live: the client reports it against its
    generation and never posts to it again."""
    worker.upload_refusals = {"netlist.cir": 1}

    report = sim.run_sim(str(write_request(tmp_path)))

    assert len(report["corners"]) == 1
    (stored,) = worker.requests.values()
    assert stored.generation == 2
    assert worker.upload_failures == [
        {
            "uploads_generation": 1,
            "failed": "s3_refused",
            "http_status": 403,
            "aws_code": "AccessDenied",
        }
    ]
    (asked,) = worker.called("POST", "/uploads")
    assert asked[2] == worker.upload_failures[0]


def test_an_upload_lost_in_transit_is_reported_as_network(worker, tmp_path):
    body, inputs = staged_request(worker, tmp_path)
    sent = []

    def drop_first(url, fields, source, size):
        sent.append(fields["x-amz-signature"])
        if len(sent) == 1:
            raise ServiceError("lost", code="batch_service_upload_failed")
        post_file(url, fields, source, size)

    transfers = Transfers(admission(body), interval_s=0, post=drop_first)
    transfers.upload_inputs(inputs, transfers.read())

    assert worker.upload_failures == [
        {
            "uploads_generation": 1,
            "failed": "network",
            "http_status": None,
            "aws_code": None,
        }
    ]
    assert sent[1] != sent[0]


def test_upload_urls_without_a_generation_are_a_bad_response(worker, tmp_path):
    body, inputs = staged_request(worker, tmp_path)
    transfers = Transfers(admission(body), interval_s=0)
    document = transfers.read()
    del document["uploads_generation"]

    with pytest.raises(ServiceError) as caught:
        transfers.upload_inputs(inputs, document)

    assert caught.value.code == "batch_service_bad_response"
    assert worker.transfer_headers == []


def test_an_upload_that_keeps_failing_is_terminal_and_withdraws_the_request(
    worker, tmp_path, capsys
):
    worker.upload_refusals = {"netlist.cir": 99}

    with pytest.raises(sim.SimError) as caught:
        sim.run_sim(str(write_request(tmp_path)))

    assert caught.value.code == "batch_service_upload_failed"
    assert "netlist.cir" in str(caught.value)
    assert "AccessDenied" in str(caught.value)
    (body,) = worker.creates
    assert worker.called("DELETE", body["job_id"])
    assert not worker.called("POST", "/ready")
    # Each of the four sets was tried once and reported once, the last included.
    generations = [f["uploads_generation"] for f in worker.upload_failures]
    assert generations == [1, 2, 3, 4]
    assert "withdrawn and holds no budget" in str(caught.value)
    text = str(caught.value) + capsys.readouterr().err
    assert "/store/" not in text and KEY not in text


def test_an_output_url_the_store_refuses_is_replaced_by_asking_again(worker, tmp_path):
    worker.download_refusals = {"report.json": 1}

    report = sim.run_sim(str(write_request(tmp_path)))

    assert len(report["corners"]) == 1
    assert len(worker.called("POST", "/outputs")) == 2


def test_outputs_are_downloaded_into_their_directories(worker, tmp_path):
    worker.outputs = {"report.json": b"{}", "artifacts/a/b.log": b"log\n"}
    transfers = Transfers(finished_request(worker), interval_s=0)
    target = tmp_path / "collected"
    target.mkdir()

    fetched = transfers.download_outputs(str(target))

    assert sorted(fetched) == ["artifacts/a/b.log", "report.json"]
    assert (target / "artifacts" / "a" / "b.log").read_bytes() == b"log\n"


def test_a_reclaimed_attempts_partial_outputs_are_never_collected(worker, tmp_path):
    finished = finished_request(worker)
    old = fixture("request-outputs-interrupted")["reservation_id"]
    worker.script(
        "outputs",
        200,
        {
            **finished.document,
            "outputs": [],
            "outputs_reservation_id": old,
        },
    )
    transfers = Transfers(finished, interval_s=0)
    assert transfers.download_outputs(str(tmp_path)) == ["report.json"]
    assert len(worker.called("POST", "/outputs")) == 2


def test_a_truncated_download_is_not_kept(worker, tmp_path):
    worker.outputs = {"report.json": b"{}"}
    original = worker._output_entries

    def overstated(stored):
        entries = original(stored)
        entries[0]["bytes"] += 5
        return entries

    worker._output_entries = overstated
    transfers = Transfers(finished_request(worker), interval_s=0)
    target = tmp_path / "collected"
    target.mkdir()

    with pytest.raises(ServiceError) as caught:
        transfers.download_outputs(str(target))

    assert caught.value.code == "batch_service_download_failed"
    assert list(target.iterdir()) == []


def test_a_download_never_uses_another_output_as_scratch(worker, tmp_path):
    worker.outputs = {"a.part": b"first", "a": b"second"}
    original = worker._output_entries
    worker._output_entries = lambda stored: original(stored)[::-1]
    transfers = Transfers(finished_request(worker), interval_s=0)
    assert transfers.download_outputs(str(tmp_path)) == ["a.part", "a"]
    for name, content in worker.outputs.items():
        assert (tmp_path / name).read_bytes() == content
