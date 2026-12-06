"""``[left, bottom, right, top]`` micrometre-box spec entries refuse a
non-finite coordinate (issue #9086). Split from ``test_erc.py`` to respect
the file-size ratchet."""

from __future__ import annotations

import json
import re

import klayout.db as kdb
import pytest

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
