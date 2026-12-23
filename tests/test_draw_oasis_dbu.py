"""OASIS database-unit limit for `klt draw` (issue #10325).

KLayout's OASIS writer stores the *resolution* -- database units per micron,
``1 / dbu`` -- in the START record, and its reader refuses one below ``1e-6``
with ``Invalid resolution of ...``. An infinite resolution instead reads back
as a zero database unit. Exercise both limits and read back every accepted
control.
"""

import json
import math

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.draw import DEFAULT_DBU_UM, REQUEST_SCHEMA, DrawError, draw
from klayout_tools.draw_validation import OASIS_DBU_UM_MAX, OASIS_RESOLUTION_MIN

#: The unit in microns corresponding to the reader's resolution floor.
_BOUND = 1e6
#: ``1 / nextafter(1e6, inf)`` rounds to exactly ``1e-6``, so the first double
#: above the bound is still accepted and the one after it is the first refused.
_LAST_ACCEPTED = math.nextafter(_BOUND, math.inf)
_FIRST_REFUSED = math.nextafter(_LAST_ACCEPTED, math.inf)
#: The reciprocal of 2**-1024 is 2**1024, just beyond the binary64 range.
_LARGEST_OVERFLOWING_DBU = 2.0**-1024

_ACCEPTED = [
    _LAST_ACCEPTED,
    _BOUND,
    math.nextafter(_BOUND, 0.0),
    999999.5,
    999999.0,
    1e5,
    1.0,
    DEFAULT_DBU_UM,
    1e-90,
    1e-300,
    math.nextafter(_LARGEST_OVERFLOWING_DBU, math.inf),
]
_BELOW_RESOLUTION_FLOOR = [
    _FIRST_REFUSED,
    1000000.5,
    1000001.0,
    1e7,
    1e9,
    1e12,
    1e20,
    1e40,
    1e70,
    1e80,
]
_OVERFLOWING_RESOLUTION = [5e-324, _LARGEST_OVERFLOWING_DBU]
_REFUSED = _BELOW_RESOLUTION_FLOOR + _OVERFLOWING_RESOLUTION
_OASIS_NAMES = ["out.oas", "out.oas.gz"]


def _id(value):
    return repr(value)


def _request(params, output):
    return {
        "schema": REQUEST_SCHEMA,
        "params": params,
        "options": {"output": str(output)},
    }


def _shapes(dbu_um):
    """A 10 x 10 database-unit square at whatever unit is under test, so
    coordinate conversion cannot overflow and only the resolution varies."""
    return [{"layer": [66, 20], "rect_um": [0, 0, 10 * dbu_um, 10 * dbu_um]}]


def _read_back(output):
    layout = kdb.Layout()
    layout.read(str(output))
    return layout


def _raw_resolution_verdict(dbu_um, output):
    """Write one layout with KLayout's own OASIS writer and read it back.

    Returns the recovered unit (zero for an infinite resolution), or raises
    the reader's ``Invalid resolution`` error.
    """
    layout = kdb.Layout()
    layout.dbu = dbu_um
    layout.create_cell("TOP").shapes(layout.layer(66, 20)).insert(kdb.Box(0, 0, 10, 10))
    options = kdb.SaveLayoutOptions()
    options.set_format_from_filename(str(output))
    layout.write(str(output), options)
    return _read_back(output).dbu


def test_bound_is_the_readers_resolution_floor():
    """A resolution of ``1e-6`` database units per micron represents one metre."""
    assert OASIS_RESOLUTION_MIN == 1e-6
    assert OASIS_DBU_UM_MAX == _BOUND
    assert 1.0 / OASIS_DBU_UM_MAX == OASIS_RESOLUTION_MIN


@pytest.mark.parametrize("name", _OASIS_NAMES)
@pytest.mark.parametrize("dbu_um", _REFUSED, ids=[_id(v) for v in _REFUSED])
def test_out_of_range_dbu_is_refused_before_any_write(tmp_path, name, dbu_um):
    output = tmp_path / name
    params = {"dbu_um": dbu_um, "shapes": _shapes(dbu_um)}

    with pytest.raises(DrawError, match=r"params\.dbu_um") as excinfo:
        draw(_request(params, output))

    assert "OASIS" in str(excinfo.value)
    assert not output.exists()


def test_refused_dbu_leaves_an_existing_output_byte_identical(tmp_path):
    output = tmp_path / "out.oas"
    sentinel = b"pre-existing output\x00\xff"
    output.write_bytes(sentinel)
    dbu_um = 1e80

    with pytest.raises(DrawError, match=r"params\.dbu_um"):
        draw(_request({"dbu_um": dbu_um, "shapes": _shapes(dbu_um)}, output))

    assert output.read_bytes() == sentinel


