"""Inline LVS with the hierarchical sky130 opt-in (issue #11418).

A routed, labelled sky130 layout of one repeated device-bearing cell, with
a hand-written reference (AC3), and the stage timings of both modes on the
same layout (AC4).
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.extract import ExtractError, extract_netlist_from_layout
from klayout_tools.extract_progress import StageTimer, active_timer
from klayout_tools.lvs import LvsError, rerun_lvs_report, run_lvs
from klayout_tools.lvs_batch_echo import echo_problems, expected_echo

ACTIVE, POLY, NWELL, TAP, LICON, LI, LABEL = (
    (65, 20),
    (66, 20),
    (64, 20),
    (65, 44),
    (66, 44),
    (67, 20),
    (67, 5),
)
PITCH = 1600
UNITS = 4
TOP = "chain"

REFERENCE = """
.subckt chain in out g0 g1 g2 g3 vdd
M0 n1 g0 in vdd pfet W=0.4U L=0.15U
M1 n2 g1 n1 vdd pfet W=0.4U L=0.15U
M2 n3 g2 n2 vdd pfet W=0.4U L=0.15U
M3 out g3 n3 vdd pfet W=0.4U L=0.15U
.ends
"""


def write_chain(path: Path, *, broken: bool, nmos: bool = False) -> None:
    """Four PMOS units in a row, bridged li-to-li in the top cell.

    Each unit: both diffusions contacted out to li stubs that stop short
    of the cell edge, a contacted gate, a well tie. The top cell draws the
    three li bridges between neighbours -- one instance's wiring -- and
    every label. ``broken`` omits the bridge between units 1 and 2.
    ``nmos`` draws no well, so the devices are NFETs, the tap is a substrate
    tie and its rail is labelled ``vss``."""
    layout = kdb.Layout()
    layout.dbu = 0.001

    def layer(pair: tuple[int, int]) -> int:
        return layout.layer(*pair)

    unit = layout.create_cell("pu")
    if not nmos:
        unit.shapes(layer(NWELL)).insert(kdb.Box(0, 200, PITCH, 1400))
    unit.shapes(layer(TAP)).insert(kdb.Box(100, 250, 300, 450))
    unit.shapes(layer(LICON)).insert(kdb.Box(150, 300, 250, 400))
    unit.shapes(layer(LI)).insert(kdb.Box(150, 300, PITCH - 100, 400))
    unit.shapes(layer(ACTIVE)).insert(kdb.Box(200, 600, 1400, 1000))
    unit.shapes(layer(POLY)).insert(kdb.Box(725, 0, 875, PITCH))
    for x in (300, 1200):
        unit.shapes(layer(LICON)).insert(kdb.Box(x, 700, x + 100, 800))
    unit.shapes(layer(LI)).insert(kdb.Box(0, 700, 400, 800))
    unit.shapes(layer(LI)).insert(kdb.Box(1200, 700, 1400, 800))
    unit.shapes(layer(LICON)).insert(kdb.Box(725, 1100, 875, 1200))
    unit.shapes(layer(LI)).insert(kdb.Box(725, 1100, 875, 1300))

    top = layout.create_cell(TOP)
    for index in range(UNITS):
        top.insert(
            kdb.CellInstArray(
                unit.cell_index(), kdb.Trans(kdb.Vector(index * PITCH, 0))
            )
        )
        top.shapes(layer(LABEL)).insert(
            kdb.Text(f"g{index}", 800 + index * PITCH, 1250)
        )
        if index < UNITS - 1 and not (broken and index == 1):
            top.shapes(layer(LI)).insert(
                kdb.Box(index * PITCH + 1400, 700, (index + 1) * PITCH, 800)
            )
    top.shapes(layer(LABEL)).insert(kdb.Text("in", 100, 750))
    top.shapes(layer(LABEL)).insert(kdb.Text("out", (UNITS - 1) * PITCH + 1300, 750))
    rail = "vss" if nmos else "vdd"
    top.shapes(layer(LABEL)).insert(kdb.Text(rail, 500, 350))
    layout.write(str(path))


def _extract(path: Path, hierarchical: bool):
    return extract_netlist_from_layout(
        str(path), "sky130", detect_dead_metal=False, hierarchical=hierarchical
    )


def _summary(netlist: kdb.Netlist) -> tuple[int, int, list[str]]:
    circuit = netlist.circuit_by_name(TOP)
    return (
        sum(1 for _ in circuit.each_device()),
        sum(1 for _ in circuit.each_net()),
        sorted(pin.name() for pin in circuit.each_pin()),
    )


@pytest.mark.parametrize("broken", [False, True])
def test_inline_lvs_verdict_agrees_across_modes(tmp_path: Path, broken: bool):
    """AC3: the intact chain matches and the one-instance wiring fault
    mismatches, with the same reference, in both modes -- and the flattened
    layout side agrees on devices, nets and the exact pin names."""
    gds = tmp_path / "chain.gds"
    write_chain(gds, broken=broken)
    reference = tmp_path / "ref.spice"
    reference.write_text(REFERENCE)

    reports = {}
    for hierarchical in (False, True):
        request = tmp_path / f"request-{hierarchical}.json"
        layout = {"file": str(gds), "deck": "sky130"}
        if hierarchical:
            layout["hierarchical"] = True
        request.write_text(
            json.dumps(
                {"layout": layout, "reference": {"netlist": str(reference), "top": TOP}}
            )
        )
        reports[hierarchical] = run_lvs(str(request))
    assert reports[False]["status"] == reports[True]["status"]
    assert reports[True]["status"] == ("mismatch" if broken else "match")
    assert reports[True]["hierarchical"] is True
    assert "hierarchical" not in reports[False]

    flat = _summary(_extract(gds, False)[0])
    deep = _summary(_extract(gds, True)[0])
    assert flat == deep
    assert flat[:2] == (4, 11 if broken else 10)
    assert flat[2] == ["g0", "g1", "g2", "g3", "in", "out", "vdd"]


def test_routed_pin_binds_to_its_own_occurrence(tmp_path: Path):
    """AC3: the top-cell gate label on unit 1 names the net of unit 1's own
    gate -- one device terminal, on the device placed at unit 1."""
    gds = tmp_path / "chain.gds"
    write_chain(gds, broken=False)
    for hierarchical in (False, True):
        netlist = _extract(gds, hierarchical)[0]
        circuit = netlist.circuit_by_name(TOP)
        pin = circuit.pin_by_name("g1")
        net = circuit.net_for_pin(pin.id())
        assert net is not None
        assert sum(1 for _ in net.each_terminal()) == 1
        attached = {
            d.net_for_terminal(t).cluster_id
            for d in circuit.each_device()
            for t in range(4)
            if d.net_for_terminal(t) is not None
        }
        assert net.cluster_id in attached
        (device,) = [
            d
            for d in circuit.each_device()
            if net.cluster_id in {d.net_for_terminal(t).cluster_id for t in range(4)}
        ]
        assert device.trans.disp.x == pytest.approx((PITCH + 800) / 1000, abs=1e-3)


def test_stage_timings_recorded_in_each_mode(tmp_path: Path):
    """AC4: the same layout timed in both modes -- region preparation, native
    extraction, post-processing (and, hierarchically, occurrence
    reconciliation) are each reported, and sum to the total."""
    gds = tmp_path / "chain.gds"
    write_chain(gds, broken=False)
    for hierarchical in (False, True):
        timer = StageTimer()
        with active_timer(timer):
            _extract(gds, hierarchical)
        stages = timer.report()["stages"]
        for stage in (
            "region_preparation",
            "l2n_extract_netlist",
            "netlist_postprocess",
        ):
            assert stage in stages, stages
        assert ("occurrence_resolution" in stages) is hierarchical


def test_hierarchical_refused_on_pre_extracted_shape(tmp_path: Path):
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "layout": {"netlist": "a.spice", "hierarchical": True},
                "reference": {"netlist": "b.spice"},
            }
        )
    )
    with pytest.raises(LvsError, match="inline extraction"):
        run_lvs(str(request))


def test_hierarchical_must_be_boolean(tmp_path: Path):
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "layout": {"file": "a.gds", "deck": "sky130", "hierarchical": "yes"},
                "reference": {"netlist": "b.spice"},
            }
        )
    )
    with pytest.raises(LvsError, match="must be a boolean"):
        run_lvs(str(request))


def test_hierarchical_echo_binds_batch_request_and_survives_rerun(tmp_path: Path):
    (tmp_path / ".git").mkdir()
    gds = tmp_path / "chain.gds"
    write_chain(gds, broken=False)
    reference = tmp_path / "ref.spice"
    reference.write_text(REFERENCE)
    request = {
        "layout": {
            "file": str(gds),
            "deck": "sky130",
            "top": TOP,
            "hierarchical": True,
        },
        "reference": {"netlist": str(reference), "top": TOP},
    }

    report = run_lvs(json.dumps(request))
    assert report["status"] == "match"
    expected = expected_echo(request, str(tmp_path))
    assert echo_problems(report, expected, str(tmp_path)) == []
    flat_report = {key: value for key, value in report.items() if key != "hierarchical"}
    assert echo_problems(flat_report, expected, str(tmp_path)) == [
        "hierarchical is None, not the staged request's True"
    ]
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report))

    rerun = rerun_lvs_report(str(report_path))
    assert rerun["status"] == "match", rerun["drift"]
    assert rerun["drift"] == []
    assert rerun["fresh"]["hierarchical"] is True


def test_contacted_substrate_rail_is_the_nmos_bulk(tmp_path: Path):
    """A routed substrate tap is the NFETs' bulk in both modes, not a second,
    open ``vsubs`` net -- and the LVS verdict says so."""
    gds = tmp_path / "nmos.gds"
    write_chain(gds, broken=False, nmos=True)
    reference = REFERENCE.replace("vdd", "vss").replace("pfet", "nfet")
    (tmp_path / "ref.spice").write_text(reference)
    for hierarchical in (False, True):
        netlist = _extract(gds, hierarchical)[0]
        circuit = netlist.circuit_by_name(TOP)
        bulks = {d.net_for_terminal("B").expanded_name() for d in circuit.each_device()}
        assert len(bulks) == 1 and "vss" in bulks.pop()
        request = tmp_path / f"request-{hierarchical}.json"
        layout = {"file": str(gds), "deck": "sky130", "hierarchical": hierarchical}
        netlist = str(tmp_path / "ref.spice")
        request.write_text(
            json.dumps(
                {"layout": layout, "reference": {"netlist": netlist, "top": TOP}}
            )
        )
        report = run_lvs(str(request))
        assert report["status"] == "match", (hierarchical, report)
    flat, deep = (_extract(gds, mode)[0] for mode in (False, True))
    assert _summary(flat) == _summary(deep)


def _chain_verdict(gds: Path, reference: Path, top: str, **options) -> str:
    request = {
        "layout": {"file": str(gds), "deck": "sky130", "top": top, **options},
        "reference": {"netlist": str(reference), "top": top},
    }
    return run_lvs(json.dumps(request))["status"]


@pytest.mark.parametrize("scaled_reference", [False, True])
def test_nested_scaled_placement_refused(tmp_path: Path, scaled_reference: bool):
    gds = tmp_path / "scaled.gds"
    write_chain(gds, broken=False)
    layout = kdb.Layout()
    layout.read(str(gds))
    scaled = layout.create_cell("scaled")
    scaled.insert(
        kdb.CellInstArray(
            layout.cell(TOP).cell_index(), kdb.ICplxTrans(2, 0, False, 0, 0)
        )
    )
    wrapper = layout.create_cell("wrapper")
    wrapper.insert(kdb.CellInstArray(scaled.cell_index(), kdb.Trans()))
    layout.write(str(gds))
    reference = tmp_path / "wrapper.spice"
    spice = REFERENCE.replace(TOP, "wrapper")
    if scaled_reference:
        spice = spice.replace("W=0.4U L=0.15U", "W=0.8U L=0.30U")
    reference.write_text(spice)

    assert _chain_verdict(gds, reference, "wrapper") == (
        "match" if scaled_reference else "mismatch"
    )
    with pytest.raises(LvsError, match=r"layout\.hierarchical.*magnification"):
        _chain_verdict(gds, reference, "wrapper", hierarchical=True)

    # Selecting the unscaled subtree of the same file remains valid.
    reference.write_text(REFERENCE)
    assert _chain_verdict(gds, reference, TOP, hierarchical=True) == "match"


def test_label_override_on_dummy_marker(tmp_path: Path):
    gds = tmp_path / "chain.gds"
    write_chain(gds, broken=False)
    layout = kdb.Layout()
    layout.read(str(gds))
    top = layout.cell(TOP)
    dummy = layout.layer(83, 20)
    # A text-only label purpose is supported, including on a marker layer.
    top.shapes(dummy).insert(kdb.Text("label", 0, 0))
    layout.write(str(gds))
    reference = tmp_path / "chain.spice"
    reference.write_text(REFERENCE)
    options = {"label_layers": {"metal1": [83, 20]}}
    assert _chain_verdict(gds, reference, TOP, hierarchical=True, **options) == "match"

    top.shapes(dummy).insert(kdb.Box(700, 575, 900, 1030))
    layout.write(str(gds))
    assert _chain_verdict(gds, reference, TOP, **options) == "mismatch"
    with pytest.raises(LvsError, match="83/20"):
        _chain_verdict(gds, reference, TOP, hierarchical=True, **options)


@pytest.mark.parametrize(
    "angle, mirror",
    [(90, False), (180, False), (270, True), (45, False), (22.5, False)],
)
def test_rotated_placement(tmp_path: Path, angle: float, mirror: bool):
    """Off the 90 degree grid flat extraction measures rounded dimensions
    that the leaf cell's own coordinates do not show: refused by name."""
    gds = tmp_path / "rotated.gds"
    write_chain(gds, broken=False)
    layout = kdb.Layout()
    layout.read(str(gds))
    wrapper = layout.create_cell("wrapper")
    wrapper.insert(
        kdb.CellInstArray(
            layout.cell(TOP).cell_index(), kdb.ICplxTrans(1, angle, mirror, 20, 50)
        )
    )
    layout.write(str(gds))
    reference = tmp_path / "wrapper.spice"
    reference.write_text(REFERENCE.replace(TOP, "wrapper"))

    if angle % 90 == 0:
        for hierarchical in (False, True):
            status = _chain_verdict(
                gds, reference, "wrapper", hierarchical=hierarchical
            )
            assert status == "match", hierarchical
        return
    assert _chain_verdict(gds, reference, "wrapper") == "mismatch"
    with pytest.raises(LvsError, match=r"layout\.hierarchical.*rotation of"):
        _chain_verdict(gds, reference, "wrapper", hierarchical=True)


