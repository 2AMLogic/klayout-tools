"""``klt render --lyp`` (issue #9380).

The shared palette (``helpers/render_fixtures.py``) covers every visibility
case the option has to preserve: a plain visible layer, a visible group with
one shown and one hidden member, a hidden group, and a stream layer the
palette does not mention.

Pixel assertions compare only against KLayout's own solid fills: ``I0`` is
opaque, so a patch is exactly the palette color, while the stippled member
must leave canvas white between its dots. Frame colors and transparency are
asserted on the loaded node properties, where they are unambiguous.
"""

from __future__ import annotations

import json
import os
import re
from collections import Counter
from pathlib import Path

import klayout.db as kdb
import klayout.lay as lay
import pytest

from helpers.render_fixtures import (
    BLUE,
    DARK_RED,
    HEAD,
    MAGENTA,
    RED,
    SIZE,
    TAIL,
    by_pair,
    ink,
    palette_entry,
    patch,
    png_rows,
    styled,
    write_layout,
    write_palette,
)
from klayout_tools.cli import main
from klayout_tools.render import RenderError, render_report
from klayout_tools.render_palette import index_layer_nodes


def _palette_view(tmp_path: Path) -> lay.LayoutView:
    """The shared layout shown under the shared palette, defaults added."""
    view = lay.LayoutView()
    view.load_layout(str(write_layout(tmp_path)), False)
    view.load_layer_props(str(write_palette(tmp_path)))
    view.add_missing_layers()
    return view


def _effective_visibility(view: lay.LayoutView) -> dict[str, bool]:
    """Node name -> whether the view shows it (own flag and every group)."""
    effective = {}
    it = view.begin_layers()
    while not it.at_end():
        node = it.current()
        effective[node.name] = node.visible
        it.next()
    return effective


def test_index_records_palette_properties_and_effective_visibility(tmp_path):
    """Every drawable node carries its palette properties, and ``shown`` is
    the node's own visibility flag folded with every group above it: the
    member of the hidden group and the hidden member of the visible group
    are not shown, the plain layer and the two default nodes (the declared
    but empty (5, 0), and (6, 0) which the palette never mentions) are.
    Groups themselves are left out of the index."""
    view = _palette_view(tmp_path)

    nodes = index_layer_nodes(view, None)

    assert {pair: [s.shown for s in group] for pair, group in nodes.items()} == {
        (1, 0): [True],
        (2, 0): [True],
        (3, 0): [False],
        (4, 0): [False],
        (5, 0): [True],
        (6, 0): [True],
    }
    assert all(not s.node.has_children() for group in nodes.values() for s in group)
    own = nodes[(1, 0)][0].node.dup()
    assert own.name == "one"
    assert own.fill_color & 0xFFFFFF == 0xFF0000
    assert own.frame_color & 0xFFFFFF == 0x800000
    member = nodes[(2, 0)][0].node.dup()
    assert member.name == "shown child"
    assert member.fill_color & 0xFFFFFF == 0xFF00FF
    assert member.frame_color & 0xFFFFFF == 0x800080
    assert member.dither_pattern == 5
    assert member.transparent is True
    assert nodes[(6, 0)][0].node.name == ""
    view.destroy()


def test_selection_keeps_groups_and_never_widens_the_palette(tmp_path):
    """Selecting a shown and a hidden member of one group hides neither the
    group nor the shown member, does not switch the hidden one on, and hides
    everything that was not selected -- the unnamed default nodes included."""
    view = _palette_view(tmp_path)

    nodes = index_layer_nodes(view, {(2, 0), (4, 0)})

    assert [(s.shown, s.node.visible) for s in nodes[(2, 0)]] == [(True, True)]
    assert [(s.shown, s.node.visible) for s in nodes[(4, 0)]] == [(False, False)]
    assert _effective_visibility(view) == {
        "one": False,
        "visible group": True,
        "shown child": True,
        "hidden child": False,
        "hidden group": False,
        "in hidden group": False,
        "": False,
    }
    view.destroy()


def test_overview_respects_palette_colors_and_visibility(tmp_path):
    """Plain red layer: solid red inside a dark-red frame outline. Stippled
    member of the visible group: magenta dots over canvas white. Hidden
    member and hidden-group member: nothing. Layer absent from the palette:
    KLayout's default style."""
    path = write_layout(tmp_path)

    report = styled(tmp_path, path, "out")
    rows = png_rows(Path(report["overview"]))
    plain, shown, hidden_group, hidden_member, default = (
        patch(layer) for layer in (1, 2, 3, 4, 6)
    )

    assert ink(rows, plain) == Counter({RED: 400})
    assert sum(rows[50][x] == DARK_RED for x in range(20, 80)) == 2
    assert set(ink(rows, shown)) == {MAGENTA}
    assert 0 < ink(rows, shown).total() < 400
    assert ink(rows, hidden_group) == {}
    assert ink(rows, hidden_member) == {}
    assert ink(rows, default) != {}