@pytest.mark.parametrize("dbu_um", _BELOW_RESOLUTION_FLOOR)
def test_klayout_rejects_resolutions_below_its_floor(tmp_path, dbu_um):
    with pytest.raises(RuntimeError, match="Invalid resolution"):
        _raw_resolution_verdict(dbu_um, tmp_path / "raw.oas")


@pytest.mark.parametrize("dbu_um", _OVERFLOWING_RESOLUTION)
def test_klayout_reads_an_overflowing_resolution_as_zero_dbu(tmp_path, dbu_um):
    assert _raw_resolution_verdict(dbu_um, tmp_path / "raw.oas") == 0.0


@pytest.mark.parametrize("name", _OASIS_NAMES)
@pytest.mark.parametrize("dbu_um", _ACCEPTED, ids=[_id(v) for v in _ACCEPTED])
def test_in_range_dbu_is_written_and_preserved(tmp_path, name, dbu_um):
    output = tmp_path / name

    report = draw(_request({"dbu_um": dbu_um, "shapes": _shapes(dbu_um)}, output))

    assert report["dbu_um"] == dbu_um
    layout = _read_back(output)
    assert layout.dbu == pytest.approx(dbu_um, rel=1e-12, abs=0.0)
    box = layout.top_cell().bbox()
    assert (box.width(), box.height()) == (10, 10)


def test_the_written_resolution_decides_not_the_unit_itself(tmp_path):
    """The first double above the bound still writes a resolution of exactly
    ``1e-6`` -- the floor -- so KLayout reads it back and `klt draw` must
    keep accepting it."""
    dbu_um = _LAST_ACCEPTED

    assert _raw_resolution_verdict(dbu_um, tmp_path / "raw.oas") == pytest.approx(
        dbu_um, rel=1e-12
    )
    output = tmp_path / "out.oas"
    draw(_request({"dbu_um": dbu_um, "shapes": _shapes(dbu_um)}, output))

    assert _read_back(output).dbu == pytest.approx(dbu_um, rel=1e-12)


@pytest.mark.parametrize("name", ["out.oas", "OUT.OAS", "out.oas.gz"])
def test_check_follows_the_writers_oasis_format_selection(tmp_path, name):
    """OASIS is selected by extension; the refusal follows the same selection."""
    output = tmp_path / name
    dbu_um = 1e80

    with pytest.raises(DrawError, match=r"params\.dbu_um"):
        draw(_request({"dbu_um": dbu_um, "shapes": _shapes(dbu_um)}, output))

    assert not output.exists()


@pytest.mark.parametrize(
    "name", ["out.gds", "out.gds.gz", "out.OaS", "out.stream", "out"]
)
def test_gds2_output_is_not_held_to_the_oasis_bound(tmp_path, name):
    """GDS2 has no such limit. A name KLayout cannot resolve -- including a
    mixed-case `.OaS` -- is written as GDS2, so it is not checked either."""
    output = tmp_path / name
    dbu_um = 1e7

    draw(_request({"dbu_um": dbu_um, "shapes": _shapes(dbu_um)}, output))

    assert _read_back(output).dbu == pytest.approx(dbu_um, rel=1e-12)


def test_omitted_dbu_keeps_the_default_unit(tmp_path):
    """Only an explicit ``params.dbu_um`` is at issue: without one the default
    unit is written and reads back as before."""
    output = tmp_path / "out.oas"

    report = draw(_request({"shapes": _shapes(DEFAULT_DBU_UM)}, output))

    assert report["dbu_um"] == DEFAULT_DBU_UM
    assert _read_back(output).dbu == pytest.approx(DEFAULT_DBU_UM)


@pytest.mark.parametrize("name", _OASIS_NAMES)
@pytest.mark.parametrize("dbu_um", [1e80, _LARGEST_OVERFLOWING_DBU])
@pytest.mark.parametrize("seeded", [False, True], ids=["fresh_path", "seeded_path"])
def test_cli_refusal_is_one_envelope_on_stderr(tmp_path, capsys, name, dbu_um, seeded):
    """The regression from the issue: under ``--format json`` a refused unit
    exits 1, stdout is empty, stderr is a single envelope and the output path
    is untouched."""
    output = tmp_path / name
    sentinel = b"pre-existing output\x00\xff"
    if seeded:
        output.write_bytes(sentinel)
    params = json.dumps({"dbu_um": dbu_um, "shapes": _shapes(dbu_um)})

    code = main(["draw", "--params", params, "-o", str(output), "--format", "json"])

    assert code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    envelope = json.loads(captured.err)
    assert envelope["error"]["command"] == "draw"
    assert "params.dbu_um" in envelope["error"]["message"]
    if seeded:
        assert output.read_bytes() == sentinel
    else:
        assert not output.exists()
