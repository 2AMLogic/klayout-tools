"""A Magic layout is refused as input by every ``klt`` verb (issue #10749).

The detector is compared with KLayout on the same bytes. Regression tests
cover both shared readers, the render view, the standalone runset, and PDK
and macro library reads.
"""

from __future__ import annotations

import gzip
import json
import os
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import gen_cap_vpp, runset_launch
from klayout_tools._c_stdout import native_stdout_to_stderr, read_layout
from klayout_tools._layout import load_layout
from klayout_tools._magic_input import (
    MagicInputError,
    is_magic_stream,
    magic_input_message,
    refuse_magic_input,
)
from klayout_tools.cells import CellsError
from klayout_tools.cli import main
from klayout_tools.gen import GenError
from klayout_tools.gen_hbt import load_hbt
from klayout_tools.gen_pcells.cap_vpp_array import _build_cap_vpp_array_pcell
from klayout_tools.lvs_base import LvsError
from klayout_tools.place_and_route_base import PlaceAndRouteError
from klayout_tools.place_and_route_gds_merge import _merge_library_views
from klayout_tools.render import RenderError
from klayout_tools.render_exclude import load_view_layout

REPO_ROOT = Path(__file__).resolve().parent.parent

#: How the first line can be spelled, and whether KLayout reads it as Magic
#: (klayout 0.30.14, measured 2026-12-23). Each is prepended to the body of
#: a real Magic file, so a near-miss is a file KLayout refuses on its own.
_HEADER_SPELLINGS = [
    ("lf", b"magic\n", True),
    ("crlf", b"magic\r\n", True),
    ("leading-space", b" magic\n", False),
    ("leading-tab", b"\tmagic\n", False),
    ("leading-blank-line", b"\nmagic\n", False),
    ("capitalised", b"Magic\n", False),
    ("trailing-space", b"magic \n", False),
    ("longer-word", b"magiceol\n", False),
    ("bare-cr", b"magic\r", False),
    ("byte-order-mark", b"\xef\xbb\xbfmagic\n", False),
    ("no-header", b"", False),
    ("empty", None, False),
]


def _inv() -> kdb.Layout:
    """The issue's layout: one 6 x 1 um box on 68/20, at 0.001 um."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    layout.create_cell("INV").shapes(layout.layer(68, 20)).insert(
        kdb.Box(0, 0, 6000, 1000)
    )
    return layout


def _thin() -> kdb.Layout:
    """A 6 x 0.05 um strip on 68/20, narrower than ``met1.width.1``."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    layout.create_cell("THIN").shapes(layout.layer(68, 20)).insert(
        kdb.Box(0, 0, 6000, 50)
    )
    return layout


def _written(
    layout: kdb.Layout, options: kdb.SaveLayoutOptions, name: str = "stream"
) -> bytes:
    """What KLayout writes for ``layout`` under ``options``. ``name`` is the
    cell's own for a Magic layout, whose writer names each cell file after
    the cell; the writer's native diagnostics go to stderr, not stdout."""
    with tempfile.TemporaryDirectory() as folder, native_stdout_to_stderr():
        path = os.path.join(folder, name)
        layout.write(path, options)
        with open(path, "rb") as handle:
            return handle.read()


def _magic_options(lambda_um: float = 0.01) -> kdb.SaveLayoutOptions:
    options = kdb.SaveLayoutOptions()
    options.format = "MAG"
    options.mag_lambda = lambda_um
    options.mag_tech = "sky130A"
    return options


def _stream_options(fmt: str) -> kdb.SaveLayoutOptions:
    options = kdb.SaveLayoutOptions()
    options.format = fmt
    return options


def _magic_bytes(lambda_um: float = 0.01) -> bytes:
    """The issue's reproduction, as KLayout's own Magic writer emits it."""
    return _written(_inv(), _magic_options(lambda_um), "INV")


def _magic_body() -> bytes:
    """The reproduction without its first line."""
    return _magic_bytes().split(b"\n", 1)[1]


def _write_magic(tmp_path: Path, name: str = "INV.mag", lambda_um=0.01) -> Path:
    path = tmp_path / name
    path.write_bytes(_magic_bytes(lambda_um))
    return path


def _klayout_reads_as_magic(path) -> bool:
    """Whether KLayout itself reads ``path`` as a Magic layout: the unit it
    cannot know comes back as ``lambda`` metadata. A stream KLayout cannot
    read at all is not one it reads as Magic."""
    layout = kdb.Layout()
    try:
        layout.read(str(path))
    except RuntimeError:
        return False
    return layout.meta_info_value("lambda") is not None


