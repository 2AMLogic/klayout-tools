"""``klt pex --engine klayout-runset --deck <curated> --digital-in-place``
end to end on a made-up two-block layout (issue #11089).

The same faked-subprocess layer as ``tests/test_pex_runset.py``'s
``fake_klayout`` (the standalone ``klayout`` is stubbed at ``subprocess.run``
and writes a real ``.lvsdb`` with the pip ``klayout.db`` API), on a layout the
curated ``sg13cmos5l`` deck can read -- the ``tests/test_pex_net_correspondence
.py`` shape. ``DIGI`` and ``ANALOG`` are two inverter-shaped cells placed under
``TOP`` on shared supply rails; the fake runset extracts ``NMOS`` devices and
the curated leg runs for real in-process, so the correspondence, the merge and
the envelope are exercised with no PDK install. ``run_sim`` is stubbed, so no
ngspice either: the measurement legs return one passing row each, which is
all the report needs to grade ``pass``. The block's statement is unit-tested in
``tests/test_pex_boundary_paths.py`` and its signoff grading in
``tests/test_signoff_digital_in_place_merged.py``.
"""

from __future__ import annotations

import json
import subprocess

import klayout.db as kdb
import pytest

from helpers.extract_inverter_fixtures import _SG13CMOS5L_TAP_LAYERS as L
from helpers.parasitics_file_fixtures import curated_document, write_file
from klayout_tools.pex import PexError, run_pex
from klayout_tools.pex_boundary_paths import merged_boundary_paths
from klayout_tools.pex_runset import PexRunset
from klayout_tools.signoff import build_tier_report
from klayout_tools.signoff_pex_disclosure import (
    DIGITAL_IN_PLACE_CELL_OPTION,
    DIGITAL_IN_PLACE_OPTION,
)
from test_signoff import _mixed_signal_manifest, _write

_PINS = frozenset({"DA", "DY", "AIN", "AOUT", "VPWR", "VGND"})
_PULSE = "Vsw DA 0 PULSE(0 1.8 2n 0.5n 0.5n 40n 80n)"
#: The fixture's own layers (see ``_SG13CMOS5L_TAP_LAYERS``).
ACTIV, GATPOLY, CONT, METAL1 = (1, 0), (5, 0), (6, 0), (8, 0)


def _block(ly: kdb.Layout, name: str, inp: str, out: str) -> kdb.Cell:
    """One inverter-shaped cell: the shared fixture's geometry, this block's
    labels, and a metal1 strip joining its two drain pads into one net."""
    cell = ly.create_cell(name)

    def draw(role, box):
        cell.shapes(ly.layer(*role)).insert(box)

    draw(L.active, kdb.Box(0, 0, 2000, 1000))
    draw(L.active, kdb.Box(0, 2000, 2000, 3000))
    draw(L.nwell, kdb.Box(-500, 1500, 2500, 3500))
    draw(L.poly, kdb.Box(800, -200, 1200, 3200))
    for y0 in (0, 2000):
        draw(L.contact, kdb.Box(100, y0 + 300, 300, y0 + 700))
        draw(L.contact, kdb.Box(1700, y0 + 300, 1900, y0 + 700))
        draw(L.metal1, kdb.Box(0, y0 + 200, 400, y0 + 800))
        draw(L.metal1, kdb.Box(1600, y0 + 200, 2000, y0 + 800))
    draw(L.metal1, kdb.Box(1600, 700, 2000, 2800))
    draw(L.contact, kdb.Box(900, 1400, 1100, 1600))
    draw(L.metal1, kdb.Box(850, 1350, 1150, 1650))
    for text, x, y in (
        ("VGND", 200, 500),
        (out, 1800, 500),
        ("VPWR", 200, 2500),
        (out, 1800, 2500),
        (inp, 1000, 1500),
    ):
        cell.shapes(ly.layer(*L.label)).insert(kdb.Text(text, kdb.Trans(x, y)))
    return cell


