"""GDS2 database-unit range for `klt draw` (issue #10312).

KLayout's GDS2 writer stores the database unit twice in the `UNITS` record --
in user units (micrometres) and in metres -- through an encoder that writes
anything below `1e-77` as a silent zero and asserts on `16**63` and above. A
finite `params.dbu_um` beyond that range used to reach the writer, which
printed its own `ERROR:` line ahead of the JSON envelope and left a truncated
file in place of any existing output. These tests pin the refusal at field
validation and the round-trip of nearby controls. Around powers of 16 the
writer can also overflow a mantissa within the exponent range.
"""

import json
import math
import subprocess
import sys

import klayout.db as kdb
import pytest

from klayout_tools.draw import REQUEST_SCHEMA, DrawError, draw

#: The writer's floor, ``1e-77``, on the metre value ``dbu * 1e-6``.
_LOW = 1e-71
#: The largest value the 7-bit excess-64 exponent field can carry lies just
#: below this, the writer's assertion point.
_HIGH = 16.0**63

_LOW_INSIDE = [_LOW, math.nextafter(_LOW, math.inf), 1e-70, 1e-65]
_LOW_OUTSIDE = [math.nextafter(_LOW, 0.0), 1e-72, 1e-90]
_USER_UNIT_POWER = 16.0**-29
_METRE_UNIT_POWER = _USER_UNIT_POWER * 1e6
_HIGH_INSIDE = [_HIGH * (1.0 - 1e-8), 1e75, 1e70]
_HIGH_OUTSIDE = [_HIGH, 1e80, 1e300]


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
    coordinate conversion cannot overflow and only the DBU encoding varies."""
    return [{"layer": [66, 20], "rect_um": [0, 0, 10 * dbu_um, 10 * dbu_um]}]


def _read_back(output):
    layout = kdb.Layout()
    layout.read(str(output))
    return layout


@pytest.mark.parametrize(
    "dbu_um",
    _LOW_OUTSIDE + _HIGH_OUTSIDE,
    ids=[_id(v) for v in _LOW_OUTSIDE + _HIGH_OUTSIDE],
)
def test_out_of_range_dbu_is_refused_before_any_write(tmp_path, dbu_um):
    output = tmp_path / "out.gds"
    params = {"dbu_um": dbu_um, "shapes": _shapes(dbu_um)}

    with pytest.raises(DrawError, match=r"params\.dbu_um") as excinfo:
        draw(_request(params, output))

    assert "GDS2" in str(excinfo.value)
    assert not output.exists()


def test_refused_dbu_leaves_an_existing_output_byte_identical(tmp_path):
    output = tmp_path / "out.gds"
    output.write_bytes(b"pre-existing output\x00\xff")
    params = {"dbu_um": 1e80, "shapes": _shapes(1e80)}

    with pytest.raises(DrawError, match=r"params\.dbu_um"):
        draw(_request(params, output))

    assert output.read_bytes() == b"pre-existing output\x00\xff"


@pytest.mark.parametrize(
    "dbu_um",
    _LOW_INSIDE
    + _HIGH_INSIDE
    + [math.nextafter(_USER_UNIT_POWER, 0.0), math.nextafter(_METRE_UNIT_POWER, 0.0)],
    ids=_id,
)
def test_in_range_dbu_is_written_and_preserved(tmp_path, dbu_um):
    output = tmp_path / "out.gds"

    report = draw(_request({"dbu_um": dbu_um, "shapes": _shapes(dbu_um)}, output))

    assert report["dbu_um"] == dbu_um
    layout = _read_back(output)
    assert layout.dbu == pytest.approx(dbu_um, rel=1e-12, abs=0)
    box = layout.top_cell().bbox()
    assert (box.width(), box.height()) == (10, 10)


@pytest.mark.parametrize(
    "dbu_um",
    [_USER_UNIT_POWER, _METRE_UNIT_POWER, math.nextafter(_USER_UNIT_POWER, math.inf)],
    ids=_id,
)
def test_mantissa_overflow_in_either_units_real(tmp_path, dbu_um):
    # Which powers overflow depends on the platform's log(). Read both reals
    # directly from KLayout's writer: Layout.read only exposes the metre real.
    layout = kdb.Layout()
    layout.dbu = dbu_um
    layout.create_cell("TOP")
    data = layout.write_bytes(kdb.SaveLayoutOptions())
    start = data.index(bytes.fromhex("00140305")) + 4  # UNITS record header
    units = []
    for pos in (start, start + 8):
        exponent = data[pos] - 64
        mantissa = int.from_bytes(data[pos + 1 : pos + 8], "big")
        units.append(mantissa * 16.0 ** (exponent - 14))

    output = tmp_path / "out.gds"
    request = _request({"dbu_um": dbu_um, "shapes": _shapes(dbu_um)}, output)
    if units == pytest.approx([dbu_um, dbu_um * 1e-6], rel=1e-12, abs=0):
        draw(request)
        assert _read_back(output).dbu == pytest.approx(dbu_um, rel=1e-12, abs=0)
    else:
        with pytest.raises(DrawError, match=r"params\.dbu_um"):
            draw(request)
        assert not output.exists()


@pytest.mark.parametrize(
    "name", ["out.gds", "OUT.GDS", "out.gds.gz", "out.gds2", "out.stream", "out"]
)
def test_check_follows_the_writers_gds2_format_selection(tmp_path, name):
    """GDS2 is selected by extension and kept for a name KLayout cannot
    resolve; the refusal follows the same selection."""
    output = tmp_path / name
    params = {"dbu_um": 1e80, "shapes": _shapes(1e80)}

    with pytest.raises(DrawError, match=r"params\.dbu_um"):
        draw(_request(params, output))

    assert not output.exists()


@pytest.mark.parametrize("name", ["out.oas", "out.oas.gz"])
def test_other_stream_formats_are_not_range_checked(tmp_path, name):
    """OASIS has no such limit, so the GDS2 bounds do not apply to it."""
    output = tmp_path / name
    dbu_um = 1e-90

    draw(_request({"dbu_um": dbu_um, "shapes": _shapes(dbu_um)}, output))

    layout = _read_back(output)
    assert layout.dbu == pytest.approx(dbu_um, rel=1e-12, abs=0)


def _run_cli(args, cwd):
    return subprocess.run(
        [sys.executable, "-m", "klayout_tools.cli", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize("seeded", [False, True], ids=["fresh_path", "seeded_path"])
def test_cli_out_of_range_dbu_leaves_one_envelope_on_stderr(tmp_path, seeded):
    """The regression from the issue: under ``--format json`` the whole of
    stderr is one envelope -- no writer ``ERROR:`` line ahead of it -- and the
    output path is untouched."""
    (tmp_path / "p.json").write_text(
        json.dumps(
            {"dbu_um": 1e80, "shapes": [{"layer": [66, 20], "rect_um": [0, 0, 1, 1]}]}
        )
    )
    output = tmp_path / "out.gds"
    sentinel = b"pre-existing output\x00\xff"
    if seeded:
        output.write_bytes(sentinel)

    proc = _run_cli(
        ["draw", "--params", "p.json", "-o", "out.gds", "--format", "json"], tmp_path
    )

    assert proc.returncode == 1
    assert proc.stdout == ""
    envelope = json.loads(proc.stderr)
    assert envelope["error"]["command"] == "draw"
    assert "params.dbu_um" in envelope["error"]["message"]
    if seeded:
        assert output.read_bytes() == sentinel
    else:
        assert not output.exists()
