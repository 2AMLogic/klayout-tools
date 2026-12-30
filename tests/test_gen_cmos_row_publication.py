"""Filesystem identity, permissions and competing writers for a row's two outputs."""

import json
import multiprocessing
import os
import stat

import pytest

from cmos_row_cli_support import CORPUS, read_top, run_row, snapshot, write_params
from klayout_tools import signoff_publish
from klayout_tools.cli import main


@pytest.mark.parametrize("protected", ["row.gds", "row.row.json"])
def test_changed_readonly_artifact_preserves_both_outputs(tmp_path, capsys, protected):
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    args = ("--pdk", "sky130", "-o", out_dir / "row.gds")
    first = write_params(tmp_path, "sky130", "nand2", "first.json")
    assert run_row(capsys, "--params", first, *args)[0] == 0
    before = snapshot(out_dir)
    path = out_dir / protected
    path.chmod(0o444)
    try:
        if os.access(path, os.W_OK):
            pytest.skip("requires a user whose write access is denied")
        # Replaying identical artifacts does not require write permission.
        assert run_row(capsys, "--params", first, *args)[0] == 0
        other = write_params(tmp_path, "sky130", "inv")
        code, out = run_row(capsys, "--params", other, *args)
        assert (code, out.out) == (1, "")
        error = json.loads(out.err)["error"]
        assert error["code"] == "write_failed"
        assert protected in error["message"]
        assert snapshot(out_dir) == before
    finally:
        path.chmod(0o600)


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes and umask")
@pytest.mark.parametrize("mask", [0o022, 0o077])
def test_staging_modes_from_creation_through_publication(tmp_path, monkeypatch, mask):
    layout, report = tmp_path / "row.gds", tmp_path / "report"
    for path, mode in ((layout, 0o600), (report, 0o640)):
        path.write_bytes(b"previous")
        path.chmod(mode)

    created = []
    real_open = os.open

    def record_new_file(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        if flags & os.O_CREAT:
            created.append(stat.S_IMODE(os.fstat(fd).st_mode))
        return fd

    monkeypatch.setattr(os, "open", record_new_file)
    previous_mask = os.umask(mask)
    try:
        signoff_publish.publish_together(
            [(str(layout), b"layout"), (str(report), b"report")]
        )
    finally:
        os.umask(previous_mask)
    # Each replacement has the proper mode before writing. The rollback name is
    # a link to the previous file, so no second copy of its bytes is created.
    assert created == [0o600, 0o640 & ~mask]
    assert [stat.S_IMODE(path.stat().st_mode) for path in (layout, report)] == [
        0o600,
        0o640,
    ]


@pytest.mark.parametrize("same_as_report", ["layout", "netlist", "params"])
def test_existing_alias_is_refused_by_identity(tmp_path, capsys, same_as_report):
    layout, report = tmp_path / "row.gds", tmp_path / "report"
    layout.write_bytes(b"previous layout")
    netlist = tmp_path / "in.spice"
    netlist.write_bytes((CORPUS / "sky130.spice").read_bytes())
    params = write_params(
        tmp_path, "sky130", "inv", report=str(report), netlist=str(netlist)
    )
    report.hardlink_to(
        {"layout": layout, "netlist": netlist, "params": params}[same_as_report]
    )
    before = snapshot(tmp_path)
    code, out = run_row(capsys, "--params", params, "--pdk", "sky130", "-o", layout)
    assert (code, out.out) == (1, "")
    assert json.loads(out.err)["error"]["code"] == "invalid_params"
    assert snapshot(tmp_path) == before


def test_absent_case_alias_is_refused_before_second_rename(
    tmp_path, capsys, monkeypatch
):
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    layout, report = out_dir / "Row.gds", out_dir / "row.gds"
    params = write_params(tmp_path, "sky130", "inv", report=str(report))

    # Model case-insensitive lookup on Linux while realpath retains the spelling.
    def case_lookup(lookup):
        def lookup_entry(path, *args, **kwargs):
            if isinstance(path, (str, os.PathLike)) and os.fspath(path) == str(report):
                path = layout
            return lookup(path, *args, **kwargs)

        return lookup_entry

    layout.touch()
    native_alias = report.exists()
    layout.unlink()
    if not native_alias:
        monkeypatch.setattr(os, "stat", case_lookup(os.stat))
        monkeypatch.setattr(os, "lstat", case_lookup(os.lstat))
    replaced = []
    replace = signoff_publish.PublicationTarget.replace

    def record_replace(target, staged):
        replaced.append(target.resolved.name)
        replace(target, staged)

    monkeypatch.setattr(signoff_publish.PublicationTarget, "replace", record_replace)
    code, out = run_row(capsys, "--params", params, "--pdk", "sky130", "-o", layout)
    assert (code, out.out) == (1, "")
    assert json.loads(out.err)["error"]["code"] == "invalid_params"
    assert report.name not in replaced
    assert snapshot(out_dir) == {}


def test_case_distinct_destinations_on_a_sensitive_volume(tmp_path, capsys):
    layout, report = tmp_path / "Row.gds", tmp_path / "row.gds"
    layout.touch()
    if report.exists():
        pytest.skip("requires distinct names on this volume")
    layout.unlink()
    params = write_params(tmp_path, "sky130", "inv", report=str(report))
    code, out = run_row(capsys, "--params", params, "--pdk", "sky130", "-o", layout)
    assert code == 0, out.err
    loaded, top = read_top(layout)
    assert top.name == json.loads(report.read_text())["cell"] == "inv"


def _competing_row(params, layout, at_lock, finished):
    lock_targets = signoff_publish._lock_targets

    def announce_lock(*args):
        at_lock.set()
        lock_targets(*args)

    signoff_publish._lock_targets = announce_lock
    args = ["--params", str(params), "--pdk", "sky130", "-o", str(layout)]
    assert main(["gen", "cmos_row", *args]) == 0
    finished.set()


@pytest.mark.parametrize("roll_back", [False, True], ids=["commit", "rollback"])
def test_two_processes_publish_consistent_rows(
    roll_back, tmp_path, capsys, monkeypatch
):
    layout = tmp_path / "row.gds"
    first = write_params(tmp_path, "sky130", "inv", "first.json")
    other = write_params(tmp_path, "sky130", "nor2")
    ctx = multiprocessing.get_context("spawn")
    at_lock, finished = ctx.Event(), ctx.Event()
    contender = ctx.Process(
        target=_competing_row, args=(other, layout, at_lock, finished)
    )
    replace = signoff_publish.PublicationTarget.replace
    restore = signoff_publish.PublicationTarget.restore

    def contend():
        contender.start()
        assert at_lock.wait(30)
        assert not finished.wait(0.5)

    def replace_artifact(target, staged):
        if roll_back and target.resolved != layout:
            raise OSError("report replacement failed")
        replace(target, staged)
        if not roll_back and target.resolved == layout:
            contend()

    def restore_layout(target, backup):
        contend()
        restore(target, backup)

    monkeypatch.setattr(signoff_publish.PublicationTarget, "replace", replace_artifact)
    monkeypatch.setattr(signoff_publish.PublicationTarget, "restore", restore_layout)
    try:
        code, out = run_row(capsys, "--params", first, "--pdk", "sky130", "-o", layout)
        if roll_back:
            assert code == 1 and json.loads(out.err)["error"]["code"] == "write_failed"
        else:
            assert code == 0, out.err
        contender.join(30)
        assert contender.exitcode == 0
        report = json.loads(layout.with_suffix(".row.json").read_text())
        loaded, top = read_top(layout)
        assert top.name == report["cell"] == "nor2"
    finally:
        if contender.is_alive():
            contender.terminate()
            contender.join(30)