def _two_block_layout() -> kdb.Layout:
    """``TOP`` holding ``DIGI`` and ``ANALOG``, 8 um apart, on shared rails."""
    ly = kdb.Layout()
    ly.dbu = 0.001
    digi = _block(ly, "DIGI", "DA", "DY")
    analog = _block(ly, "ANALOG", "AIN", "AOUT")
    top = ly.create_cell("TOP")
    top.insert(kdb.CellInstArray(digi.cell_index(), kdb.Trans(0, 0)))
    top.insert(kdb.CellInstArray(analog.cell_index(), kdb.Trans(8000, 0)))
    metal = ly.layer(*L.metal1)

    def rail(box: kdb.Box) -> None:
        top.shapes(metal).insert(box)

    rail(kdb.Box(-200, -600, 8600, -200))  # VGND, below both blocks
    rail(kdb.Box(-200, 3800, 8600, 4200))  # VPWR, above both wells
    for x in (0, 8000):  # stubs from each rail to that block's supply pads
        rail(kdb.Box(x + 100, -400, x + 300, 500))
        rail(kdb.Box(x + 100, 2500, x + 300, 4000))
    return ly


def _write_lvsdb(gds: str, schem: str, out: str, *, isolate: bool) -> None:
    """Stand in for the PDK runset, flat: ``NMOS`` devices, metal1 joined
    through contacts and the gate poly through its contact, as a real runset
    does. ``isolate`` drops every contact join, so each electrical net splits
    into fragments and the correspondence matches nothing."""
    ly = kdb.Layout()
    ly.read(gds)
    ly.flatten(ly.top_cell())
    l2n = kdb.LayoutVsSchematic(kdb.RecursiveShapeIterator(ly, ly.top_cell(), []))
    activ = l2n.make_layer(ly.layer(*ACTIV), "activ")
    poly = l2n.make_layer(ly.layer(*GATPOLY), "gatpoly")
    cont = l2n.make_layer(ly.layer(*CONT), "cont")
    metal1 = l2n.make_layer(ly.layer(*METAL1), "metal1")
    gate, sd = activ & poly, activ - poly
    l2n.extract_devices(
        kdb.DeviceExtractorMOS4Transistor("NMOS"),
        {"SD": sd, "G": gate, "tG": poly, "W": poly},
    )
    for region in (sd, poly, gate, cont, metal1):
        l2n.connect(region)
    if not isolate:
        l2n.connect(metal1, cont)
        l2n.connect(cont, sd)
        l2n.connect(cont, poly)
    l2n.extract_netlist()
    l2n.netlist().make_top_level_pins()
    ref = kdb.Netlist()
    ref.read(schem, kdb.NetlistSpiceReader())
    l2n.reference = ref
    l2n.compare(kdb.NetlistComparer())
    l2n.write(out)


@pytest.fixture
def fake_klayout(monkeypatch, tmp_path):
    """Replace the runset subprocess; ``state["isolate"]`` splits every net."""
    state: dict = {"isolate": False, "cmd": None}
    fake_bin = tmp_path / "klayout"
    fake_bin.write_text("#!/bin/sh\n")
    fake_bin.chmod(0o755)
    monkeypatch.setenv("KLT_KLAYOUT_BINARY", str(fake_bin))
    real_run = subprocess.run

    def fake_run(cmd, *a, **kw):
        if cmd[0] != str(fake_bin):
            return real_run(cmd, *a, **kw)
        if cmd[1:] == ["-v"]:
            return subprocess.CompletedProcess(cmd, 0, "KLayout 0.30.12\n", "")
        args = dict(c.split("=", 1) for c in cmd if "=" in c and c != "-rd")
        state["cmd"] = cmd
        _write_lvsdb(
            args["input"], args["schematic"], args["report"], isolate=state["isolate"]
        )
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    return state


