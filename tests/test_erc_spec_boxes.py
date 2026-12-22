"""``[left, bottom, right, top]`` micrometre-box spec entries refuse a
non-finite coordinate (issue #9086) and report a finite one the layout grid
cannot hold through the error envelope (issue #9829). Split from
``test_erc.py`` to respect the file-size ratchet."""

from __future__ import annotations

import json
import re

import klayout.db as kdb
import pytest

from helpers.erc_substrate_fixtures import _ptie, _run, _spec, _two_rails
from klayout_tools.cli import main
from klayout_tools.erc import ErcError, run_erc, validate_erc_spec

DBU = 0.001

NON_FINITE = [
    pytest.param(float("nan"), id="nan"),
    pytest.param(float("inf"), id="inf"),
    pytest.param(float("-inf"), id="-inf"),
    pytest.param(float("1e400"), id="1e400"),
    pytest.param(10**400, id="huge-int"),
]

_STACKUP = [
    {"name": "poly", "layer": "1/0", "role": "gate"},
    {"name": "li1", "layer": "3/0", "label_layer": "3/5"},
]
_TIE = {"well_layer": "10/0", "tap_layer": "11/0", "connect_to": "li1", "net": "VDD"}
_GOOD_BOX = [0.0, 0.0, 1.0, 1.0]
_NAN_BOX = [0.0, 0.0, float("nan"), 1.0]


def _box(position: int, value) -> list:
    box = list(_GOOD_BOX)
    box[position] = value
    return box


def _tie_spec(**boxes) -> dict:
    return {"stackup": _STACKUP, "ties": [{**_TIE, **boxes}]}


def _write(tmp_path, spec: dict) -> tuple[str, str]:
    """Write ``spec`` and a one-cell layout; return their paths. The spec is
    written with ``json.dumps``, which emits a ``NaN``/``Infinity``
    coordinate as the bare token and a huge int as its integer literal --
    the bytes ``json.load`` then hands the parser."""
    gds = tmp_path / "boxes.gds"
    layout = kdb.Layout()
    layout.dbu = DBU
    layout.create_cell("TOP")
    layout.write(str(gds))
    spec_path = tmp_path / "boxes.erc.json"
    spec_path.write_text(json.dumps(spec))
    return str(gds), str(spec_path)


def _assert_refused(gds: str, spec_path: str, field: str) -> None:
    expected = re.escape(
        f"spec '{spec_path}': {field} must be a 4-number "
        "[left, bottom, right, top] array of finite numbers"
    )
    with pytest.raises(ErcError, match=expected):
        validate_erc_spec(spec_path)
    with pytest.raises(ErcError, match=expected):
        run_erc(gds, spec_path)


@pytest.mark.parametrize("position", range(4))
@pytest.mark.parametrize("value", NON_FINITE)
def test_tap_boxes_refuse_a_non_finite_coordinate(tmp_path, value, position):
    """``ties[].tap_boxes`` refuses ``NaN``/``Infinity``/``1e400``/``10**400``
    in any of the four coordinates. Before the fix ``NaN`` passed the
    ``left >= right`` check (every comparison with it is ``False``),
    ``Infinity`` passed whenever it sat on the far side, and ``10**400``
    escaped ``float()`` as an uncaught ``OverflowError``."""
    gds, spec_path = _write(
        tmp_path, _tie_spec(tap_boxes=[_GOOD_BOX, _box(position, value)])
    )
    _assert_refused(gds, spec_path, "ties[0].tap_boxes[1]")


@pytest.mark.parametrize("position", range(4))
@pytest.mark.parametrize("value", NON_FINITE)
def test_unlabelled_allowed_boxes_refuse_a_non_finite_coordinate(
    tmp_path, value, position
):
    """``nets[].unlabelled_allowed_boxes`` goes through the same shared
    parser under another ``section``, so its refusal names the caller's own
    key path."""
    gds, spec_path = _write(
        tmp_path,
        {
            "stackup": _STACKUP,
            "nets": [
                {
                    "name": "VDD",
                    "roles": ["li1"],
                    "unlabelled_allowed_boxes": [_GOOD_BOX, _box(position, value)],
                }
            ],
        },
    )
    _assert_refused(gds, spec_path, "nets[0].unlabelled_allowed_boxes[1]")


@pytest.mark.parametrize(
    ("field", "spec"),
    [
        ("ties[0].well_boxes[0]", _tie_spec(well_layer=None, well_boxes=[_NAN_BOX])),
        ("ties[0].isolation_boxes[0]", _tie_spec(isolation_boxes=[_NAN_BOX])),
        ("ties[0].well_requires_boxes[0]", _tie_spec(well_requires_boxes=[_NAN_BOX])),
        ("ties[0].well_excludes_boxes[0]", _tie_spec(well_excludes_boxes=[_NAN_BOX])),
        # ``ties[].anchor.box`` (issue #9067) takes the one box, not a list.
        (
            "ties[0].anchor.box",
            _tie_spec(anchor={"role": "li1", "box": _NAN_BOX}),
        ),
        (
            "floating_gate_allowed[0].box[0]",
            {
                "stackup": _STACKUP,
                "floating_gate_allowed": [{"box": _NAN_BOX, "reason": "dummy"}],
            },
        ),
    ],
)
def test_every_box_key_shares_the_refusal(tmp_path, field, spec):
    """The remaining callers of the shared parser inherit the same refusal,
    each under its own key path."""
    gds, spec_path = _write(tmp_path, spec)
    _assert_refused(gds, spec_path, field)