def _envelope(stderr: str) -> dict:
    """The JSON document that is the whole of ``stderr``."""
    assert stderr.startswith("{")
    return json.loads(stderr)


@pytest.fixture(params=["file", "pipe"])
def layout_stream_path(request, tmp_path):
    """Supply the same small fixtures as regular files and one-shot streams."""
    if request.param == "pipe" and not os.path.isdir("/dev/fd"):
        pytest.skip("requires /dev/fd")

    @contextmanager
    def open_path(data, name):
        if request.param == "file":
            path = tmp_path / name
            path.write_bytes(data)
            yield str(path)
            return
        read_fd, write_fd = os.pipe()
        with os.fdopen(read_fd, "rb") as reader:
            with os.fdopen(write_fd, "wb") as writer:
                writer.write(data)
            yield f"/dev/fd/{reader.fileno()}"

    return open_path


# --- The detector -------------------------------------------------------------


@pytest.mark.parametrize("lambda_um", [1.0, 0.1, 0.01])
def test_the_reproduction_is_magic_at_every_lambda(tmp_path, lambda_um):
    path = _write_magic(tmp_path, lambda_um=lambda_um)

    assert is_magic_stream(path)
    assert _klayout_reads_as_magic(path)


@pytest.mark.parametrize(
    ("header", "magic"),
    [(header, magic) for _, header, magic in _HEADER_SPELLINGS],
    ids=[spell for spell, _, _ in _HEADER_SPELLINGS],
)
def test_klayout_and_the_detector_agree_on_the_first_line(tmp_path, header, magic):
    """Every spelling KLayout accepts is refused, and every near-miss is left
    to KLayout's own read error: nothing KLayout reads as Magic is missed."""
    path = tmp_path / "stream"
    path.write_bytes(b"" if header is None else header + _magic_body())

    assert is_magic_stream(path) is magic
    assert _klayout_reads_as_magic(path) is magic


def test_a_header_with_nothing_after_it_is_magic(tmp_path):
    path = tmp_path / "stream"
    path.write_bytes(b"magic")

    assert is_magic_stream(path)
    assert _klayout_reads_as_magic(path)


@pytest.mark.parametrize("name", ["INV.mag", "INV.MAG", "INV.gds", "INV.oas", "INV"])
def test_the_name_does_not_decide(tmp_path, name):
    path = _write_magic(tmp_path, name)

    assert is_magic_stream(path)
    assert _klayout_reads_as_magic(path)


@pytest.mark.parametrize("name", ["INV.mag.gz", "INV.gz", "INV.gds", "INV"])
def test_a_gzipped_magic_layout_is_refused_whatever_its_name(tmp_path, name):
    path = tmp_path / name
    path.write_bytes(gzip.compress(_magic_bytes()))

    assert is_magic_stream(path)
    assert _klayout_reads_as_magic(path)


def test_a_plain_magic_layout_named_gz_is_refused(tmp_path):
    path = _write_magic(tmp_path, "INV.mag.gz")

    assert is_magic_stream(path)
    assert _klayout_reads_as_magic(path)


def test_a_damaged_gzip_is_left_to_klayouts_own_error(tmp_path):
    path = tmp_path / "INV.mag.gz"
    path.write_bytes(b"\x1f\x8b\x08\x00" + b"\x00" * 20)

    assert not is_magic_stream(path)
    with pytest.raises(RuntimeError):
        kdb.Layout().read(str(path))


#: Shorter than the detector's read; level 0 stores it as is after 15 bytes.
_SHORT_MAGIC = b"magic\ntech sky130A\ntimestamp 0\n<< met1 >>\nrect 0 0 600 5\n"
_STORED = gzip.compress(_SHORT_MAGIC + b"<< end >>\n", compresslevel=0, mtime=0)


@pytest.mark.parametrize(
    "data",
    [
        _STORED[: 15 + len(b"magic")],
        _STORED[: 15 + len(_SHORT_MAGIC)],
        gzip.compress(b"mag") + gzip.compress(_SHORT_MAGIC[3:]),
    ],
    ids=["cut-to-header", "cut-after-geometry", "header-split-over-members"],
)
def test_a_cut_short_or_split_gzipped_magic_layout_is_refused(tmp_path, data):
    path = tmp_path / "INV.mag.gz"
    path.write_bytes(data)

    assert is_magic_stream(path)
    assert _klayout_reads_as_magic(path)


@pytest.mark.parametrize(
    ("fmt", "name"),
    [
        ("GDS2", "TOP.mag"),
        ("GDS2", "TOP.gds"),
        ("OASIS", "TOP.mag"),
        ("OASIS", "TOP.oas"),
    ],
)
def test_a_gdsii_or_oasis_stream_is_not_magic_whatever_its_name(tmp_path, fmt, name):
    path = tmp_path / name
    path.write_bytes(_written(_inv(), _stream_options(fmt)))

    assert not is_magic_stream(path)
    assert not _klayout_reads_as_magic(path)
    assert load_layout(str(path), CellsError).cell("INV") is not None


