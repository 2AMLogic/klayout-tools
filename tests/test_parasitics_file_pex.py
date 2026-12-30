"""``klt pex --parasitics-file`` (issue #11236): the default engine with a
deck-less file, the dry run, and the merged ``--engine klayout-runset``
route, where the file's ground and overlap terms attach to the runset
devices.

The made-up process and its coefficient file come from
``tests/test_parasitics_file.py``; the runset subprocess is faked the way
``tests/test_extract_runset.py`` fakes it, with a stand-in that also knows
the wiring layers. Hand-computed values for the fixture below (fF, ohm):

- source net: a 0.4 x 0.4 metal0 pad (1 square x 1.0) under a 0.4 x 3
  metal1 wire (3/0.4 squares x 0.5) -- R 4.75; C 0.16 x 0.05 + 1.6 x 0.04
  + 1.2 x 0.03 + 6.8 x 0.03 = 0.312.
- drain net: the pad alone -- R 1.0; C 0.16 x 0.05 + 1.6 x 0.04 = 0.072.
- gate net: the two 0.2 x 0.2 poly ends outside the gate -- 2 squares x
  10 = 20; C 0.08 x 0.1 + 1.6 x 0.05 = 0.088.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import klayout.db as kdb
import pytest

import test_extract_runset
from helpers.parasitics_file_fixtures import (
    CONTACT,
    LABEL,
    METAL0,
    METAL1,
    POLY,
    V1,
    document,
    write_file,
)
from klayout_tools.cli import main
from klayout_tools.pex import PexError, run_pex
from klayout_tools.pex_dry_run import run_pex_dry_run
from klayout_tools.pex_report_check import COEFFICIENT_FILE_FIELD, check_pex_report
from klayout_tools.pex_runset import PexExtractOptions, PexRunset, run_extract_leg
from test_extract import _write_gds
from test_extract_runset import fake_klayout as fake_klayout

ACTIVE, NWELL, BULK = 9, 10, 12


def devices_document() -> dict:
    """The coefficient file with the device layers bound, so the file-built
    deck recognises the NMOS the stand-in runset extracts."""
    doc = document()
    doc["layers"].update(active=f"{ACTIVE}/0", nwell=f"{NWELL}/0")
    return doc


def make_nmos_layout() -> kdb.Layout:
    """One NMOS with its source strapped up to a metal1 wire (um)."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")

    def box(layer: int, x0: int, y0: int, x1: int, y1: int) -> None:
        top.shapes(layout.layer(layer, 0)).insert(kdb.Box(x0, y0, x1, y1))

    box(ACTIVE, 0, 0, 1000, 1000)
    box(POLY, 400, -200, 600, 1200)
    box(BULK, -1500, -1500, 2500, 4500)
    for x0 in (100, 700):
        box(CONTACT, x0, 400, x0 + 200, 600)
        box(METAL0, x0 - 100, 300, x0 + 300, 700)
    box(V1, 100, 400, 300, 600)
    box(METAL1, 0, 300, 400, 3300)
    for layer, text, x, y in ((METAL0, "D", 800, 500), (METAL1, "S", 200, 2000)):
        top.shapes(layout.layer(layer, LABEL)).insert(kdb.Text(text, kdb.Trans(x, y)))
    return layout


