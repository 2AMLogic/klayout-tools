"""An sg13g2 ``inductor2`` on TopMetal1 leads, through ``klt extract`` and the
merged ``klt pex --engine klayout-runset`` route (issue #12242).

The geometry is hand-drawn (:mod:`helpers.inductor_tm1_leads`) and the runset
databases are the pinned IHP runset's own output over it, so neither a PDK
install nor a ``klayout`` binary is needed.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.inductor_tm1_leads import (
    TOPMETAL1,
    TOPMETAL2,
    TOPVIA2,
    UM,
    coil,
)
from helpers.merged_runset_fake import install_fake_runset
from klayout_tools.cli import main
from klayout_tools.extract import run_extract

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

FIXTURES = Path(__file__).parent / "fixtures" / "runset_inductor"


def _extract(tmp_path: Path, layout: kdb.Layout) -> dict:
    gds = tmp_path / "coil.gds"
    layout.write(str(gds))
    return run_extract(
        str(gds), "sg13g2", parasitics=True, output=str(tmp_path / "coil.spice")
    )


def _inductor(report: dict) -> dict:
    (inductor,) = [d for d in report["devices"] if d["class"] == "inductor"]
    return inductor["nets"]


def _device_counts(report: dict) -> dict:
    return {net["name"]: net["device_count"] for net in report["nets"]}


def _merged_leg(
    tmp_path: Path,
    monkeypatch,
    capsys,
    layout: kdb.Layout,
    database: str,
    pins: str | None = None,
) -> dict:
    """``klt pex --engine klayout-runset --deck sg13g2`` over ``layout``, with
    the committed ``database`` standing in for the runset run. The report's
    ``extraction`` block; exit 4 is ``--extract-only``'s own "nothing graded"."""
    install_fake_runset(monkeypatch, tmp_path, {"database": FIXTURES / database})
    gds = tmp_path / "coil.gds"
    layout.write(str(gds))
    deck_file = tmp_path / "sg13g2.lvs"
    deck_file.write_text("# runset\n")
    argv = ["pex", str(gds), "--top", "COIL", "--engine", "klayout-runset"]
    argv += ["--deck-file", str(deck_file), "--deck", "sg13g2", "--extract-only"]
    argv += ["--output", str(tmp_path / "leg.spice"), "--format", "json"]
    argv += ["--outdir", str(tmp_path / "art")]
    argv += ["--pins", pins] if pins else []
    assert main(argv) == 4
    return json.loads(capsys.readouterr().out)["extraction"]


# --------------------------------------------------------------------------- #
# Curated extraction
# --------------------------------------------------------------------------- #


def test_topmetal1_leads_reach_their_own_device_terminals(tmp_path):
    report = _extract(tmp_path, coil())

    assert _inductor(report) == {"a": "A", "b": "B", "sub": "vsubs"}
    counts = _device_counts(report)
    assert (counts["A"], counts["B"]) == (1, 1)
    rc = {net["net"]: net for net in report["parasitics"]["nets"]}
    for name in ("A", "B"):
        assert rc[name]["resistance_ohm"] > 0
        assert rc[name]["capacitance_ff"] > 0


def test_a_lead_that_stops_short_of_the_pin_stays_disconnected(tmp_path):
    report = _extract(tmp_path, coil(gap_um=2))

    nets = _inductor(report)
    assert nets["a"] != "A" and nets["b"] == "B"
    assert _device_counts(report)["A"] == 0


def test_externally_bridged_leads_are_reported_as_joined(tmp_path):
    report = _extract(tmp_path, coil(bridge=True))

    nets = _inductor(report)
    assert nets["a"] == nets["b"]
    assert ["A|B"] == [entry["net"] for entry in report["merged_net_labels"]]


