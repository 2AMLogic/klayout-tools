"""An ASAP7 tie whose ACTIVE tap stops short of the M1 rail (issue #11571).

The contact stack is ACTIVE (11/0) -> SDT (88/0) -> LISD (17/0) -> V0
(18/0) -> M1 (19/0). Without ``through`` a tie joins ``connect_to`` by
plan-view overlap, so ``connect_to: "M1"`` can never fire on a tap the rail
does not cross. The documented form names the conductor on the cut --
``connect_to: "LISD"``, ``through: "SDT"`` -- and leaves LISD -> V0 -> M1 to
the ordinary ``vias[]`` graph.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.erc_substrate_fixtures import _run
from klayout_tools.erc import ErcError, validate_erc_spec
from klayout_tools.gen_asap7 import ASAP7_LAYERS
from klayout_tools.gen_asap7_tap import tap_layout

_IDS = ['erc.missing_tie:["nwell_vdd"]', 'erc.missing_tie:["psub_vss"]']
_BOTH = [("erc.missing_tie", "nwell_vdd"), ("erc.missing_tie", "psub_vss")]


_ACTIVE, _WELL = 11, 1
_GATE, _LISD, _V0, _M1, _SDT = 7, 17, 18, 19, 88
_M1_LABEL = 251


def _implant(device):
    """The implant layer ASAP7's own tap generator draws for ``device``, so
    the fixture's polarity cannot merely agree with the spec's."""
    boxes = tap_layout(device, nfin=2, ncol=1)["boxes"]
    [role] = {"nselect", "pselect"} & set(boxes)
    return ASAP7_LAYERS[role][0]


_NTAP, _PTAP = _implant("ntap"), _implant("ptap")


def _layout(*, sdt=True):
    """One VDD row inside a drawn n-well and one VSS row on the substrate.

    Each row draws an opposite-implant diffusion beside the tap (so
    ``tap_requires`` removes something), the tap's ACTIVE under its implant,
    ``SDT`` on it, ``LISD`` running from the ACTIVE to under the M1 rail and
    a ``V0`` landing. The ACTIVE stops 18 nm short of the rail, so no 11/0
    shape overlaps any 19/0 shape.
    """
    layout = kdb.Layout()
    layout.dbu = 0.00025
    top = layout.create_cell("TIE")

    def box(layer, left, bottom, right, upper):
        top.shapes(layout.layer(layer, 0)).insert(kdb.Box(left, bottom, right, upper))

    box(_WELL, 0, 400, 1000, 700)
    for bottom, net, implant, other in (
        (100, "VSS", _PTAP, _NTAP),
        (500, "VDD", _NTAP, _PTAP),
    ):
        box(_ACTIVE, 40, bottom, 160, bottom + 200)
        box(other, 0, bottom - 50, 180, bottom + 250)
        box(_ACTIVE, 200, bottom, 400, bottom + 200)
        box(implant, 180, bottom - 50, 450, bottom + 250)
        if sdt:
            box(_SDT, 200, bottom, 400, bottom + 200)
        box(_LISD, 200, bottom, 1000, bottom + 200)
        box(_V0, 500, bottom + 50, 600, bottom + 150)
        box(_M1, 472, bottom, 1600, bottom + 200)
        top.shapes(layout.layer(_M1, _M1_LABEL)).insert(
            kdb.Text(net, kdb.Trans(800, bottom + 100))
        )
    return layout


def _spec(connect_to="LISD", through="SDT"):
    ties = []
    for name, net, implant, well in (
        ("nwell_vdd", "VDD", "12/0", {"well_layer": "1/0"}),
        (
            "psub_vss",
            "VSS",
            "13/0",
            {"well_layer": None, "well_boxes": [[0.0, 0.025, 0.25, 0.075]]},
        ),
    ):
        tie = {
            "name": name,
            **well,
            "tap_layer": "11/0",
            "tap_requires": [implant],
            "connect_to": connect_to,
            "net": net,
        }
        if through:
            tie["through"] = through
        ties.append(tie)
    return {
        "common_native_substrate": True,
        "stackup": [
            {"name": "Gate", "layer": "7/0", "role": "gate"},
            {"name": "LISD", "layer": "17/0"},
            {"name": "M1", "layer": "19/0", "label_layer": "19/251"},
        ],
        "vias": [
            {"name": "SDT", "layer": "88/0", "between": ["Gate", "LISD"]},
            {"name": "V0", "layer": "18/0", "between": ["LISD", "M1"]},
        ],
        "nets": [{"name": n, "kind": "supply"} for n in ("VDD", "VSS")],
        "ties": ties,
    }


def _missing(report):
    return sorted(
        (f["rule"], f["layer"])
        for f in report["erc_findings"]
        if f["rule"] == "erc.missing_tie"
    )


def _skips(report):
    return {r["id"]: r["reason"] for r in report["erc_coverage"]["skipped"]}


def test_doc_recipe_is_the_tested_spec():
    """An edit to the guide's recipe or to ``_spec()`` alone fails here."""
    doc = Path(__file__).resolve().parent.parent / "docs" / "cli" / "erc.md"
    heading = "#### A tap that reaches the rail through two cuts"
    section = re.search(
        rf"^{re.escape(heading)}[^\n]*\n(.*?)(?=^#{{2,4}} |\Z)",
        doc.read_text(encoding="utf-8"),
        flags=re.MULTILINE | re.DOTALL,
    )
    assert section is not None, f"{doc}: missing section {heading!r}"
    [fence] = re.findall(r"^```json\n(.*?)^```$", section[1], re.MULTILINE | re.DOTALL)

    assert json.loads(fence) == _spec()


