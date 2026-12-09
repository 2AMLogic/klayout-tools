"""Direct stream reads must forward KLayout reader warnings to stderr (issue #9534).

``kdb.Layout.read`` and ``LayoutView.load_layout`` write the GDSII reader's
``Warning:`` lines to file descriptor 1. ``load_layout`` forwards them since
issue #9530; the reads here do not go through it, so a stream the reader
warns about put those lines ahead of a verb's ``--format json`` envelope.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import klayout.db as kdb
import klayout.lay as lay
import pytest

from klayout_tools import (
    extract_preflight,
    gen_cap_vpp,
    gen_compose,
    layout_plan_check,
    lvs_runset_label_layers,
    signoff_attest_stream,
)
from klayout_tools._provenance import cell_geometry_digest, layout_geometry_digest
from klayout_tools.cli import main
from klayout_tools.gen_compose_base import GenComposeError
from klayout_tools.place_and_route_pin_connectivity import _Stream
from klayout_tools.render import RenderError
from klayout_tools.render_exclude import load_view_layout
from test_layout_load_stdout_warnings import WARNING, _write_warning_stream

_DECK = SimpleNamespace(
    metals=[(68, 20), (69, 20)], vias=[(68, 44)], metal_labels=[None, None]
)
_DIGEST = "sha256:" + "0" * 64


def _is_digest(value: object) -> bool:
    return isinstance(value, str) and value.startswith("sha256:")


def _loads_through_view(path: Path) -> object:
    view = lay.LayoutView()
    load_view_layout(view, str(path), None, None, None, RenderError)
    return view.cellview(0).layout().top_cell().name


def _loads_through_layout_read(path: Path) -> object:
    view = lay.LayoutView()
    load_view_layout(view, str(path), None, ["CHILD"], None, RenderError)
    return view.cellview(0).layout().top_cell().name


def _loads_stream(path: Path) -> object:
    stream = _Stream(str(path), "TOP", _DECK)
    return stream.layout.cell("TOP").name


def _inspects_gds(path: Path) -> object:
    cells = gen_cap_vpp._inspect_gds(str(path), path.stat().st_mtime_ns, "")
    return sorted(cells)


def _reads_block_cell(path: Path) -> object:
    block = {"gds_path": str(path), "cell_name": "TOP"}
    layout, cell = gen_compose._load_block_cell("b", block)
    return cell.name


def _runs_preflight(path: Path) -> object:
    preflight = extract_preflight.preflight_layout(str(path), "sky130")
    return preflight.top_cell.name


def _runs_stream_checks(path: Path) -> object:
    return [
        check["passed"]
        for check in signoff_attest_stream._stream_checks(str(path), _DIGEST)
    ]


#: ``(id, call, expected)`` -- every direct stream read, called the way its
#: verb calls it. ``expected`` compares what the call returns once its read
#: has succeeded, so a read that fails early cannot pass as a forwarded one.
READS: list[tuple[str, Callable[[Path], object], Callable[[object], bool]]] = [
    (
        "layout_geometry_digest",
        lambda path: layout_geometry_digest(str(path)),
        _is_digest,
    ),
    (
        "cell_geometry_digest",
        lambda path: cell_geometry_digest(str(path), "TOP"),
        _is_digest,
    ),
    (
        "extract_preflight.preflight_layout",
        _runs_preflight,
        lambda name: name == "TOP",
    ),
    (
        "gen_cap_vpp._inspect_gds",
        _inspects_gds,
        lambda names: names == ["CHILD", "TOP"],
    ),
    (
        "gen_compose.read_cell_bbox_um",
        lambda path: gen_compose.read_cell_bbox_um(str(path), "TOP", "block 'b'"),
        lambda box: box["x1"] > box["x0"],
    ),
    ("gen_compose._load_block_cell", _reads_block_cell, lambda name: name == "TOP"),
    (
        "layout_plan_check._load_group_bboxes",
        lambda path: layout_plan_check._load_group_bboxes(str(path), None, []),
        lambda found: found == ("TOP", {}),
    ),
    (
        "lvs_runset_label_layers.layout_text_layers",
        lambda path: lvs_runset_label_layers.layout_text_layers(str(path), None),
        lambda layers: layers == [],
    ),
    (
        "place_and_route_pin_connectivity._Stream",
        _loads_stream,
        lambda name: name == "TOP",
    ),
    ("load_view_layout: view.load_layout", _loads_through_view, lambda n: n == "TOP"),
    ("load_view_layout: layout.read", _loads_through_layout_read, lambda n: n == "TOP"),
    (
        "signoff_attest_stream._stream_checks",
        _runs_stream_checks,
        lambda passed: passed == [True, True, True],
    ),
]


def _after_read(capfd) -> tuple[str, str]:
    """Capture around a read, with a line written to fd 1 afterwards: it
    lands on stdout only if the read restored the descriptor."""
    os.write(1, b"after read\n")
    return capfd.readouterr()


@pytest.mark.parametrize(("_id", "call", "expected"), READS, ids=[r[0] for r in READS])
def test_direct_read_keeps_reader_warnings_off_stdout(
    tmp_path, capfd, _id, call, expected
):
    path = _write_warning_stream(tmp_path / "off_grid.gds")

    assert expected(call(path))
    captured = _after_read(capfd)
    assert captured.out == "after read\n"
    assert WARNING in captured.err


@pytest.mark.parametrize("extra", [[], ["--format", "json"]], ids=["text", "json"])
def test_stats_geometry_digest_stdout_is_the_report_only(tmp_path, capfd, extra):
    path = _write_warning_stream(tmp_path / "off_grid.gds")

    assert main(["stats", str(path), "--geometry-digest", *extra]) == 0
    captured = capfd.readouterr()
    if extra:
        assert json.loads(captured.out)["geometry_digest"].startswith("sha256:")
    else:
        assert "geometry_digest: sha256:" in captured.out
        assert f"file: {path}" in captured.out
    assert WARNING in captured.err
    assert "Warning:" not in captured.out


def test_cell_hash_json_stdout_is_one_document(tmp_path, capfd):
    path = _write_warning_stream(tmp_path / "off_grid.gds")

    argv = ["cell-hash", str(path), "--cell", "TOP", "--format", "json"]
    assert main(argv) == 0
    captured = capfd.readouterr()
    assert json.loads(captured.out)["cell_hash"].startswith("sha256:")
    assert WARNING in captured.err
    assert "Warning:" not in captured.out


@pytest.mark.parametrize("exclude", [None, ["CHILD"]], ids=["view", "layout-read"])
def test_render_json_stdout_is_one_document(tmp_path, capfd, exclude):
    path = _write_warning_stream(tmp_path / "off_grid.gds")

    argv = ["render", str(path), "-o", str(tmp_path / "out"), "--format", "json"]
    assert main([*argv, *(["--exclude-cells", *exclude] if exclude else [])]) == 0
    captured = capfd.readouterr()
    assert json.loads(captured.out)["file"] == str(path)
    assert WARNING in captured.err
    assert "Warning:" not in captured.out


def test_swallowed_read_failure_leaves_the_warning_on_stderr(tmp_path, capfd):
    path = _write_warning_stream(tmp_path / "truncated.gds", endlib=False)

    assert layout_geometry_digest(str(path)) is None
    captured = _after_read(capfd)
    assert captured.out == "after read\n"
    assert WARNING in captured.err


def test_raising_read_leaves_the_warning_on_stderr(tmp_path, capfd):
    path = _write_warning_stream(tmp_path / "truncated.gds", endlib=False)

    with pytest.raises(GenComposeError, match="could not read cell.gds_path"):
        gen_compose.read_cell_bbox_um(str(path), "TOP", "block 'b'")
    captured = _after_read(capfd)
    assert captured.out == "after read\n"
    assert WARNING in captured.err


def test_unreadable_stream_attestation_fails_its_checks(tmp_path, capfd):
    path = _write_warning_stream(tmp_path / "truncated.gds", endlib=False)

    assert _runs_stream_checks(path) == [False, False, False]
    captured = _after_read(capfd)
    assert captured.out == "after read\n"
    assert WARNING in captured.err


def test_silent_stream_writes_nothing_to_stderr(tmp_path, capfd):
    layout = kdb.Layout()
    layout.create_cell("TOP").shapes(layout.layer(10, 0)).insert(
        kdb.Box(0, 0, 100, 100)
    )
    path = tmp_path / "silent.gds"
    layout.write(str(path))

    for argv in (
        ["stats", str(path), "--geometry-digest", "--format", "json"],
        ["cell-hash", str(path), "--cell", "TOP", "--format", "json"],
    ):
        assert main(argv) == 0
        captured = capfd.readouterr()
        assert captured.err == ""
        assert json.loads(captured.out)["schema_version"] == 1
