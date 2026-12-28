"""Reading the ``--rules`` file's keep-out distances and ``spacing_to``
(issue #11050): what is accepted and each refusal. The process is invented
(``tests/helpers/fill_rules_fixture.py``).
"""

from __future__ import annotations

import re

import pytest

from helpers.fill_rules_fixture import GATE, entry, gate_entry, rules, run, write
from klayout_tools.fill import FillError
from klayout_tools.fill_rules_file import load_fill_rules

_BAD_ENTRIES = [
    ("exclude_layers", [5], "exclude_layers[0] must be a [layer, datatype] pair"),
    ("exclude_layers", ["90/5"], "exclude_layers[0] must be a [layer, datatype] pair"),
    (
        "exclude_layers",
        [{"layer": [90, 5]}],
        "layers[0]: exclude_layers[0]: missing spacing_um",
    ),
    (
        "exclude_layers",
        [{"spacing_um": 1.0}],
        "layers[0]: exclude_layers[0]: missing layer",
    ),
    (
        "exclude_layers",
        [{"layer": [90, 5], "spacing_um": 1.0, "gap": 1}],
        "layers[0]: exclude_layers[0]: unknown key(s) gap",
    ),
    (
        "exclude_layers",
        [{"layer": 90, "spacing_um": 1.0}],
        "exclude_layers[0].layer must be a [layer, datatype] pair",
    ),
    (
        "exclude_layers",
        [{"layer": [90, 5], "spacing_um": -1}],
        "exclude_layers[0].spacing_um must be >= 0, got -1",
    ),
    (
        "exclude_layers",
        [{"layer": [90, 5], "spacing_um": "1"}],
        "exclude_layers[0].spacing_um must be a finite number",
    ),
    ("spacing_to", [], "layers[0]: spacing_to must be an object"),
    (
        "spacing_to",
        {"20": 1.0},
        "layers[0]: spacing_to key '20' must be \"layer/datatype\"",
    ),
    ("spacing_to", {"20/x": 1.0}, "spacing_to key '20/x' must be"),
    ("spacing_to", {"20/0/4": 1.0}, "spacing_to key '20/0/4' must be"),
    ("spacing_to", {"-1/0": 1.0}, "spacing_to key '-1/0' must be"),
    ("spacing_to", {"70000/0": 1.0}, "spacing_to key '70000/0' must be"),
    (
        "spacing_to",
        {"20/0": -1},
        "layers[0]: spacing_to['20/0'] must be >= 0, got -1",
    ),
    (
        "spacing_to",
        {"20/0": "1"},
        "layers[0]: spacing_to['20/0'] must be a finite number",
    ),
    (
        "spacing_to",
        {"20/0": 1.0, "020/0": 2.0},
        "layers[0]: spacing_to names 20/0 twice",
    ),
    (
        "spacing_to",
        {"10/0": 1.0},
        "layers[0]: spacing_to names the entry's own layer 10/0",
    ),
]


@pytest.mark.parametrize(("key", "value", "message"), _BAD_ENTRIES)
def test_a_malformed_keep_out_or_spacing_is_refused(tmp_path, key, value, message):
    bad = entry()
    bad[key] = value

    with pytest.raises(FillError, match=re.escape(message)):
        load_fill_rules(rules(tmp_path, bad))


@pytest.mark.parametrize(
    ("first", "second", "message"),
    [
        (
            {},
            {"spacing_to": {"10/4": 0.3}},
            "layers[1]: spacing_to['10/4'] 10/4 is the fill_layer of layers[0]",
        ),
        (
            {"spacing_to": {"20/4": 0.3}},
            {},
            "layers[0]: spacing_to['20/4'] 20/4 is the fill_layer of layers[1]",
        ),
        (
            {"fill_layer": [[10, 4], [10, 5]]},
            {"spacing_to": {"10/5": 0.3}},
            "layers[1]: spacing_to['10/5'] 10/5 is the fill_layer of layers[0]",
        ),
    ],
)
def test_spacing_to_may_not_name_another_entrys_fill_layer(
    tmp_path, first, second, message
):
    """A neighbour is named by its drawing layer, never by its fill."""
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, entry(**first), gate_entry() | second)
    out = tmp_path / "out.gds"

    with pytest.raises(FillError, match=re.escape(message)):
        run(src, path, out)
    assert not out.exists()


@pytest.mark.parametrize(
    "fill_layer", [[20, 0], [[20, 4], [20, 0]]], ids=["one", "second_of_two"]
)
def test_a_spacing_to_neighbour_may_fill_onto_its_own_drawing_layer(
    tmp_path, fill_layer
):
    """The neighbour is named by its drawing layer, so its fill layer being
    that layer is no other entry's fill being named."""
    path = rules(
        tmp_path,
        entry(spacing_to={"20/0": 0.3}),
        entry(layer=list(GATE), fill_layer=fill_layer),
    )

    assert list(load_fill_rules(path).layers[0].spacing_to) == [GATE]


def test_keep_out_distances_and_neighbour_spacings_are_read_in_file_order(tmp_path):
    path = rules(
        tmp_path,
        entry(
            exclude_layers=[[91, 0], {"layer": [90, 5], "spacing_um": 1.5}],
            spacing_to={"30/0": 0.3, "20/0": 0.2},
        ),
    )

    [rule] = load_fill_rules(path).layers

    assert rule.exclude_layers == ((91, 0), (90, 5))
    assert rule.exclude_spacing_um == (0.0, 1.5)
    assert list(rule.spacing_to.items()) == [((30, 0), 0.3), ((20, 0), 0.2)]
