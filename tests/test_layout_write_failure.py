"""A write KLayout abandons partway leaves the destination alone (#10725).

``klayout_tools._layout.write_layout`` is the one writer behind every
stream-producing ``klt`` verb. It used to hand KLayout the final path, and
KLayout raises for some geometry only once the file is open: an odd path width
in OASIS, a layer number above 65535 in GDS2. The command then exited 1 having
already replaced a good file with a truncated one, or, for an output that was
also the input, having destroyed the input.

Successful writes are covered here for what staging the stream could change:
the bytes, the format and compression the name selects, and the file a
symlink or a home-relative path leads to.

A write the operating system cuts short, which KLayout does not report, is
`test_layout_write_truncated.py` (#10733).
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools._c_stdout import stream_format
from klayout_tools._layout import write_layout
from klayout_tools.cli import main

ODD_WIDTH = "Paths with odd width"
#: One geometry each format's writer rejects after it has opened the file.
FAILURES = [("out.oas", ODD_WIDTH), ("out.gds", "layer numbers")]
#: What the writer says of a stream KLayout did not finish.
INCOMPLETE = "could not write the complete stream"


class _WriteError(Exception):
    pass


def _layout(boxes: int = 1) -> kdb.Layout:
    layout = kdb.Layout()
    layout.dbu = 0.001
    shapes = layout.create_cell("TOP").shapes(layout.layer(1, 0))
    for i in range(boxes):
        shapes.insert(kdb.Box(i, 3 * i, 1000 + 7 * i, 2000 + 11 * i))
    return layout


def _unwritable_layout(name: str) -> kdb.Layout:
    layout = _layout()
    top = layout.top_cell()
    top.shapes(layout.layer(9, 0)).insert(kdb.Box(0, 0, 10, 10))  # `klt cut` drops it
    if ".oas" in name:
        path = kdb.Path([kdb.Point(0, 0), kdb.Point(1000, 0)], 5)
        top.shapes(layout.layer(1, 0)).insert(path)
    else:
        top.shapes(layout.layer(70000, 0)).insert(kdb.Box(0, 0, 10, 10))
    return layout


def _reference_bytes(layout: kdb.Layout, path: Path) -> bytes:
    """What KLayout writes for ``layout`` when given ``path`` directly."""
    options = kdb.SaveLayoutOptions()
    stream_format(str(path), options)
    options.gds2_write_timestamps = False
    options.write_context_info = False
    path.parent.mkdir()
    layout.write(str(path), options)
    return path.read_bytes()


def _tree(root: Path) -> dict[str, bytes | None]:
    """Every entry below ``root``, with the contents of the regular files."""
    return {
        str(entry.relative_to(root)): entry.read_bytes() if entry.is_file() else None
        for entry in root.rglob("*")
    }


def _no_cells() -> kdb.Layout:
    return kdb.Layout()


def _no_shapes() -> kdb.Layout:
    return _layout(0)


#: Layouts whose whole streams must be written as they are: a completeness
#: check that refused one of them would refuse every write of its format.
WHOLE_LAYOUTS = [_no_cells, _no_shapes, _layout]


@contextmanager
def _file_size_limit(limit: int) -> Iterator[None]:
    """Keep every file the process writes at or below ``limit`` bytes."""
    resource = pytest.importorskip("resource")
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (limit, hard))
    try:
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))


# --- The shared writer --------------------------------------------------------


@pytest.mark.parametrize("existing", [False, True], ids=["new", "existing"])
@pytest.mark.parametrize(("name", "words"), FAILURES)
def test_a_failed_write_changes_nothing(tmp_path, name, words, existing):
    output = tmp_path / name
    if existing:
        write_layout(_layout(), str(output), _WriteError)
    before = _tree(tmp_path)

    with pytest.raises(_WriteError, match=words) as excinfo:
        write_layout(_unwritable_layout(name), str(output), _WriteError)

    assert str(excinfo.value).startswith(f"could not write output '{output}': ")
    assert _tree(tmp_path) == before


@pytest.mark.parametrize("name", ["out.oas", "out.oas.gz", "out.gds", "out.gds.gz"])
@pytest.mark.parametrize(
    "new_layout", WHOLE_LAYOUTS, ids=["no cells", "no shapes", "one box"]
)
@pytest.mark.parametrize("existing", [False, True], ids=["new", "existing"])
def test_a_successful_write_is_klayouts_own_stream(
    tmp_path, name, existing, new_layout
):
    output = tmp_path / name
    expected = _reference_bytes(new_layout(), tmp_path / "reference" / name)
    if existing:
        output.write_bytes(b"earlier output")

    write_layout(new_layout(), str(output), _WriteError)

    assert output.read_bytes() == expected
    assert sorted(os.listdir(tmp_path)) == [name, "reference"]


@pytest.mark.parametrize("target_exists", [False, True], ids=["dangling", "existing"])
def test_a_symlinked_output_updates_its_target(tmp_path, target_exists):
    """The link's name selects the format, whatever the target is called."""
    target, link = tmp_path / "store" / "blob", tmp_path / "out.oas"
    target.parent.mkdir()
    if target_exists:
        target.write_bytes(b"earlier output")
    link.symlink_to("store/blob")

    write_layout(_layout(), str(link), _WriteError)

    assert os.readlink(link) == "store/blob"
    assert target.read_bytes().startswith(b"%SEMI-OASIS")
    before = _tree(tmp_path)
    with pytest.raises(_WriteError, match=ODD_WIDTH):
        write_layout(_unwritable_layout("out.oas"), str(link), _WriteError)
    assert _tree(tmp_path) == before
    assert os.readlink(link) == "store/blob"