def test_sdt_cuts_join_both_taps_to_the_rail(tmp_path):
    report = _run(tmp_path, _layout(), _spec(), deck="asap7")

    assert report["erc_status"] == "clean" and report["erc_findings"] == []
    assert _skips(report) == {}
    assert set(_IDS) <= set(report["erc_coverage"]["checked"])
    assert "erc.supply_short.substrate" in report["erc_coverage"]["checked"]


def test_removing_every_sdt_cut_reports_both_rails(tmp_path):
    report = _run(tmp_path, _layout(sdt=False), _spec(), deck="asap7")

    assert _missing(report) == _BOTH
    assert report["erc_status"] == "violations"
    assert _skips(report) == {}
    assert set(_IDS) <= set(report["erc_coverage"]["checked"])


def test_without_through_the_lisd_overlap_hides_the_missing_cut(tmp_path):
    report = _run(tmp_path, _layout(sdt=False), _spec(through=None), deck="asap7")

    assert report["erc_status"] == "clean" and report["erc_findings"] == []


def test_connect_to_m1_without_through_cannot_join(tmp_path):
    report = _run(
        tmp_path, _layout(), _spec(connect_to="M1", through=None), deck="asap7"
    )

    assert _missing(report) == _BOTH
    assert _skips(report) == dict.fromkeys(_IDS, "degenerate_connect_target")
    assert [record["missing"] for record in report["erc_coverage"]["skipped"]] == [
        ["tap-site contact with connect_to 'M1'"]
    ] * 2
    assert not set(_IDS) & set(report["erc_coverage"]["checked"])


def test_sdt_via_needs_two_distinct_roles(tmp_path):
    spec = _spec()
    spec["vias"][0]["between"] = ["LISD", "LISD"]
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec))

    with pytest.raises(ErcError, match=r"vias\[0\]\.between must name two distinct"):
        validate_erc_spec(str(path))


def test_second_role_joins_gate_to_lisd_wherever_sdt_crosses_both(tmp_path):
    """The pairing is a real join: a gate over a tap's SDT (illegal, per the
    DRM's SDT.GATE.S.2 spacing) reads as the rail's net."""
    layout = _layout()
    top = layout.top_cell()
    top.shapes(layout.layer(_GATE, 0)).insert(kdb.Box(300, 520, 380, 580))
    top.shapes(layout.layer(_GATE, 251)).insert(kdb.Text("G", kdb.Trans(340, 550)))
    report = _run(tmp_path, layout, _spec(), deck="asap7")

    assert [gate["net"] for gate in report["gates"]] == ["VDD"]
