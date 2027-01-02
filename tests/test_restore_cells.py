"""Record-level preservation on a real DEF + GDS merge (issue #12614)."""

from __future__ import annotations

import json
import os
import stat
import struct
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.stream_reader_warnings import _boundary, _real8, _record
from klayout_tools import restore_cells
from klayout_tools.cli import main
from klayout_tools.place_and_route import _merge_def_to_gds
from klayout_tools.restore_cells import RestoreCellsError, run_restore_cells
from test_place_and_route import (
    _fake_pdk_info,
    _write_matching_cell_gds,
    _write_tiny_cell_lef,
    _write_tiny_def_with_macro,
    _write_tiny_macro_lef,
    _write_tiny_tech_lef,
)


def _structure(name: str, body: bytes, *, merged: bool = False) -> bytes:
    # The merge zeroes timestamps. Keep both source dates non-zero to
    # distinguish copying the whole structure from copying only the elements.
    stamp = bytes(24) if merged else struct.pack(">6h", 2026, 12, 9, 0, 0, 0) * 2
    return _record(5, 2, stamp) + _record(6, 6, name.encode()) + body + _record(7, 0)


def _sref(name: str, offset: int) -> bytes:
    return (
        _record(0x0A, 0)
        + _record(0x12, 6, name.encode())
        + _record(0x10, 3, struct.pack(">2i", offset, offset))
        + _record(0x11, 0)
    )


def _metal(bottom: int = 40) -> bytes:
    xy = struct.pack(">10i", 80, bottom, 80, 360, 320, 360, 320, bottom, 80, bottom)
    return (
        _record(0x08, 0)
        + _record(0x0D, 2, struct.pack(">h", 22))
        + _record(0x0E, 2, bytes(2))
        + _record(0x10, 3, xy)
        + _record(0x11, 0)
    )


_HEADER = (
    _record(0, 2, struct.pack(">h", 600))
    + _record(1, 2, bytes(24))
    + _record(2, 6, b"ORIGINAL")
    + _record(3, 5, _real8(0.001) + _real8(1e-9))
)
_ENDLIB = _record(4, 0)
_VIA = _structure("VIA", _boundary(21, 200, 200))
_CHILD = _structure("CHILD", _sref("VIA", 0))
_INDIRECT = _sref("CHILD", 100)
_DIRECT = _sref("VIA", 100)
_MACRO = _structure("MACRO", _metal() + _INDIRECT + _DIRECT)
_SOURCE = _HEADER + _VIA + _CHILD + _MACRO + _ENDLIB


def _merge(tmp_path: Path, source: Path, merged: Path) -> None:
    tech, cells, macro = (tmp_path / s for s in ("tech.tlef", "cells.lef", "macro.lef"))
    std, design = tmp_path / "std.gds", tmp_path / "design.def"
    _write_tiny_tech_lef(tech)
    _write_tiny_cell_lef(cells, "STD")
    _write_matching_cell_gds(std, "STD")
    _write_tiny_macro_lef(macro, "MACRO", (5.0, 5.0))
    _write_tiny_def_with_macro(
        design, design_name="TOP", cell_name="STD", macro_cell_name="MACRO"
    )
    _merge_def_to_gds(
        def_path=str(design),
        tech_lef=str(tech),
        cell_lef=str(cells),
        cell_gds=str(std),
        pdk_info=_fake_pdk_info(tmp_path),
        cell_library="sky130_fd_sc_hd",
        hdl_toplevel="TOP",
        macros=[{"cell_name": "MACRO", "lef": str(macro), "gds": str(source)}],
        out_path=str(merged),
    )


def _argv(merged: Path, source: Path, out: Path) -> list[str]:
    return [
        "restore-cells",
        str(merged),
        "--source",
        str(source),
        "--cell",
        "MACRO",
        "--cell",
        "CHILD",
        "-o",
        str(out),
    ]