def test_a_home_relative_output_still_lands_in_the_home_directory(
    tmp_path, monkeypatch
):
    """KLayout expands ``~`` in an output path, so staging has to as well."""
    monkeypatch.setenv("HOME", str(tmp_path))

    write_layout(_layout(), "~/out.gds", _WriteError)

    assert os.listdir(tmp_path) == ["out.gds"]


@pytest.mark.parametrize("name", ["~out.gds", "n" * 250 + ".gds"], ids=["~", "long"])
def test_a_name_klayout_cannot_back_up_leaves_nothing_behind(
    tmp_path, monkeypatch, capfd, name
):
    """KLayout moves the file it overwrites to ``<name>.~backup``. That is too
    long for one of these names, and lands in the working directory for the
    other. Neither may happen to the staged stream."""
    monkeypatch.chdir(tmp_path)
    output = tmp_path / "store" / name
    output.parent.mkdir()

    for _ in range(2):
        write_layout(_layout(), str(output), _WriteError)

    assert set(_tree(tmp_path)) == {"store", f"store/{name}"}
    assert capfd.readouterr() == ("", "")


def test_a_url_output_is_still_resolved_by_klayout(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    write_layout(_layout(), "file:out.gds", _WriteError)

    assert os.listdir(tmp_path) == ["out.gds"]


@pytest.mark.skipif(not os.path.exists("/dev/fd"), reason="needs /dev/fd")
def test_a_descriptor_output_is_passed_to_klayout_by_name(tmp_path):
    """The name leads to a regular file here, which must not make it a path to
    stage for and replace."""

    class Recorder:
        dbu = 0.001
        written: list[str] = []

        def write(self, path, options):
            self.written.append(path)

    with open(tmp_path / "open.gds", "wb") as stream:
        names = [f"/dev/fd/{stream.fileno()}", str(tmp_path / "link.gds")]
        os.symlink(*names)
        for name in names:
            write_layout(Recorder(), name, _WriteError)

    assert Recorder.written == names


def test_a_directory_as_output_is_refused(tmp_path):
    output = tmp_path / "out.gds"
    output.mkdir()

    with pytest.raises(_WriteError, match="is a directory"):
        write_layout(_layout(), str(output), _WriteError)

    assert _tree(tmp_path) == {"out.gds": None}


def test_a_missing_parent_directory_is_named_as_the_caller_gave_it(tmp_path):
    output = tmp_path / "missing" / "out.gds"

    with pytest.raises(_WriteError) as excinfo:
        write_layout(_layout(), str(output), _WriteError)

    assert str(excinfo.value) == (
        f"could not write output '{output}': "
        f"[Errno 2] No such file or directory: '{output}'"
    )


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="root ignores directory permissions",
)
def test_a_writable_file_in_a_read_only_directory(tmp_path):
    """No sibling can be created there, yet the file itself can be rewritten,
    and a failed write must leave it as it was."""
    folder = tmp_path / "read_only"
    folder.mkdir()
    output = folder / "out.oas"
    output.write_bytes(b"earlier output")
    folder.chmod(0o555)
    try:
        with pytest.raises(_WriteError, match=ODD_WIDTH):
            write_layout(_unwritable_layout("out.oas"), str(output), _WriteError)
        assert output.read_bytes() == b"earlier output"

        write_layout(_layout(), str(output), _WriteError)
        assert output.read_bytes().startswith(b"%SEMI-OASIS")

        with pytest.raises(_WriteError, match="Permission denied"):
            write_layout(_layout(), str(folder / "new.oas"), _WriteError)
        assert os.listdir(folder) == ["out.oas"]
    finally:
        folder.chmod(0o755)