def _write_lvsdb(
    gds: str, schem: str, out: str, extract: bool = True, extra_circuit: bool = False
) -> None:
    """The stand-in runset, extended to connect the wiring stack so its
    nets carry the metal the correspondence probes."""
    ly = kdb.Layout()
    ly.read(gds)
    l2n = kdb.LayoutVsSchematic(kdb.RecursiveShapeIterator(ly, ly.top_cell(), []))
    act = l2n.make_layer(ly.layer(ACTIVE, 0), "act")
    poly = l2n.make_layer(ly.layer(POLY, 0), "poly")
    gate, sd = act & poly, act - poly
    bulk = l2n.make_layer(ly.layer(BULK, 0), "bulk")
    if extract:
        l2n.extract_devices(
            kdb.DeviceExtractorMOS4Transistor("NMOS"),
            {"SD": sd, "G": gate, "tG": poly, "W": bulk},
        )
    contact, m0, v1, m1 = (
        l2n.make_layer(ly.layer(layer, 0), f"l{layer}")
        for layer in (CONTACT, METAL0, V1, METAL1)
    )
    # The stack lands contact-on-diffusion, metal0-on-contact, and so on.
    for lower, upper in ((sd, contact), (contact, m0), (m0, v1), (v1, m1)):
        l2n.connect(lower, upper)
    for region in (sd, poly, gate, bulk):
        l2n.connect(region)
    l2n.extract_netlist()
    l2n.netlist().make_top_level_pins()
    ref = kdb.Netlist()
    ref.read(schem, kdb.NetlistSpiceReader())
    l2n.reference = ref
    l2n.compare(kdb.NetlistComparer())
    l2n.write(out)


@pytest.fixture
def wiring_runset(monkeypatch):
    """Route the faked ``klayout`` runset through :func:`_write_lvsdb`."""
    monkeypatch.setattr(test_extract_runset, "_write_lvsdb", _write_lvsdb)


def _extract_only(
    tmp_path, *, runset_engine: bool = False, coefficients=None, **kwargs
) -> dict:
    gds = _write_gds(make_nmos_layout(), tmp_path / "nmos.gds")
    runset = None
    if runset_engine:
        path = tmp_path / "pdk.lvs"
        path.write_text("# runset\n")
        runset = PexRunset(deck_file=str(path))
    return run_pex(
        gds,
        [],
        None,
        output=str(tmp_path / "out.spice"),
        artifacts_dir=str(tmp_path / "art"),
        extract_only=True,
        parasitics_file=str(write_file(tmp_path, coefficients or devices_document())),
        runset=runset,
        **kwargs,
    )


def _cards(text: str, prefix: str) -> dict[str, float]:
    """``{node: value}`` of every card whose name starts with ``prefix``:
    ``RD_plr``/``RD_t0`` is the drain's, ``C_3`` the anonymous gate's."""
    cards = {}
    for line in text.splitlines():
        words = line.split()
        if words and words[0].startswith(prefix):
            cards[words[0][len(prefix) :].split("_")[0]] = float(words[-1])
    return cards


# --------------------------------------------------------------------------- #
# The default engine: a deck-less file is the deck
# --------------------------------------------------------------------------- #


def test_default_engine_deckless_run(tmp_path):
    report = _extract_only(tmp_path)
    extraction = report["extraction"]
    assert extraction["deck"] is None
    assert extraction["device_count"] == 1
    assert report["provenance"]["deck"]["name"] == "coeff.json"
    assert extraction["coefficient_file"]["name"] == "coeff.json"
    assert "engine" not in extraction  # the curated engine, as ever
    text = (tmp_path / "out.spice").read_text()
    assert text.startswith("* extracted by klt extract --parasitics-file ")
    assert _cards(text, "R") == pytest.approx(
        {"": 20.0, "D": 1.0, "S": 4.75, "vsubs": 1e12}, rel=1e-5
    )
    assert _cards(text, "C") == pytest.approx(
        {"": 0.088e-15, "D": 0.072e-15, "S": 0.312e-15}, rel=1e-5
    )


@pytest.mark.parametrize("budget", [None, 2.5])
def test_cli_deck_is_optional_with_the_file(tmp_path, capsys, budget):
    gds = _write_gds(make_nmos_layout(), tmp_path / "nmos.gds")
    file = write_file(tmp_path, devices_document())
    common = [
        "--extract-only",
        "--output",
        str(tmp_path / "out.spice"),
        "--outdir",
        str(tmp_path / "art"),
        "--format",
        "json",
    ]
    capsys.readouterr()
    graph = (
        []
        if budget is None
        else ["--resistance-graph", "--resistance-graph-max-net-seconds", str(budget)]
    )
    code = main(["pex", gds, "--parasitics-file", str(file), *graph, *common])
    assert code == 4  # extract-only grades nothing
    report = json.loads(capsys.readouterr().out)
    assert report["extraction"]["deck"] is None
    if budget is not None:
        assert (
            report["extraction"]["resistance_graph"]["caps"]["max_net_seconds"]
            == budget
        )
    assert (
        report["extraction"]["coefficient_file"]["sha256"]
        == hashlib.sha256(file.read_bytes()).hexdigest()
    )
    capsys.readouterr()
    assert main(["pex", gds, *common]) == 2
    assert "--deck required" in json.loads(capsys.readouterr().err)["error"]["message"]