@pytest.fixture
def two_block(tmp_path, monkeypatch, fake_klayout) -> dict:
    """The inputs of one declared run, plus ``sims`` counting the legs that
    ran: ``run_sim`` returns one passing ``vout`` row per leg."""
    gds = str(tmp_path / "two.gds")
    _two_block_layout().write(gds)
    (tmp_path / "dut.spice").write_text(
        ".subckt TOP AIN AOUT DA DY VGND VPWR\n"
        "X1 VPWR DA DY DA NMOS\nX2 VGND DA DY DA NMOS\n"
        "X3 VPWR AIN AOUT AIN NMOS\nX4 VGND AIN AOUT AIN NMOS\n"
        ".ends\n"
    )
    (tmp_path / "tb.spice").write_text(
        '.include "dut.spice"\n'
        f"{_PULSE}\n"
        "Vdd VPWR 0 DC 1.8\nVg VGND 0 DC 0\n"
        "Xdut AIN AOUT DA DY VGND VPWR TOP\n"
    )
    request = tmp_path / "req.json"
    request.write_text(
        json.dumps(
            {
                "netlist": str(tmp_path / "tb.spice"),
                "analysis": {"kind": "tran", "args": "1n 200n"},
                "measurements": [
                    {"name": "vout", "spice": ".meas tran vout FIND v(DY) AT=100n"}
                ],
            }
        )
    )
    deck = tmp_path / "pdk.lvs"
    deck.write_text("# runset\n")
    sims: list[str] = []

    def fake_sim(path, **_kwargs):
        sims.append(path)
        return {
            "corner_count": 1,
            "measurements": [{"name": "vout"}],
            "corners": [
                {
                    "corner_id": "tt/1.800V/27C",
                    "measurements": [
                        {
                            "name": "vout",
                            "value": 1.0,
                            "unit": "V",
                            "status": "pass",
                            "margin": 0.0,
                        }
                    ],
                }
            ],
        }

    monkeypatch.setattr("klayout_tools.pex.run_sim", fake_sim)
    return {
        "gds": gds,
        "request": str(request),
        "deck": str(deck),
        "sims": sims,
        "pex": tmp_path / "pex.json",
    }


def _run(inputs, **overrides):
    """One run over the fixture: a declared merged run unless overridden
    (``deck=None`` is the plain runset leg, ``declared_pins=None`` the
    runset's own top interface)."""
    options = {
        "deck": "sg13cmos5l",
        "runset": PexRunset(deck_file=inputs["deck"]),
        "declared_pins": _PINS,
        "digital_in_place_cell": "DIGI",
        "digital_switch_sources": ["Vsw"],
        "output": str(inputs["gds"]).replace(".gds", ".spice"),
        "artifacts_dir": str(inputs["gds"]).replace(".gds", "-art"),
        **overrides,
    }
    deck = options.pop("deck")
    return run_pex(inputs["gds"], [inputs["request"]], deck, **options)


