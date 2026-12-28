"""Dependency validation and ordering for fill rules with ``enclosed_by`` (#11066)."""

from __future__ import annotations

import json
import re

import pytest

from helpers.fill_rules_fixture import (
    FIN,
    FIN_FILL,
    FIN_FILL2,
    VIA_FILL,
    docstring_examples,
    entry,
    gate_entry,
    reference_json,
    rules,
    run,
    split_entry,
    via_entry,
    write,
)
from klayout_tools.cli import main
from klayout_tools.fill import FillError
from klayout_tools.fill_rules_file import fill_order, load_fill_rules, parse_fill_rules

_GROUP = {"fill_layer": list(FIN_FILL), "margin_um": 0.1}

#: Malformed ``enclosed_by`` values of an entry, with what each is told.
_BAD_GROUPS = [
    (5, "layers[0]: enclosed_by must be an array of groups, got 5"),
    ([5], "layers[0]: enclosed_by[0] must be a JSON object, got 5"),
    ([{}], "layers[0]: enclosed_by[0]: missing fill_layer, margin_um"),
    (
        [{"fill_layer": [20, 4]}],
        "layers[0]: enclosed_by[0]: missing margin_um",
    ),
    (
        [{"margin_um": 0.1}],
        "layers[0]: enclosed_by[0]: missing fill_layer",
    ),
    (
        [dict(_GROUP, margin=1)],
        "layers[0]: enclosed_by[0]: unknown key(s) margin",
    ),
    (
        [{"fill_layer": [20], "margin_um": 0.1}],
        "layers[0]: enclosed_by[0].fill_layer must be a [layer, datatype] pair",
    ),
    (
        [{"fill_layer": [20, 4], "margin_um": -1}],
        "layers[0]: enclosed_by[0].margin_um must be >= 0, got -1",
    ),
    (
        [{"fill_layer": [20, 4], "margin_um": "0.1"}],
        "layers[0]: enclosed_by[0].margin_um must be a finite number",
    ),
    (
        [dict(_GROUP, drawn_layers=40)],
        "layers[0]: enclosed_by[0].drawn_layers must be an array of",
    ),
    (
        [dict(_GROUP, drawn_layers=[[40]])],
        "layers[0]: enclosed_by[0].drawn_layers[0] must be a [layer, datatype] pair",
    ),
]


@pytest.mark.parametrize(("value", "message"), _BAD_GROUPS)
def test_a_malformed_group_is_refused(tmp_path, value, message):
    with pytest.raises(FillError, match=re.escape(message)):
        load_fill_rules(rules(tmp_path, entry(enclosed_by=value)))


#: Files whose ``enclosed_by`` dependencies are refused, in file order.
_BAD_DEPENDENCIES = [
    (
        [split_entry(enclosed_by=[{"fill_layer": list(FIN_FILL2), "margin_um": 0}])],
        "--rules layers[0]: enclosed_by[0] fill_layer 10/5 is this entry's own "
        "fill_layer",
    ),
    (
        [
            gate_entry(enclosed_by=[dict(_GROUP, drawn_layers=[list(FIN_FILL2)])]),
            split_entry(),
        ],
        "--rules layers[0]: enclosed_by[0].drawn_layers[0] 10/5 is the "
        "fill_layer of layers[1]",
    ),
    (
        [gate_entry(enclosed_by=[{"fill_layer": list(VIA_FILL), "margin_um": 0.1}])],
        "--rules layers[0]: enclosed_by[0] fill_layer 30/4 is no entry's fill_layer",
    ),
    (
        [entry(enclosed_by=[{"fill_layer": list(FIN_FILL), "margin_um": 0.1}])],
        "--rules layers[0]: enclosed_by[0] fill_layer 10/4 is this entry's own "
        "fill_layer",
    ),
    (
        [
            gate_entry(enclosed_by=[dict(_GROUP, drawn_layers=[list(VIA_FILL)])]),
            via_entry(),
        ],
        "--rules layers[0]: enclosed_by[0].drawn_layers[0] 30/4 is the "
        "fill_layer of layers[1]",
    ),
    (
        [
            gate_entry(enclosed_by=[_GROUP]),
            entry(enclosed_by=[{"fill_layer": [20, 4], "margin_um": 0.1}]),
        ],
        "--rules: enclosed_by forms a cycle among 20/0, 10/0",
    ),
    (
        [
            entry(enclosed_by=[{"fill_layer": [20, 4], "margin_um": 0.1}]),
            gate_entry(enclosed_by=[{"fill_layer": list(VIA_FILL), "margin_um": 0.1}]),
            via_entry(enclosed_by=[{"fill_layer": list(FIN_FILL), "margin_um": 0.1}]),
        ],
        "--rules: enclosed_by forms a cycle among 10/0, 20/0, 30/0",
    ),
]


