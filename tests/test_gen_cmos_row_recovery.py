"""``klt gen cmos_row``: what a failed run leaves behind."""

import errno
import io
import json
import os
import subprocess
import sys

import pytest

from cmos_row_cli_support import CORPUS, run_row, snapshot, write_params
from klayout_tools import gen_cmos_row
from klayout_tools.cli import main

OUTPUTS = ("row.gds", "row.row.json")


def publish_nand2(tmp_path, capsys):
    """A previous pair in ``out/``, with fixed times, and the arguments for it."""
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    args = ("--pdk", "sky130", "-o", out_dir / "row.gds")
    first = write_params(tmp_path, "sky130", "nand2", "first.json")
    code, out = run_row(capsys, "--params", first, *args)
    assert code == 0, out.err
    for name in OUTPUTS:
        os.utime(out_dir / name, ns=(1_000_000_000, 1_000_000_000))
    return out_dir, args


def state(directory):
    """Bytes, identity and modification time of every entry."""
    return {
        path.name: (path.read_bytes(), path.stat().st_ino, path.stat().st_mtime_ns)
        for path in directory.iterdir()
    }


@pytest.mark.parametrize("existing", [False, True], ids=["new", "existing"])
@pytest.mark.parametrize("destination", OUTPUTS)
@pytest.mark.parametrize("moved", ["params", "netlist"])
def test_an_input_moved_onto_a_destination_is_kept(
    moved, destination, existing, tmp_path, capsys, monkeypatch
):
    if existing:
        out_dir, _ = publish_nand2(tmp_path, capsys)
    else:
        out_dir = tmp_path / "out"
        out_dir.mkdir()
    netlist = tmp_path / "in.spice"
    netlist.write_bytes((CORPUS / "sky130.spice").read_bytes())
    params = write_params(tmp_path, "sky130", "inv", netlist=str(netlist))
    source = {"params": params, "netlist": netlist}[moved]
    content = source.read_bytes()
    expected = {**snapshot(out_dir), destination: content}
    build = gen_cmos_row._build

    def move_then_build(*args):
        source.replace(out_dir / destination)
        return build(*args)

    monkeypatch.setattr(gen_cmos_row, "_build", move_then_build)
    code, out = run_row(
        capsys, "--params", params, "--pdk", "sky130", "-o", out_dir / "row.gds"
    )
    assert (code, out.out) == (1, "")
    assert json.loads(out.err)["error"]["code"] == "invalid_params"
    assert snapshot(out_dir) == expected


class _FullDisk(io.StringIO):
    """Takes the result into its buffer and fails to flush it."""

    def flush(self):
        # The layout writer flushes an untouched stdout first; that is harmless.
        if self.tell():
            raise OSError(errno.ENOSPC, "No space left on device")


@pytest.mark.parametrize("format", ["json", "text"])
def test_an_undeliverable_result_restores_the_pair(
    format, tmp_path, capsys, monkeypatch
):
    out_dir, args = publish_nand2(tmp_path, capsys)
    before = state(out_dir)
    other = write_params(tmp_path, "sky130", "inv")
    with monkeypatch.context() as patch:
        patch.setattr(sys, "stdout", _FullDisk())
        code = main(
            ["gen", "cmos_row", "--params", str(other), "--format", format]
            + [str(arg) for arg in args]
        )
    assert code == 1
    error = capsys.readouterr().err
    assert "could not write <stdout>: No space left on device" in error
    assert state(out_dir) == before


def run_process(params, args, stdout):
    command = [sys.executable, "-m", "klayout_tools.cli", "gen", "cmos_row"]
    command += ["--params", str(params), "--format", "json", *map(str, args)]
    return subprocess.run(command, stdout=stdout, stderr=subprocess.PIPE, timeout=120)


@pytest.mark.skipif(not os.path.exists("/dev/full"), reason="needs /dev/full")
def test_a_full_stdout_is_a_structured_write_failure(tmp_path, capsys):
    out_dir, args = publish_nand2(tmp_path, capsys)
    before = state(out_dir)
    other = write_params(tmp_path, "sky130", "inv")
    with open("/dev/full", "wb") as full:
        result = run_process(other, args, full)
    assert result.returncode == 1, result.stderr
    assert json.loads(result.stderr)["error"]["code"] == "write_failed"
    assert state(out_dir) == before


@pytest.mark.skipif(os.name == "nt", reason="POSIX pipe semantics")
def test_a_departed_reader_still_publishes(tmp_path, capsys):
    out_dir, args = publish_nand2(tmp_path, capsys)
    other = write_params(tmp_path, "sky130", "inv")
    read, write = os.pipe()
    os.close(read)
    try:
        result = run_process(other, args, write)
    finally:
        os.close(write)
    assert result.returncode == 0, result.stderr
    assert json.loads((out_dir / "row.row.json").read_text())["cell"] == "inv"


def refuse_links(*args, **kwargs):
    raise OSError(errno.EPERM, "Operation not permitted")


def fail_report_rename(monkeypatch):
    replace = os.replace

    def full_disk(source, destination, **kwargs):
        if str(destination).endswith(".row.json"):
            raise OSError(errno.ENOSPC, "No space left on device")
        replace(source, destination, **kwargs)

    monkeypatch.setattr(os, "replace", full_disk)


@pytest.mark.skipif(os.name == "nt", reason="POSIX sticky directories")
@pytest.mark.parametrize("why", ["no hard links", "another user in a sticky dir"])
def test_an_unlinkable_file_is_copied_with_its_times(
    why, tmp_path, capsys, monkeypatch
):
    out_dir, args = publish_nand2(tmp_path, capsys)
    before = snapshot(out_dir)
    other = write_params(tmp_path, "sky130", "inv")
    if why == "no hard links":
        monkeypatch.setattr(os, "link", refuse_links)
    else:
        out_dir.chmod(0o1777)
        stranger = os.geteuid() + 1
        monkeypatch.setattr(os, "geteuid", lambda: stranger)
        monkeypatch.setattr(os, "link", lambda *a, **k: pytest.fail("linked"))
    fail_report_rename(monkeypatch)
    code, out = run_row(capsys, "--params", other, *args)
    assert (code, out.out) == (1, "")
    assert json.loads(out.err)["error"]["code"] == "write_failed"
    assert snapshot(out_dir) == before
    assert (out_dir / "row.gds").stat().st_mtime_ns == 1_000_000_000


def test_a_linked_file_that_cannot_be_kept_is_not_replaced(
    tmp_path, capsys, monkeypatch
):
    out_dir, args = publish_nand2(tmp_path, capsys)
    (tmp_path / "link.gds").hardlink_to(out_dir / "row.gds")
    before = state(out_dir)
    other = write_params(tmp_path, "sky130", "inv")
    monkeypatch.setattr(os, "link", refuse_links)
    code, out = run_row(capsys, "--params", other, *args)
    assert (code, out.out) == (1, "")
    assert json.loads(out.err)["error"]["code"] == "write_failed"
    assert state(out_dir) == before