SHARED_REFERENCE = """.subckt pair GP GN WELL vsubs
MP pd GP ps WELL pfet L=0.2U W=0.5U AS=0.2P AD={ad}P PS=1.8U PD={pd}U
MN nd GN ns vsubs nfet L=0.2U W=0.5U AS=0.15P AD=0.2P PS=1.6U PD=1.8U
.ends
"""


def _write_abutting_pair(path: Path, *, well_right: int) -> None:
    """Two instances of one MOS cell whose diffusions abut; the top cell's
    nwell ends at ``well_right``."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    leaf = layout.create_cell("mos")
    leaf.shapes(layout.layer(*ACTIVE)).insert(kdb.Box(0, 0, 1000, 500))
    leaf.shapes(layout.layer(*POLY)).insert(kdb.Box(400, -100, 600, 600))
    top = layout.create_cell("pair")
    for x in (0, 1000):
        top.insert(kdb.CellInstArray(leaf.cell_index(), kdb.Trans(kdb.Vector(x, 0))))
    top.shapes(layout.layer(*NWELL)).insert(kdb.Box(-200, -200, well_right, 700))
    poly_label = layout.layer(66, 5)
    top.shapes(poly_label).insert(kdb.Text("GP", 500, 550))
    top.shapes(poly_label).insert(kdb.Text("GN", 1500, 550))
    top.shapes(layout.layer(64, 5)).insert(kdb.Text("WELL", 0, -150))
    layout.write(str(path))


def _mos_parameters(netlist: kdb.Netlist, top: str) -> list[tuple]:
    return sorted(
        (device.device_class().name,)
        + tuple(round(device.parameter(n), 6) for n in ("AS", "AD", "PS", "PD"))
        for device in netlist.circuit_by_name(top).each_device()
    )


def test_shared_diffusion_across_types_refused(tmp_path: Path):
    """Flat extraction apportions a diffusion shared by an NFET and a PFET;
    the opt-in refuses it rather than report other areas."""
    gds = tmp_path / "pair.gds"
    _write_abutting_pair(gds, well_right=1100)
    assert ("pfet", 0.2, 0.125, 1.8, 1.0) in _mos_parameters(
        _extract(gds, False)[0], "pair"
    )
    with pytest.raises(ExtractError, match="shared between an NFET and a PFET"):
        _extract(gds, True)

    reference = tmp_path / "pair.spice"
    compare = {"pfet": ["W", "L", "AS", "AD", "PS", "PD"]}
    for ad, pd, expected in (("0.125", "1", "match"), ("0.25", "2", "mismatch")):
        reference.write_text(SHARED_REFERENCE.format(ad=ad, pd=pd))
        request = {
            "layout": {"file": str(gds), "deck": "sky130", "top": "pair"},
            "reference": {"netlist": str(reference), "top": "pair"},
            "options": {"compare_parameters": compare},
        }
        assert run_lvs(json.dumps(request))["status"] == expected
        request["layout"]["hierarchical"] = True
        with pytest.raises(LvsError, match=r"layout\.hierarchical.*shared between"):
            run_lvs(json.dumps(request))


def test_shared_diffusion_of_one_type_matches_flat(tmp_path: Path):
    """Abutting PFETs share a diffusion inside one extraction pass."""
    gds = tmp_path / "pair.gds"
    _write_abutting_pair(gds, well_right=2200)
    flat, deep = (_extract(gds, mode)[0] for mode in (False, True))
    assert _mos_parameters(flat, "pair") == _mos_parameters(deep, "pair")