@pytest.mark.parametrize(("entries", "message"), _BAD_DEPENDENCIES)
def test_an_invalid_enclosure_dependency_is_refused_over_the_whole_file(
    tmp_path, entries, message
):
    """A group naming a fill layer no entry fills, its own, another entry's
    among its drawn layers, or a cycle: refused before anything is written,
    and under ``--layers`` too."""
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, *entries)
    out = tmp_path / "out.gds"

    with pytest.raises(FillError, match=re.escape(message)):
        run(src, path, out)
    assert not out.exists()
    with pytest.raises(FillError, match=re.escape(message)):
        run(src, path, out, layers=[(20, 0)])
    assert not out.exists()


def test_a_group_may_name_the_entrys_own_fill_layer_among_its_drawn_layers(tmp_path):
    """Only a group's ``fill_layer`` is a dependency. Its drawn layers are
    read from the input, so the entry's own fill among them is no other
    entry's business, as for ``exclude_layers``."""
    group = {"fill_layer": [20, 4], "margin_um": 0, "drawn_layers": [list(FIN_FILL)]}
    path = rules(tmp_path, gate_entry(), entry(enclosed_by=[group]))

    [dependent] = [r for r in load_fill_rules(path).layers if r.layer == FIN]
    [other] = [r for r in load_fill_rules(path).layers if r.layer != FIN]
    assert (dependent.enclosed_by[0].drawn_layers, other.enclosed_by) == (
        (FIN_FILL,),
        (),
    )


def test_cli_layers_omitting_a_producer_exits_1_with_the_envelope(tmp_path, capsys):
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, entry(), gate_entry(enclosed_by=[_GROUP]))
    out = tmp_path / "out.gds"

    rc = main(
        [
            "fill",
            str(src),
            "--rules",
            path,
            "--layers",
            "[[20,0]]",
            "--extent",
            "0,0,10,10",
            "-o",
            str(out),
            "--format",
            "json",
        ]
    )

    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    envelope = json.loads(captured.err)
    assert (envelope["schema_version"], envelope["error"]["command"]) == (1, "fill")
    assert envelope["error"]["message"] == (
        "--layers omits 10/0, whose fill on 10/4 must enclose the fill of "
        "20/0 (enclosed_by[0])"
    )
    assert not out.exists()


def test_fill_order_takes_the_first_ready_entry_in_file_order():
    """40/0 needs 10/4 and 20/4, 50/0 needs 20/4: 20/0 goes first, then
    50/0, then 10/0, which unblocks 40/0. Entries without groups keep the
    file order and carry none."""

    def needs(*fill_layers):
        return [{"fill_layer": list(lay), "margin_um": 0} for lay in fill_layers]

    ordered = fill_order(
        parse_fill_rules(
            {
                "layers": [
                    entry(
                        layer=[40, 0],
                        fill_layer=[40, 4],
                        enclosed_by=needs(FIN_FILL, (20, 4)),
                    ),
                    entry(
                        layer=[50, 0], fill_layer=[50, 4], enclosed_by=needs((20, 4))
                    ),
                    gate_entry(),
                    entry(),
                ]
            }
        ).layers
    )

    assert [r.name for r in ordered] == ["20/0", "50/0", "10/0", "40/0"]
    assert [r.enclosed_by for r in ordered if r.layer in (FIN, (20, 0))] == [(), ()]


def test_the_documented_enclosure_examples_are_valid_and_reorder_the_entries(
    tmp_path,
):
    """The docstring's file lists a via above the producer it names; the
    reference's via names two producers, one with a drawn layer."""
    docstring = load_fill_rules(rules(tmp_path, text=docstring_examples()[1])).layers

    assert [r.name for r in docstring] == ["3/0", "1/0"]
    assert [r.name for r in fill_order(docstring)] == ["1/0", "3/0"]
    assert [vars(g) for g in docstring[0].enclosed_by] == [
        {"fill_layer": (1, 4), "drawn_layers": (), "margin_um": 0.07}
    ]

    via = json.loads(reference_json("### Enclosure"))
    reference = load_fill_rules(
        rules(
            tmp_path,
            via,
            {"layer": [1, 0], "fill_layer": [1, 4], "spacing_um": 0, "fill_size_um": 1},
            {"layer": [2, 0], "fill_layer": [2, 4], "spacing_um": 0, "fill_size_um": 1},
        )
    ).layers

    assert [r.name for r in reference] == ["3/0", "1/0", "2/0"]
    assert [r.name for r in fill_order(reference)] == ["1/0", "2/0", "3/0"]
    assert [vars(g) for g in reference[0].enclosed_by] == [
        {"fill_layer": (1, 4), "drawn_layers": ((1, 0),), "margin_um": 0.07},
        {"fill_layer": (2, 4), "drawn_layers": (), "margin_um": 0.07},
    ]
