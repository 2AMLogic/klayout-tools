"""A finite socket-descriptor number can still be too large for the layout (#10959).

The loader knows no database unit and accepts any finite number
(``tests/test_socket_check_non_finite.py``). The checks then round
``outline.*``, ``pins[].x``/``y`` and ``pins[].tolerance_um`` to database-unit
integers, and past KLayout's signed 32-bit coordinate range that raised:

* on a supply pin's probe box -- a ``RuntimeError`` wrapping ``OverflowError``
  for ``1e300`` um, a ``TypeError`` for ``3e6`` um and for a value one
  database unit past the range -- while a signal pin at the same position was
  an ordinary ``misplaced`` violation;
* on ``round()`` once ``value / dbu`` is itself infinite (``1e308`` um), for
  any pin and for ``outline.*``;
* on the ``power_ports`` corridors, which run to the outline's corners, so a
  huge ``outline`` passed unless a supply pin's conductor was drawn.

Each escaped ``klt socket-check`` as a Python traceback with an empty stdout.
``run_socket_check`` now refuses such a value before any check runs, with the
standard error envelope and exit code 1, naming the field and the range for
that layout -- for signal and supply pins alike, which turns the signal-pin
``misplaced`` verdict and the huge-outline pass into refusals too (the
deliberate choice recorded in the issue).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable

import pytest

from klayout_tools.cli import main
from klayout_tools.socket_check import SocketCheckError, run_socket_check
from test_socket_check import (
    _basic_descriptor,
    _layout_with_pin,
    _supply_descriptor,
    _supply_layout,
    _write_layout,
    _write_socket,
)
from test_socket_check_non_finite import _outline, _pin

#: Database unit of ``_layout_with_pin``'s layout.
_DBU_UM = 0.001

#: The last absolute coordinate the checks accept at that database unit:
#: 2147483646 dbu, KLayout's signed 32-bit coordinate range less the one
#: database unit either side a pin's position is probed.
_LAST_IN_RANGE_UM = 2147483646 * _DBU_UM

#: Magnitudes past it, each of which raised before the fix (see the module
#: docstring).
_PAST_RANGE = [
    pytest.param(1e300, id="1e300"),
    pytest.param(3e6, id="3e6"),
    pytest.param(2147483.647, id="one-dbu-past"),
    pytest.param(1e308, id="1e308"),
]


def _signal_pin(key: str) -> Callable[[dict, float], None]:
    """The default pin as a signal pin. It keeps its ``VDD`` name, whose label
    ``_layout_with_pin`` draws, so the ``pins`` check goes on to convert the
    pin's position; no port is measured for it."""

    def mutate(descriptor: dict, value: float) -> None:
        descriptor["pins"][0]["use"] = "SIGNAL"
        descriptor["pins"][0][key] = value

    return mutate


def _lower_outline(key: str) -> Callable[[dict, float], None]:
    """A lower outline corner, negated: a positive value there is refused by
    the loader's ``x1 > x0`` rule before any range could be known."""

    def mutate(descriptor: dict, value: float) -> None:
        descriptor["outline"][key] = -value

    return mutate


def _outline_without_pins(key: str) -> Callable[[dict, float], None]:
    def mutate(descriptor: dict, value: float) -> None:
        descriptor["pins"] = []
        descriptor["outline"][key] = value

    return mutate


#: ``(field path as named in the error message, mutator)`` -- one entry for
#: every descriptor value the checks convert to database units.
RANGE_FIELDS = [
    pytest.param("outline.x0", _lower_outline("x0"), id="outline.x0"),
    pytest.param("outline.y0", _lower_outline("y0"), id="outline.y0"),
    pytest.param("outline.x1", _outline("x1"), id="outline.x1"),
    pytest.param("outline.y1", _outline("y1"), id="outline.y1"),
    pytest.param("outline.x1", _outline_without_pins("x1"), id="outline.x1.no-pins"),
    pytest.param("pins[0].x", _pin("x"), id="supply-pin.x"),
    pytest.param("pins[0].y", _pin("y"), id="supply-pin.y"),
    pytest.param("pins[0].x", _signal_pin("x"), id="signal-pin.x"),
    pytest.param("pins[0].y", _signal_pin("y"), id="signal-pin.y"),
    pytest.param(
        "pins[0].tolerance_um",
        _signal_pin("tolerance_um"),
        id="signal-pin.tolerance_um",
    ),
]


def _descriptor_with(mutate: Callable[[dict, float], None], value: float) -> dict:
    descriptor = _basic_descriptor()
    mutate(descriptor, value)
    return descriptor


def _run_cli(layout_path: str, socket_path: str) -> int:
    return main(
        ["socket-check", layout_path, "--socket", socket_path, "--format", "json"]
    )


def _pins_check(report: dict) -> dict:
    return next(c for c in report["checks"] if c["name"] == "pins")


# ---------------------------------------------------------------------------
# past the range: refused through the error envelope
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", _PAST_RANGE)
@pytest.mark.parametrize(("field", "mutate"), RANGE_FIELDS)
def test_run_socket_check_refuses_value_past_coordinate_range(
    tmp_path, field, mutate, value
):
    layout_path = _write_layout(_layout_with_pin(), tmp_path)
    socket_path = _write_socket(_descriptor_with(mutate, value), tmp_path)

    with pytest.raises(SocketCheckError, match=re.escape(field)):
        run_socket_check(layout_path, socket_path)


@pytest.mark.parametrize("value", _PAST_RANGE)
@pytest.mark.parametrize(("field", "mutate"), RANGE_FIELDS)
def test_cli_emits_error_envelope_for_value_past_coordinate_range(
    tmp_path, capsys, field, mutate, value
):
    layout_path = _write_layout(_layout_with_pin(), tmp_path)
    socket_path = _write_socket(_descriptor_with(mutate, value), tmp_path)

    code = _run_cli(layout_path, socket_path)

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    error = json.loads(captured.err)
    assert error["schema_version"] == 1
    assert error["error"]["command"] == "socket-check"
    assert field in error["error"]["message"]


