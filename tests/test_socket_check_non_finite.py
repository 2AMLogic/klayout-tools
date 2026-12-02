"""Non-finite numbers in a socket descriptor are refused, not crashed on (#8657).

Python's ``json`` module accepts the non-standard ``Infinity`` / ``-Infinity`` /
``NaN`` tokens on load, and ``_jsonnum.is_number`` admits the resulting
``float``. Before this fix the descriptor validators stopped there, so:

* ``outline.*`` and ``pins[].x/y`` reached an integer dbu conversion and
  escaped ``klt socket-check`` as a raw ``OverflowError`` / ``ValueError``
  traceback (no JSON error envelope on stderr, empty stdout);
* ``pins[].tolerance_um`` passed the ``< 0`` check (``nan < 0`` is False);
* ``budgets[].value`` and ``power_ports.edge_band_um`` were accepted and then
  echoed into the success envelope as non-standard ``Infinity`` / ``NaN``
  tokens, i.e. invalid JSON for a strict consumer.

The policy (settled in the issue, matching ``klt characterize`` #7812 and
``klt gen`` #8104) is to refuse at ``load_socket_descriptor`` with the
module's own ``SocketCheckError``, so the CLI emits the standard error
envelope and exit code 1. ``klt lef-abstract`` loads the same descriptor and
re-raises the loader's message, so it is covered by the loader tests here.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest

from klayout_tools.cli import main
from klayout_tools.lef_abstract import LefAbstractError, run_lef_abstract
from klayout_tools.socket_check import (
    SocketCheckError,
    load_socket_descriptor,
    run_socket_check,
)
from test_socket_check import (
    _basic_descriptor,
    _layout_with_pin,
    _write_layout,
    _write_socket,
)

NON_FINITE = [
    pytest.param(float("inf"), id="inf"),
    pytest.param(float("-inf"), id="-inf"),
    pytest.param(float("nan"), id="nan"),
]


def _outline(key: str) -> Callable[[dict, float], None]:
    def mutate(descriptor: dict, value: float) -> None:
        descriptor["outline"][key] = value

    return mutate


def _pin(key: str) -> Callable[[dict, float], None]:
    def mutate(descriptor: dict, value: float) -> None:
        descriptor["pins"][0][key] = value

    return mutate


def _budget_value(descriptor: dict, value: float) -> None:
    descriptor["budgets"][0]["value"] = value


def _edge_band(descriptor: dict, value: float) -> None:
    descriptor["power_ports"] = {"edge_band_um": value}


#: ``(field path as named in the error message, mutator)`` -- one entry for
#: every numeric field ``_validate_*`` admits through ``is_number``.
FIELDS = [
    pytest.param("outline.x0", _outline("x0"), id="outline.x0"),
    pytest.param("outline.y0", _outline("y0"), id="outline.y0"),
    pytest.param("outline.x1", _outline("x1"), id="outline.x1"),
    pytest.param("outline.y1", _outline("y1"), id="outline.y1"),
    pytest.param("pins[0].x", _pin("x"), id="pins.x"),
    pytest.param("pins[0].y", _pin("y"), id="pins.y"),
    pytest.param("pins[0].tolerance_um", _pin("tolerance_um"), id="pins.tolerance_um"),
    pytest.param("pins[0].width_um", _pin("width_um"), id="pins.width_um"),
    pytest.param("pins[0].height_um", _pin("height_um"), id="pins.height_um"),
    pytest.param("budgets[0].value", _budget_value, id="budgets.value"),
    pytest.param("power_ports.edge_band_um", _edge_band, id="power_ports.edge_band_um"),
]


def _descriptor_with(mutate: Callable[[dict, float], None], value: float) -> dict:
    descriptor = _basic_descriptor()
    mutate(descriptor, value)
    return descriptor


@pytest.mark.parametrize("value", NON_FINITE)
@pytest.mark.parametrize(("field", "mutate"), FIELDS)
def test_loader_refuses_non_finite_descriptor_number(tmp_path, field, mutate, value):
    socket_path = _write_socket(_descriptor_with(mutate, value), tmp_path)

    with pytest.raises(SocketCheckError, match="finite") as excinfo:
        load_socket_descriptor(socket_path)
    assert field in str(excinfo.value)


@pytest.mark.parametrize("value", NON_FINITE)
@pytest.mark.parametrize(("field", "mutate"), FIELDS)
def test_cli_emits_error_envelope_for_non_finite_descriptor_number(
    tmp_path, capsys, field, mutate, value
):
    layout_path = _write_layout(_layout_with_pin(), tmp_path)
    socket_path = _write_socket(_descriptor_with(mutate, value), tmp_path)

    code = main(
        ["socket-check", layout_path, "--socket", socket_path, "--format", "json"]
    )

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    error = json.loads(captured.err)
    assert error["schema_version"] == 1
    assert error["error"]["command"] == "socket-check"
    assert field in error["error"]["message"]
    assert "finite" in error["error"]["message"]


@pytest.mark.parametrize("value", NON_FINITE)
def test_lef_abstract_refuses_non_finite_descriptor_number(tmp_path, value):
    """``lef-abstract`` shares the loader; the refusal surfaces as its own error."""
    layout_path = _write_layout(_layout_with_pin(), tmp_path)
    socket_path = _write_socket(_descriptor_with(_outline("x1"), value), tmp_path)

    with pytest.raises(LefAbstractError, match="finite"):
        run_lef_abstract(
            layout_path,
            socket_path,
            macro_name="TOP",
            cell_library="sky130_fd_sc_hd",
            output_path=str(tmp_path / "out.lef"),
        )


@pytest.mark.parametrize("value", ["inf", "-inf", "nan"])
def test_cli_edge_band_um_override_refuses_non_finite(tmp_path, capsys, value):
    layout_path = _write_layout(_layout_with_pin(), tmp_path)
    socket_path = _write_socket(_basic_descriptor(), tmp_path)

    code = main(
        [
            "socket-check",
            layout_path,
            "--socket",
            socket_path,
            # `=` form: argparse reads a bare `-inf` as an option flag.
            f"--edge-band-um={value}",
            "--format",
            "json",
        ]
    )

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    error = json.loads(captured.err)
    assert error["error"]["command"] == "socket-check"
    assert "edge_band_um" in error["error"]["message"]
    assert "finite" in error["error"]["message"]


@pytest.mark.parametrize("value", [float("inf"), float("-inf"), float("nan")])
def test_run_socket_check_edge_band_um_override_refuses_non_finite(tmp_path, value):
    layout_path = _write_layout(_layout_with_pin(), tmp_path)
    socket_path = _write_socket(_basic_descriptor(), tmp_path)

    with pytest.raises(SocketCheckError, match="edge_band_um.*finite"):
        run_socket_check(layout_path, socket_path, edge_band_um=value)


# ---------------------------------------------------------------------------
# behaviour that must not change
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(_budget_value, id="budgets.value"),
        pytest.param(_pin("tolerance_um"), id="pins.tolerance_um"),
        pytest.param(_pin("width_um"), id="pins.width_um"),
        pytest.param(_edge_band, id="power_ports.edge_band_um"),
    ],
)
def test_finite_extreme_numbers_still_load(tmp_path, mutate):
    socket_path = _write_socket(_descriptor_with(mutate, 1e300), tmp_path)

    descriptor = load_socket_descriptor(socket_path)

    assert descriptor["outline"]["x1"] == 10.0


def test_oversized_integer_is_still_a_socket_check_error(tmp_path):
    """An int too large for a float is non-finite to ``is_finite_number``."""
    descriptor = _basic_descriptor()
    descriptor["budgets"][0]["value"] = 10**400
    socket_path = _write_socket(descriptor, tmp_path)

    with pytest.raises(SocketCheckError, match="budgets\\[0\\].value"):
        load_socket_descriptor(socket_path)


@pytest.mark.parametrize(
    ("field", "mutate"),
    [
        pytest.param("outline.x1", _outline("x1"), id="outline.x1"),
        pytest.param("pins[0].x", _pin("x"), id="pins.x"),
        pytest.param("budgets[0].value", _budget_value, id="budgets.value"),
    ],
)
def test_bool_is_still_refused_as_not_a_number(tmp_path, field, mutate):
    descriptor: dict[str, Any] = _descriptor_with(mutate, True)  # type: ignore[arg-type]
    socket_path = _write_socket(descriptor, tmp_path)

    with pytest.raises(SocketCheckError, match="number") as excinfo:
        load_socket_descriptor(socket_path)
    assert field in str(excinfo.value)


def test_zero_tolerance_and_omitted_optionals_are_unchanged(tmp_path):
    descriptor = _basic_descriptor()
    socket_path = _write_socket(descriptor, tmp_path)

    loaded = load_socket_descriptor(socket_path)

    assert loaded["pins"][0]["tolerance_um"] == 0.0
    assert loaded["pins"][0]["width_um"] is None
    assert loaded["pins"][0]["height_um"] is None
    assert loaded["power_ports"] is None


def test_multi_fault_descriptor_still_reports_first_fault(tmp_path):
    """The finite check sits in each field's existing guard, so check order holds."""
    descriptor = _basic_descriptor()
    descriptor["outline"]["x0"] = "left"  # not a number: reported before the inf
    descriptor["outline"]["x1"] = float("inf")
    socket_path = _write_socket(descriptor, tmp_path)

    with pytest.raises(SocketCheckError, match=r"outline\.x0"):
        load_socket_descriptor(socket_path)
