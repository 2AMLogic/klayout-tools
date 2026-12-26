"""Terminal CLI errors publish evidence without clobbering recovery state."""

from __future__ import annotations

import gzip
import json
import subprocess

import pytest

from helpers.batch_launch_fakes import PaidFleet
from helpers.subprocess_fakes import fake_completed
from klayout_tools import output_lock, remote_transport
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from test_output_lock import holder_factory as holder_factory
from test_sim_batch import (
    _VCPU_REFUSAL,
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _write_body,
    _write_request,
)
from test_sim_batch_receipt_before_launch import CORNER_ID
from test_sim_decks import (
    install_fake_remote,
    remote_deck_request,
    write_request,
    write_stub_engine,
)
from test_sim_decks_batch_split import _request
from test_sim_decks_split_resume import _interrupted
from test_sim_decks_split_submit import _no_host_fleet_config, _submit_args  # noqa: F401


def _document(capsys):
    captured = capsys.readouterr()
    assert captured.out == ""
    return captured.err[captured.err.index("{\n") :]


@pytest.mark.parametrize("use_symlink", [False, True])
def test_report_collision_cannot_erase_a_paid_launch_receipt(
    tmp_path, monkeypatch, capsys, use_symlink
):
    fleet = _install_fake_batch_transport(monkeypatch, runner=PaidFleet(CORNER_ID))
    _write_body(tmp_path)
    request = str(_write_request(tmp_path, _batch_request(tmp_path)))
    outdir = tmp_path / "out"
    receipt_path = outdir / sb.BATCH_RECEIPT_FILENAME
    alias = tmp_path / "alias.json"
    alias.symlink_to(receipt_path)
    collision = alias if use_symlink else receipt_path
    report = outdir / "evidence.json"
    argv = ["sim", request, "-o", str(outdir), "--format", "json"]
    fleet.launch_outcomes = [("paid", subprocess.TimeoutExpired("launch", 900.0))]

    assert main([*argv, "--report-out", str(collision)]) == 1
    assert json.loads(_document(capsys))["error"]["code"] == "sim_report_out_collision"
    assert fleet.paid == []
    assert fleet.submitted == set()
    assert not receipt_path.exists()

    assert main([*argv, "--report-out", str(report)]) == 1
    assert report.read_text() == _document(capsys)
    receipt_bytes = receipt_path.read_bytes()
    receipt = json.loads(receipt_bytes)
    assert fleet.paid == [receipt["job_id"]]

    assert main([*argv, "--resume", "--report-out", str(collision)]) == 1
    assert json.loads(_document(capsys))["error"]["code"] == "sim_report_out_collision"
    assert receipt_path.read_bytes() == receipt_bytes
    # The fixture collects its corner without any requested measurement limits.
    assert main([*argv, "--resume", "--report-out", str(report)]) == 4
    result = json.loads(capsys.readouterr().out)
    assert result["environment"]["remote"]["job_id"] == receipt["job_id"]
    assert fleet.paid == [receipt["job_id"]]


def _deck_refusal(tmp_path, monkeypatch):
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    runner.queue("launch", fake_completed(stderr=_VCPU_REFUSAL, returncode=1))
    req = write_request(tmp_path, _request(tmp_path, count=3))
    return ["sim", str(req), "--wait-for-capacity", "0", "--format", "json"]


@pytest.mark.skipif(output_lock.fcntl is None, reason="requires fcntl.flock")
@pytest.mark.parametrize("alias", [False, True])
def test_refusal_respects_the_lock_on_an_explicit_report(
    tmp_path, monkeypatch, capsys, holder_factory, alias
):
    argv = _deck_refusal(tmp_path, monkeypatch)
    other = tmp_path / "other"
    other.mkdir()
    owner_report = other / "report.json"
    owner_report.write_text('{"status": "pass"}\n')
    holder = holder_factory(other)
    report_out = owner_report
    if alias:
        report_out = tmp_path / "alias.json"
        report_out.symlink_to(owner_report)

    assert (
        main([*argv, "-o", str(tmp_path / "mine"), "--report-out", str(report_out)])
        == 1
    )
    error = json.loads(_document(capsys))["error"]
    assert error["code"] == "batch_no_capacity"
    assert f"could not write report to '{report_out}'" in error["message"]
    assert str(holder.proc.pid) in error["message"]
    assert owner_report.read_text() == '{"status": "pass"}\n'


