"""A ``[layer, datatype]`` pair outside KLayout's integer range is refused,
not crashed on (issue #10966).

``socket_descriptor._is_layer_pair`` accepted any Python integer, and a supply
pin's ``layer``/``metal_layer`` is the one descriptor value that reaches
``klayout.db`` as a layer: ``socket_power_ports`` passes it to
``Layout.find_layer``, which raises ``TypeError`` above 2147483647. That
escaped ``klt socket-check`` as a raw traceback -- empty stdout, no JSON error
envelope -- while the same number anywhere else, or on a signal pin, got an
ordinary report.

The refusal now sits in the shared descriptor loader, after each field's shape
check, so it covers every ``[layer, datatype]`` field whatever the pin's
``use`` -- and ``klt lef-abstract``, which shares the loader and has its own
``find_layer`` call. The accepted range is ``0..2147483647`` for both
components: the upper bound is KLayout's signed 32-bit storage, and a negative
value names no stream layer. A negative value used to be accepted and simply
never matched (an ordinary exit ``3`` report); it is a descriptor error now.

Fixtures come from ``test_socket_check`` (as ``test_socket_check_non_finite``
does), so this file stays under the per-file size ratchet.
"""

from __future__ import annotations

import json
from typing import Any

import jsonschema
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
    _load_schema,
    _write_layout,
    _write_socket,
)

#: KLayout's largest signed 32-bit integer: the last value ``find_layer`` takes.
_MAX = 2147483647


def _pin_pair(key: str):
    def mutate(descriptor: dict, pair: list, use: str | None) -> None:
        descriptor["pins"][0].update({key: pair, "use": use})

    return mutate


def _reserved_layers(descriptor: dict, pair: list, use: str | None) -> None:
    descriptor["reserved_layers"] = [pair]
    descriptor["pins"][0]["use"] = use


def _allowed_layers(descriptor: dict, pair: list, use: str | None) -> None:
    descriptor["power_ports"] = {"allowed_layers": [pair]}
    descriptor["pins"][0]["use"] = use


#: ``(field as the error names it, how to set it, where it is normalised)``.
FIELDS = [
    pytest.param(
        "pins[0].layer", _pin_pair("layer"), ("pins", 0, "layer"), id="pins.layer"
    ),
    pytest.param(
        "pins[0].metal_layer",
        _pin_pair("metal_layer"),
        ("pins", 0, "metal_layer"),
        id="pins.metal_layer",
    ),
    pytest.param(
        "reserved_layers[0]", _reserved_layers, ("reserved_layers", 0), id="reserved"
    ),
    pytest.param(
        "power_ports.allowed_layers[0]",
        _allowed_layers,
        ("power_ports", "allowed_layers", 0),
        id="power_ports.allowed_layers",
    ),
]

#: ``(position in the pair, value, component as the error names it)``.
OUT_OF_RANGE = [
    pytest.param(0, _MAX + 1, "layer number", id="layer-number-above-max"),
    pytest.param(1, _MAX + 1, "datatype", id="datatype-above-max"),
    pytest.param(0, -1, "layer number", id="negative-layer-number"),
    pytest.param(1, -1, "datatype", id="negative-datatype"),
]

#: ``None`` omits ``use``: the fixture's ``VDD`` is then a supply by the name
#: heuristic, which is how the issue reproduces the traceback.
PIN_USES = [
    pytest.param("POWER", id="supply"),
    pytest.param("SIGNAL", id="signal"),
    pytest.param(None, id="use-omitted"),
]


def _descriptor(mutate, pair: list, use: str | None) -> dict:
    descriptor = _basic_descriptor()
    mutate(descriptor, pair, use)
    return descriptor


def _out_of_range(field: str, value: int, component: str) -> str:
    return (
        f"socket descriptor '{field}' must be a [layer, datatype] pair of "
        f"integers in 0..{_MAX} (got {value} as its {component})"
    )


def _at(descriptor: dict, path: tuple) -> Any:
    for key in path:
        descriptor = descriptor[key]
    return descriptor


def _run_cli(layout_path: str, socket_path: str) -> int:
    return main(
        ["socket-check", layout_path, "--socket", socket_path, "--format", "json"]
    )


