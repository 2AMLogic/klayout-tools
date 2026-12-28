"""``write_layout`` derives the stream format from the output extension (#9578).

``klayout_tools._layout.write_layout`` is the one writer behind every
stream-producing ``klt`` verb. It hands ``Layout.write`` explicit
``SaveLayoutOptions``, and with those KLayout keeps the default ``"GDS2"``
format whatever the file name is -- so ``-o out.oas`` used to receive a GDSII
stream. KLayout's own reader detects a stream by content, which hid the
mislabel from every KLayout-based tool, so the assertions here are on bytes.

Format selection also reaches names that resolve to a writer KLayout warns
about: the compressed-OASIS warning is printed to fd 1, which is where the
``--format json`` envelope goes, so the write runs with native stdout
forwarded to stderr exactly as the reads in
``test_layout_load_stdout_warnings.py`` do (issue #9530).

The verb-level cases live here rather than beside their verbs:
``tests/test_draw.py`` is at its ceiling under the per-file size ratchet, and
a test added to ``tests/test_clip.py`` would push it over the 500-line limit.
"""

from __future__ import annotations

import json
import os
import time
from functools import partial
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import make_install
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools._c_stdout import stream_format
from klayout_tools._layout import write_layout
from klayout_tools.cli import main
from klayout_tools.draw import DrawError
from klayout_tools.gen import generate

OASIS_MAGIC = b"%SEMI-OA"
GDS2_HEADER = b"\x00\x06\x00\x02\x02\x58"
GZIP_MAGIC = b"\x1f\x8b"
OASIS_GZIP_WARNING = "File compression is discouraged"

_JSON = ["--format", "json"]
_DRAW_PARAMS = {"shapes": [{"layer": [10, 0], "rect_um": [0, 0, 1, 0.5]}]}
_make_install = partial(make_install, assets=())


def _layout() -> kdb.Layout:
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    metal = layout.layer(10, 0)
    top.shapes(metal).insert(kdb.Box(0, 0, 1000, 500))
    top.shapes(metal).insert(kdb.Text("IN", kdb.Trans(100, 100)))
    return layout


def _draw(tmp_path: Path, name: str) -> Path:
    output = tmp_path / name
    argv = ["draw", "--params", json.dumps(_DRAW_PARAMS), "-o", str(output), *_JSON]
    assert main(argv) == 0
    return output


def _clip_fixture(path: Path) -> None:
    layout = kdb.Layout()
    layout.dbu = 0.001
    layout.create_cell("TOP").shapes(layout.layer(10, 0)).insert(
        kdb.Box(0, 0, 5000, 5000)
    )
    layout.write(str(path))


# --- The helper's own contract -------------------------------------------


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("dir_\udcff/out.oas.gz", "OASIS"),
        ("tile_\udcff.Mag", "GDS2"),
        ("out.ma\udcffg", "GDS2"),
    ],
)
def test_format_lookup_with_an_undecodable_filename_byte(name, expected):
    assert stream_format(name, kdb.SaveLayoutOptions()) == expected


@pytest.mark.parametrize("name", ["x.oas", "x.OAS", ".oas"])
def test_oas_extension_writes_an_oasis_stream(tmp_path, name):
    path = tmp_path / name

    write_layout(_layout(), str(path), DrawError)

    assert path.read_bytes().startswith(OASIS_MAGIC)


@pytest.mark.parametrize("name", ["x.gds", "x.GDS"])
def test_gds_extension_still_writes_gds2(tmp_path, name):
    path = tmp_path / name

    write_layout(_layout(), str(path), DrawError)

    assert path.read_bytes().startswith(GDS2_HEADER)


@pytest.mark.parametrize("name", ["x.gds", "x.GDS", "x.gds.gz"])
def test_gds2_bytes_are_unchanged_by_format_selection(tmp_path, name):
    """GDSII output stays byte-for-byte what the helper wrote before it
    selected the format from the name: committed goldens, hash pins and the
    byte-comparison tests all cover these bytes."""
    written = tmp_path / f"written_{name}"
    reference = tmp_path / f"reference_{name}"
    options = kdb.SaveLayoutOptions()
    options.gds2_write_timestamps = False
    options.write_context_info = False

    write_layout(_layout(), str(written), DrawError)
    _layout().write(str(reference), options)

    assert written.read_bytes() == reference.read_bytes()


