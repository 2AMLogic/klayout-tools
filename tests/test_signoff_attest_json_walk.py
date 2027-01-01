"""The dotted-field JSON walker item 8's metric bindings and item 9's pin
references share (issue #12507).

:func:`~klayout_tools.signoff_attest_pins.json_nodes` keeps every node on the
walk so item 8 can read the corner label of the list element a digit segment
selected. Item 9 reads only the leaf, through ``json_node``, and must behave
exactly as before: a label on the way to a pin is not its business.
"""

from __future__ import annotations

import json

import pytest

from helpers.signoff_item9 import OK_ARGV, make_inventory, make_repo
from klayout_tools.signoff_attest import build_attestation
from klayout_tools.signoff_attest_pins import json_node, json_nodes
from test_signoff_attest_item8_corner_label import _CITED, _ROWS, _repo


def test_item9_pin_reference_through_a_labelled_list_resolves_as_before(tmp_path):
    repo = make_repo(tmp_path)
    (repo / "config").mkdir()
    (repo / "config" / "toolchain.json").write_text(
        json.dumps({"tools": [{"corner": "ss", "commit": "a1b2c3d4e5f6"}]})
    )
    reference = {"from": "config/toolchain.json", "key": "tools.0.commit"}
    inventory = make_inventory(
        repo,
        pins={
            "pdk": {"name": "sky130A", "revision": "0fe599b2"},
            "tools": {"ngspice": reference},
        },
        testbenches=["tb/a.spice"],
        cold_start={"argv": OK_ARGV},
    )

    envelope = build_attestation(9, inventory)

    assert envelope["status"] == "pass"
    (tools,) = [
        c
        for c in envelope["attestation"]["checks"]
        if c["check"] == "pin" and c["role"] == "tools"
    ]
    assert tools == {
        "check": "pin",
        "role": "tools",
        "passed": True,
        "value": {"ngspice": "a1b2c3d4e5f6"},
        "resolved_from": {"ngspice": reference},
    }


@pytest.mark.parametrize(
    ("field", "leaf"),
    [
        ("result.1.fmax_mhz", 300.0),
        ("result.1", _ROWS[1]),
        ("status", "pass"),
        ("result.2.fmax_mhz", None),  # past the end of the list
        ("result.x.fmax_mhz", None),  # a list takes digit segments only
        ("result.1.fmax_mhz.unit", None),  # below a scalar
        ("absent", None),
    ],
)
def test_json_node_is_the_last_node_of_the_walk(tmp_path, field, leaf):
    repo = _repo(tmp_path, result=_ROWS)

    nodes = json_nodes(str(repo), _CITED, field)

    assert json_node(str(repo), _CITED, field) == leaf
    if leaf is None:
        assert nodes is None
    else:
        assert nodes[0] == json.loads((repo / _CITED).read_text())
        assert nodes[-1] == leaf
        assert len(nodes) == field.count(".") + 2


def test_json_nodes_of_an_unreadable_file_is_none(tmp_path):
    repo = _repo(tmp_path, result=_ROWS)
    (repo / _CITED).write_text("{not json")

    assert json_nodes(str(repo), _CITED, "result") is None
    assert json_nodes(str(repo), "sim/absent.json", "result") is None
    assert json_node(str(repo), _CITED, "result") is None