@pytest.mark.parametrize("file_only", [False, True], ids=["curated", "file-only"])
def test_the_merged_run_emits_the_block_and_grades_under_the_opt_in(
    two_block, tmp_path, capsys, file_only
):
    """AC 1, AC 4: a merged leg that attached cards writes the block in its
    own statement, and `klt signoff` item 7 grades it `met`."""
    options = {}
    if file_only:
        doc = curated_document(
            "sg13cmos5l",
            layers={
                "poly": "5/0",
                "contact": "6/0",
                "active": "1/0",
                "nwell": "31/0",
                "metals": ["8/0", "10/0", "30/0", "50/0", "126/0"],
                "cuts": ["19/0", "29/0", "49/0", "125/0"],
                "metal_labels": ["8/2", "10/2", "30/2", "50/2", "126/2"],
            },
        )
        options = {"deck": None, "parasitics_file": str(write_file(tmp_path, doc))}
    report = _run(two_block, **options)

    assert report["status"] == "pass" and len(two_block["sims"]) == 2
    extraction = report["extraction"]
    assert (extraction["engine"], extraction["parasitics_carried"]) == (
        "klayout-runset",
        True,
    )
    corr = extraction["net_correspondence"]
    assert len(corr["matched"]) == 6 and corr["omitted_couplings"] == []
    block = report["digital_in_place"]
    assert (block["top"], block["cell"], block["instance_count"]) == ("TOP", "DIGI", 1)
    assert block["stimulus"]["legs"] == ["schematic", "extracted"]
    assert block["stimulus"]["cards"] == [
        {"testbench": 0, "source": "Vsw", "card": _PULSE, "tran_stop_s": 2e-07}
    ]
    assert block["boundary_paths"] == merged_boundary_paths(corr)
    coupling = block["boundary_paths"]["inter_block_coupling"]
    assert coupling["coverage"]["complete"] is True
    # The tie the block names is the one on the written netlist.
    assert block["boundary_paths"]["substrate"]["dc_tie"] == corr["substrate_return"]
    netlist = open(str(tmp_path / "two.spice")).read()
    assert ".GLOBAL vsubs" in netlist and "Rvsubs_dctie vsubs 0 1e+12" in netlist
    # The gate is joined through its contact, so every terminal maps and DY's
    # series R is a star over its legs rather than one hub resistor.
    cards = [line.split()[:3] for line in netlist.splitlines()]
    assert ["RDY_plt0", "DY__kltt0", "DY"] in cards
    assert ["CDY_plc", "DY", "vsubs"] in cards

    pex = _write(tmp_path, "pex.json", report)
    manifest = _write(
        tmp_path,
        "m.json",
        _mixed_signal_manifest(
            evidence={
                "7.analog": {
                    "file": pex,
                    DIGITAL_IN_PLACE_OPTION: True,
                    DIGITAL_IN_PLACE_CELL_OPTION: "DIGI",
                }
            }
        ),
    )
    item = _item7(manifest)
    assert (item["status"], item["reason"]) == ("met", None)
    assert item["citation"]["digital_in_place"] == block


def test_a_plain_runset_leg_is_refused_before_the_runset_runs(two_block, fake_klayout):
    """AC 2: with no `--deck` the leg has no parasitics to disclose."""
    with pytest.raises(PexError, match="--digital-in-place") as refused:
        _run(two_block, deck=None)
    assert "merged route (--deck <curated> or --parasitics-file)" in str(refused.value)
    assert fake_klayout["cmd"] is None and two_block["sims"] == []


def test_a_merged_leg_that_attached_nothing_is_refused_before_any_leg_runs(
    two_block, fake_klayout, tmp_path
):
    """AC 5: a declared run needs cards. The merge itself succeeded, so the
    leg is a valid parasitic-free netlist -- but no simulation runs, and the
    message says why."""
    fake_klayout["isolate"] = True

    with pytest.raises(PexError, match="attached no parasitic card") as refused:
        _run(two_block, declared_pins=None)
    message = str(refused.value)
    assert message.startswith("--digital-in-place: the merged runset leg")
    assert "the digital-in-place claim cannot be made" in message
    assert "re-run without --digital-in-place" in message
    assert two_block["sims"] == []
    leg = open(str(tmp_path / "two.spice")).read()
    assert "no parasitics: this engine extracts devices" in leg


def test_without_the_declaration_the_merged_envelope_is_unchanged(two_block):
    report = _run(two_block, digital_in_place_cell=None, digital_switch_sources=None)

    assert report["status"] == "pass"
    assert "digital_in_place" in report and report["digital_in_place"] is None
    assert "top" not in report["extraction"]


def test_text_output_states_the_merged_coverage(two_block, capsys):
    from klayout_tools.cli import main

    code = main(
        [
            "pex",
            two_block["gds"],
            two_block["request"],
            "--deck",
            "sg13cmos5l",
            "--engine",
            "klayout-runset",
            "--deck-file",
            two_block["deck"],
            "--pins",
            ",".join(sorted(_PINS)),
            "--digital-in-place",
            "DIGI",
            "--digital-switch-source",
            "Vsw",
            "--backend",
            "local",
            "--format",
            "text",
        ]
    )
    out = capsys.readouterr().out

    assert code == 0
    assert "inter_block_coupling=modelled(lateral=off)(coverage=complete)" in out
    assert "substrate=not_modelled" in out


def _item7(manifest: str) -> dict:
    report = build_tier_report(json.loads(open(manifest).read()))
    return next(
        i for i in report["items"] if i["id"] == 7 and i["partition"] == "analog"
    )