@pytest.mark.parametrize("name", ["out.oas", "out.gds"])
def test_an_io_error_klayout_does_not_raise_keeps_the_existing_file(tmp_path, name):
    """KLayout swallows an ``EFBIG`` this close to the end and puts back the
    file it was overwriting. A staged stream has no earlier version to put
    back, so the writer has to notice, or it would install what is left."""
    output = tmp_path / name
    write_layout(_layout(4000), str(output), _WriteError)
    before = _tree(tmp_path)
    # KLayout writes 16 KiB at a time and raises for a failed block, except
    # for the one before the last: there it restores the file it was
    # overwriting without a word, which here is the empty staged file.
    limit = output.stat().st_size - 16384
    assert limit > 0

    with _file_size_limit(limit):
        with pytest.raises(_WriteError, match="could not write the complete stream"):
            write_layout(_layout(4000), str(output), _WriteError)

    assert _tree(tmp_path) == before


@pytest.mark.parametrize("name", ["out.oas", "out.gds"])
def test_an_io_error_names_the_output_and_not_the_staged_file(tmp_path, name):
    """KLayout puts the path it was given into this message."""
    output = tmp_path / name

    with _file_size_limit(4096):
        with pytest.raises(_WriteError) as excinfo:
            write_layout(_layout(4000), str(output), _WriteError)

    assert f"Write error on file: {output} (errno=" in str(excinfo.value)
    assert _tree(tmp_path) == {}


# --- Through the verbs --------------------------------------------------------


def _draw(source: Path, output: Path) -> list[str]:
    params = {
        "base_gds": str(source),
        "shapes": [{"layer": [2, 0], "rect_um": [0, 0, 1, 1]}],
    }
    return ["draw", "--params", json.dumps(params), "-o", str(output)]


def _cut(source: Path, output: Path) -> list[str]:
    return ["cut", str(source), "--remove-layer", "9/0", "-o", str(output)]


def _clip(source: Path, output: Path) -> list[str]:
    return ["clip", str(source), "--cell", "TOP", "-o", str(output)]


def _source(tmp_path: Path, output_name: str) -> Path:
    """An input whose geometry only the *other* format can store."""
    source = tmp_path / ("in.gds" if ".oas" in output_name else "in.oas")
    write_layout(_unwritable_layout(output_name), str(source), _WriteError)
    return source