def _write_stack(tmp_path: Path, blue: kdb.Box) -> tuple[Path, str]:
    """A red square on (1, 0) under ``blue`` on (2, 0), and the palette entry
    that draws the red one."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    top.shapes(layout.layer(1, 0)).insert(kdb.Box(0, 0, 1000, 1000))
    top.shapes(layout.layer(2, 0)).insert(blue)
    path = tmp_path / "stack.gds"
    layout.write(str(path))
    return path, palette_entry("red", "1/0@1", "#ff0000")


def test_palette_draw_order_decides_what_is_on_top(tmp_path):
    """The palette's last entry is drawn over the earlier one."""
    path, red = _write_stack(tmp_path, kdb.Box(0, 0, 1000, 1000))
    blue = palette_entry("blue", "2/0@1", "#0000ff")

    for name, (first, last, on_top) in {
        "red_on_top": (blue, red, RED),
        "blue_on_top": (red, blue, BLUE),
    }.items():
        lyp = write_palette(tmp_path, HEAD + first + last + TAIL, f"{name}.lyp")
        report = styled(tmp_path, path, name, lyp=lyp)
        assert ink(png_rows(Path(report["overview"])), 50) == Counter({on_top: 400})


def test_palette_transparency_blends_the_overlap(tmp_path):
    """An opaque layer covers what is under it; a transparent one composites
    with it, so the overlap is neither of the two palette colors."""
    path, red = _write_stack(tmp_path, kdb.Box(500, 0, 1500, 1000))
    window = (-0.5, -0.5, 2.5, 1.5)

    for transparent in (False, True):
        name = f"transparent_{transparent}"
        blue = palette_entry("blue", "2/0@1", "#0000ff", transparent=transparent)
        lyp = write_palette(tmp_path, HEAD + red + blue + TAIL, f"{name}.lyp")
        report = styled(
            tmp_path, path, name, lyp=lyp, bbox=window, width=600, height=400
        )
        rows = png_rows(Path(report["overview"]))
        red_only, overlap, blue_only = (ink(rows, x, 200) for x in (150, 250, 350))

        assert red_only == Counter({RED: 400}) and blue_only == Counter({BLUE: 400})
        if transparent:
            assert overlap.total() == 400 and not ({RED, BLUE} & set(overlap))
        else:
            assert overlap == Counter({BLUE: 400})


def test_hidden_layers_are_skipped_for_per_layer_pngs(tmp_path):
    """A layer the palette hides gets no per-layer PNG but keeps its stream
    shape count; a shown member of a visible group renders on its own, in
    its color, with nothing else in the frame."""
    path = write_layout(tmp_path)

    report = styled(tmp_path, path, "out")
    by = by_pair(report["layers"])

    assert report["rendered_count"] == 3
    for pair in ((3, 0), (4, 0)):
        assert by[pair]["shapes"] == 1
        assert by[pair]["rendered"] is False
        assert by[pair]["path"] is None
        assert not (tmp_path / "out" / f"{pair[0]}_0.png").exists()
    assert by[(5, 0)]["shapes"] == 0
    member = png_rows(Path(by[(2, 0)]["path"]))
    assert set(ink(member, patch(2))) == {MAGENTA}
    assert ink(member, patch(1)) == {} and ink(member, patch(4)) == {}


def test_layers_narrows_the_palette_without_widening_it(tmp_path):
    """A shown and a hidden member selected together: the shown one is drawn
    (its group stays visible), the hidden one stays out of every image."""
    path = write_layout(tmp_path)

    report = styled(tmp_path, path, "out", layers=[(2, 0), (4, 0)])
    rows = png_rows(Path(report["overview"]))
    by = by_pair(report["layers"])

    assert set(ink(rows, patch(2))) == {MAGENTA}
    for layer in (1, 3, 4, 6):
        assert ink(rows, patch(layer)) == {}
    assert report["requested_layers"] == [[2, 0], [4, 0]]
    assert report["rendered_count"] == 1
    assert by[(4, 0)]["shapes"] == 1
    assert by[(4, 0)]["rendered"] is False and by[(4, 0)]["path"] is None
    assert Path(by[(2, 0)]["path"]).is_file()


