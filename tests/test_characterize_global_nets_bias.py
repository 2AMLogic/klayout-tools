"""Ties that would change a specified bias, and globals declared outside the cell.

Companion to ``test_characterize_global_nets``: offsets between joined nodes,
resistor multipliers and the request's model inputs (issue #12337).
"""

from __future__ import annotations

import pytest

from klayout_tools.characterize_netlist import GlobalNodes, resolve_global_nodes
from klayout_tools.characterize_netlist_reader import ModelInputs
from test_characterize_global_nets import _RAILS, _inverter, _resolve

_ANCHOR_CELL = ".subckt anchor B\nRa B 0 1T\n.ends\n"
_ORDERS = ["vsubs vref", "vref vsubs"]


@pytest.mark.parametrize("order", _ORDERS)
@pytest.mark.parametrize(
    "source",
    [
        "Voffset vsubs vref 0.3",
        "Voffset vsubs vref DC -0.3",
        "Voffset vsubs vref dc=0.3",
        "Voffset vsubs vref PULSE(0 1 1n 1n 1n 1n 10n)",
        "Voffset vsubs vref {shift}",
        "Eoffset vsubs vref A 0 1",
        "Hoffset vsubs vref Vsense 1",
        "Boffset vsubs vref V=0.3",
    ],
)
def test_an_offset_between_joined_nodes_blocks_the_tie(tmp_path, order, source):
    """Which node is grounded would otherwise follow the declaration order."""
    text = _inverter(head=f".global {order}\n", tail=f"{source}\nRref vref 0 1T\n")
    found = _resolve(tmp_path, text)
    assert not found.tie
    assert [node for node, _ in found.floating] == order.split()
    assert all(source.split()[0] in why for _, why in found.floating)


@pytest.mark.parametrize("order", _ORDERS)
@pytest.mark.parametrize("value", ["", "0", "DC 0", "dc=0", "0m"])
def test_nodes_joined_by_a_zero_volt_source_get_one_tie(tmp_path, order, value):
    source = f"Vj vsubs vref {value}\nRref vref 0 1T\n"
    text = _inverter(head=f".global {order}\n", tail=source)
    assert _resolve(tmp_path, text) == GlobalNodes(tie=(order.split()[0],))


@pytest.mark.parametrize("where", ["param_file", "lib"])
def test_a_global_declared_by_a_request_model_input_is_found(tmp_path, where):
    cell = tmp_path / "cell.spice"
    cell.write_text(_inverter(head=""))
    if where == "param_file":
        (tmp_path / "globals.inc").write_text(".global vsubs\n")
        inputs = ModelInputs({"param_file": "globals.inc"}, None, str(tmp_path))
    else:
        (tmp_path / "models.lib").write_text(
            ".lib tt\n.global vsubs\n.endl\n.lib ss\n.global A\n.endl\n"
        )
        inputs = ModelInputs({"lib": "models.lib"}, "tt", str(tmp_path))
    found = resolve_global_nodes(str(cell), "inv_demo", _RAILS, inputs)
    assert found == GlobalNodes(tie=("vsubs",))


@pytest.mark.parametrize(
    ("tail", "reason"),
    [
        ("Rsub vsubs 0 1T m=1e8", "smallest resistor to ground is 10000 ohm"),
        ("Rsub vsubs 0 r=1T m = 1e8", "smallest resistor to ground is 10000 ohm"),
        ("Rsub vsubs 0 1T scale=1e-8", "smallest resistor to ground is 10000 ohm"),
        ("Rsub vsubs 0 1T m={mult}", "not a known number"),
        ("Rsub vsubs 0 1T m=0", "not a known number"),
        ("Rsub vsubs 0 1T tc1=0.01", "not a known number"),
        ("Rsub vsubs 0 -5", "not a known number"),
        (_ANCHOR_CELL + "Xsub vsubs anchor m=1e8", "not a known number"),
        (_ANCHOR_CELL + "Xsub vsubs anchor params: m={k}", "not a known number"),
        (
            _ANCHOR_CELL + ".subckt via P\nXa P anchor\n.ends\nXv vsubs via m=2",
            "not a known number",
        ),
    ],
)
def test_resistor_modifiers_cannot_turn_a_finite_tie_into_a_short(
    tmp_path, tail, reason
):
    found = _resolve(tmp_path, _inverter("", tail=f"{tail}\n"))
    assert not found.tie
    [(_, why)] = found.floating
    assert reason in why


@pytest.mark.parametrize(
    "tail",
    [
        "Rsub vsubs 0 1e20 m=1e8",
        "Rsub vsubs 0 2T m=2 tc1=0",
        _ANCHOR_CELL + "Xsub vsubs anchor m=1",
    ],
)
def test_an_effective_anchor_is_still_tied(tmp_path, tail):
    found = _resolve(tmp_path, _inverter("", tail=f"{tail}\n"))
    assert found == GlobalNodes(tie=("vsubs",))