# ---------------------------------------------------------------------------
# the refusal: loader, CLI, and the path that used to crash
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("use", PIN_USES)
@pytest.mark.parametrize(("position", "value", "component"), OUT_OF_RANGE)
@pytest.mark.parametrize(("field", "mutate", "path"), FIELDS)
def test_loader_refuses_a_layer_pair_outside_klayout_range(
    tmp_path, field, mutate, path, position, value, component, use
):
    pair = [67, 20]
    pair[position] = value
    socket_path = _write_socket(_descriptor(mutate, pair, use), tmp_path)

    with pytest.raises(SocketCheckError) as excinfo:
        load_socket_descriptor(socket_path)

    assert str(excinfo.value) == _out_of_range(field, value, component)


@pytest.mark.parametrize("use", PIN_USES)
@pytest.mark.parametrize(("position", "value", "component"), OUT_OF_RANGE)
@pytest.mark.parametrize(("field", "mutate", "path"), FIELDS)
def test_cli_emits_the_error_envelope_for_a_layer_pair_outside_klayout_range(
    tmp_path, capsys, field, mutate, path, position, value, component, use
):
    layout_path = _write_layout(_layout_with_pin(), tmp_path)
    pair = [67, 20]
    pair[position] = value
    socket_path = _write_socket(_descriptor(mutate, pair, use), tmp_path)

    exit_code = _run_cli(layout_path, socket_path)

    captured = capsys.readouterr()
    # Exit status alone cannot catch the regression: the uncaught TypeError
    # also exits 1 -- but with an empty envelope and a traceback on stderr.
    assert exit_code == 1
    assert captured.out == ""
    assert "Traceback" not in captured.err
    envelope = json.loads(captured.err)
    assert envelope["schema_version"] == 1
    assert envelope["error"]["command"] == "socket-check"
    assert envelope["error"]["message"] == _out_of_range(field, value, component)


@pytest.mark.parametrize("key", ["layer", "metal_layer"])
@pytest.mark.parametrize(
    ("position", "component"), [(0, "layer number"), (1, "datatype")]
)
def test_run_socket_check_refuses_the_supply_pin_that_reached_find_layer(
    tmp_path, key, position, component
):
    """The issue's reproduction. No ``power_ports`` object is needed: the
    ``power_ports`` facts look every supply pin's conductor up regardless."""
    layout_path = _write_layout(_layout_with_pin(), tmp_path)
    pair = [67, 20]
    pair[position] = 3000000000
    socket_path = _write_socket(_descriptor(_pin_pair(key), pair, None), tmp_path)

    with pytest.raises(SocketCheckError, match=key) as excinfo:
        run_socket_check(layout_path, socket_path)

    assert str(excinfo.value) == _out_of_range(f"pins[0].{key}", 3000000000, component)


def test_lef_abstract_refuses_a_layer_pair_outside_klayout_range(tmp_path):
    """``lef-abstract`` shares the loader, so the refusal surfaces as its own
    error before its own ``find_layer`` call is reached."""
    layout_path = _write_layout(_layout_with_pin(), tmp_path)
    socket_path = _write_socket(
        _descriptor(_pin_pair("layer"), [_MAX + 1, 0], None), tmp_path
    )

    with pytest.raises(LefAbstractError, match=r"pins\[0\].layer.*in 0\.\.2147483647"):
        run_lef_abstract(
            layout_path,
            socket_path,
            macro_name="TOP",
            cell_library="sky130_fd_sc_hd",
            output_path=str(tmp_path / "out.lef"),
        )


# ---------------------------------------------------------------------------
# what must not change
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("field", "mutate", "path"), FIELDS)
@pytest.mark.parametrize("pair", [[_MAX, _MAX], [0, 0]], ids=["largest", "zero"])
def test_the_range_bounds_are_accepted(tmp_path, capsys, field, mutate, path, pair):
    layout_path = _write_layout(_layout_with_pin(), tmp_path)
    socket_path = _write_socket(_descriptor(mutate, pair, "POWER"), tmp_path)

    descriptor = load_socket_descriptor(socket_path)
    exit_code = _run_cli(layout_path, socket_path)

    captured = capsys.readouterr()
    assert _at(descriptor, path) == tuple(pair)
    # A supply pin's conductor lookup is what used to throw; with the largest
    # value it runs, and the invocation ends as an ordinary report.
    assert exit_code in (0, 3)
    assert captured.err == ""
    assert json.loads(captured.out)["status"] in ("pass", "fail")