def test_cli_lyp_flag_applies_the_palette(tmp_path, capsys):
    """``--lyp`` changes what is drawn, never the report's shape: its fields
    and per-layer fields are exactly those of a run without the flag."""
    path, lyp = write_layout(tmp_path), write_palette(tmp_path)
    argv = ["render", str(path), "-o", str(tmp_path / "out"), "--format", "json"]

    assert main([*argv, "--lyp", str(lyp)]) == 0
    data = json.loads(capsys.readouterr().out)
    assert main(argv) == 0
    default = json.loads(capsys.readouterr().out)

    assert data["rendered_count"] == 3 and default["rendered_count"] == 5
    assert {p for p, e in by_pair(data["layers"]).items() if e["rendered"]} == {
        (1, 0),
        (2, 0),
        (6, 0),
    }
    assert set(data) == set(default)
    assert all(set(e) == set(default["layers"][0]) for e in data["layers"])


def test_omitting_the_new_options_keeps_the_report_and_the_overview(tmp_path):
    """Passing the defaults explicitly is the same call: same report (the
    per-layer ``path``s differ only by output directory) and a byte-identical
    overview."""
    path = write_layout(tmp_path)
    defaults = render_report(str(path), output_dir=str(tmp_path / "a"), **SIZE)
    explicit = render_report(
        str(path),
        output_dir=str(tmp_path / "b"),
        lyp=None,
        overview_only=False,
        **SIZE,
    )

    strip = {"output_dir", "overview", "layers"}
    assert {k: v for k, v in defaults.items() if k not in strip} == {
        k: v for k, v in explicit.items() if k not in strip
    }
    assert [
        {k: v for k, v in e.items() if k != "path"} for e in defaults["layers"]
    ] == [{k: v for k, v in e.items() if k != "path"} for e in explicit["layers"]]
    assert (
        Path(defaults["overview"]).read_bytes()
        == Path(explicit["overview"]).read_bytes()
    )
    assert defaults["rendered_count"] == 5


def test_unusable_palette_path_raises_before_writing(tmp_path):
    """A missing palette, a directory, or an unreadable file is a
    path-specific error raised before the output directory is created."""
    path = write_layout(tmp_path)
    directory = tmp_path / "dir.lyp"
    directory.mkdir()
    locked = write_palette(tmp_path)
    locked.chmod(0)

    cases = [(tmp_path / "nope.lyp", "not found"), (directory, "is not a file")]
    if not os.access(locked, os.R_OK):
        cases.append((locked, "is not readable"))
    for lyp, reason in cases:
        out = tmp_path / "out"
        with pytest.raises(RenderError, match=f"{reason}: {re.escape(str(lyp))}"):
            render_report(str(path), output_dir=str(out), lyp=str(lyp), **SIZE)
        assert not out.exists()


@pytest.mark.parametrize(
    "text",
    [
        "this is not xml\n",
        '<?xml version="1.0"?>\n<foo><bar/></foo>\n',
        HEAD + palette_entry("one", "1/0@1", "#ff0000")[:40],
    ],
    ids=["not-xml", "wrong-root", "truncated"],
)
def test_malformed_palette_raises_a_path_specific_error(tmp_path, text):
    path, lyp = write_layout(tmp_path), write_palette(tmp_path, text)

    with pytest.raises(
        RenderError, match=f"layer properties file '{re.escape(str(lyp))}'"
    ):
        render_report(str(path), output_dir=str(tmp_path / "out"), lyp=str(lyp), **SIZE)


def test_palette_errors_keep_the_previous_images(tmp_path):
    """A palette that cannot be read leaves every image of the previous
    render in the same directory exactly as it was."""
    path = write_layout(tmp_path)
    styled(tmp_path, path, "out")
    before = {p.name: p.read_bytes() for p in (tmp_path / "out").iterdir()}
    assert {"overview.png", "1_0.png"} <= set(before)
    malformed = write_palette(tmp_path, "not a palette\n", "bad.lyp")

    for lyp in (tmp_path / "nope.lyp", malformed):
        with pytest.raises(RenderError, match=re.escape(str(lyp))):
            styled(tmp_path, path, "out", lyp=lyp)
    assert {p.name: p.read_bytes() for p in (tmp_path / "out").iterdir()} == before


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_cli_palette_errors_use_the_error_envelope(tmp_path, capsys, fmt):
    path = write_layout(tmp_path)
    missing = tmp_path / "nope.lyp"

    assert (
        main(
            [
                "render",
                str(path),
                "-o",
                str(tmp_path / "out"),
                "--lyp",
                str(missing),
                "--format",
                fmt,
            ]
        )
        == 1
    )
    captured = capsys.readouterr()

    assert captured.out == ""
    assert str(missing) in captured.err
    if fmt == "json":
        error = json.loads(captured.err)
        assert error["schema_version"] == 1
        assert error["error"]["command"] == "render"
        assert "layer properties file not found" in error["error"]["message"]
    else:
        assert captured.err.startswith("klt render:")
