"""A stream the operating system cuts short is not installed (#10733).

``klayout_tools._layout.write_layout`` stages a stream before it moves the
file into place (issue #10725), and KLayout reports no write the operating
system cuts short: not the last block of a GDS2 or OASIS stream, and not any
block of a compressed one. ``klt`` therefore exited 0 with an empty stderr and
left a file that could not be read, replacing a good one. The staged stream is
now read back for its last record before it is installed.

A file-size limit stands in for a full disk: it is the same failed ``write``.
"""

from __future__ import annotations

from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools._c_stdout import _stream_is_complete
from klayout_tools._layout import write_layout
from klayout_tools.cli import main
from test_layout_write_failure import (
    INCOMPLETE,
    _assert_one_error,
    _clip,
    _file_size_limit,
    _layout,
    _reference_bytes,
    _tree,
    _WriteError,
)

#: The four streams a file-size limit cuts short without KLayout reporting it.
CUT_STREAMS = ["out.gds", "out.oas", "out.gds.gz", "out.oas.gz"]


def _full_stream(folder: Path, name: str) -> Path:
    """The 4000-box stream of issue #10733, written whole under ``folder``."""
    full = folder / "full" / name
    full.parent.mkdir()
    write_layout(_layout(4000), str(full), _WriteError)
    return full


# --- The shared writer --------------------------------------------------------


@pytest.mark.parametrize("existing", [False, True], ids=["new", "existing"])
@pytest.mark.parametrize("short", [1, 100], ids=["1 byte short", "100 bytes short"])
@pytest.mark.parametrize("name", CUT_STREAMS)
def test_a_cut_stream_is_not_installed(tmp_path, name, short, existing):
    """KLayout says nothing when the operating system cuts the last block of
    a stream, so the staged file is checked before it is moved into place."""
    full = _full_stream(tmp_path, name)
    output = tmp_path / name
    if existing:
        output.write_bytes(full.read_bytes())
    before = _tree(tmp_path)

    with _file_size_limit(full.stat().st_size - short):
        with pytest.raises(_WriteError, match=INCOMPLETE) as excinfo:
            write_layout(_layout(4000), str(output), _WriteError)

    assert str(excinfo.value).startswith(f"could not write output '{output}': ")
    assert _tree(tmp_path) == before