@pytest.mark.parametrize("fmt", ["GDS2", "OASIS"])
def test_a_stream_carrying_lambda_metadata_is_not_magic(tmp_path, fmt):
    """KLayout also reads back persisted ``lambda`` metadata from GDSII and OASIS."""
    layout = _inv()
    layout.add_meta_info(kdb.LayoutMetaInfo("lambda", "0.01", "", True))
    path = tmp_path / "TOP.gds"
    path.write_bytes(_written(layout, _stream_options(fmt)))

    read_back = kdb.Layout()
    read_back.read(str(path))
    assert read_back.meta_info_value("lambda") == "0.01"
    assert not is_magic_stream(path)


def test_paths_that_cannot_be_read_are_not_magic(tmp_path):
    assert not is_magic_stream(str(tmp_path / "absent.mag"))
    assert not is_magic_stream(str(tmp_path))


def test_refusal_raises_the_callers_error_with_one_message(tmp_path):
    path = _write_magic(tmp_path)

    with pytest.raises(ValueError) as excinfo:
        refuse_magic_input(str(path), ValueError)

    message = str(excinfo.value)
    assert message == magic_input_message(str(path))
    assert message.startswith("Magic input is not supported: ")
    assert "does not state its unit" in message
    assert "export GDSII from Magic" in message

    gds = tmp_path / "INV.gds"
    gds.write_bytes(_written(_inv(), _stream_options("GDS2")))
    assert refuse_magic_input(str(gds), ValueError) is None


# --- The shared readers -------------------------------------------------------


def test_load_layout_raises_the_verbs_error(tmp_path):
    path = _write_magic(tmp_path)

    with pytest.raises(CellsError) as excinfo:
        load_layout(str(path), CellsError)

    assert str(excinfo.value) == magic_input_message(str(path))


def test_read_layout_refuses_before_klayout_reads(tmp_path):
    path = _write_magic(tmp_path)

    class _Recording:
        reads: list[str] = []

        def read(self, path):
            self.reads.append(path)

    layout = _Recording()
    with pytest.raises(MagicInputError) as excinfo:
        read_layout(layout, str(path))

    assert str(excinfo.value) == magic_input_message(str(path))
    assert layout.reads == []


@pytest.mark.parametrize("fmt", ["GDS2", "OASIS"])
def test_read_layout_accepts_persisted_lambda(layout_stream_path, fmt):
    source = _inv()
    source.add_meta_info(kdb.LayoutMetaInfo("lambda", "0.01", "", True))
    layout = kdb.Layout()
    with layout_stream_path(_written(source, _stream_options(fmt)), "INV.mag") as path:
        read_layout(layout, path)

    assert layout.meta_info("lambda").persisted
    assert [cell.name for cell in layout.each_cell()] == ["INV"]


# --- Every read path ----------------------------------------------------------


def test_cli_refusal_is_one_envelope_and_one_line(tmp_path, capfd):
    path = _write_magic(tmp_path)

    assert main(["cells", str(path), "--format", "json"]) == 1
    captured = capfd.readouterr()
    assert captured.out == ""
    assert _envelope(captured.err) == {
        "schema_version": 1,
        "error": {"command": "cells", "message": magic_input_message(str(path))},
    }

    assert main(["cells", str(path)]) == 1
    captured = capfd.readouterr()
    assert captured.out == ""
    assert captured.err == f"klt cells: {magic_input_message(str(path))}\n"


def test_clip_writes_nothing_from_a_magic_layout(tmp_path, capfd):
    path = _write_magic(tmp_path)
    output = tmp_path / "clip.gds"

    argv = ["clip", str(path), "--cell", "INV", "-o", str(output), "--format", "json"]
    assert main(argv) == 1
    captured = capfd.readouterr()
    assert captured.out == ""
    assert _envelope(captured.err)["error"]["message"] == magic_input_message(str(path))
    assert not output.exists()


def test_drc_no_longer_passes_a_strip_that_should_fail(layout_stream_path, capfd):
    """The curator's case: a 6 x 0.05 um strip on 68/20 fails ``met1.width.1``
    as GDSII, and was ``clean`` with exit 0 as Magic written at lambda 0.01."""
    gds = _written(_thin(), _stream_options("GDS2"))
    with layout_stream_path(gds, "THIN.gds") as path:
        assert main(["drc", path, "--deck", "sky130", "--format", "json"]) == 3
        assert "met1.width.1" in capfd.readouterr().out

    magic = _written(_thin(), _magic_options(), "THIN.mag")
    with layout_stream_path(magic, "THIN.mag") as path:
        assert main(["drc", path, "--deck", "sky130", "--format", "json"]) == 1
    captured = capfd.readouterr()
    assert captured.out == ""
    assert _envelope(captured.err)["error"]["message"] == magic_input_message(path)


