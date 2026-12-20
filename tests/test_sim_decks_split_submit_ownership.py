"""Regression coverage for split deck submit receipt paths and ownership."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from klayout_tools import sim
from klayout_tools import sim_decks_split_submit as split_submit
from klayout_tools.cli import main
from klayout_tools.output_lock import OutputDirLockedError
from test_sim_decks import write_request
from test_sim_decks_batch_split import _request
from test_sim_decks_split_submit import (
    _MAP,
    _entries,
    _install,
    _no_host_fleet_config,  # noqa: F401  (pytest fixture, requested by pytestmark)
    _submit_args,
)

pytestmark = pytest.mark.usefixtures("_no_host_fleet_config")


@pytest.mark.parametrize(
    ("deck_id", "report_out", "explicit_outdir"),
    [
        (_MAP, None, True),
        (_MAP, None, False),
        ("report.json", None, True),
        ("report.json", None, False),
        ("report.json", "receipt.json", True),
        ("d2", "out/d2", True),
        ("d2", "alias/d2", True),
    ],
)
def test_submit_files_cannot_occupy_a_deck_directory(
    tmp_path, monkeypatch, capsys, deck_id, report_out, explicit_outdir
):
    fleet, calls = _install(monkeypatch)
    monkeypatch.chdir(tmp_path)
    request = _request(tmp_path)
    request["decks"][2]["id"] = deck_id
    path = str(write_request(tmp_path, request))
    out = tmp_path / ("out" if explicit_outdir else ".klt/sim")
    (tmp_path / "alias").symlink_to(out)
    args = _submit_args(path, "2")
    if explicit_outdir:
        args.extend(["-o", str(out)])
    if report_out:
        args.extend(["--report-out", report_out])

    code = main(args)

    captured = capsys.readouterr()
    assert code == 1 and captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["code"] == "batch_deck_directory_collision"
    assert str(out / deck_id) in error["message"]
    if report_out and deck_id != "report.json":
        assert report_out in error["message"]
    assert calls == [] and not fleet.specs
    assert not out.exists()


def test_implicit_attach_report_cannot_point_to_a_deck_directory(
    tmp_path, monkeypatch, capsys
):
    fleet, calls = _install(monkeypatch)
    path = str(write_request(tmp_path, _request(tmp_path)))
    out = tmp_path / "out"
    out.mkdir()
    report = out / "report.json"
    report.symlink_to("d2")

    code = main(_submit_args(path, "2", "-o", str(out)))

    captured = capsys.readouterr()
    assert code == 1 and captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["code"] == "batch_deck_directory_collision"
    assert str(report) in error["message"] and str(out / "d2") in error["message"]
    assert list(out.iterdir()) == [report] and report.is_symlink()
    assert calls == [] and not fleet.specs


@pytest.mark.parametrize(
    ("explicit_receipt", "symlink_parent"),
    [(False, False), (True, False), (False, True)],
)
def test_implicit_attach_report_cannot_point_to_the_shard_map(
    tmp_path, monkeypatch, capsys, explicit_receipt, symlink_parent
):
    fleet, calls = _install(monkeypatch)
    path = str(write_request(tmp_path, _request(tmp_path)))
    out = tmp_path / "out"
    out.mkdir()
    report = out / "report.json"
    map_path = out / _MAP
    out_arg = out
    if symlink_parent:
        target = tmp_path / "nested" / "target"
        target.mkdir(parents=True)
        link = tmp_path / "link"
        link.symlink_to(target)
        out_arg = link / ".." / "out"
        report = target.parent / "out" / report.name
        report.parent.mkdir()
    map_target = map_path if symlink_parent else map_path.relative_to(out)
    report.symlink_to(map_target)
    args = _submit_args(path, "2", "-o", str(out_arg))
    receipt = tmp_path / "receipt.json"
    if explicit_receipt:
        args.extend(["--report-out", str(receipt)])

    code = main(args)

    captured = capsys.readouterr()
    assert code == 1 and captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["code"] == split_submit.REPORT_OUT_COLLISION_CODE
    assert str(out_arg / report.name) in error["message"]
    assert str(map_path) in error["message"]
    assert list(report.parent.iterdir()) == [report]
    assert report.readlink() == map_target
    assert not map_path.exists()
    assert not receipt.exists()
    assert calls == [] and not fleet.specs


def test_receipt_can_use_the_deck_name_outside_the_collection_directory(
    tmp_path, monkeypatch, capsys
):
    fleet, calls = _install(monkeypatch)
    path = str(write_request(tmp_path, _request(tmp_path)))
    receipt = tmp_path / "d2"

    code = main(
        _submit_args(
            path, "2", "-o", str(tmp_path / "out"), "--report-out", str(receipt)
        )
    )

    assert code == 0 and len(fleet.specs) == calls.count("launch") == 3
    assert json.loads(receipt.read_text()) == json.loads(capsys.readouterr().out)


@pytest.mark.parametrize(
    ("batch", "overrides"),
    [
        ({"max_concurrent_jobs": 0}, ["--max-concurrent-jobs", "3"]),
        ({"capacity_wait_s": -1}, ["--wait-for-capacity", "60"]),
    ],
)
def test_report_collision_uses_effective_request(
    tmp_path, monkeypatch, capsys, batch, overrides
):
    fleet, calls = _install(monkeypatch)
    path = str(write_request(tmp_path, _request(tmp_path, **batch)))
    out = tmp_path / "out"

    code = main(
        _submit_args(
            path, "2", "-o", str(out), "--report-out", str(out / _MAP), *overrides
        )
    )

    captured = capsys.readouterr()
    assert code == 1 and captured.out == ""
    assert json.loads(captured.err)["error"]["code"] == (
        split_submit.REPORT_OUT_COLLISION_CODE
    )
    assert calls == [] and not fleet.specs


def test_report_collision_uses_dispatch_outdir(tmp_path, monkeypatch, capsys):
    fleet, calls = _install(monkeypatch)
    path = str(write_request(tmp_path, _request(tmp_path)))
    (tmp_path / "nested" / "target").mkdir(parents=True)
    (tmp_path / "link").symlink_to(tmp_path / "nested" / "target")
    monkeypatch.chdir(tmp_path)

    code = main(
        _submit_args(path, "2", "-o", "link/../out", "--report-out", f"out/{_MAP}")
    )

    captured = capsys.readouterr()
    assert code == 1 and captured.out == ""
    assert json.loads(captured.err)["error"]["code"] == (
        split_submit.REPORT_OUT_COLLISION_CODE
    )
    assert calls == [] and not fleet.specs


@pytest.mark.parametrize(
    "mode", [["--list-jobs"], ["--job-status", "klt-sim-1"], ["--cancel", "klt-sim-1"]]
)
def test_job_control_submit_conflicts_remain_usage_errors(mode, tmp_path, capsys):
    code = main(
        [
            "sim",
            *mode,
            "--submit-only",
            "--report-out",
            str(tmp_path / "receipt.json"),
            "--format",
            "json",
        ]
    )

    captured = capsys.readouterr()
    assert code == 2 and captured.out == ""
    assert (
        f"{mode[0]} cannot be combined with --submit-only"
        in json.loads(captured.err)["error"]["message"]
    )


@pytest.mark.parametrize("paused_at", ["_record", "_launch"])
def test_overlapping_submit_cannot_replace_map(tmp_path, monkeypatch, paused_at):
    fleet, calls = _install(monkeypatch)
    path = str(write_request(tmp_path, _request(tmp_path)))
    out = tmp_path / "out"
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path)
    alias_out = alias / "out"
    entered = Event()
    resume = Event()
    original = getattr(split_submit, paused_at)

    def pause_first(*args, **kwargs):
        if not entered.is_set():
            entered.set()
            assert resume.wait(timeout=10)
        return original(*args, **kwargs)

    monkeypatch.setattr(split_submit, paused_at, pause_first)

    def submit(directory):
        return sim.run_sim(
            path,
            backend="batch",
            artifacts_dir=str(directory),
            max_units_per_job=2,
            submit_only=True,
        )

    with ThreadPoolExecutor(max_workers=1) as pool:
        owner = pool.submit(submit, out)
        try:
            assert entered.wait(timeout=10)
            with pytest.raises(OutputDirLockedError):
                submit(alias_out)
            assert calls == [] and not fleet.specs
        finally:
            resume.set()
        receipt = owner.result(timeout=10)

    assert calls.count("submit") == calls.count("launch") == 3
    assert [shard["job_id"] for shard in _entries(out)] == [
        shard["job_id"] for shard in receipt["shards"]
    ]
    with pytest.raises(sim.SimError) as err:
        submit(alias_out)
    assert err.value.code == split_submit.SHARD_MAP_EXISTS_CODE
    assert calls.count("launch") == 3
