"""Terminal CLI errors publish evidence without clobbering recovery state."""

from __future__ import annotations

import gzip
import json
import subprocess

import pytest

from helpers.batch_launch_fakes import PaidFleet
from helpers.subprocess_fakes import fake_completed
from klayout_tools import output_lock, remote_transport, sim, sim_commands, sim_decks
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from klayout_tools.sim_decks_jobs import EARLIER_JOBS_FILENAME
from klayout_tools.sim_errors import SimError
from test_output_lock import holder_factory as holder_factory
from test_sim_batch import (
    _VCPU_REFUSAL,
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _write_body,
    _write_request,
)
from test_sim_batch_receipt_before_launch import PAID_REPORT
from test_sim_commands import _approvals, _unit_outputs
from test_sim_commands import _request as _command_request
from test_sim_commands import fake as command_fleet  # noqa: F401
from test_sim_decks import (
    deck_request,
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
    fleet = _install_fake_batch_transport(monkeypatch, runner=PaidFleet(PAID_REPORT))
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
    fleet.status_reads, fleet.inventory_readable = [fake_completed(returncode=1)], False

    assert main([*argv, "--report-out", str(collision)]) == 1
    assert json.loads(_document(capsys))["error"]["code"] == "sim_report_out_collision"
    assert fleet.paid == []
    assert fleet.submitted == set()
    assert not receipt_path.exists()

    assert main([*argv, "--report-out", str(report)]) == 1
    assert report.read_text() == _document(capsys)
    assert '"batch_launch_unknown"' in report.read_text()  # unconfirmed (#10665)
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


@pytest.mark.parametrize("retarget_at_launch", [False, True])
def test_a_deck_refusal_preserves_the_earlier_job_record(
    tmp_path, monkeypatch, capsys, retarget_at_launch
):
    argv = _deck_refusal(tmp_path, monkeypatch)
    outdir = tmp_path / "out"
    outdir.mkdir()
    record = outdir / EARLIER_JOBS_FILENAME
    previous = b'{"jobs": [], "abandoned": ["klt-sim-abandoned"]}\n'
    record.write_bytes(previous)
    alias = tmp_path / "report.json"
    alias.symlink_to(tmp_path / "evidence.json" if retarget_at_launch else record)
    runner = sb._run_subprocess

    def run(command, timeout_s):
        if retarget_at_launch and "launch" in command:
            alias.unlink()
            alias.symlink_to(record)
        return runner(command, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", run)
    assert main([*argv, "-o", str(outdir), "--report-out", str(alias)]) == 1
    error = json.loads(_document(capsys))["error"]
    assert error["code"] == (
        "batch_no_capacity" if retarget_at_launch else "sim_report_out_collision"
    )
    assert str(record) in error["message"]
    assert bool(runner.calls) == retarget_at_launch
    assert record.read_bytes() == previous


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


@pytest.mark.skipif(output_lock.fcntl is None, reason="requires fcntl.flock")
def test_completed_run_respects_the_lock_on_an_explicit_report(
    tmp_path, capsys, holder_factory
):
    request = deck_request(tmp_path)
    request_path = write_request(tmp_path, request)
    outdir = tmp_path / "mine"
    owner_report = _stale_report(tmp_path)
    holder = holder_factory(owner_report.parent)
    argv = ["sim", str(request_path), "-o", str(outdir), "--format", "json"]

    assert main([*argv, "--report-out", str(owner_report)]) == 1
    error = json.loads(_document(capsys))["error"]
    assert error["code"] == "outdir_locked"
    assert str(owner_report) in error["message"]
    assert str(holder.proc.pid) in error["message"]
    assert owner_report.read_text() == _STALE
    assert all(
        (outdir / deck["id"] / "unit.json").is_file() for deck in request["decks"]
    )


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


def test_a_plain_alias_of_a_gz_target_is_saved_uncompressed(
    tmp_path, monkeypatch, capsys
):
    """Compression follows the name passed, and the alias stays a link."""
    argv = _deck_refusal(tmp_path, monkeypatch)
    target = tmp_path / "evidence.json.gz"
    report_out = tmp_path / "report.json"
    report_out.symlink_to(target)

    assert (
        main([*argv, "-o", str(tmp_path / "out"), "--report-out", str(report_out)]) == 1
    )
    assert target.read_text() == _document(capsys)
    assert report_out.is_symlink()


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


@pytest.mark.parametrize("alias", [False, True])
def test_blocking_split_cannot_publish_over_its_shard_map(
    tmp_path, monkeypatch, capsys, alias
):
    fleet = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    request = _request(tmp_path, count=3, max_units_per_job=2)
    path = str(write_request(tmp_path, request))
    outdir = tmp_path / "out"
    map_path = outdir / sb.BATCH_SHARDS_FILENAME
    report_out = map_path
    if alias:
        report_out = tmp_path / "evidence.json"
        report_out.symlink_to(map_path)
    argv = ["sim", path, "-o", str(outdir), "--report-out", str(report_out)]

    def submit(*args, **kwargs):
        # Fail at once, instead of polling forever, if the guard is lost.
        raise SimError("submitted past the report collision")

    monkeypatch.setattr(sb, "submit_job", submit)

    assert main([*argv, "--format", "json"]) == 1
    assert json.loads(_document(capsys))["error"]["code"] == "sim_report_out_collision"
    assert fleet.calls == []
    assert not map_path.exists()


_STALE = '{"status": "pass"}\n'


def _stale_report(tmp_path):
    report = tmp_path / "out" / "report.json"
    report.parent.mkdir()
    report.write_text(_STALE)
    return report


def test_command_batch_install_failure_replaces_stale_report(
    tmp_path,
    monkeypatch,
    capsys,
    command_fleet,  # noqa: F811
):
    command_fleet.outputs = _unit_outputs()

    def refuse(*args, **kwargs):
        raise SimError("cannot install the collected outputs")

    monkeypatch.setattr(sim_commands, "ensure_fresh_dir", refuse)
    report = _stale_report(tmp_path)
    argv = ["sim", _command_request(tmp_path), "--backend", "batch"]
    argv += ["--command-approvals", _approvals(tmp_path)]

    assert main([*argv, "-o", str(report.parent), "--format", "json"]) == 1
    assert report.read_text() == _document(capsys)
    assert "cannot install" in json.loads(report.read_text())["error"]["message"]


def test_local_deck_failure_after_a_unit_ran_replaces_stale_report(
    tmp_path, monkeypatch, capsys
):
    request = write_request(tmp_path, deck_request(tmp_path))
    report = _stale_report(tmp_path)
    run_unit = sim_decks.run_deck_unit
    ran = []

    def fail_second(unit, **kwargs):
        if ran:
            raise SimError("the second deck failed")
        ran.append(run_unit(unit, **kwargs))
        return ran[-1]

    monkeypatch.setattr(sim_decks, "run_deck_unit", fail_second)
    argv = ["sim", str(request), "--backend", "local", "--format", "json"]

    assert main([*argv, "-o", str(report.parent)]) == 1
    assert len(ran) == 1
    assert report.read_text() == _document(capsys)


@pytest.mark.parametrize("extra", [[], ["--submit-only"]])
def test_invalid_batch_knob_leaves_the_previous_report(
    tmp_path, monkeypatch, capsys, extra
):
    fleet = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    _write_body(tmp_path)
    request = _batch_request(tmp_path)
    request.setdefault("batch", {})["poll_interval_s"] = -1
    path = str(_write_request(tmp_path, request))
    report = _stale_report(tmp_path)
    argv = ["sim", path, "--backend", "batch", "-o", str(report.parent), *extra]

    assert main([*argv, "--format", "json"]) == 1
    assert json.loads(_document(capsys))["error"]["code"] == "batch_poll_knob_invalid"
    assert fleet.calls == []
    assert report.read_text() == _STALE


@pytest.mark.usefixtures("_no_host_fleet_config")
def test_unresolved_batch_config_on_split_attach_leaves_the_previous_report(
    tmp_path, monkeypatch, capsys
):
    request, map_path, _, _, calls = _interrupted(
        tmp_path, monkeypatch, ["launched", "launched", "launched"]
    )
    path = str(write_request(tmp_path, request))

    def unresolved(*args, **kwargs):
        raise SimError("no batch configuration on this host")

    monkeypatch.setattr(sb, "resolve_batch_config", unresolved)
    report = map_path.with_name("report.json")
    report.write_text(_STALE)
    before = list(calls)
    argv = ["sim", path, "--backend", "batch", "--attach", str(map_path)]
    argv += ["--max-units-per-job", "2"]

    assert main([*argv, "-o", str(report.parent), "--format", "json"]) == 1
    assert "no batch configuration" in _document(capsys)
    assert calls == before
    assert report.read_text() == _STALE


def _link_to(tmp_path, directory):
    directory.mkdir(parents=True)
    link = tmp_path / "link"
    link.symlink_to(directory)
    return link


def test_refusal_report_follows_dotdot_from_the_link_target(
    tmp_path, monkeypatch, capsys
):
    argv = _deck_refusal(tmp_path, monkeypatch)
    link = _link_to(tmp_path, tmp_path / "nested" / "target")
    argv += ["-o", str(tmp_path / "out"), "--report-out", f"{link}/../result.json"]

    assert main(argv) == 1
    assert (tmp_path / "nested" / "result.json").read_text() == _document(capsys)
    assert not (tmp_path / "result.json").exists()


def test_completed_report_follows_dotdot_from_the_link_target(tmp_path, capsys):
    request = write_request(tmp_path, deck_request(tmp_path))
    link = _link_to(tmp_path, tmp_path / "nested" / "target")
    argv = ["sim", str(request), "--backend", "local", "--dry-run", "--format", "json"]

    assert main([*argv, "--report-out", f"{link}/../result.json"]) == 0
    assert (tmp_path / "nested" / "result.json").read_text() == capsys.readouterr().out
    assert not (tmp_path / "result.json").exists()


def test_dotdot_after_a_link_cannot_reach_a_completion_record(tmp_path, capsys):
    request = deck_request(tmp_path)
    unit = tmp_path / "out" / request["decks"][0]["id"]
    link = _link_to(tmp_path, unit / "sub")
    path = str(write_request(tmp_path, request))
    argv = ["sim", path, "--backend", "local", "-o", str(tmp_path / "out")]
    argv += ["--report-out", f"{link}/../unit.json", "--format", "json"]

    assert main(argv) == 1
    assert json.loads(_document(capsys))["error"]["code"] == "sim_report_out_collision"
    assert not (unit / "unit.json").exists()


def test_local_corner_failure_during_dispatch_replaces_stale_report(
    tmp_path, monkeypatch, capsys
):
    _write_body(tmp_path)
    path = str(_write_request(tmp_path, _batch_request(tmp_path)))
    report = _stale_report(tmp_path)

    def fail(**kwargs):
        raise SimError("the corner pool failed")

    monkeypatch.setitem(sim._BACKENDS, "local", fail)
    argv = ["sim", path, "--backend", "local", "--format", "json"]

    assert main([*argv, "-o", str(report.parent)]) == 1
    assert report.read_text() == _document(capsys)
    assert "corner pool failed" in report.read_text()
