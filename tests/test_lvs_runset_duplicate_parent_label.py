"""Physical connectivity of labelled parent nets in the GF180 LVS overlay."""

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.lvs import run_lvs
from test_lvs_runset_abstract import METALS, _request


@pytest.mark.parametrize("joined", [False, True], ids=["disconnected", "shared"])
def test_name_binding_requires_one_physical_net_per_layout_label(tmp_path, joined):
    """Two selected pins may share a binding only when metal connects them."""
    request = _request(tmp_path, "intact", foundry=True, equal=True, binding=True)
    layout = kdb.Layout()
    gds = request["layout"]["file"]
    layout.read(gds)
    top = layout.top_cell()
    metal5 = METALS[-1]
    points = {}
    for shape in top.shapes(layout.layer(metal5, 10)).each():
        if shape.is_text() and shape.text.string in {"N0_VDD", "N0_VSS"}:
            text = shape.text
            points[text.string] = kdb.Point(text.x, text.y)
            text.string = "N0_VSS"
            shape.text = text
    a, b = points["N0_VDD"], points["N0_VSS"]
    if joined:
        x = top.bbox().right + 5000
        wire = kdb.Path([a, kdb.Point(x, a.y), kdb.Point(x, b.y), b], 400)
        top.shapes(layout.layer(metal5, 0)).insert(wire)
        cdl = Path(request["reference"]["netlist"])
        lines = cdl.read_text().splitlines()
        cdl.write_text(
            "\n".join(
                row.replace(" N0_VDD ", " ")
                if row.startswith(".SUBCKT DIE ")
                else row.replace("N0_VDD", "N0_VSS")
                for row in lines
            )
            + "\n"
        )
    layout.write(gds)
    report = run_lvs(json.dumps(request))
    binding = report["provenance"]["runset"]["abstract_cell_name_binding"]
    name = {"circuit": "DIE", "net": "N0_VSS"}
    if joined:
        assert report["status"] == "match"
        assert binding["bound_parent_nets"].count(name) == 1
        assert binding["unbound_parent_nets"] == []
    else:
        assert report["status"] == "mismatch"
        assert name not in binding["bound_parent_nets"]
        assert binding["unbound_parent_nets"] == [
            {**name, "reason": "ambiguous_layout_net"}
        ]
        (finding,) = [
            m
            for m in report["mismatches"]
            if m["category"] == "abstract_cell.parent_net_unbound"
        ]
        assert finding["side"] == "layout" and finding["severity"] == "error"
        assert finding["details"] == name