@pytest.mark.parametrize("value", [1e300, 1e308], ids=["1e300", "1e308"])
def test_outline_past_coordinate_range_is_refused_under_a_drawn_port(
    tmp_path, capsys, value
):
    """The ``power_ports`` corridors run from a port to the outline's corners,
    so before the fix a huge outline raised only once a supply pin's conductor
    was drawn."""
    layout_path = _write_layout(_supply_layout(), tmp_path)
    descriptor = _supply_descriptor(power_ports={})
    descriptor["outline"]["x1"] = value
    socket_path = _write_socket(descriptor, tmp_path)

    code = _run_cli(layout_path, socket_path)

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    error = json.loads(captured.err)
    assert error["error"]["command"] == "socket-check"
    assert "outline.x1" in error["error"]["message"]


def test_range_message_states_the_range_for_this_layout(tmp_path, capsys):
    """The limit follows the layout's database unit: 1e7 um is past the range
    at 0.001 um, and an ordinary off-position pin at 0.005 um."""
    descriptor = _basic_descriptor(reserved_layers=[])
    descriptor["pins"][0]["x"] = 1e7
    socket_path = _write_socket(descriptor, tmp_path)

    layout_path = _write_layout(_layout_with_pin(), tmp_path)
    code = _run_cli(layout_path, socket_path)

    captured = capsys.readouterr()
    assert code == 1
    message = json.loads(captured.err)["error"]["message"]
    assert "'pins[0].x'" in message
    assert "-2147483.646..2147483.646 um" in message
    assert "0.001 um database unit" in message
    assert "(got 10000000.0)" in message

    layout_path = _write_layout(_layout_with_pin(dbu_um=0.005), tmp_path)
    code = _run_cli(layout_path, socket_path)

    captured = capsys.readouterr()
    assert code == 3
    assert captured.err == ""
    report = json.loads(captured.out)
    assert report["dbu_um"] == 0.005
    assert [v["reason"] for v in _pins_check(report)["violations"]] == ["misplaced"]


def test_range_error_in_text_format_names_the_field(tmp_path, capsys):
    socket_path = _write_socket(
        _descriptor_with(_pin("x"), 1e300), tmp_path, "socket.json"
    )
    layout_path = _write_layout(_layout_with_pin(), tmp_path)

    code = main(["socket-check", layout_path, "--socket", socket_path])

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert captured.err.startswith("klt socket-check: ")
    assert "'pins[0].x'" in captured.err


# ---------------------------------------------------------------------------
# inside the range: the verdict is unchanged
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("sign", [1.0, -1.0], ids=["positive", "negative"])
@pytest.mark.parametrize("use", ["POWER", "SIGNAL"], ids=["supply", "signal"])
def test_position_at_the_range_limit_keeps_its_verdict(tmp_path, capsys, sign, use):
    """One database unit inside the limit a pin is graded as usual: its label
    is far from the declared position, and a supply pin's probe still builds."""
    descriptor = _basic_descriptor(reserved_layers=[])
    descriptor["pins"][0].update(use=use, x=sign * _LAST_IN_RANGE_UM)
    layout_path = _write_layout(_layout_with_pin(), tmp_path)
    socket_path = _write_socket(descriptor, tmp_path)

    code = _run_cli(layout_path, socket_path)

    captured = capsys.readouterr()
    assert code == 3
    assert captured.err == ""
    report = json.loads(captured.out)
    (violation,) = _pins_check(report)["violations"]
    assert violation["reason"] == "misplaced"
    assert violation["expected"]["x_um"] == sign * _LAST_IN_RANGE_UM
    ports = report["power_ports"]["ports"]
    if use == "SIGNAL":
        assert ports == []
    else:
        assert [port["geometry_source"] for port in ports] == ["none"]


def test_tolerance_at_the_range_limit_still_grades(tmp_path, capsys):
    layout_path = _write_layout(_layout_with_pin(x_um=3.0, y_um=3.0), tmp_path)
    descriptor = _basic_descriptor(reserved_layers=[])
    descriptor["pins"][0]["tolerance_um"] = _LAST_IN_RANGE_UM

    code = _run_cli(layout_path, _write_socket(descriptor, tmp_path))

    captured = capsys.readouterr()
    assert code == 0
    assert json.loads(captured.out)["status"] == "pass"

    descriptor["pins"][0]["tolerance_um"] = 2147483.647
    code = _run_cli(layout_path, _write_socket(descriptor, tmp_path, "past_range.json"))

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    message = json.loads(captured.err)["error"]["message"]
    assert "'pins[0].tolerance_um'" in message


def test_outline_at_the_range_limit_still_grades_power_ports(tmp_path):
    """A supply pin's corridor runs to the outline's far corner one database
    unit inside the limit: VSS no longer touches the right edge."""
    layout_path = _write_layout(_supply_layout(), tmp_path)
    descriptor = _supply_descriptor(power_ports={})
    descriptor["outline"]["x1"] = _LAST_IN_RANGE_UM
    socket_path = _write_socket(descriptor, tmp_path)

    report = run_socket_check(layout_path, socket_path)

    check = next(c for c in report["checks"] if c["name"] == "power_ports")
    assert check["violations"] == [
        {"pin": "VSS", "reason": "interior_only", "use": "GROUND"}
    ]
    vss = next(p for p in report["power_ports"]["ports"] if p["name"] == "VSS")
    assert vss["edge_distance_um"]["right"] == 2147473.646