#: A wrong-shape value for each field and the message it has always raised: the
#: range refusal is a second step and must not reword the first.
_SHAPE_FAULTS = [
    pytest.param(
        _pin_pair("layer"),
        [67],
        "socket descriptor 'pins[0].layer' must be a [layer, datatype] pair "
        "of integers",
        id="pins.layer",
    ),
    pytest.param(
        _pin_pair("metal_layer"),
        [67],
        "socket descriptor 'pins[0].metal_layer' must be a [layer, datatype] "
        "pair of integers or null",
        id="pins.metal_layer",
    ),
    pytest.param(
        _reserved_layers,
        [67],
        "socket descriptor 'reserved_layers[0]' must be a [layer, datatype] "
        "pair of integers",
        id="reserved_layers",
    ),
    pytest.param(
        _allowed_layers,
        [67],
        "socket descriptor 'power_ports.allowed_layers' must be a list of "
        "[layer, datatype] pairs of integers or null",
        id="power_ports.allowed_layers",
    ),
]


@pytest.mark.parametrize(("mutate", "pair", "message"), _SHAPE_FAULTS)
def test_a_wrong_shape_keeps_the_message_it_always_had(tmp_path, mutate, pair, message):
    socket_path = _write_socket(_descriptor(mutate, pair, "POWER"), tmp_path)

    with pytest.raises(SocketCheckError) as excinfo:
        load_socket_descriptor(socket_path)

    assert str(excinfo.value) == message


def test_an_out_of_range_layer_is_reported_ahead_of_a_later_pin_fault(tmp_path):
    """``layer`` precedes ``x`` in the descriptor, so it is the fault named.
    Before the fix the pair passed validation and the ``x`` fault was."""
    descriptor = _basic_descriptor()
    descriptor["pins"][0].update(layer=[_MAX + 1, 0], x="no")
    socket_path = _write_socket(descriptor, tmp_path)

    with pytest.raises(SocketCheckError) as excinfo:
        load_socket_descriptor(socket_path)

    assert str(excinfo.value) == _out_of_range(
        "pins[0].layer", _MAX + 1, "layer number"
    )


@pytest.mark.parametrize(
    ("overrides", "field", "value", "component"),
    [
        pytest.param(
            {"reserved_layers": [[64, 20], [67, _MAX + 1]]},
            "reserved_layers[1]",
            _MAX + 1,
            "datatype",
            id="reserved_layers",
        ),
        pytest.param(
            {"power_ports": {"allowed_layers": [[68, 20], [-1, 0]]}},
            "power_ports.allowed_layers[1]",
            -1,
            "layer number",
            id="power_ports.allowed_layers",
        ),
    ],
)
def test_the_first_out_of_range_pair_is_the_one_named(
    tmp_path, overrides, field, value, component
):
    socket_path = _write_socket(_basic_descriptor(**overrides), tmp_path)

    with pytest.raises(SocketCheckError) as excinfo:
        load_socket_descriptor(socket_path)

    assert str(excinfo.value) == _out_of_range(field, value, component)


# ---------------------------------------------------------------------------
# the schema document states the same range
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("field", "mutate", "path"), FIELDS)
@pytest.mark.parametrize("pair", [[_MAX + 1, 0], [0, -1]], ids=["above", "negative"])
def test_schema_document_refuses_a_layer_pair_outside_klayout_range(
    field, mutate, path, pair
):
    with pytest.raises(jsonschema.exceptions.ValidationError):
        jsonschema.validate(
            instance=_descriptor(mutate, pair, "POWER"), schema=_load_schema()
        )


@pytest.mark.parametrize(("field", "mutate", "path"), FIELDS)
def test_schema_document_accepts_the_largest_layer_value(field, mutate, path):
    jsonschema.validate(
        instance=_descriptor(mutate, [_MAX, _MAX], "POWER"), schema=_load_schema()
    )