@pytest.mark.parametrize(
    "box",
    [
        [0, 0, 1, 1],
        [-(10**300), 0, 10**300, 1],
        [1e300, -1e300, 1e308, 1e308],
    ],
    ids=["integers", "huge-finite-integers", "huge-finite-floats"],
)
def test_finite_coordinates_still_parse(tmp_path, box):
    """Only non-finite coordinates are refused: a finite box, however large,
    is still a valid declaration."""
    _, spec_path = _write(tmp_path, _tie_spec(tap_boxes=[box]))
    assert validate_erc_spec(spec_path)["status"] == "valid"


def _write_with_geometry(tmp_path, spec: dict) -> tuple[str, str]:
    """:func:`_write` plus a gate, an li1 strap and a ``VDD`` label. An empty
    cell stops the run at "no circuit named 'TOP'", before any box is
    converted, so it cannot reach the code under test."""
    gds, spec_path = _write(tmp_path, spec)
    layout = kdb.Layout()
    layout.read(gds)
    top = layout.top_cell()
    top.shapes(layout.layer(1, 0)).insert(kdb.Box(0, 0, 1000, 1000))
    top.shapes(layout.layer(3, 0)).insert(kdb.Box(0, 0, 2000, 1000))
    top.shapes(layout.layer(3, 5)).insert(kdb.Text("VDD", 500, 500))
    layout.write(gds)
    return gds, spec_path


def _net_box(box) -> dict:
    return {
        "stackup": _STACKUP,
        "nets": [{"name": "VDD", "roles": ["li1"], "unlabelled_allowed_boxes": [box]}],
    }


#: One spec per box key that reaches a ``kdb.Box`` conversion. ``ties[]``
#: keys share ``_boxes_region``; ``unlabelled_allowed_boxes`` and
#: ``anchor.box`` convert on their own.
_OVERFLOW_SPECS = {
    "unlabelled_allowed_boxes": _net_box,
    "tap_boxes": lambda box: _tie_spec(tap_boxes=[box]),
    "well_boxes": lambda box: _tie_spec(well_layer=None, well_boxes=[box]),
    "well_requires_boxes": lambda box: _tie_spec(well_requires_boxes=[box]),
    "well_excludes_boxes": lambda box: _tie_spec(well_excludes_boxes=[box]),
    "anchor.box": lambda box: _tie_spec(anchor={"role": "li1", "box": box}),
}


@pytest.mark.parametrize("extent", [1e300, 1e12], ids=["1e300", "1e12"])
@pytest.mark.parametrize("key", _OVERFLOW_SPECS)
def test_out_of_range_box_exits_through_the_error_envelope(
    tmp_path, capsys, key, extent
):
    """A finite coordinate the layout grid cannot hold is a spec error, not a
    traceback. KLayout reports ``1e300`` as a bare ``RuntimeError`` wrapping an
    ``OverflowError`` and ``1e12`` as a ``TypeError``; both used to escape
    ``klt erc`` with an empty stdout and no envelope (issue #9829)."""
    gds, spec_path = _write_with_geometry(
        tmp_path, _OVERFLOW_SPECS[key]([0.0, 0.0, extent, extent])
    )
    with pytest.raises(ErcError, match="exceeds the layout grid range"):
        run_erc(gds, spec_path)

    assert main(["erc", gds, spec_path, "--format", "json"]) == 1
    streams = capsys.readouterr()
    assert streams.out == ""
    envelope = json.loads(streams.err)
    assert "schema_version" in envelope
    assert envelope["error"]["command"] == "erc"
    assert "exceeds the layout grid range" in envelope["error"]["message"]


def test_out_of_range_box_error_names_the_box_and_the_key(tmp_path):
    """The message must say which box to shrink: its coordinates, and the
    key where the call site knows it."""
    gds, spec_path = _write_with_geometry(tmp_path, _net_box([0.0, 0.0, 1e12, 1e12]))
    with pytest.raises(ErcError) as caught:
        run_erc(gds, spec_path)
    message = str(caught.value)
    assert "[0.0, 0.0, 1000000000000.0, 1000000000000.0]" in message
    assert "unlabelled_allowed_boxes" in message


def test_box_just_inside_the_grid_still_runs(tmp_path):
    """The guard reports only what the grid cannot hold: 1e6 um is 1e9 dbu at
    a 0.001 um grid, inside KLayout's 32-bit coordinate range, so a very
    large box keeps working."""
    gds, spec_path = _write_with_geometry(tmp_path, _net_box([0.0, 0.0, 1e6, 1e6]))
    report = run_erc(gds, spec_path)
    assert report["nets"][0]["name"] == "VDD"


@pytest.mark.parametrize("extent", [1e300, 1e12], ids=["1e300", "1e12"])
def test_out_of_range_isolation_box_is_an_erc_error(tmp_path, extent):
    """``ties[].isolation_boxes`` converts only for a live (non-degenerate)
    tie, so it needs the substrate fixture rather than the one-cell layout
    above. It shares ``_boxes_region`` with the other ``ties[]`` keys."""
    layout, _ = _two_rails()
    spec = _spec(
        [_ptie("p1", "VSS"), _ptie("p2", "VSS2", isolation_boxes=[[-1, 4, extent, 7]])]
    )
    with pytest.raises(ErcError, match="exceeds the layout grid range"):
        _run(tmp_path, layout, spec, deck="sky130")