@pytest.mark.parametrize("family", ["inductor2", "inductor3"])
def test_a_pin_joins_routing_on_either_top_metal(tmp_path, family):
    """The runset's ``connect(ind_pin, ...)`` is global: a TopMetal2 lead onto
    a pin drawn over a TopMetal1 lead names the same terminal."""
    layout = coil()
    top = layout.top_cell()
    stub = layout.layer(*TOPMETAL1)
    for shape in list(top.shapes(stub).each()):
        if shape.is_box() and shape.box == kdb.Box(10 * UM, -30 * UM, 16 * UM, 0):
            shape.delete()
    top.shapes(layout.layer(*TOPMETAL2)).insert(kdb.Box(10 * UM, -30 * UM, 16 * UM, 0))
    for shape in top.shapes(layout.layer(126, 25)).each():
        if shape.text.string == "A":
            shape.delete()
            break
    top.shapes(layout.layer(134, 25)).insert(
        kdb.Text("A", kdb.Trans(13 * UM, -20 * UM))
    )
    if family == "inductor3":
        for shape in top.shapes(layout.layer(63, 0)).each():
            shape.delete()
        top.shapes(layout.layer(63, 0)).insert(
            kdb.Text("inductor3", kdb.Trans(30 * UM, 30 * UM))
        )
        # A centre tap: a TopMetal2 strip from the winding to the marker edge.
        top.shapes(layout.layer(*TOPMETAL2)).insert(
            kdb.Box(27 * UM, -10 * UM, 33 * UM, 50 * UM)
        )
        top.shapes(layout.layer(27, 2)).insert(kdb.Box(27 * UM, 0, 33 * UM, UM))
        top.shapes(layout.layer(27, 25)).insert(
            kdb.Text("LC", kdb.Trans(30 * UM, UM // 2))
        )
        top.shapes(layout.layer(134, 25)).insert(
            kdb.Text("CT", kdb.Trans(30 * UM, -5 * UM))
        )
        assert not top.shapes(layout.layer(*TOPVIA2)).is_empty()

    report = _extract(tmp_path, layout)

    (inductor,) = [d for d in report["devices"] if d["class"].startswith("inductor")]
    assert (inductor["nets"]["a"], inductor["nets"]["b"]) == ("A", "B")
    if family == "inductor3":
        assert inductor["nets"]["c"] == "CT"


# --------------------------------------------------------------------------- #
# Merged route
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("database", "mim", "pins"),
    [
        ("tm1_leads.lvsdb", False, "A,B"),
        ("tm1_leads_mim.lvsdb", True, "A,B,BOT,PLUS"),
    ],
    ids=["coil", "coil-and-mim"],
)
def test_merged_route_matches_each_lead_and_writes_its_rc(
    tmp_path, monkeypatch, capsys, database, mim, pins
):
    report = _merged_leg(tmp_path, monkeypatch, capsys, coil(mim=mim), database, pins)

    names = set(pins.split(","))
    corr = report["net_correspondence"]
    assert report["parasitics_carried"] is True
    assert corr["incomplete_geometry"] == []
    assert corr["disagreements"] == []
    assert {entry["curated"] for entry in corr["matched"]} == names
    assert {entry["declared"] for entry in corr["declared_ports"]} == names
    cards = (tmp_path / "leg.spice").read_text().splitlines()
    (device,) = [c for c in cards if c.startswith("X") and c.endswith(" inductor")]
    assert device.split()[1:3] == ["A", "B"]
    for name in names:
        (resistor,) = [c for c in cards if c.startswith(f"R{name}_plr ")]
        (capacitor,) = [c for c in cards if c.startswith(f"C{name}_plc ")]
        assert resistor.split()[1] == name  # on the device's own net
        assert float(resistor.split()[3]) > 0
        assert float(capacitor.split()[3]) > 0


def test_merged_route_still_reports_coordinate_drift(tmp_path, monkeypatch, capsys):
    """The same database over a layout moved by 1 um: nothing may be probed."""
    layout = coil()
    layout.transform(kdb.Trans(UM, 0))

    report = _merged_leg(tmp_path, monkeypatch, capsys, layout, "tm1_leads.lvsdb")

    corr = report["net_correspondence"]
    assert report["parasitics_carried"] is False
    assert corr["matched"] == []
    assert corr["probe_count"] == 0
    assert {gap["reason"] for gap in corr["incomplete_geometry"]} == {
        "coordinate_mismatch"
    }
