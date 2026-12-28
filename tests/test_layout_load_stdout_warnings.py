"""KLayout stream-reader warnings must not land on ``klt`` stdout (issue #9530).

``klayout_tools._layout.load_layout`` reads through ``kdb.Layout.read``, and the
GDSII reader writes its ``Warning:`` lines to file descriptor 1. For a stream
it warns about, those lines used to precede the ``--format json`` envelope on
stdout. The warning fixtures are hand-assembled GDSII streams: KLayout's own
writer cannot emit the off-grid AREF the reader warns about.
"""

from __future__ import annotations

import json
import os
import struct
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools._layout import load_layout
from klayout_tools.cells import CellsError
from klayout_tools.cli import main
from klayout_tools.layers import LayersError
from klayout_tools.stats import StatsError

REPO_ROOT = Path(__file__).resolve().parent.parent
WARNING = "Off-grid AREF column vector"


def _record(record_type: int, data_type: int, payload: bytes = b"") -> bytes:
    """One GDSII record; the payload is NUL-padded to an even length."""
    payload += b"\x00" * (len(payload) % 2)
    return struct.pack(">HBB", 4 + len(payload), record_type, data_type) + payload


def _real8(value: float) -> bytes:
    """A GDSII 8-byte real: sign, excess-64 base-16 exponent, 56-bit mantissa."""
    exponent = 64
    mantissa = abs(value)
    while mantissa >= 1:
        mantissa /= 16
        exponent += 1
    while mantissa < 1 / 16:
        mantissa *= 16
        exponent -= 1
    return bytes([(value < 0) << 7 | exponent]) + int(mantissa * 2**56).to_bytes(
        7, "big"
    )


def _structure(name: str, body: bytes) -> bytes:
    """One GDSII structure: BGNSTR, STRNAME, ``body``, ENDSTR."""
    stamp = struct.pack(">6h", 2026, 12, 9, 0, 0, 0)
    return (
        _record(0x05, 0x02, stamp)
        + _record(0x06, 0x06, name.encode())
        + body
        + _record(0x07, 0x00)
    )


def _write_warning_stream(path: Path, *, endlib: bool = True) -> Path:
    """Write a stream KLayout reads with a warning, and return ``path``.

    ``TOP`` places ``CHILD`` as a 3 x 1 AREF whose column extent, 2000 dbu,
    does not divide into three whole pitches, so the reader splits it into
    subarrays and says so. With ``endlib=False`` the stream stops after
    ``TOP``, so the reader warns and then fails on the missing ENDLIB.
    """
    child_box = (
        _record(0x0D, 0x02, struct.pack(">h", 10))
        + _record(0x0E, 0x02, struct.pack(">h", 0))
        + _record(0x10, 0x03, struct.pack(">10i", 0, 0, 0, 100, 100, 100, 100, 0, 0, 0))
    )
    array = (
        _record(0x12, 0x06, b"CHILD")
        + _record(0x13, 0x02, struct.pack(">2H", 3, 1))
        + _record(0x10, 0x03, struct.pack(">6i", 0, 0, 2000, 0, 0, 0))
    )
    data = (
        _record(0x00, 0x02, struct.pack(">h", 600))
        + _record(0x01, 0x02, struct.pack(">12h", *([2026, 12, 9, 0, 0, 0] * 2)))
        + _record(0x02, 0x06, b"LIB")
        + _record(0x03, 0x05, _real8(0.001) + _real8(1e-9))
        + _structure("CHILD", _record(0x08, 0x00) + child_box + _record(0x11, 0x00))
        + _structure("TOP", _record(0x0B, 0x00) + array + _record(0x11, 0x00))
    )
    if endlib:
        data += _record(0x04, 0x00)
    path.write_bytes(data)
    return path


@pytest.mark.parametrize("verb", ["layers", "cells", "stats"])
def test_json_stdout_is_one_document_when_the_reader_warns(tmp_path, capfd, verb):
    path = _write_warning_stream(tmp_path / "off_grid.gds")

    assert main([verb, str(path), "--format", "json"]) == 0
    captured = capfd.readouterr()
    assert json.loads(captured.out)["schema_version"] == 1
    assert WARNING in captured.err
    assert "Warning:" not in captured.out


def test_clip_json_stdout_is_one_document_when_the_reader_warns(tmp_path, capfd):
    path = _write_warning_stream(tmp_path / "off_grid.gds")
    out_path = tmp_path / "top.gds"

    argv = ["clip", str(path), "--cell", "TOP", "-o", str(out_path), "--format", "json"]
    assert main(argv) == 0
    captured = capfd.readouterr()
    assert json.loads(captured.out)["mode"] == "cell"
    assert WARNING in captured.err
    assert "Warning:" not in captured.out


