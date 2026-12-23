"""Target units the output format cannot carry, for `klt rescale` (issue
#10381).

`klt draw` already refuses a `params.dbu_um` its output format cannot carry
(GDS2 in #10312, OASIS in #10325); `klt rescale` reached the writer with one.
An OASIS target above one metre exited 0 and replaced the output with a file
KLayout's reader rejects, a GDS2 target below the `UNITS` floor read back as a
zero unit, one above its ceiling surfaced the writer's own assertion, and a
far larger one a traceback from the grid check. These tests pin the refusal --
made before the stream is read -- on both sides of each format's limit, and
reopen every accepted control.
"""

from __future__ import annotations

import json
import math

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.rescale import RescaleError, run_rescale

#: The unit at the OASIS reader's resolution floor, ``1e-6`` per micron.
_OASIS_BOUND = 1e6
#: ``1 / nextafter(1e6, inf)`` rounds to exactly ``1e-6``, so the first double
#: above the bound is still read back and the one after it is the first not.
_OASIS_LAST_ACCEPTED = math.nextafter(_OASIS_BOUND, math.inf)
_OASIS_FIRST_REFUSED = math.nextafter(_OASIS_LAST_ACCEPTED, math.inf)
#: The GDS2 writer's floor, ``1e-77``, on the metre value ``dbu * 1e-6``.
_GDS2_LOW = 1e-71
_GDS2_BELOW_LOW = math.nextafter(_GDS2_LOW, 0.0)
#: The writer's assertion point: the 7-bit excess-64 exponent ends below it.
_GDS2_HIGH = 16.0**63
_GDS2_BELOW_HIGH = _GDS2_HIGH * (1.0 - 1e-8)
#: A unit whose metre value is a power of 16, where the mantissa can overflow.
_METRE_UNIT_POWER = 16.0**-29 * 1e6

_SEED = b"pre-existing output\x00\xff"
#: The fixture's box edge in source units: 10 and 16 both divide it.
_EDGE = 80

# (input name, the input's unit, the target unit)
_OASIS_REFUSED = [
    ("in.gds", _OASIS_FIRST_REFUSED, _OASIS_FIRST_REFUSED),
    ("in.gds", 1e6, 1e7),
    ("in.gds", 1e6, 1e80),
    ("in.oas", 1e-300, 2.0**-1024),  # 1 / dbu overflows to infinity
]
_GDS2_REFUSED = [
    ("in.gds", 16.0**62, _GDS2_HIGH),
    ("in.gds", 1e75, 1e76),
    ("in.gds", 1e6, 1e80),
    ("in.oas", _GDS2_BELOW_LOW, _GDS2_BELOW_LOW),
    ("in.oas", 1e-72, 1e-72),
]
# (input name, the input's unit, the target unit, the factor between them)
_OASIS_ACCEPTED = [
    ("in.gds", 1e5, _OASIS_BOUND, 10),
    ("in.gds", _OASIS_LAST_ACCEPTED, _OASIS_LAST_ACCEPTED, 1),
    ("in.oas", 1e-91, 1e-90, 10),  # the GDS2 floor does not apply to OASIS
]
_GDS2_ACCEPTED = [
    ("in.gds", 1e74, 1e75, 10),
    ("in.gds", _GDS2_BELOW_HIGH, _GDS2_BELOW_HIGH, 1),
    ("in.oas", 1e-72, _GDS2_LOW, 10),
    ("in.gds", 1e6, 1e7, 10),  # the OASIS bound does not apply to GDS2
]


def _case_id(case):
    return "->".join(repr(value) for value in case[1:3])


def _write_input(path, dbu_um):
    """One cell holding a square of `_EDGE` database units, written by
    KLayout's own writer in the format the name selects."""
    layout = kdb.Layout()
    layout.dbu = dbu_um
    layout.create_cell("TOP").shapes(layout.layer(66, 20)).insert(
        kdb.Box(0, 0, _EDGE, _EDGE)
    )
    options = kdb.SaveLayoutOptions()
    options.set_format_from_filename(str(path))
    layout.write(str(path), options)
    return path


def _read_back(path):
    layout = kdb.Layout()
    layout.read(str(path))
    return layout