def _assert_one_error(argv: list[str], output: Path, words: str, capfd) -> None:
    capfd.readouterr()
    assert main([*argv, "--format", "json"]) == 1
    captured = capfd.readouterr()
    assert captured.out == ""
    message = json.loads(captured.err)["error"]["message"]
    assert message.startswith(f"could not write output '{output}': ")
    assert words in message
    assert ".klt-write-" not in message


@pytest.mark.parametrize("existing", [False, True], ids=["new", "existing"])
@pytest.mark.parametrize(("name", "words"), FAILURES)
@pytest.mark.parametrize("command", [_draw, _cut, _clip])
def test_cli_failure_is_one_error_and_changes_nothing(
    tmp_path, capfd, command, name, words, existing
):
    source, output = _source(tmp_path, name), tmp_path / name
    if existing:
        write_layout(_layout(), str(output), _WriteError)
    before = _tree(tmp_path)

    _assert_one_error(command(source, output), output, words, capfd)

    assert _tree(tmp_path) == before


@pytest.mark.parametrize(("name", "words"), FAILURES)
def test_cli_in_place_failure_keeps_the_input(tmp_path, capfd, name, words):
    """The stream is recognised by content on input and by name on output, so
    a misnamed file is an input its own name cannot be written back to.

    Only ``klt draw`` gets that far: ``klt clip``, ``klt cut`` and ``klt
    fill`` refuse an output that is the input before they read it (#10882).
    """
    source = tmp_path / name
    _source(tmp_path, name).rename(source)
    before = _tree(tmp_path)

    _assert_one_error(_draw(source, source), source, words, capfd)

    assert _tree(tmp_path) == before


@pytest.mark.skipif(not os.path.exists("/dev/fd"), reason="needs /dev/fd")
@pytest.mark.parametrize("name", ["/dev/stdout", "/dev/fd/1", "link.gds"])
def test_cli_standard_output_is_refused(tmp_path, monkeypatch, capfd, name):
    """fd 1 is a temporary file during the write, so the layout used to land on
    stderr or in a stray file while the command reported success."""
    source = tmp_path / "in.gds"
    write_layout(_layout(), str(source), _WriteError)
    (tmp_path / "link.gds").symlink_to("/dev/stdout")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    _assert_one_error(_draw(source, Path(name)), Path(name), "standard output", capfd)

    assert sorted(os.listdir(tmp_path)) == ["in.gds", "link.gds"]
    assert os.readlink("link.gds") == "/dev/stdout"


def test_magic_output_keeps_every_cell_file(tmp_path, capfd):
    """KLayout writes one Magic file per cell and names the top cell after the
    output, so the stream cannot be staged under another name. Through the
    shared writer: `klt cut` and `klt fill` refuse Magic output (#10748)."""
    layout = _layout()
    top, sub = layout.top_cell(), layout.create_cell("SUB")
    sub.shapes(layout.layer(1, 0)).insert(kdb.Box(0, 0, 1000, 1000))
    top.insert(kdb.CellInstArray(sub.cell_index(), kdb.Trans(5000, 0)))
    options = kdb.SaveLayoutOptions()
    options.format = "MAG"
    options.mag_lambda = 0.1
    options.mag_tech = "scmos"
    source, output = tmp_path / "in" / "TOP.mag", tmp_path / "out" / "TOP.mag"
    source.parent.mkdir()
    output.parent.mkdir()
    layout.write(str(source), options)

    loaded = kdb.Layout()
    loaded.read(str(source))  # carries the lambda the MAG writer needs
    write_layout(loaded, str(output), _WriteError)

    assert "not corresponding to an existing cell name" not in capfd.readouterr().err
    assert sorted(os.listdir(output.parent)) == ["SUB.mag", "TOP.mag"]
    for path, cells in ((output, {"TOP", "SUB"}), (output.parent / "SUB.mag", {"SUB"})):
        written = kdb.Layout()
        written.read(str(path))
        assert {cell.name for cell in written.each_cell()} == cells
        assert not written.top_cell().bbox().empty()
