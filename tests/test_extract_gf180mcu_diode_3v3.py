"""gf180mcu's 3.3 V junction diodes, `diode_nd2ps_03v3` and `diode_pd2nw_03v3`
(issue #9873), next to the 6 V classes they differ from only by voltage.

A size-split: `test_extract.py` and `test_lvs_device_provenance.py` sit at their
file-size ceilings, so the tests this change adds or reshapes live here --
the dual-diode golden pair for both voltage flavours (it was in
`test_lvs_device_provenance.py`) and the near-miss tests (they were in
`test_extract.py`). The voltage predicate is `Dualgate` (55/0) for 6 V, its
absence for 3.3 V, and neither for a `v5_xtor` (112/1) shape.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.decks.gf180mcu import EXTRACTION_DECK as GF180MCU_DECK
from klayout_tools.extract import run_extract
from klayout_tools.lvs import run_lvs
from test_extract import (
    _diode_substrate_warnings,
    _make_gf180mcu_diode_layout,
    _make_gf180mcu_diode_with_substrate_tie,
    _make_gf180mcu_pd2nw_junction,
    _near_miss_warnings,
    _write_gds,
)


def _diode_clamp_layout(voltage_layer: tuple[int, int] | None) -> kdb.Layout:
    """`test_extract.py`'s dual-diode clamp with its `Dualgate` boxes moved onto
    ``voltage_layer``: `(55, 0)` is the 6 V flavour, ``None`` the 3.3 V one."""
    layout = _make_gf180mcu_diode_layout()
    top = layout.top_cell()
    dualgate = top.shapes(layout.layer(55, 0))
    boxes = [shape.box for shape in dualgate.each()]
    dualgate.clear()
    if voltage_layer:
        for box in boxes:
            top.shapes(layout.layer(*voltage_layer)).insert(box)
    return layout


@pytest.mark.parametrize(
    ("voltage", "voltage_layer"), [("06v0", (55, 0)), ("03v3", None)]
)
def test_golden_pair_gf180mcu_diodes_extract_with_provenance_cited_devices(
    tmp_path: Path, voltage: str, voltage_layer: tuple[int, int] | None
):
    """The synthetic dual-diode clamp extracts exactly the two `D` devices
    its topology describes, each matching its own provenance-cited entry --
    validating `EXTRACTION_DECK.diodes[].provenance`'s
    `gf180mcu_fd_pr__diode_nd2ps_*`/`...diode_pd2nw_*` citations
    end-to-end (issue #904; the 3.3V classes are issue #9873)."""
    by_name = {d.name: d for d in GF180MCU_DECK.diodes}
    assert by_name[f"diode_nd2ps_{voltage}"].provenance.rule_id == (
        f"gf180mcu_fd_pr__diode_nd2ps_{voltage}"
    )
    assert by_name[f"diode_pd2nw_{voltage}"].provenance.rule_id == (
        f"gf180mcu_fd_pr__diode_pd2nw_{voltage}"
    )

    path = _write_gds(_diode_clamp_layout(voltage_layer), tmp_path / "diode.gds")
    report = run_extract(path, "gf180mcu", output=str(tmp_path / "diode.spice"))

    assert report["device_counts"] == {
        f"diode_nd2ps_{voltage}": 1,
        f"diode_pd2nw_{voltage}": 1,
    }
    by_class = {device["class"]: device for device in report["devices"]}
    nd2ps = by_class[f"diode_nd2ps_{voltage}"]
    assert nd2ps["nets"] == {"a": GF180MCU_DECK.substrate_net, "c": "CATH"}
    assert nd2ps["params"] == {"area_um2": 1.0, "perimeter_um": 4.0}
    pd2nw = by_class[f"diode_pd2nw_{voltage}"]
    assert pd2nw["nets"]["a"] == "ANOD"
    assert pd2nw["params"] == {"area_um2": 1.0, "perimeter_um": 4.0}


def test_gf180mcu_v5_xtor_junction_is_neither_diode_voltage_class(tmp_path: Path):
    """`v5_xtor` (112/1) without `Dualgate` is neither `ncomp_lv` nor
    `ncomp_mv` upstream, so no class may claim it (#9873)."""
    path = _write_gds(_diode_clamp_layout((112, 1)), tmp_path / "v5.gds")
    report = run_extract(path, "gf180mcu", output=str(tmp_path / "v5.spice"))

    assert report["device_counts"] == {}


def test_gf180mcu_diode_junction_missing_several_predicates_names_them_all(tmp_path):
    """The reported failure took two rounds because fixing one missing layer
    exposed the next. The search is leave-many-out, so a layout short of
    both the marker and an implant is told about both at once."""
    path = _write_gds(
        _make_gf180mcu_pd2nw_junction(marker=False, pplus=False),
        tmp_path / "no_marker_no_pplus.gds",
    )
    report = run_extract(path, "gf180mcu", output=str(tmp_path / "several.spice"))

    (warning,) = _near_miss_warnings(report)
    assert "diode_mk (115/5)" in warning
    assert "Pplus (31/0)" in warning


def test_gf180mcu_diode_junction_without_dualgate_is_the_3v3_class(tmp_path):
    """Without `Dualgate` the same junction is a `diode_pd2nw_03v3` (#9873),
    and not also a near miss of the 6 V class."""
    path = _write_gds(
        _make_gf180mcu_pd2nw_junction(dualgate=False), tmp_path / "lv.gds"
    )
    report = run_extract(path, "gf180mcu", output=str(tmp_path / "lv.spice"))

    assert report["device_counts"] == {"diode_pd2nw_03v3": 1}
    assert _near_miss_warnings(report) == []


def test_gf180mcu_unmarked_3v3_junction_names_only_the_closer_class(tmp_path):
    """Unmarked and without `Dualgate`, the junction is one layer short of the
    3.3 V class and two short of the 6 V one. Only the closer is reported."""
    path = _write_gds(
        _make_gf180mcu_pd2nw_junction(marker=False, dualgate=False),
        tmp_path / "lv_nomark.gds",
    )
    report = run_extract(path, "gf180mcu", output=str(tmp_path / "lv_nomark.spice"))

    assert report["device_counts"] == {}
    (warning,) = _near_miss_warnings(report)
    assert "diode_pd2nw_03v3" in warning
    assert "diode_mk (115/5)" in warning and "55/0" not in warning


@pytest.mark.parametrize("junction", ["nd2ps", "pd2nw"])
@pytest.mark.parametrize("voltage", ["03v3", "06v0"])
def test_gf180mcu_marked_diode_preserves_near_miss_at_another_site(
    tmp_path: Path, junction: str, voltage: str
):
    if junction == "nd2ps":
        unmarked = _make_gf180mcu_diode_with_substrate_tie(pplus=True, label=None)
        marked = _make_gf180mcu_diode_with_substrate_tie(pplus=True, label=None)
    else:
        unmarked = _make_gf180mcu_pd2nw_junction()
        marked = _make_gf180mcu_pd2nw_junction()
    unmarked.top_cell().shapes(unmarked.layer(115, 5)).clear()
    if voltage == "03v3":
        for layout in (unmarked, marked):
            layout.top_cell().shapes(layout.layer(55, 0)).clear()
    marked.top_cell().transform(kdb.Trans(20000, 0))

    path = _write_gds(unmarked, tmp_path / "unmarked.gds")
    isolated = run_extract(path, "gf180mcu", output=str(tmp_path / "isolated.spice"))
    unmarked.top_cell().copy_tree(marked.top_cell())
    path = _write_gds(unmarked, tmp_path / "both.gds")
    both = run_extract(path, "gf180mcu", output=str(tmp_path / "both.spice"))

    diode_class = f"diode_{junction}_{voltage}"
    assert isolated["device_counts"] == {}
    assert both["device_counts"] == {diode_class: 1}
    (warning,) = _near_miss_warnings(isolated)
    assert f"1 candidate '{diode_class}'" in warning
    assert "diode_mk (115/5)" in warning and "55/0" not in warning
    assert _near_miss_warnings(both) == [warning]


@pytest.mark.parametrize("labelled_voltage", ["03v3", "06v0"])
def test_gf180mcu_substrate_label_warns_only_at_the_labelled_diode(
    tmp_path: Path, labelled_voltage: str
):
    low = _make_gf180mcu_diode_with_substrate_tie(
        pplus=False, label="VSS" if labelled_voltage == "03v3" else None
    )
    high = _make_gf180mcu_diode_with_substrate_tie(
        pplus=False, label="VSS" if labelled_voltage == "06v0" else None
    )
    low.top_cell().shapes(low.layer(55, 0)).clear()
    high.top_cell().transform(kdb.Trans(20000, 0))
    low.top_cell().copy_tree(high.top_cell())

    path = _write_gds(low, tmp_path / "diodes.gds")
    report = run_extract(path, "gf180mcu", output=str(tmp_path / "diodes.spice"))

    assert report["device_counts"] == {"diode_nd2ps_03v3": 1, "diode_nd2ps_06v0": 1}
    (warning,) = _diode_substrate_warnings(report)
    assert f"1 diode_nd2ps_{labelled_voltage} 'a'" in warning
    assert "(VSS)" in warning


#: Both diodes on one signal net, as a routed antenna diode pair is.
_ONE_NET_REFERENCE = """\
.SUBCKT TOP CATH SUB WELL
D1 SUB CATH diode_nd2ps_03v3 A=1P P=4U
D2 CATH WELL diode_pd2nw_03v3 A=1P P=4U
.ENDS TOP
"""


@pytest.mark.parametrize(("wired", "status"), [(True, "match"), (False, "mismatch")])
def test_lvs_reports_an_open_diode_connection(tmp_path: Path, wired: bool, status: str):
    """The reported failure (#9873): one of the net's two diodes has no wire.
    While the class was not modelled, there was no device to miss."""
    layout = _diode_clamp_layout(None)
    top = layout.top_cell()
    top.shapes(layout.layer(34, 10)).clear()  # two labels, but one net here
    if wired:
        metal1 = top.shapes(layout.layer(34, 0))
        metal1.insert(kdb.Box(200, 400, 5800, 600))
        metal1.insert(kdb.Box(5200, 400, 5800, 1300))
    gds = _write_gds(layout, tmp_path / "clamp.gds")
    reference = tmp_path / "ref.spice"
    reference.write_text(_ONE_NET_REFERENCE)

    request = {
        "layout": {"file": gds, "deck": "gf180mcu", "top": "TOP"},
        "reference": {"netlist": str(reference), "top": "TOP"},
    }
    assert run_lvs(json.dumps(request))["status"] == status