def _assert_refused(tmp_path, source, target, name, seeded, words):
    """The target is refused naming itself and the format, and the directory
    is left as it was: the output absent or byte-identical, nothing staged."""
    source_path = _write_input(tmp_path / source[0], source[1])
    output = tmp_path / name
    if seeded:
        output.write_bytes(_SEED)
    before = sorted(path.name for path in tmp_path.iterdir())

    with pytest.raises(RescaleError) as excinfo:
        run_rescale(str(source_path), str(output), target_dbu=target)

    assert f"the target dbu={target}" in str(excinfo.value)
    assert words in str(excinfo.value)
    assert sorted(path.name for path in tmp_path.iterdir()) == before
    if seeded:
        assert output.read_bytes() == _SEED


def _assert_rescaled(tmp_path, source, target, factor, name):
    source_path = _write_input(tmp_path / source[0], source[1])
    output = tmp_path / name
    output.write_bytes(_SEED)

    report = run_rescale(str(source_path), str(output), target_dbu=target)

    assert (report["target_dbu_um"], report["factor"]) == (target, factor)
    layout = _read_back(output)
    assert layout.dbu == pytest.approx(target, rel=1e-12, abs=0.0)
    box = layout.top_cell().bbox()
    assert (box.width(), box.height()) == (_EDGE // factor, _EDGE // factor)


@pytest.mark.parametrize("seeded", [False, True], ids=["fresh_path", "seeded_path"])
@pytest.mark.parametrize("name", ["out.oas", "out.oas.gz"])
@pytest.mark.parametrize("case", _OASIS_REFUSED, ids=_case_id)
def test_a_target_oasis_cannot_resolve_is_refused_before_any_write(
    tmp_path, case, name, seeded
):
    source_name, source_dbu, target = case
    _assert_refused(
        tmp_path, (source_name, source_dbu), target, name, seeded, "OASIS stream"
    )


@pytest.mark.parametrize("seeded", [False, True], ids=["fresh_path", "seeded_path"])
@pytest.mark.parametrize("name", ["out.gds", "out.stream"])
@pytest.mark.parametrize("case", _GDS2_REFUSED, ids=_case_id)
def test_a_target_gds2_cannot_encode_is_refused_before_any_write(
    tmp_path, case, name, seeded
):
    source_name, source_dbu, target = case
    _assert_refused(
        tmp_path, (source_name, source_dbu), target, name, seeded, "GDS2 UNITS record"
    )


@pytest.mark.parametrize("name", ["out.oas", "out.oas.gz"])
@pytest.mark.parametrize("case", _OASIS_ACCEPTED, ids=_case_id)
def test_a_target_oasis_resolves_is_written_and_read_back(tmp_path, case, name):
    source_name, source_dbu, target, factor = case
    _assert_rescaled(tmp_path, (source_name, source_dbu), target, factor, name)


@pytest.mark.parametrize("name", ["out.gds", "out.stream"])
@pytest.mark.parametrize("case", _GDS2_ACCEPTED, ids=_case_id)
def test_a_target_gds2_encodes_is_written_and_read_back(tmp_path, case, name):
    source_name, source_dbu, target, factor = case
    _assert_rescaled(tmp_path, (source_name, source_dbu), target, factor, name)


@pytest.mark.parametrize(
    ("name", "words"),
    [
        ("out.gds", "GDS2 UNITS record"),
        ("OUT.GDS", "GDS2 UNITS record"),
        ("out.gds.gz", "GDS2 UNITS record"),
        ("out.gds2", "GDS2 UNITS record"),
        ("out", "GDS2 UNITS record"),
        ("out.OaS", "GDS2 UNITS record"),
        ("OUT.OAS", "OASIS stream"),
    ],
)
def test_the_refusal_follows_the_writers_format_selection(tmp_path, name, words):
    """The limit applied is the one of the format the output name selects on
    write, including GDS2 for a name KLayout cannot resolve. `1e80` is beyond
    both, so every name refuses it and says which format it could not carry."""
    _assert_refused(tmp_path, ("in.gds", 1e6), 1e80, name, True, words)


@pytest.mark.parametrize(
    "target",
    [_METRE_UNIT_POWER, math.nextafter(_METRE_UNIT_POWER, 0.0)],
    ids=repr,
)
def test_a_gds2_mantissa_overflow_is_refused_where_the_writer_has_one(tmp_path, target):
    """Inside the exponent range the writer can still lose a mantissa at a
    power of 16, and which powers do depends on the platform's log(). Read the
    two UNITS reals KLayout encodes here and hold `klt rescale` to them."""
    layout = kdb.Layout()
    layout.dbu = target
    layout.create_cell("TOP")
    data = layout.write_bytes(kdb.SaveLayoutOptions())
    start = data.index(bytes.fromhex("00140305")) + 4  # UNITS record header
    units = []
    for pos in (start, start + 8):
        exponent = data[pos] - 64
        mantissa = int.from_bytes(data[pos + 1 : pos + 8], "big")
        units.append(mantissa * 16.0 ** (exponent - 14))

    if units == pytest.approx([target, target * 1e-6], rel=1e-12, abs=0):
        _assert_rescaled(tmp_path, ("in.oas", target), target, 1, "out.gds")
    else:
        _assert_refused(
            tmp_path, ("in.oas", target), target, "out.gds", True, "GDS2 UNITS record"
        )


# --- CLI ----------------------------------------------------------------------


@pytest.mark.parametrize("seeded", [False, True], ids=["fresh_path", "seeded_path"])
@pytest.mark.parametrize(
    ("source", "target", "name"),
    [
        (("in.gds", 1e6), 1e7, "out.oas"),  # exited 0 with an unreadable file
        (("in.gds", 1e6), 1e7, "out.oas.gz"),
        (("in.gds", 1e75), 1e76, "out.gds"),  # the writer's own assertion text
        (("in.gds", 1e75), 1e76, "out.stream"),
        (("in.gds", 1e6), 1e80, "out.gds"),  # a traceback from the grid check
        (("in.oas", 1e-72), 1e-72, "out.gds"),  # exited 0 with a zero unit
    ],
    ids=lambda value: value if isinstance(value, str) else repr(value),
)
def test_cli_refusal_is_one_envelope_and_leaves_the_output_alone(
    tmp_path, capfd, source, target, name, seeded
):
    """The regression from the issue: under ``--format json`` a refused target
    exits 1 with empty stdout, the whole of stderr -- native writer lines
    included -- is one envelope naming the target unit, and the output path is
    untouched."""
    source_path = _write_input(tmp_path / source[0], source[1])
    output = tmp_path / name
    if seeded:
        output.write_bytes(_SEED)

    code = main(
        [
            "rescale",
            str(source_path),
            "--dbu",
            repr(target),
            "-o",
            str(output),
            "--format",
            "json",
        ]
    )

    captured = capfd.readouterr()
    assert code == 1
    assert captured.out == ""
    envelope = json.loads(captured.err)
    assert envelope["error"]["command"] == "rescale"
    assert f"the target dbu={target}" in envelope["error"]["message"]
    if seeded:
        assert output.read_bytes() == _SEED
    else:
        assert not output.exists()


@pytest.mark.parametrize(
    ("source", "target", "name"),
    [(("in.gds", 1e5), _OASIS_BOUND, "out.oas"), (("in.gds", 1e74), 1e75, "out.gds")],
    ids=["oasis_bound", "gds2_in_range"],
)
def test_cli_in_range_target_replaces_the_output_and_reads_back(
    tmp_path, capfd, source, target, name
):
    source_path = _write_input(tmp_path / source[0], source[1])
    output = tmp_path / name
    output.write_bytes(_SEED)

    code = main(
        [
            "rescale",
            str(source_path),
            "--dbu",
            repr(target),
            "-o",
            str(output),
            "--format",
            "json",
        ]
    )

    assert code == 0
    report = json.loads(capfd.readouterr().out)
    assert (report["target_dbu_um"], report["factor"]) == (target, 10)
    assert _read_back(output).dbu == pytest.approx(target, rel=1e-12, abs=0.0)


def test_cli_text_refusal_names_the_target_unit(tmp_path, capfd):
    source_path = _write_input(tmp_path / "in.gds", 1e6)
    output = tmp_path / "out.oas"

    code = main(["rescale", str(source_path), "--dbu", "1e7", "-o", str(output)])

    captured = capfd.readouterr()
    assert code == 1
    assert captured.out == ""
    assert captured.err.startswith("klt rescale: the target dbu=10000000.0 cannot be")
    assert not output.exists()