def test_extract_labels_the_refusal_like_any_other_unreadable_stream(
    layout_stream_path, capfd
):
    """``extract`` reads through ``_c_stdout.read_layout`` and wraps what it
    raises, so its own error text carries the refusal."""
    with layout_stream_path(_magic_bytes(), "INV.mag") as path:
        assert main(["extract", path, "--deck", "sky130", "--format", "json"]) == 1
    captured = capfd.readouterr()
    assert captured.out == ""
    assert _envelope(captured.err)["error"]["message"] == (
        f"could not read layout '{path}': {magic_input_message(path)}"
    )


@pytest.mark.parametrize("exclude_cells", [None, ["*_FILL"]])
def test_render_refuses_before_the_view_loads_anything(
    layout_stream_path, exclude_cells
):
    """The view remains empty both with and without exclusions."""
    klay = pytest.importorskip("klayout.lay")
    view = klay.LayoutView()
    try:
        with layout_stream_path(_magic_bytes(), "INV.mag") as path:
            with pytest.raises(RenderError) as excinfo:
                load_view_layout(view, path, None, exclude_cells, None, RenderError)
        assert str(excinfo.value) == magic_input_message(path)
        assert view.cellviews() == 0
    finally:
        view.destroy()


def test_a_runset_never_starts_klayout_on_a_magic_layout(tmp_path, monkeypatch):
    path = _write_magic(tmp_path, "TOP.mag")
    reference = tmp_path / "ref.sp"
    reference.write_text(".subckt TOP\n.ends\n")

    def unexpected(*args, **kwargs):
        raise AssertionError("klayout must not be launched on a Magic layout")

    monkeypatch.setattr(subprocess, "run", unexpected)
    with pytest.raises(LvsError) as excinfo:
        runset_launch.run_runset(
            binary="klayout",
            deck_file="deck.lvs",
            layout=str(path),
            reference=str(reference),
            top=None,
            deck_vars={},
            timeout_s=1.0,
            work_dir=str(tmp_path),
            error_cls=LvsError,
        )

    assert str(excinfo.value) == magic_input_message(str(path))


def test_a_magic_macro_gds_view_is_refused(tmp_path):
    """The standard-cell view is imported first; the macro view that follows
    is a Magic layout, and the merge refuses it by the merge's own error."""
    cells = tmp_path / "cells.gds"
    cells.write_bytes(_written(_inv(), _stream_options("GDS2")))
    path = _write_magic(tmp_path, "macro.mag")

    with pytest.raises(PlaceAndRouteError) as excinfo:
        _merge_library_views(kdb, kdb.Layout(), str(cells), [{"gds": str(path)}])

    assert str(excinfo.value) == (
        f"could not read macro GDS view '{path}' for GDS merge: "
        f"{magic_input_message(str(path))}"
    )


def test_a_magic_hbt_library_is_refused(tmp_path):
    path = tmp_path / "libs.ref" / "sg13g2_pr" / "gds" / "sg13g2_pr.gds"
    path.parent.mkdir(parents=True)
    path.write_bytes(_magic_bytes())
    pdk_info = {"assets": {"libs_ref": str(tmp_path / "libs.ref")}}

    with pytest.raises(GenError) as excinfo:
        load_hbt(pdk_info, "")

    assert str(excinfo.value) == (
        f"generator 'bjt_array': cannot read PDK HBT library {path}: "
        f"{magic_input_message(str(path))}"
    )


def test_cap_vpp_array_reads_no_magic_library(tmp_path):
    """``klt gen`` looks the cell up in the library before the PCell runs, and
    the PCell reads the same file again to copy the geometry."""
    path = _write_magic(tmp_path, "sky130_fd_pr.gds")

    with pytest.raises(MagicInputError):
        gen_cap_vpp._inspect_gds(str(path), os.stat(path).st_mtime_ns)

    pcell = _build_cap_vpp_array_pcell()["cap_vpp_array"]()
    pcell.vpp_gds_path = str(path)
    with pytest.raises(MagicInputError):
        pcell.produce_impl()


def test_the_detector_is_a_shared_core_module():
    groups = json.loads((REPO_ROOT / "import-boundaries.json").read_text())["groups"]
    assert "klayout_tools._magic_input" in groups["shared-core"]["modules"]