def test_cut_json_stdout_is_one_document_when_the_reader_warns(tmp_path, capfd):
    path = _write_warning_stream(tmp_path / "off_grid.gds")
    out_path = tmp_path / "cut.gds"

    argv = [
        "cut",
        str(path),
        "--remove-cell",
        "CHILD",
        "--remove-layer",
        "10/0",
        "-o",
        str(out_path),
        "--format",
        "json",
    ]
    assert main(argv) == 0
    captured = capfd.readouterr()
    assert json.loads(captured.out)["removed_total"] == 1
    assert WARNING in captured.err
    assert "Warning:" not in captured.out


def test_rescale_json_stdout_is_one_document_when_the_reader_warns(tmp_path, capfd):
    path = _write_warning_stream(tmp_path / "off_grid.gds")
    out_path = tmp_path / "rescaled.gds"

    argv = [
        "rescale",
        str(path),
        "--dbu",
        "0.001",
        "-o",
        str(out_path),
        "--format",
        "json",
    ]
    assert main(argv) == 0
    captured = capfd.readouterr()
    assert json.loads(captured.out)["factor"] == 1
    assert WARNING in captured.err
    assert "Warning:" not in captured.out


@pytest.mark.parametrize("verb", ["layers", "cells", "stats"])
def test_text_format_carries_the_warning_on_stderr_only(tmp_path, capfd, verb):
    path = _write_warning_stream(tmp_path / "off_grid.gds")

    assert main([verb, str(path)]) == 0
    captured = capfd.readouterr()
    assert captured.out
    assert WARNING in captured.err
    assert "Warning:" not in captured.out


def test_silent_stream_writes_nothing_to_stderr(tmp_path, capfd):
    layout = kdb.Layout()
    layout.create_cell("TOP").shapes(layout.layer(10, 0)).insert(
        kdb.Box(0, 0, 100, 100)
    )
    path = tmp_path / "silent.gds"
    layout.write(str(path))

    assert main(["layers", str(path), "--format", "json"]) == 0
    captured = capfd.readouterr()
    assert captured.err == ""
    assert json.loads(captured.out)["layer_count"] == 1


@pytest.mark.parametrize(
    ("target", "message"),
    [("missing.gds", "file not found: {path}"), (None, "not a file: {path}")],
)
def test_missing_file_and_directory_errors_are_unchanged(tmp_path, target, message):
    path = tmp_path / target if target else tmp_path
    for error_cls in (LayersError, CellsError, StatsError):
        with pytest.raises(error_cls) as excinfo:
            load_layout(str(path), error_cls)
        assert str(excinfo.value) == message.format(path=path)


def test_unreadable_stream_error_is_unchanged(tmp_path, capfd):
    path = tmp_path / "invalid.gds"
    path.write_bytes(b"invalid layout")

    assert main(["layers", str(path), "--format", "json"]) == 1
    captured = capfd.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["command"] == "layers"
    assert error["message"].startswith(f"could not read layout '{path}':")


def test_raising_read_restores_stdout_and_keeps_the_warning_on_stderr(tmp_path, capfd):
    path = _write_warning_stream(tmp_path / "truncated.gds", endlib=False)

    with pytest.raises(LayersError) as excinfo:
        load_layout(str(path), LayersError)
    assert str(excinfo.value).startswith(f"could not read layout '{path}':")
    os.write(1, b"after read\n")
    captured = capfd.readouterr()
    assert captured.out == "after read\n"
    assert WARNING in captured.err


def test_cli_error_after_a_warning_leaves_stdout_empty(tmp_path, capfd):
    path = _write_warning_stream(tmp_path / "truncated.gds", endlib=False)

    assert main(["layers", str(path), "--format", "json"]) == 1
    captured = capfd.readouterr()
    assert captured.out == ""
    assert WARNING in captured.err
    error = json.loads(captured.err[captured.err.index("{") :])["error"]
    assert error["message"].startswith(f"could not read layout '{path}':")


def test_native_stdout_helper_is_a_shared_core_module():
    groups = json.loads((REPO_ROOT / "import-boundaries.json").read_text())["groups"]
    assert "klayout_tools._c_stdout" in groups["shared-core"]["modules"]
    assert "klayout_tools._c_stdout" not in groups["place_and_route"]["modules"]