def test_dry_run_validates_the_file_and_names_it(tmp_path):
    gds = _write_gds(make_nmos_layout(), tmp_path / "nmos.gds")
    file = write_file(tmp_path, devices_document())
    report = run_pex_dry_run(
        gds, [], None, extract_only=True, parasitics_file=str(file)
    )
    assert report["status"] == "valid"
    assert report["deck"] is None
    assert report["parasitics_file"]["name"] == "coeff.json"
    bad = write_file(tmp_path, document() | {"bogus": 1}, "bad.json")
    with pytest.raises(PexError, match="unknown key\\(s\\) 'bogus'"):
        run_pex_dry_run(gds, [], None, extract_only=True, parasitics_file=str(bad))
    with pytest.raises(PexError, match="unknown key\\(s\\) 'bogus'"):
        run_pex(
            gds,
            [],
            None,
            output=str(tmp_path / "o.spice"),
            artifacts_dir=str(tmp_path / "art"),
            extract_only=True,
            parasitics_file=str(bad),
        )


# --------------------------------------------------------------------------- #
# The merged runset route with no --deck
# --------------------------------------------------------------------------- #


def test_merged_route_with_a_file_and_no_deck(tmp_path, fake_klayout, wiring_runset):
    report = _extract_only(tmp_path, runset_engine=True)
    extraction = report["extraction"]
    assert extraction["engine"] == "klayout-runset"
    assert extraction["deck"] is None
    assert extraction["parasitics_carried"] is True
    correspondence = extraction["net_correspondence"]
    assert correspondence["deck"] is None
    assert sorted(m["curated"] for m in correspondence["matched"]) == ["D", "S", "\\$3"]
    assert correspondence["attached_card_count"] == 7  # R + C for S, D, gate; the tie
    assert report["provenance"]["deck"]["name"] == "pdk.lvs"  # the runset's own
    assert report["provenance"]["curated_deck"]["name"] == "coeff.json"
    assert extraction["coefficient_file"]["name"] == "coeff.json"
    text = (tmp_path / "out.spice").read_text()
    assert (
        "* parasitics attached from parasitics coefficient file 'coeff.json' via "
        "geometric net correspondence" in text
    )
    assert _cards(text, "R") == pytest.approx(
        {"D": 1.0, "S": 4.75, "\\$3": 20.0, "vsubs": 1e12}, rel=1e-5
    )
    assert _cards(text, "C") == pytest.approx(
        {"D": 0.072e-15, "S": 0.312e-15, "\\$3": 0.088e-15}, rel=1e-5
    )
    # The gate has no metal, so it is joined through its poly (issue #11841)
    # and its own parasitics reach the netlist: nothing is left to guess at.
    assert correspondence["unmatched_curated_clusters"] == []
    assert correspondence["disagreements"] == []


def test_file_backed_merged_report_uses_written_node_names(
    tmp_path, fake_klayout, wiring_runset
):
    gds = _write_gds(make_nmos_layout(), tmp_path / "nmos.gds")
    deck_file = tmp_path / "pdk.lvs"
    deck_file.write_text("# runset\n")
    coefficient_file = write_file(tmp_path, devices_document())
    netlist = tmp_path / "out.spice"

    report = run_extract_leg(
        gds,
        None,
        runset=PexRunset(deck_file=str(deck_file)),
        output=str(netlist),
        options=PexExtractOptions(parasitics_file=str(coefficient_file)),
    )

    matches = report["net_correspondence"]["matched"]
    assert all(match["runset"].startswith("\\$") for match in matches)
    assert {"D", "S"} <= {net["name"] for net in report["nets"]}
    (device,) = report["devices"]
    assert {device["nets"]["s"], device["nets"]["d"]} == {"D", "S"}
    text = netlist.read_text()
    card = next(
        line for line in text.splitlines() if line.startswith("X" + device["name"])
    )
    # Each mapped terminal reads its own leg node (issue #11528); folded
    # back to its hub, the card names the device's nets as the report does.
    legs = {
        leg["node"]: row["hub"]
        for row in report["net_correspondence"]["series_resistance"]
        for leg in row["legs"]
    }
    assert set(device["nets"].values()) <= {legs.get(t, t) for t in card.split()}