@pytest.mark.parametrize("name", ["out", "out.", "out.foo", "out.gds.tmp", "out.oasis"])
def test_unrecognised_name_keeps_the_gds2_default(tmp_path, name):
    """KLayout cannot tell the format of these names; the write must still
    succeed as GDS2 rather than become a new error."""
    path = tmp_path / name

    write_layout(_layout(), str(path), DrawError)

    assert path.read_bytes().startswith(GDS2_HEADER)


def test_unwritable_path_raises_the_callers_error_class(tmp_path, capfd):
    """The failure surfaces as ``error_cls`` and leaves fd 1 as it found it,
    so a later report on stdout still reaches stdout."""
    path = tmp_path / "missing_dir" / "out.oas"

    with pytest.raises(DrawError, match="could not write output"):
        write_layout(_layout(), str(path), DrawError)
    os.write(1, b"after write\n")
    captured = capfd.readouterr()
    assert captured.out == "after write\n"
    assert captured.err == ""


# --- Through the verbs ----------------------------------------------------


def test_draw_oasis_output_is_byte_reproducible(tmp_path):
    """Two `klt draw` runs writing `.oas` are byte-identical, as the GDS
    streams `tests/test_draw.py` pins are (#320). The sleep straddles a
    second, so a write that depended on the clock could not slip through."""
    output_a = _draw(tmp_path, "a.oas")
    time.sleep(1.1)
    output_b = _draw(tmp_path, "b.oas")

    assert output_a.read_bytes().startswith(OASIS_MAGIC)
    assert output_a.read_bytes() == output_b.read_bytes()


def test_clip_oasis_output_by_extension(tmp_path, capsys):
    """`klt clip -o out.oas` writes an OASIS stream, not a GDSII one under an
    OASIS name."""
    fixture = tmp_path / "fixture.gds"
    _clip_fixture(fixture)
    out_path = tmp_path / "out.oas"

    argv = ["clip", str(fixture), "--cell", "TOP", "-o", str(out_path), *_JSON]
    assert main(argv) == 0
    assert json.loads(capsys.readouterr().out)["output"] == str(out_path)
    assert out_path.read_bytes().startswith(OASIS_MAGIC)


def test_json_stdout_is_one_document_when_the_oasis_writer_warns(tmp_path, capfd):
    """`.oas.gz` now resolves to the OASIS writer, which warns on fd 1 about
    file compression; the warning goes to stderr and the envelope stays the
    only thing on stdout."""
    out_path = _draw(tmp_path, "out.oas.gz")

    assert out_path.read_bytes().startswith(GZIP_MAGIC)
    captured = capfd.readouterr()
    assert json.loads(captured.out)["schema_version"] == 1
    assert OASIS_GZIP_WARNING in captured.err
    assert "Warning:" not in captured.out


@pytest.mark.usefixtures("pdk_isolation")
def test_generated_oasis_carries_the_gds_cell_tree(tmp_path):
    """A PCell-generated layout written as OASIS carries the same cells as its
    GDS and no ``$$$CONTEXT_INFO$$$`` structure: ``write_context_info = False``
    binds the OASIS writer too, so a ``.oas`` block read back in a process
    with the library registered is not re-linked to it (issue #5499)."""
    root = tmp_path / "pdk_install"
    _make_install(root, "sky130A")
    request = {
        "generator": "resistor_strip",
        "pdk": {"variant": "sky130A", "root": str(root)},
        "params": {"length_um": 1.5, "width_um": 0.3, "spacing_um": 0.5, "num": 3},
        "options": {"cell_name": "res_strip_0"},
    }
    trees = {}
    for suffix in (".gds", ".oas"):
        output = tmp_path / f"strip{suffix}"
        generate({**request, "options": {**request["options"], "output": str(output)}})
        layout = kdb.Layout()
        layout.read(str(output))
        trees[suffix] = sorted(cell.name for cell in layout.each_cell())

    assert output.read_bytes().startswith(OASIS_MAGIC)
    assert trees[".oas"] == trees[".gds"]
    assert not any("CONTEXT_INFO" in name for name in trees[".oas"])
