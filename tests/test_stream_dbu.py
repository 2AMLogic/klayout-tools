"""Database units a stream format can carry, checked by the shared writer
(issue #10381).

The GDS2 `UNITS` range (#10312) and the OASIS resolution floor (#10325) were
enforced for `klt draw`'s explicit `params.dbu_um` only, so every other verb
that writes a stream could still write a layout whose own unit the format
cannot carry: `klt clip` of a GDS2 input at `1e7` microns to `.oas` exited 0
with a file KLayout's reader rejects. The rules now live in
`klayout_tools._stream_dbu` and `write_layout()` applies them to the unit it
is about to write, so these tests cover the rule, the writer and one verb
that takes no unit of its own.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools._c_stdout import output_dbu_problem, write_stream
from klayout_tools._layout import write_layout
from klayout_tools._stream_dbu import stream_dbu_problem
from klayout_tools.cli import main

_SEED = b"pre-existing output\x00\xff"

# (output name, a unit its format cannot carry)
_REFUSED = [
    ("out.oas", 1e7),
    ("out.oas.gz", 1e7),
    ("out.oas", 2.0**-1024),
    ("out.gds", 1e80),
    ("out.gds", 1e-72),
    ("out", 1e80),
]
# (output name, a unit beyond the *other* format's limit that this one carries)
_ACCEPTED = [("out.oas", 1e6), ("out.oas", 1e-90), ("out.gds", 1e7), ("out", 1e75)]


class _VerbError(Exception):
    """Stands in for a verb's own error type."""


def _layout(dbu_um):
    layout = kdb.Layout()
    layout.dbu = dbu_um
    layout.create_cell("TOP").shapes(layout.layer(66, 20)).insert(kdb.Box(0, 0, 10, 10))
    return layout


def _read_back(path):
    layout = kdb.Layout()
    layout.read(str(path))
    return layout


@pytest.mark.parametrize(
    ("stream_format", "dbu_um", "words"),
    [
        ("OASIS", 1e7, "cannot be resolved by an OASIS stream"),
        ("OASIS", 2.0**-1024, "cannot be resolved by an OASIS stream"),
        ("GDS2", 1e80, "cannot be encoded in the GDS2 UNITS record"),
        ("GDS2", 1e-72, "cannot be encoded in the GDS2 UNITS record"),
        # A zero unit: what a GDS2 stream written below the range reads back as.
        ("OASIS", 0.0, "cannot be resolved by an OASIS stream"),
        ("GDS2", 0.0, "cannot be encoded in the GDS2 UNITS record"),
    ],
)
def test_the_rule_says_why_a_format_cannot_carry_a_unit(stream_format, dbu_um, words):
    assert stream_dbu_problem(dbu_um, stream_format).startswith(words)


@pytest.mark.parametrize(
    ("stream_format", "dbu_um"),
    [
        ("OASIS", 1e6),
        ("OASIS", 1e-72),
        ("GDS2", 1e7),
        ("GDS2", 1e-71),
        ("GDS2Text", 1e80),  # only the two binary encodings have a limit
        ("CIF", 1e80),
    ],
)
def test_the_rule_passes_a_unit_the_format_carries(stream_format, dbu_um):
    assert stream_dbu_problem(dbu_um, stream_format) is None


@pytest.mark.parametrize(("name", "dbu_um"), _REFUSED + _ACCEPTED)
def test_the_rule_by_output_name_follows_the_writers_format_selection(name, dbu_um):
    expected = (name, dbu_um) in _REFUSED

    assert (output_dbu_problem(name, dbu_um) is not None) is expected


@pytest.mark.parametrize("seeded", [False, True], ids=["fresh_path", "seeded_path"])
@pytest.mark.parametrize(("name", "dbu_um"), _REFUSED)
def test_write_layout_refuses_a_unit_the_format_cannot_carry(
    tmp_path, name, dbu_um, seeded
):
    """The refusal comes before the file is opened, in the caller's own error
    type, and names the unit."""
    output = tmp_path / name
    if seeded:
        output.write_bytes(_SEED)

    with pytest.raises(_VerbError, match="could not write output") as excinfo:
        write_layout(_layout(dbu_um), str(output), _VerbError)

    assert f"database unit ({dbu_um!r} um)" in str(excinfo.value)
    if seeded:
        assert output.read_bytes() == _SEED
    else:
        assert not output.exists()


@pytest.mark.parametrize(("name", "dbu_um"), _ACCEPTED)
def test_write_layout_writes_a_unit_the_format_carries(tmp_path, name, dbu_um):
    output = tmp_path / name

    write_layout(_layout(dbu_um), str(output), _VerbError)

    assert _read_back(output).dbu == pytest.approx(dbu_um, rel=1e-12, abs=0.0)


def test_the_unit_checked_is_the_one_the_save_options_write(tmp_path):
    """`SaveLayoutOptions.dbu` replaces the layout's unit in the stream, so an
    explicit one is what the format has to carry."""
    output = tmp_path / "out.oas"
    options = kdb.SaveLayoutOptions()
    options.dbu = 1e7

    with pytest.raises(ValueError, match=r"database unit \(10000000\.0 um\)"):
        write_stream(_layout(0.001), str(output), options)

    assert not output.exists()
    options.dbu = 1e6
    write_stream(_layout(1e7), str(output), options)
    assert _read_back(output).dbu == pytest.approx(1e6)


@pytest.mark.parametrize("seeded", [False, True], ids=["fresh_path", "seeded_path"])
def test_cli_clip_refuses_an_input_unit_the_output_format_cannot_carry(
    tmp_path, capfd, seeded
):
    """A verb that takes no unit of its own: the stream's unit reaches the
    writer unchanged, and OASIS cannot resolve it."""
    source = tmp_path / "in.gds"
    _layout(1e7).write(str(source))
    output = tmp_path / "out.oas"
    if seeded:
        output.write_bytes(_SEED)

    code = main(
        ["clip", str(source), "--cell", "TOP", "-o", str(output), "--format", "json"]
    )

    captured = capfd.readouterr()
    assert code == 1
    assert captured.out == ""
    envelope = json.loads(captured.err)
    assert envelope["error"]["command"] == "clip"
    assert "database unit (10000000.0 um)" in envelope["error"]["message"]
    if seeded:
        assert output.read_bytes() == _SEED
    else:
        assert not output.exists()