def test_file_backed_merged_route_attaches_selected_sidewall_coupling(
    tmp_path, fake_klayout, wiring_runset
):
    # The 0.4 um facing edges of the D and S metal0 pads are 0.2 um apart.
    doc = devices_document()
    doc["metal_sidewall_lookback_um"][0] = 0.3
    report = _extract_only(
        tmp_path, runset_engine=True, coefficients=doc, critical_nets=["S"]
    )
    extraction = report["extraction"]
    assert extraction["critical_nets"] == ["S"]
    assert extraction["lateral_coupling"] == "computed"
    assert extraction["coefficient_file"]["name"] == "coeff.json"
    cards = (tmp_path / "out.spice").read_text().splitlines()
    # Each net's terminals sit on star legs, so the hub is the net itself
    # (issue #11528) and the coupling capacitor lands between the two nets.
    assert "CD_S_plcc D S 2.4e-17" in cards
    assert "X$1 S__kltt0" in " ".join(cards)


# --------------------------------------------------------------------------- #
# `klt pex --check` re-hashes the coefficient file (issue #10806's verb)
# --------------------------------------------------------------------------- #


def _committed_report(tmp_path, **kwargs) -> tuple[str, Path]:
    """An extract-only report saved inside a checkout, and its coefficient file."""
    (tmp_path / ".git").mkdir()
    report = tmp_path / "pex.json"
    report.write_text(json.dumps(_extract_only(tmp_path, **kwargs)))
    return str(report), tmp_path / "coeff.json"


def _coefficient_row(result: dict) -> dict:
    (row,) = [c for c in result["checks"] if c["field"] == COEFFICIENT_FILE_FIELD]
    return row


@pytest.mark.parametrize("runset_engine", [False, True])
def test_pex_check_reports_an_edited_or_missing_coefficient_file(
    tmp_path, fake_klayout, wiring_runset, runset_engine
):
    report, file = _committed_report(tmp_path, runset_engine=runset_engine)
    recorded = hashlib.sha256(file.read_bytes()).hexdigest()

    unchanged = check_pex_report(report)
    assert unchanged["status"] == "match"
    assert _coefficient_row(unchanged)["expected"] == recorded

    doc = devices_document()
    doc["metals"][0]["cap_area_ff_um2"] = 9.0
    write_file(tmp_path, doc)
    edited = check_pex_report(report)
    assert edited["status"] == "drifted"
    assert [c["field"] for c in edited["checks"] if not c["match"]] == [
        COEFFICIENT_FILE_FIELD
    ]
    assert (
        _coefficient_row(edited)["actual"]
        == hashlib.sha256(file.read_bytes()).hexdigest()
    )

    file.unlink()
    missing = check_pex_report(report)
    assert missing["status"] == "drifted"
    assert _coefficient_row(missing)["actual"] is None
    assert "input_not_found" in _coefficient_row(missing)


@pytest.mark.parametrize("record", [None, {"name": "coeff.json"}, {"sha256": ""}])
def test_pex_check_fails_closed_on_a_coefficient_file_without_a_digest(
    tmp_path, record
):
    report, _ = _committed_report(tmp_path)
    data = json.loads(Path(report).read_text())
    data["extraction"]["coefficient_file"] = record
    Path(report).write_text(json.dumps(data))

    result = check_pex_report(report)
    assert result["status"] == "drifted"
    assert "records no" in _coefficient_row(result)["error"]