@pytest.mark.parametrize("alias", [False, True])
def test_unsplit_refusal_accepts_an_unrelated_shard_map_basename(
    tmp_path, monkeypatch, capsys, alias
):
    argv = _deck_refusal(tmp_path, monkeypatch)
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    target = evidence / sb.BATCH_SHARDS_FILENAME
    report_out = target
    if alias:
        report_out = evidence / "report.json.gz"
        report_out.symlink_to(target)

    assert (
        main([*argv, "-o", str(tmp_path / "out"), "--report-out", str(report_out)]) == 1
    )
    document = _document(capsys).encode()
    saved = target.read_bytes()
    assert (gzip.decompress(saved) if alias else saved) == document
    assert json.loads(document)["error"]["code"] == "batch_no_capacity"


@pytest.mark.usefixtures("_no_host_fleet_config")
def test_split_submit_unknown_launch_replaces_stale_report(
    tmp_path, monkeypatch, capsys
):
    request, map_path, _, _, calls = _interrupted(
        tmp_path, monkeypatch, ["launching", "collected", "launching"]
    )
    previous_map = map_path.read_bytes()
    report = map_path.with_name("report.json")
    report.write_text('{"status": "pass"}\n')
    request_path = str(write_request(tmp_path, request))

    assert main(_submit_args(request_path, "2", "-o", str(report.parent))) == 1
    assert report.read_text() == _document(capsys)
    assert json.loads(report.read_text())["error"]["code"] == "batch_launch_unknown"
    assert map_path.read_bytes() == previous_map
    assert not any(call[0] in {"submit", "launch"} for call in calls)


def test_remote_transport_failure_replaces_stale_report(tmp_path, monkeypatch, capsys):
    write_stub_engine(tmp_path)
    remote = install_fake_remote(monkeypatch, tmp_path)
    request = write_request(tmp_path, remote_deck_request(tmp_path))
    report = tmp_path / "out" / "report.json"
    report.parent.mkdir()
    report.write_text('{"status": "pass"}\n')

    push = remote_transport.push_job

    def disconnect(**kwargs):
        push(**kwargs)
        raise remote_transport.RemoteTransportError("connection lost after upload")

    monkeypatch.setattr(remote_transport, "push_job", disconnect)

    assert (
        main(["sim", str(request), "-o", str(report.parent), "--format", "json"]) == 1
    )
    assert "job" in remote
    assert report.read_text() == _document(capsys)
    assert (
        "connection lost after upload"
        in json.loads(report.read_text())["error"]["message"]
    )


def test_deck_completion_record_is_an_ineligible_report_destination(
    tmp_path, monkeypatch, capsys
):
    remote = install_fake_remote(monkeypatch, tmp_path)
    request = write_request(tmp_path, remote_deck_request(tmp_path))
    outdir = tmp_path / "out"
    record = outdir / "tt_27c" / "unit.json"
    record.parent.mkdir(parents=True)
    record.write_bytes(b"previous completion record\n")
    alias = tmp_path / "evidence.json"
    alias.symlink_to(record)

    argv = [
        "sim",
        str(request),
        "-o",
        str(outdir),
        "--report-out",
        str(alias),
        "--format",
        "json",
    ]
    assert main(argv) == 1
    assert json.loads(_document(capsys))["error"]["code"] == "sim_report_out_collision"
    assert remote == {}
    assert record.read_bytes() == b"previous completion record\n"


@pytest.mark.usefixtures("_no_host_fleet_config")
def test_collection_cannot_replace_the_attached_map(tmp_path, monkeypatch, capsys):
    request, map_path, _, _, calls = _interrupted(
        tmp_path, monkeypatch, ["launched", "launched", "launched"]
    )
    external_map = tmp_path / sb.BATCH_SHARDS_FILENAME
    map_path.rename(external_map)
    previous_map = external_map.read_bytes()
    alias = tmp_path / "evidence.json"
    alias.symlink_to(external_map)
    request_path = str(write_request(tmp_path, request))

    argv = [
        "sim",
        request_path,
        "--backend",
        "batch",
        "--attach",
        str(external_map),
        "-o",
        str(map_path.parent),
        "--report-out",
        str(alias),
        "--format",
        "json",
    ]
    assert main(argv) == 1
    assert json.loads(_document(capsys))["error"]["code"] == "sim_report_out_collision"
    assert external_map.read_bytes() == previous_map
    assert calls == []
