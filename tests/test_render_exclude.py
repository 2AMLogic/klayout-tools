"""``klt render --exclude-cells`` / ``--exclude-datatypes`` (issue #9381).

Post-fill full-die streams carry dummy-fill cells and fill datatypes that
paint the core as an opaque wash in ``overview.png``. Both flags drop the
offending geometry from the in-memory copy the offscreen view shows; the
stream on disk is never written and ``layers[]`` keeps its on-disk shape
counts, exactly like ``--no-labels``. This file covers what the images and
the report show; ``test_render_exclude_cli.py`` covers refusals and the CLI.

Default layer styles are dithered and their colors are KLayout's, so no
color is hardcoded: the probes are "ink vs. canvas" in a patch, grid dots
aside, and "kept layers render pixel for pixel as they do without the
flags".
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import klayout.db as kdb
import klayout.lay as lay
import pytest

from helpers.render_fixtures import (
    DIE,
    HEAD,
    RED,
    TAIL,
    WHITE,
    by_pair,
    fill_layout,
    palette_entry,
    png_rows,
    render_fill,
    um_ink,
    um_pixel,
    write_fill_design,
    write_palette,
)
from klayout_tools.render import RenderError, render_report
from klayout_tools.render_exclude import load_view_layout

# --- what the images show ----------------------------------------------------


def _rows(report: dict, image: str):
    return png_rows(Path(report["output_dir"]) / image)


def _ink(report: dict, image: str, x_um: float = 5, y_um: float = 5) -> int:
    return um_ink(_rows(report, image), report["actual_extent"], x_um, y_um)


def _pixel(report: dict, image: str, x_um: float, y_um: float):
    return um_pixel(_rows(report, image), report["actual_extent"], x_um, y_um)


def test_exclude_cells_drops_the_fill_and_everything_only_it_reached(tmp_path):
    path = write_fill_design(tmp_path)
    full = render_fill(tmp_path, "full", path)
    kept = render_fill(tmp_path, "kept", path, exclude_cells=["*_FILL"])

    assert _ink(full, "67_20.png") > 0  # whole-die fill ...
    assert _ink(kept, "67_20.png") == 0  # ... gone
    # FILL_UNIT is drawn through METAL1_FILL; with that gone it must not
    # resurface anywhere -- neither where it was instanced nor at the
    # origin, where a child promoted to a top cell would be drawn.
    assert _ink(full, "68_0.png", 5.5, 5.5) > 0
    assert _ink(kept, "68_0.png", 5.5, 5.5) == 0
    assert _ink(kept, "68_0.png", 0.5, 0.5) == 0
    assert _rows(kept, "overview.png") != _rows(full, "overview.png")
    # Kept geometry renders pixel for pixel as it does without the flag.
    for image in ("1_0.png", "1_4.png", "2_0.png"):
        assert _rows(kept, image) == _rows(full, image)
    assert kept["actual_extent"] == full["actual_extent"]


def test_excluded_render_is_the_render_of_a_stream_without_the_fill(tmp_path):
    """Styled by a palette, so no default style depends on the layer table:
    what an exclusion leaves is the image a stream that never had the fill
    and datatype 4 renders, byte for byte."""
    cluttered = write_fill_design(tmp_path, name="cluttered.gds")
    bare = write_fill_design(
        tmp_path, fill_layout(fill=False, datatype4=False), "bare.gds"
    )
    lyp = str(
        write_palette(
            tmp_path,
            HEAD
            + palette_entry("die", "1/0@1", "#ff0000", frame="#800000")
            + palette_entry("keep", "2/0@1", "#0000ff", frame="#000080")
            + TAIL,
        )
    )

    clean = render_fill(
        tmp_path,
        "clean",
        cluttered,
        lyp=lyp,
        exclude_cells=["*_FILL"],
        exclude_datatypes=[4],
    )
    reference = render_fill(tmp_path, "reference", bare, lyp=lyp)

    for image in ("1_0.png", "2_0.png", "overview.png"):
        assert (tmp_path / "clean" / image).read_bytes() == (
            tmp_path / "reference" / image
        ).read_bytes()
    assert clean["actual_extent"] == reference["actual_extent"]


def test_exclude_cells_removes_every_instance_of_the_cell(tmp_path):
    """A fill cell reached from several parents leaves all of them."""
    layout = fill_layout()
    other = layout.create_cell("OTHER")
    other.shapes(layout.layer(3, 0)).insert(DIE)
    other.insert(
        kdb.CellInstArray(layout.cell("METAL1_FILL").cell_index(), kdb.Trans())
    )
    path = write_fill_design(tmp_path, layout)

    for top in ("TOP", "OTHER"):
        full = render_fill(tmp_path, f"full_{top}", path, top=top)
        kept = render_fill(
            tmp_path, f"kept_{top}", path, top=top, exclude_cells=["METAL1_FILL"]
        )
        assert _ink(full, "67_20.png") > 0
        assert _ink(kept, "67_20.png") == 0


def test_exclude_datatypes_clears_shapes_on_every_layer_and_cell(tmp_path):
    path = write_fill_design(tmp_path)
    full = render_fill(tmp_path, "full", path)
    kept = render_fill(tmp_path, "kept", path, exclude_datatypes=[4])

    # Datatype 4 in TOP itself and inside the fill cell, on different layers.
    for image in ("1_4.png", "67_4.png"):
        assert _ink(full, image) > 0
        assert _ink(kept, image) == 0
    # Every other datatype is untouched, fill cells included.
    for image in ("1_0.png", "2_0.png", "67_20.png", "68_0.png"):
        assert _rows(kept, image) == _rows(full, image)
    assert _rows(kept, "overview.png") != _rows(full, "overview.png")
    assert kept["actual_extent"] == full["actual_extent"]


def test_exclusions_apply_under_a_palette(tmp_path):
    """``--lyp`` styles what is left; it cannot bring an exclusion back."""
    path = write_fill_design(tmp_path)
    lyp = str(
        write_palette(
            tmp_path,
            HEAD + palette_entry("fill", "67/20@1", "#ff0000", frame="#800000") + TAIL,
        )
    )
    options = {"lyp": lyp, "layers": [(67, 20)]}

    full = render_fill(tmp_path, "full", path, **options)
    kept = render_fill(tmp_path, "kept", path, exclude_cells=["METAL1_FILL"], **options)

    for image in ("overview.png", "67_20.png"):
        assert _pixel(full, image, 5.5, 5.5) == RED
        assert _pixel(kept, image, 5.5, 5.5) == WHITE


def test_exclusions_never_write_the_input_stream(tmp_path):
    path = write_fill_design(tmp_path)
    before = hashlib.sha256(path.read_bytes()).hexdigest()

    render_fill(tmp_path, "cells", path, exclude_cells=["*_FILL"])
    render_fill(tmp_path, "datatypes", path, exclude_datatypes=[4])
    render_fill(tmp_path, "both", path, exclude_cells=["*_FILL"], exclude_datatypes=[4])

    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


# --- the report --------------------------------------------------------------


def test_report_echoes_the_exclusions_and_defaults_to_empty_lists(tmp_path):
    path = write_fill_design(tmp_path)

    plain = render_fill(tmp_path, "a", path)
    assert plain["exclude_cells"] == [] and plain["exclude_datatypes"] == []
    assert plain["schema_version"] == 1

    empty = render_fill(tmp_path, "b", path, exclude_cells=[], exclude_datatypes=[])
    assert empty["exclude_cells"] == [] and empty["exclude_datatypes"] == []

    both = render_fill(
        tmp_path,
        "c",
        path,
        exclude_cells=["*_FILL", "FILL_UNIT"],
        exclude_datatypes=[4, 5],
    )
    assert both["exclude_cells"] == ["*_FILL", "FILL_UNIT"]
    assert both["exclude_datatypes"] == [4, 5]


def test_layers_keep_their_on_disk_shape_counts(tmp_path):
    """Display only: ``layers[]`` describes the stream on disk, so a layer
    whose shapes were all excluded still reports them and still renders
    (blank)."""
    path = write_fill_design(tmp_path)
    full = render_fill(tmp_path, "full", path)
    kept = render_fill(
        tmp_path, "kept", path, exclude_cells=["*_FILL"], exclude_datatypes=[4]
    )

    assert [(e["layer"], e["datatype"], e["shapes"]) for e in kept["layers"]] == [
        (e["layer"], e["datatype"], e["shapes"]) for e in full["layers"]
    ]
    fill = by_pair(kept["layers"])[(67, 20)]
    assert fill["shapes"] == 1 and fill["rendered"] is True
    assert Path(fill["path"]).is_file()
    assert kept["rendered_count"] == full["rendered_count"]
    assert kept["layer_count"] == full["layer_count"]


def test_a_glob_matching_no_cell_is_a_noop(tmp_path):
    """Report and images are those of a render without the flag -- which
    also pins that the filtered load path draws what ``load_layout``
    draws."""
    path = write_fill_design(tmp_path)
    full = render_fill(tmp_path, "full", path)
    nomatch = render_fill(tmp_path, "nomatch", path, exclude_cells=["*NOPE*"])

    assert nomatch["exclude_cells"] == ["*NOPE*"]
    assert sorted(os.listdir(tmp_path / "nomatch")) == sorted(
        os.listdir(tmp_path / "full")
    )
    for name in os.listdir(tmp_path / "full"):
        assert (tmp_path / "nomatch" / name).read_bytes() == (
            tmp_path / "full" / name
        ).read_bytes()
    drop = {"output_dir", "overview", "layers", "exclude_cells"}
    assert {k: v for k, v in nomatch.items() if k not in drop} == {
        k: v for k, v in full.items() if k not in drop
    }
    assert [{k: v for k, v in e.items() if k != "path"} for e in nomatch["layers"]] == [
        {k: v for k, v in e.items() if k != "path"} for e in full["layers"]
    ]


# --- what the in-memory layout holds ----------------------------------------


def test_load_view_layout_deletes_orphans_and_keeps_shared_children(tmp_path):
    """``delete_cell`` alone would turn a child only reached through the
    deleted cell into a top cell; a child another cell still instances
    must survive."""
    layout = fill_layout()
    shared = layout.create_cell("SHARED")
    shared.shapes(layout.layer(9, 0)).insert(kdb.Box(0, 0, 100, 100))
    fill_cell = layout.cell("METAL1_FILL")
    fill_cell.insert(kdb.CellInstArray(shared.cell_index(), kdb.Trans()))
    layout.cell("KEEP").insert(kdb.CellInstArray(shared.cell_index(), kdb.Trans()))
    path = write_fill_design(tmp_path, layout)

    def shown(cells: list[str] | None, datatypes: list[int] | None):
        view = lay.LayoutView()
        load_view_layout(view, str(path), None, cells, datatypes, RenderError)
        loaded = view.cellview(0).layout()
        fill_cell = loaded.cell("METAL1_FILL")
        state = (
            sorted(c.name for c in loaded.each_cell()),
            sorted(c.name for c in loaded.top_cells()),
            None
            if fill_cell is None
            else fill_cell.shapes(loaded.layer(67, 20)).size(),
            loaded.cell("TOP").shapes(loaded.layer(1, 4)).size(),
            sorted(str(info) for info in loaded.layer_infos()),
        )
        view.destroy()
        return state

    everything = shown(None, None)
    assert everything[:3] == (
        ["FILL_UNIT", "KEEP", "METAL1_FILL", "SHARED", "TOP"],
        ["TOP"],
        1,
    )

    # SHARED is reached through KEEP as well: it survives, FILL_UNIT does not.
    assert shown(["*_FILL"], None)[:3] == (["KEEP", "SHARED", "TOP"], ["TOP"], None)
    cleared = shown(None, [4, 20])
    assert cleared[2:4] == (0, 0)  # on both layers
    assert cleared[4] == everything[4]  # the layers stay declared
    assert shown(["*NOPE*"], None) == everything


# --- library refusals (the CLI forms: test_render_exclude_cli.py) ------------


@pytest.mark.parametrize("bad", [-1, "4", 4.0, True, None, ["4"]])
def test_bad_datatype_raises(tmp_path, bad):
    path = write_fill_design(tmp_path)
    with pytest.raises(RenderError, match="--exclude-datatypes"):
        render_report(
            str(path), output_dir=str(tmp_path / "out"), exclude_datatypes=[bad]
        )


@pytest.mark.parametrize("bad", ["", "   ", None, 42, ["TOP"]])
def test_bad_cell_glob_raises(tmp_path, bad):
    path = write_fill_design(tmp_path)
    with pytest.raises(RenderError, match="--exclude-cells"):
        render_report(str(path), output_dir=str(tmp_path / "out"), exclude_cells=[bad])


def test_excluding_the_top_cell_raises_instead_of_rendering_blank(tmp_path):
    path = write_fill_design(tmp_path)

    with pytest.raises(RenderError, match="--top cell 'TOP'"):
        render_fill(tmp_path, "a", path, top="TOP", exclude_cells=["T?P", "NOPE"])
    # The only top cell of a stream rendered without --top is refused the
    # same way: there would be nothing left to draw.
    with pytest.raises(RenderError, match="every top cell"):
        render_fill(tmp_path, "b", path, exclude_cells=["*"])
    # A refusal comes before the output directory's earlier images go.
    stale = tmp_path / "c" / "overview.png"
    stale.parent.mkdir()
    stale.write_bytes(b"stale")
    with pytest.raises(RenderError):
        render_fill(tmp_path, "c", path, exclude_cells=["TOP"])
    assert stale.read_bytes() == b"stale"


def test_excluding_one_of_several_top_cells_keeps_the_rest(tmp_path):
    layout = fill_layout()
    layout.create_cell("OTHER").shapes(layout.layer(3, 0)).insert(DIE)
    path = write_fill_design(tmp_path, layout)

    kept = render_fill(tmp_path, "a", path, top="TOP", exclude_cells=["OTHER"])
    assert kept["exclude_cells"] == ["OTHER"]
    assert by_pair(kept["layers"])[(3, 0)]["shapes"] == 0  # --top scoping, as ever

    with pytest.raises(RenderError, match="--top cell 'TOP'"):
        render_fill(tmp_path, "b", path, exclude_cells=["*"], top="TOP")
    with pytest.raises(RenderError, match="every top cell"):
        render_fill(tmp_path, "c", path, exclude_cells=["*"])
