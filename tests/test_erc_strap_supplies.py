"""Which supply a special net's strap is on, by the labelled connectivity of
the whole committed stream (issue #11569)."""

from __future__ import annotations

import json

import pytest

from klayout_tools.erc_strap_supplies import supply_bound_nets

kdb = pytest.importorskip("klayout.db")

_GROUND = {"name": "VGND", "kind": "supply"}


@pytest.mark.parametrize(
    ("labels", "nets", "bound"),
    [
        (["VPWR"], [{"name": "VPWR", "kind": "supply"}, _GROUND], ["VPWR"]),
        # One conductor carrying two unaliased supplies binds neither.
        (["VPWR", "VGND"], [{"name": "VPWR", "kind": "supply"}, _GROUND], []),
        # Declared aliases are one net, under either name.
        (
            ["VGND"],
            [{"name": "VPWR", "kind": "supply", "same_net_as": "VGND"}, _GROUND],
            ["VPWR", "VGND"],
        ),
    ],
    ids=["own-label", "both-labels", "alias"],
)
def test_a_strap_binds_to_the_supply_that_labels_its_conductor(
    tmp_path, labels, nets, bound
):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("top")
    top.shapes(layout.layer(68, 20)).insert(kdb.Box(0, 0, 1000, 100))
    for index, label in enumerate(labels):
        top.shapes(layout.layer(68, 5)).insert(kdb.Text(label, 100 * index, 50))
    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps(
            {
                "stackup": [
                    {"name": "poly", "layer": "66/20", "role": "gate"},
                    {"name": "M1", "layer": "68/20", "label_layer": "68/5"},
                ],
                "nets": nets,
            }
        )
    )
    run = {"68/20": kdb.Region(kdb.Box(500, 0, 600, 100))}

    assert (
        supply_bound_nets(str(spec), layout, top, {"VPWR": run, "VGND": run}) == bound
    )
