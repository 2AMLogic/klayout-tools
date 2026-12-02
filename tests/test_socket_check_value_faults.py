"""Descriptor values that used to escape ``klt socket-check``'s error envelope
(issue #8636).

Every unusable descriptor value must surface as a ``SocketCheckError`` -- which
the CLI renders as the JSON error envelope with exit 1 -- never a raw
``TypeError`` / ``OverflowError`` traceback:

* a JSON array/object for ``pins[].direction`` / ``pins[].use`` (unhashable, so
  the frozenset membership test itself raised), and
* a JSON integer too large for ``float()`` in any converted numeric field.

Fixtures come from ``test_socket_check`` (a sibling of ``test_socket_check_label``
does the same), so this file stays under the per-file size ratchet.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools.cli import main
from klayout_tools.socket_check import SocketCheckError, load_socket_descriptor
from test_socket_check import (
    _basic_descriptor,
    _layout_with_pin,
    _write_layout,
    _write_socket,
)

# ---------------------------------------------------------------------------
# descriptor values that used to escape the error envelope (issue #8636)
#
# Every unusable descriptor value must surface as a SocketCheckError (-> the
# JSON error envelope, exit 1), never a raw TypeError/OverflowError traceback.
# ---------------------------------------------------------------------------

#: A valid JSON integer literal that is too large for ``float()``.
_HUGE = 10**400

_DIRECTION_MESSAGE = (
    "socket descriptor 'pins[0].direction' must be one of: "
    "FEEDTHRU, INOUT, INPUT, OUTPUT"
)
_USE_MESSAGE = (
    "socket descriptor 'pins[0].use' must be one of: "
    "ANALOG, CLOCK, GROUND, POWER, SIGNAL"
)
_PIN_X_MESSAGE = "socket descriptor 'pins[0].x' is required and must be a finite number"
_PIN_Y_MESSAGE = "socket descriptor 'pins[0].y' is required and must be a finite number"
_TOLERANCE_MESSAGE = (
    "socket descriptor 'pins[0].tolerance_um' must be a finite, non-negative number"
)
_BUDGET_MESSAGE = (
    "socket descriptor 'budgets[0].value' is required and must be a finite number"
)
_EDGE_BAND_MESSAGE = (
    "socket descriptor 'power_ports.edge_band_um' must be a finite, non-negative number"
)
_OUTLINE_ORDER_MESSAGE = "socket descriptor 'outline' must satisfy x1 > x0 and y1 > y0"


def _outline_message(key: str) -> str:
    return f"socket descriptor 'outline.{key}' is required and must be a finite number"


def _unit_outline(**overrides) -> dict:
    outline = {"x0": 0, "y0": 0, "x1": 1, "y1": 1}
    outline.update(overrides)
    return outline


def _with_pin(**fields) -> dict:
    pin = _basic_descriptor()["pins"][0]
    pin.update(fields)
    return _basic_descriptor(pins=[pin])


# (id, descriptor, expected diagnostic). Each descriptor is otherwise valid.
_ESCAPING_DESCRIPTORS = [
    *(
        pytest.param(
            _with_pin(direction=bad), _DIRECTION_MESSAGE, id=f"direction-{label}"
        )
        for label, bad in (("list", []), ("object", {}), ("list-of-str", ["a"]))
    ),
    *(
        pytest.param(_with_pin(use=bad), _USE_MESSAGE, id=f"use-{label}")
        for label, bad in (("list", []), ("object", {}), ("list-of-str", ["a"]))
    ),
    pytest.param(
        _basic_descriptor(outline=_unit_outline(x0=-_HUGE)),
        _outline_message("x0"),
        id="outline-x0-negative",
    ),
    pytest.param(
        _basic_descriptor(outline=_unit_outline(y0=-_HUGE)),
        _outline_message("y0"),
        id="outline-y0-negative",
    ),
    pytest.param(
        _basic_descriptor(outline=_unit_outline(x1=_HUGE)),
        _outline_message("x1"),
        id="outline-x1-positive",
    ),
    pytest.param(
        _basic_descriptor(outline=_unit_outline(y1=_HUGE)),
        _outline_message("y1"),
        id="outline-y1-positive",
    ),
    pytest.param(_with_pin(x=_HUGE), _PIN_X_MESSAGE, id="pin-x"),
    pytest.param(_with_pin(y=-_HUGE), _PIN_Y_MESSAGE, id="pin-y"),
    pytest.param(_with_pin(tolerance_um=_HUGE), _TOLERANCE_MESSAGE, id="pin-tolerance"),
    pytest.param(
        _basic_descriptor(
            budgets=[{"name": "r", "value": _HUGE, "unit": "ohm", "notes": None}]
        ),
        _BUDGET_MESSAGE,
        id="budget-value",
    ),
    pytest.param(
        _basic_descriptor(power_ports={"edge_band_um": _HUGE}),
        _EDGE_BAND_MESSAGE,
        id="power-ports-edge-band",
    ),
]


@pytest.mark.parametrize(("descriptor", "message"), _ESCAPING_DESCRIPTORS)
def test_loader_raises_socket_check_error_for_values_that_used_to_crash(
    tmp_path, descriptor, message
):
    socket_path = _write_socket(descriptor, tmp_path)
    with pytest.raises(SocketCheckError) as excinfo:
        load_socket_descriptor(socket_path)
    assert str(excinfo.value) == message


@pytest.mark.parametrize(("descriptor", "message"), _ESCAPING_DESCRIPTORS)
def test_cli_emits_error_envelope_for_values_that_used_to_crash(
    tmp_path, capsys, descriptor, message
):
    layout_path = _write_layout(_layout_with_pin(), tmp_path)
    socket_path = _write_socket(descriptor, tmp_path)

    exit_code = main(
        ["socket-check", layout_path, "--socket", socket_path, "--format", "json"]
    )

    captured = capsys.readouterr()
    # Exit status alone cannot catch the regression: the uncaught-exception path
    # also exits 1 -- but with an empty envelope and a traceback on stderr.
    assert exit_code == 1
    assert captured.out == ""
    envelope = json.loads(captured.err)
    assert envelope["schema_version"] == 1
    assert envelope["error"]["command"] == "socket-check"
    assert envelope["error"]["message"] == message


@pytest.mark.parametrize("bad", ["BAD", 7, True])
def test_non_string_scalar_pin_enums_keep_the_same_diagnostic(tmp_path, bad):
    """Controls: ordinary bad values already took the 'must be one of' error."""
    for field, message in (("direction", _DIRECTION_MESSAGE), ("use", _USE_MESSAGE)):
        socket_path = _write_socket(_with_pin(**{field: bad}), tmp_path)
        with pytest.raises(SocketCheckError) as excinfo:
            load_socket_descriptor(socket_path)
        assert str(excinfo.value) == message


def test_omitted_null_and_valid_pin_enums_normalise_as_before(tmp_path):
    omitted = load_socket_descriptor(_write_socket(_with_pin(), tmp_path))
    assert omitted["pins"][0]["direction"] is None
    assert omitted["pins"][0]["use"] is None

    nulled = load_socket_descriptor(
        _write_socket(_with_pin(direction=None, use=None), tmp_path)
    )
    assert nulled["pins"][0]["direction"] is None
    assert nulled["pins"][0]["use"] is None

    valid = load_socket_descriptor(
        _write_socket(_with_pin(direction="INOUT", use="POWER"), tmp_path)
    )
    assert valid["pins"][0]["direction"] == "INOUT"
    assert valid["pins"][0]["use"] == "POWER"


def test_large_but_representable_integers_still_normalise(tmp_path):
    """Control: only an int beyond float range is refused; 10**300 still fits."""
    big = 10**300
    descriptor = _basic_descriptor(
        outline=_unit_outline(x0=-big, y0=-big, x1=big, y1=big),
        pins=[
            {
                "name": "VDD",
                "layer": [67, 20],
                "x": big,
                "y": -big,
                "tolerance_um": big,
            }
        ],
        budgets=[{"name": "r", "value": big, "unit": "ohm", "notes": None}],
        power_ports={"edge_band_um": big},
    )
    loaded = load_socket_descriptor(_write_socket(descriptor, tmp_path))

    assert loaded["outline"] == {
        "x0": -1e300,
        "y0": -1e300,
        "x1": 1e300,
        "y1": 1e300,
    }
    pin = loaded["pins"][0]
    assert (pin["x"], pin["y"], pin["tolerance_um"]) == (1e300, -1e300, 1e300)
    assert loaded["budgets"][0]["value"] == 1e300
    assert loaded["power_ports"]["edge_band_um"] == 1e300


@pytest.mark.parametrize(
    ("descriptor", "expected"),
    [
        pytest.param(_with_pin(x=_HUGE, direction="BAD"), _PIN_X_MESSAGE, id="pin-x"),
        pytest.param(_with_pin(y=_HUGE, use=["a"]), _PIN_Y_MESSAGE, id="pin-y"),
        *(
            pytest.param(
                _basic_descriptor(outline=_unit_outline(**{field: value})),
                _outline_message(field),
                id=f"inverted-{field}",
            )
            for field, value in (
                ("x0", _HUGE),
                ("x1", -_HUGE),
                ("y0", _HUGE),
                ("y1", -_HUGE),
            )
        ),
        pytest.param(
            _basic_descriptor(outline=_unit_outline(x0=1, x1=0)),
            _OUTLINE_ORDER_MESSAGE,
            id="inverted-finite",
        ),
    ],
)
def test_multi_fault_descriptor_reports_the_first_invalid_field(
    tmp_path, descriptor, expected
):
    socket_path = _write_socket(descriptor, tmp_path)
    with pytest.raises(SocketCheckError) as excinfo:
        load_socket_descriptor(socket_path)
    assert str(excinfo.value) == expected