@pytest.mark.parametrize("existing", [False, True], ids=["new", "existing"])
@pytest.mark.parametrize("name", ["out.gds.gz", "out.oas.gz", "out.dxf.gz"])
def test_a_cut_gzip_stream_is_not_installed_in_any_block(tmp_path, name, existing):
    """No failed write of a compressed stream reaches KLayout, whichever of
    its 16 KiB blocks it falls in, whatever the format inside."""
    full = _full_stream(tmp_path, name)
    output = tmp_path / name
    if existing:
        output.write_bytes(full.read_bytes())
    before = _tree(tmp_path)

    with _file_size_limit(full.stat().st_size // 2):
        with pytest.raises(_WriteError, match=INCOMPLETE):
            write_layout(_layout(4000), str(output), _WriteError)

    assert _tree(tmp_path) == before


def test_a_cut_oasis_stream_is_not_installed_near_its_end(tmp_path):
    """The last 256 bytes of an OASIS stream are its END record, and its
    first byte turns up in the records before it too. So every limit from
    here to 300 bytes below the full size has to be refused, not just the
    ones that leave the record's start where it belongs."""
    output = tmp_path / "out.oas"
    write_layout(_layout(300), str(output), _WriteError)
    before = _tree(tmp_path)

    for short in range(1, 301):
        with _file_size_limit(output.stat().st_size - short):
            with pytest.raises(_WriteError, match=INCOMPLETE):
                write_layout(_layout(300), str(output), _WriteError)

        assert _tree(tmp_path) == before


def test_a_cut_gds2_stream_whose_last_bytes_are_endlib_s_own_is_not_installed(tmp_path):
    """Coordinate bytes can be the ENDLIB record's four bytes, so where the
    last record starts is known only from the records before it."""
    layout = _layout(0)
    layout.top_cell().shapes(layout.layer(1, 0)).insert(
        kdb.Box(0x00040400, 0, 0x00040700, 0x00041100)
    )
    output = tmp_path / "out.gds"
    write_layout(layout, str(output), _WriteError)
    full = output.read_bytes()
    endlib = full.rfind(b"\x00\x04\x04\x00")
    assert endlib + 4 == len(full)
    spelled = full.find(b"\x00\x04\x04\x00")
    assert spelled not in (-1, endlib)

    with _file_size_limit(spelled + 4):
        with pytest.raises(_WriteError, match=INCOMPLETE):
            write_layout(layout, str(output), _WriteError)

    assert output.read_bytes() == full


def test_a_stream_that_does_not_parse_is_not_complete(tmp_path):
    """Refused like a cut one, rather than accepted or crashing: a GDS2 record
    shorter than its own length field, and a gzip stream with a wrong checksum."""
    output = tmp_path / "out.gds"
    output.write_bytes(b"\x00\x06\x00\x02\x02\x58\x00" + b"\x00\x00\x00\x00")
    assert not _stream_is_complete(str(output), "GDS2")

    whole = tmp_path / "whole.gds.gz"
    write_layout(_layout(), str(whole), _WriteError)
    corrupt = bytearray(whole.read_bytes())
    corrupt[-5] ^= 0xFF  # inside the checksum that ends the gzip member
    output = tmp_path / "out.gds.gz"
    output.write_bytes(corrupt)
    assert not _stream_is_complete(str(output), "GDS2")


@pytest.mark.parametrize(
    ("name", "compressed"),
    [
        ("out.gds.GZ", True),
        ("out.oas.gzip", True),
        ("out.gds.z", False),
        ("out.gdsz", False),
    ],
    ids=["GZ", "gzip", "z", "gdsz"],
)
def test_compression_is_recognised_by_the_stream_and_not_by_the_suffix(
    tmp_path, name, compressed
):
    """KLayout compresses ``.GZ`` and ``.gzip``, and writes ``.z`` and
    ``.gdsz`` as they are, so the stream's first two bytes say which it is."""
    output = tmp_path / name
    expected = _reference_bytes(_layout(), tmp_path / "reference" / name)

    write_layout(_layout(), str(output), _WriteError)

    assert output.read_bytes() == expected
    assert output.read_bytes().startswith(b"\x1f\x8b") is compressed
    before = _tree(tmp_path)
    with _file_size_limit(len(expected) - 1):
        with pytest.raises(_WriteError, match=INCOMPLETE):
            write_layout(_layout(), str(output), _WriteError)
    assert _tree(tmp_path) == before


@pytest.mark.parametrize("name", ["out.dxf", "out.dxf.gz", "out.lstr"])
def test_a_format_without_a_completeness_check_writes_as_before(tmp_path, name):
    output = tmp_path / name
    expected = _reference_bytes(_layout(), tmp_path / "reference" / name)

    write_layout(_layout(), str(output), _WriteError)

    assert output.read_bytes() == expected


# --- Through a verb -----------------------------------------------------------


@pytest.mark.parametrize("existing", [False, True], ids=["new", "existing"])
@pytest.mark.parametrize("name", ["out.gds", "out.oas", "out.gds.gz"])
def test_cli_a_cut_stream_is_one_error_and_changes_nothing(
    tmp_path, capfd, name, existing
):
    """``klt`` used to exit 0 here and leave a file that could not be read."""
    source = tmp_path / "in.gds"
    write_layout(_layout(4000), str(source), _WriteError)
    full = tmp_path / "full" / name
    full.parent.mkdir()
    assert main([*_clip(source, full), "--format", "json"]) == 0
    output = tmp_path / name
    if existing:
        output.write_bytes(full.read_bytes())
    before = _tree(tmp_path)

    with _file_size_limit(full.stat().st_size - 1):
        _assert_one_error(_clip(source, output), output, INCOMPLETE, capfd)

    assert _tree(tmp_path) == before
