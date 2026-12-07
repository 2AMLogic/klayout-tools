"""``klt render --overview-only`` (issue #9380).

A release pipeline that wants a single composite should not pay for -- or
publish -- one PNG per layer. The flag writes ``overview.png`` alone and
keeps the report: every layer is still listed with its stream shape count,
each ``rendered: false, path: null``.

The layout, palette and pixel probes are shared with ``test_render_lyp.py``
through ``helpers/render_fixtures.py``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

import klayout_tools.render as render_module
from helpers.render_fixtures import (
    MAGENTA,
    by_pair,
    ink,
    png_rows,
    styled,
    write_layout,
    write_palette,
)
from klayout_tools.cli import main
from klayout_tools.render import RenderError, render_report

_WITH_SHAPES = {(1, 0), (2, 0), (3, 0), (4, 0), (6, 0)}


def test_overview_only_writes_the_same_overview_and_nothing_else(tmp_path, monkeypatch):
    """Exactly one image capture: the overview a full render writes, byte for
    byte, with no per-layer PNG and a report that still lists every layer."""
    path = write_layout(tmp_path)
    captures: list[str] = []
    real = render_module._save_image

    def counting_save(view, image, width, height, subject):
        captures.append(image)
        real(view, image, width, height, subject)

    monkeypatch.setattr(render_module, "_save_image", counting_save)

    full = styled(tmp_path, path, "full")
    only = styled(tmp_path, path, "only", overview_only=True)

    assert [Path(p).relative_to(tmp_path).as_posix() for p in captures] == [
        "full/overview.png",
        "full/1_0.png",
        "full/2_0.png",
        "full/6_0.png",
        "only/overview.png",
    ]
    assert os.listdir(tmp_path / "only") == ["overview.png"]
    assert Path(only["overview"]).read_bytes() == Path(full["overview"]).read_bytes()
    assert only["rendered_count"] == 0
    assert only["layer_count"] == full["layer_count"] == 6
    assert [(e["layer"], e["shapes"]) for e in only["layers"]] == [
        (e["layer"], e["shapes"]) for e in full["layers"]
    ]
    assert all(e["rendered"] is False and e["path"] is None for e in only["layers"])
    varying = {"output_dir", "overview", "rendered_count", "layers"}
    assert {k: v for k, v in only.items() if k not in varying} == {
        k: v for k, v in full.items() if k not in varying
    }


def test_overview_only_without_a_palette_keeps_the_default_overview(tmp_path):
    """Without ``--lyp`` the one overview is the one a full render writes."""
    path = write_layout(tmp_path)
    full = render_report(str(path), output_dir=str(tmp_path / "full"))
    only = render_report(
        str(path), output_dir=str(tmp_path / "only"), overview_only=True
    )

    assert os.listdir(tmp_path / "only") == ["overview.png"]
    assert Path(only["overview"]).read_bytes() == Path(full["overview"]).read_bytes()
    assert (full["rendered_count"], only["rendered_count"]) == (5, 0)
    assert only["layer_count"] == 6


def test_overview_only_composes_with_lyp_layers_and_bbox(tmp_path):
    """A 6 x 2 um crop at 100 px/um over layers 2/0, 3/0 and 4/0, selecting
    the shown and the hidden member of the visible group: only the shown one
    is drawn, and the overview is still the only image."""
    path = write_layout(tmp_path)
    window = (1.5, -0.5, 7.5, 1.5)

    report = styled(
        tmp_path,
        path,
        "out",
        overview_only=True,
        layers=[(2, 0), (4, 0)],
        bbox=window,
        width=600,
        height=200,
    )
    rows = png_rows(Path(report["overview"]))
    shown, unselected, hidden = (ink(rows, x, 100) for x in (100, 300, 500))

    assert os.listdir(tmp_path / "out") == ["overview.png"]
    assert report["requested_layers"] == [[2, 0], [4, 0]]
    assert report["requested_bbox"] == {
        "left": 1.5,
        "bottom": -0.5,
        "right": 7.5,
        "top": 1.5,
    }
    assert report["actual_extent"] == pytest.approx(report["requested_bbox"])
    assert report["rendered_count"] == 0
    assert set(shown) == {MAGENTA}
    assert unselected == {} and hidden == {}


def test_overview_only_rerender_clears_stale_layer_pngs(tmp_path):
    """A directory that held a full render keeps only its overview and the
    files the renderer does not own once it is re-rendered overview-only."""
    path = write_layout(tmp_path)
    report = styled(tmp_path, path, "out")
    out = tmp_path / "out"
    (out / "999_999.png").write_bytes(b"stale")
    (out / "keepme.txt").write_text("do not touch")

    again = styled(tmp_path, path, "out", overview_only=True)

    assert sorted(os.listdir(out)) == ["keepme.txt", "overview.png"]
    assert (out / "keepme.txt").read_text() == "do not touch"
    assert Path(again["overview"]) == Path(report["overview"])
    assert again["rendered_count"] == 0


def test_cli_overview_only_flag_reports_json(tmp_path, capsys):
    """``-o`` keeps its meaning (the overview's directory), and the report
    lists the full inventory with its shape counts and nothing rendered."""
    path, lyp = write_layout(tmp_path), write_palette(tmp_path)
    out = tmp_path / "out"

    assert (
        main(
            [
                "render",
                str(path),
                "-o",
                str(out),
                "--lyp",
                str(lyp),
                "--overview-only",
                "--format",
                "json",
            ]
        )
        == 0
    )
    data = json.loads(capsys.readouterr().out)

    assert os.listdir(out) == ["overview.png"]
    assert data["overview"] == str(out / "overview.png")
    assert data["output_dir"] == str(out)
    assert data["layer_count"] == 6 and data["rendered_count"] == 0
    assert all(e["rendered"] is False and e["path"] is None for e in data["layers"])
    assert {
        p for p, e in by_pair(data["layers"]).items() if e["shapes"]
    } == _WITH_SHAPES


def test_cli_overview_only_keeps_the_text_table(tmp_path, capsys):
    path = write_layout(tmp_path)
    out = tmp_path / "out"

    assert main(["render", str(path), "-o", str(out), "--overview-only"]) == 0
    text = capsys.readouterr().out

    assert os.listdir(out) == ["overview.png"]
    assert "layers: 6" in text and "rendered: 0" in text


def test_overview_only_does_not_mask_palette_errors(tmp_path):
    """A bad palette is still a path-specific error, never a silent unstyled
    overview."""
    path = write_layout(tmp_path)
    missing = tmp_path / "nope.lyp"

    with pytest.raises(RenderError, match="layer properties file not found"):
        styled(tmp_path, path, "out", lyp=missing, overview_only=True)
    assert not (tmp_path / "out").exists()