def test_restore_after_def_merge(tmp_path, capsys):
    source, merged, out = (tmp_path / s for s in ("macro.gds", "merged.gds", "out.gds"))
    source.write_bytes(_SOURCE)
    _merge(tmp_path, source, merged)
    ordinary = merged.read_bytes()
    macro = _structure("MACRO", _DIRECT + _INDIRECT + _metal(), merged=True)
    child = _structure("CHILD", _sref("VIA", 0), merged=True)
    assert ordinary.count(macro) == ordinary.count(child) == 1
    assert _structure("VIA", _boundary(21, 200, 200), merged=True) in ordinary
    expected = ordinary.replace(macro, _MACRO).replace(child, _CHILD)

    args = _argv(merged, source, out)
    capsys.readouterr()
    assert main([*args, "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "schema_version": 1,
        "file": str(merged),
        "source": str(source),
        "output": str(out),
        "cells": ["MACRO", "CHILD"],
    }
    assert out.read_bytes() == expected
    before, after = kdb.Layout(), kdb.Layout()
    before.read(str(merged))
    after.read(str(out))
    assert kdb.LayoutDiff().compare(before, after, 0, 0)
    assert main(args) == 0
    assert str(out) in capsys.readouterr().out
    assert out.read_bytes() == expected
    assert merged.read_bytes() == ordinary
    assert source.read_bytes() == _SOURCE


@pytest.mark.parametrize(
    ("original", "changed", "error"),
    [
        (_MACRO, b"", "missing cells"),
        (_MACRO, _MACRO * 2, "ambiguous cell"),
        (_real8(1e-9), _real8(2e-9), "database units"),
        (_metal(), _metal(41), "shape"),
        # Removing just the direct placement leaves the same flat via footprint.
        (_DIRECT, b"", "reference"),
        (_DIRECT, _DIRECT * 2, "reference"),
        (_DIRECT, _INDIRECT, "reference"),
        (_DIRECT, _sref("VIA", 101), "reference"),
        (_sref("VIA", 0), _sref("VIA", 1), "reference"),
    ],
)
@pytest.mark.parametrize("side", ["merged", "source"])
def test_refuse_unsafe_replacement(tmp_path, capsys, original, changed, error, side):
    merged, source, out = (
        tmp_path / s for s in ("merged.gds", "source.gds", "out.gds")
    )
    damaged = _SOURCE.replace(original, changed)
    merged.write_bytes(damaged if side == "merged" else _SOURCE)
    source.write_bytes(damaged if side == "source" else _SOURCE)
    out.write_bytes(b"previous result")
    untouched = {p: p.read_bytes() for p in tmp_path.iterdir()}
    assert main([*_argv(merged, source, out), "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert not captured.out
    failure = json.loads(captured.err)["error"]
    assert failure["command"] == "restore-cells"
    assert error in failure["message"]
    assert {p: p.read_bytes() for p in tmp_path.iterdir()} == untouched


def test_layout_diff_alone_loses_half_dbu_path_end(tmp_path):
    def path_file(path, style):
        body = (
            _record(9, 0)
            + _record(13, 2, struct.pack(">h", 21))
            + _record(14, 2, bytes(2))
            + _record(33, 2, struct.pack(">h", style))
            + _record(15, 3, struct.pack(">i", 1))
            + _record(16, 3, struct.pack(">4i", 0, 0, 10, 0))
            + _record(17, 0)
        )
        path.write_bytes(_HEADER + _structure("WIRE", body) + _ENDLIB)
        return str(path)

    merged = path_file(tmp_path / "merged.gds", 0)
    source = path_file(tmp_path / "source.gds", 2)
    out = tmp_path / "out.gds"
    with pytest.raises(RestoreCellsError, match="WIRE"):
        run_restore_cells(merged, source, str(out), cells=["WIRE"])
    assert not out.exists()


def test_whole_layout_check_gates_publication(tmp_path, monkeypatch):
    """An unrelated second top lost in staging must still fail the check."""
    merged = tmp_path / "merged.gds"
    source = tmp_path / "source.gds"
    out = tmp_path / "out.gds"
    unrelated = _structure("OTHER", _boundary(50, 200, 200))
    merged.write_bytes(_SOURCE.replace(_ENDLIB, unrelated + _ENDLIB))
    source.write_bytes(_SOURCE)
    splice = restore_cells._splice

    def lose_top(base, original, cells, staged):
        splice(base, original, cells, staged)
        path = Path(staged)
        path.write_bytes(path.read_bytes().replace(unrelated, b""))

    monkeypatch.setattr(restore_cells, "_splice", lose_top)
    with pytest.raises(RestoreCellsError, match="zero-tolerance"):
        run_restore_cells(str(merged), str(source), str(out), cells=["MACRO"])
    assert not out.exists()


@pytest.mark.parametrize("target", ["source", "merged", "symlink", "hardlink"])
def test_refuse_output_aliases(tmp_path, target):
    merged = tmp_path / "merged.gds"
    source = tmp_path / "source.gds"
    source.write_bytes(_SOURCE)
    merged.write_bytes(_SOURCE + bytes(32))
    out = tmp_path / f"{target}.gds"
    if target == "symlink":
        out.symlink_to(source)
    elif target == "hardlink":
        out.hardlink_to(merged)
    with pytest.raises(RestoreCellsError, match="--output must differ"):
        run_restore_cells(str(merged), str(source), str(out), cells=["MACRO"])
    assert source.read_bytes() == _SOURCE
    assert merged.read_bytes() == _SOURCE + bytes(32)


@pytest.fixture
def output_paths(tmp_path):
    merged, source, out = (
        tmp_path / s for s in ("merged.gds", "source.gds", "out.gds")
    )
    merged.write_bytes(_SOURCE)
    source.write_bytes(_SOURCE)
    out.write_bytes(b"previous result")
    return merged, source, out


@pytest.mark.parametrize("via_link", [False, True])
def test_invalid_output_parent_cannot_be_normalized_away(
    output_paths, capsys, via_link
):
    merged, source, out = output_paths
    requested = out.parent / "missing" / ".." / out.name
    if via_link:
        requested = out.with_name("link.gds")
        requested.symlink_to("missing/../out.gds")
    assert main([*_argv(merged, source, requested), "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert not captured.out
    assert str(requested) in json.loads(captured.err)["error"]["message"]
    assert out.read_bytes() == b"previous result"
    assert not requested.exists()
    assert requested.is_symlink() == via_link


def test_read_only_output_is_not_replaced(output_paths, capsys):
    merged, source, out = output_paths
    out.chmod(0o444)
    try:
        if os.access(out, os.W_OK):
            pytest.skip("this account can write a read-only file")
        assert main([*_argv(merged, source, out), "--format", "json"]) == 1
        captured = capsys.readouterr()
        assert not captured.out
        assert str(out) in json.loads(captured.err)["error"]["message"]
        assert out.read_bytes() == b"previous result"
    finally:
        out.chmod(0o600)


def test_write_access_check_does_not_truncate_output(output_paths, monkeypatch):
    merged, source, out = output_paths

    def fail_replace(staged, destination):
        assert Path(destination) == out
        raise OSError("rename refused")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(RestoreCellsError, match="rename refused"):
        run_restore_cells(str(merged), str(source), str(out), cells=["MACRO"])
    assert out.read_bytes() == b"previous result"


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes and umask")
@pytest.mark.parametrize(("mode", "mask"), [(0o600, 0o022), (0o640, 0o077)])
def test_replacement_preserves_output_permissions(output_paths, mode, mask):
    merged, source, out = output_paths
    out.chmod(mode)
    link = out.with_name("link.gds")
    link.symlink_to(out.name)
    previous = os.umask(mask)
    try:
        assert main(_argv(merged, source, link)) == 0
    finally:
        os.umask(previous)
    assert link.is_symlink()
    assert out.read_bytes() == _SOURCE
    assert stat.S_IMODE(out.stat().st_mode) == mode


def test_valid_link_to_a_new_output(output_paths):
    merged, source, out = output_paths
    link = out.with_name("link.gds")
    link.symlink_to("new.gds")
    assert main(_argv(merged, source, link)) == 0
    assert link.is_symlink()
    assert link.read_bytes() == _SOURCE


def test_retargeted_link_does_not_publish_to_either_file(output_paths, monkeypatch):
    merged, source, out = output_paths
    link = out.with_name("link.gds")
    link.symlink_to(out.name)
    other = out.with_name("other.gds")
    splice = restore_cells._splice

    def retarget(*args):
        splice(*args)
        link.unlink()
        link.symlink_to(other.name)

    monkeypatch.setattr(restore_cells, "_splice", retarget)
    with pytest.raises(RestoreCellsError, match="--output changed"):
        run_restore_cells(str(merged), str(source), str(link), cells=["MACRO"])
    assert out.read_bytes() == b"previous result"
    assert not other.exists()
    assert not list(out.parent.glob(".klt-restore-*"))


@pytest.mark.parametrize(
    ("damaged", "message"),
    [
        (b"not GDS", "uncompressed GDSII"),
        (_SOURCE[:-4] + bytes(4), "invalid GDSII record"),
        (_SOURCE[:-4], "missing ENDLIB"),
        (_SOURCE + _SOURCE, "trailing data"),
        (_SOURCE.replace(_HEADER[-20:], b""), "missing UNITS"),
        (_SOURCE.replace(_HEADER, _HEADER + _HEADER[-20:]), "invalid UNITS"),
        (_SOURCE.replace(_real8(1e-9), bytes(8)), "invalid database unit"),
        (_SOURCE.replace(_MACRO[:28], b""), "missing BGNSTR"),
        (_SOURCE.replace(_record(6, 6, b"MACRO"), b""), "missing STRNAME"),
        (_SOURCE.replace(b"MACRO", b"MAC\0O"), "invalid STRNAME"),
        (_SOURCE.replace(_record(7, 0), b""), "missing ENDSTR"),
    ],
)
def test_reject_malformed_source(tmp_path, damaged, message):
    source = tmp_path / "source.gds"
    merged = tmp_path / "merged.gds"
    out = tmp_path / "out.gds"
    source.write_bytes(damaged)
    merged.write_bytes(_SOURCE)
    with pytest.raises(RestoreCellsError, match=message):
        run_restore_cells(str(merged), str(source), str(out), cells=["MACRO"])
    assert not out.exists()


def test_selection_is_explicit_and_preserves_padding(tmp_path):
    source = tmp_path / "source.gds"
    merged = tmp_path / "merged.gds"
    out = tmp_path / "out.gds"
    macro = _structure("MACRO", _DIRECT + _INDIRECT + _metal(), merged=True)
    ordinary = _SOURCE.replace(_MACRO, macro) + bytes(100)
    merged.write_bytes(ordinary)
    # The source need not include unselected definitions, even descendants.
    source.write_bytes(_HEADER + _MACRO + _ENDLIB)
    report = run_restore_cells(
        str(merged), str(source), str(out), cells=["MACRO", "MACRO"]
    )
    assert report["cells"] == ["MACRO"]
    assert out.read_bytes() == _SOURCE + bytes(100)


def test_invalid_arguments_and_output_failure(tmp_path):
    source = tmp_path / "source.gds"
    merged = tmp_path / "merged.gds"
    out = tmp_path / "out.gds"
    source.write_bytes(_SOURCE)
    args = str(merged), str(source)
    with pytest.raises(RestoreCellsError, match="--cell"):
        run_restore_cells(*args, str(out), cells=[" "])
    with pytest.raises(RestoreCellsError, match="regular GDSII file"):
        run_restore_cells(*args, str(out), cells=["MACRO"])
    merged.write_bytes(_SOURCE)
    with pytest.raises(RestoreCellsError, match="uncompressed GDSII"):
        run_restore_cells(*args, str(out) + ".gz", cells=["MACRO"])
    with pytest.raises(RestoreCellsError, match="cannot restore"):
        run_restore_cells(*args, str(tmp_path / "absent" / "out.gds"), cells=["MACRO"])
    out.mkdir()
    with pytest.raises(RestoreCellsError, match="regular file"):
        run_restore_cells(*args, str(out), cells=["MACRO"])
    assert out.is_dir()
