"""Merged SG13G2 PEX on the two-contact TAPS layout of issue #12277."""

import json
import shutil
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.merged_runset_fake import install_fake_runset
from klayout_tools.cli import main
from klayout_tools.extract import run_extract
from klayout_tools.pex_errors import PexError
from klayout_tools.pex_merged_pins import _resolve_ports
from klayout_tools.pex_net_correspondence import correspondence, substrate_taps
from test_lvs_runset_cmos5l_cards import _pinned_runset
from test_pex_net_correspondence import _nets, _probe
from test_pex_runset_body_bias import _device

FIXTURE = Path(__file__).parent / "fixtures" / "pex_substrate_tap"
LAYOUT = FIXTURE / "tap.gds"


def _stub_runset(tmp_path, monkeypatch, *, bridged):
    """Extract both labelled stubs and their landings in both controls."""
    layout = kdb.Layout()
    layout.read(str(LAYOUT))
    lvs = kdb.LayoutVsSchematic(
        kdb.RecursiveShapeIterator(layout, layout.top_cell(), [])
    )
    metal = lvs.make_layer(layout.layer(8, 0), "metal1")
    contact = lvs.make_layer(layout.layer(6, 0), "contact")
    labels = lvs.make_text_layer(layout.layer(8, 25), "metal1_labels")
    lvs.connect(metal)
    lvs.connect(metal, contact)
    lvs.connect(metal, labels)
    lvs.extract_netlist()
    netlist = lvs.netlist()
    if bridged:
        _device(
            netlist,
            netlist.top_circuit(),
            "DeviceClassResistor",
            "ptap1",
            ("TIE", "WELL"),
            tie="VSS",
            well="SUB",
        )
    netlist.make_top_level_pins()
    database = tmp_path / "taps.lvsdb"
    lvs.write(str(database))
    install_fake_runset(monkeypatch, tmp_path, {"database": database})
    deck = tmp_path / "stub.lvs"
    deck.write_text("# runset\n")
    return deck


def _pex(tmp_path, capsys, deck, *, pin=None, bench=False):
    output = tmp_path / "leg.spice"
    args = ["pex", str(LAYOUT)]
    args += [str(FIXTURE / "bench.json")] if bench else ["--extract-only"]
    args += [
        "--top",
        "TAPS",
        "--engine",
        "klayout-runset",
        "--deck-file",
        str(deck),
        "--deck-var",
        "run_mode=deep",
        "--deck",
        "sg13g2",
        "--format",
        "json",
        "--outdir",
        str(tmp_path / "out"),
        "-o",
        str(output),
    ]
    if pin:
        args += ["--pins", pin, "--rename-declared-pins"]
    code = main(args)
    captured = capsys.readouterr()
    report = json.loads(captured.out or captured.err)
    return code, report, output


def _check_rail(report, output):
    extraction = report["extraction"]
    assert extraction["parasitics_carried"] is True
    corr = extraction["net_correspondence"]
    (match,) = corr["matched"]
    (port,) = corr["declared_ports"]
    assert port == {"declared": "VSS", **match}
    assert match["curated"] == match["runset"] == "VSS"
    tap = match["retained_tap"]
    assert (tap["class"], tap["body"]) == ("ptap1", "SUB")
    assert tap["body_cluster_id"] != match["runset_cluster_id"]
    assert corr["unmatched_runset_nets"] == ["SUB"]
    assert corr["disagreements"] == corr["incomplete_geometry"] == []

    curated = run_extract(
        str(LAYOUT),
        "sg13g2",
        parasitics=True,
        no_netlist=True,
        declared_pins=frozenset({"VSS"}),
        rename_declared_pins=True,
    )
    (rc,) = curated["parasitics"]["nets"]
    assert rc["net_id"] == match["cluster_id"] and rc["net"] == "VSS"
    cards = [line.split() for line in output.read_text().splitlines() if line.strip()]
    assert [c for c in cards if c[0] == ".SUBCKT"] == [[".SUBCKT", "TAPS", "VSS"]]
    (instance,) = tap["instances"]
    assert [c for c in cards if c[0].startswith("X")] == [
        ["X" + instance, "VSS", "SUB", "ptap1"]
    ]
    # Walk the entire R/C branch from the port. The return shunt is separate.
    ret = corr["substrate_return"]["node"]
    resistors = [row for row in cards if row[0].startswith("R")]
    (r,) = [row for row in resistors if row[1] == "VSS"]
    (shunt,) = [row for row in resistors if row != r]
    (c,) = [row for row in cards if row[0].startswith("C")]
    hub = r[2]
    assert hub not in {"VSS", "SUB", ret}
    assert c[1:3] == [hub, ret]
    assert shunt[1:3] == [ret, "0"]
    assert float(r[3]) == pytest.approx(rc["resistance_ohm"], rel=5e-6)
    assert float(c[3]) * 1e15 == pytest.approx(rc["capacitance_ff"], rel=5e-6)


def test_declared_rail_receives_the_cluster_once(tmp_path, monkeypatch, capsys):
    deck = _stub_runset(tmp_path, monkeypatch, bridged=True)
    code, report, output = _pex(tmp_path, capsys, deck, pin="VSS")
    assert code == 4 and report["status"] == "not_checked"  # extraction only
    _check_rail(report, output)
    code, report, _ = _pex(tmp_path, capsys, deck, pin="SUB")
    assert code == 1 and report["error"]["code"] == "merged_pin_unresolved"


def test_same_two_probed_nets_without_a_bridging_tap(tmp_path, monkeypatch, capsys):
    deck = _stub_runset(tmp_path, monkeypatch, bridged=False)
    code, report, output = _pex(tmp_path, capsys, deck)
    assert code == 4 and report["extraction"]["parasitics_carried"] is False
    corr = report["extraction"]["net_correspondence"]
    assert corr["probe_count"] == 4 and corr["incomplete_geometry"] == []
    assert corr["matched"] == [] and corr["attached_card_count"] == 0
    (merge,) = corr["disagreements"]
    assert merge["kind"] == "merge" and merge["runset_nets"] == ["SUB", "VSS"]
    assert merge["curated_net"] == "SUB|VSS"
    assert not any(
        line.startswith(("R", "C")) for line in output.read_text().splitlines()
    )
    code, report, _ = _pex(tmp_path, capsys, deck, pin="VSS")
    assert code == 1 and report["error"]["code"] == "merged_pin_unresolved"


def test_declared_tap_label_uses_the_physical_name_before_spice_renaming():
    # The body carries V_SS as an alias. The rail's written node happens to
    # spell that alias, but its drawn name is V.SS.
    match = {
        "curated": "V_SS",
        "cluster_id": 3,
        "runset": "V_SS",
        "runset_cluster_id": 1,
        "retained_tap": {"body": "SUB|V_SS", "body_cluster_id": 2},
    }
    corr = {
        "matched": [match],
        "runset_node_renames": [
            {"runset_cluster_id": 1, "original": "V.SS", "node": "V_SS"}
        ],
    }
    nets = [
        {
            "net_id": 3,
            "pin_index": 0,
            "label_positions_um": [{"text": "V.SS"}, {"text": "V_SS"}],
        }
    ]
    (port,) = _resolve_ports(frozenset({"V.SS"}), nets, corr, None, [], {})
    assert port["runset"] == "V_SS"
    with pytest.raises(PexError) as exc:
        _resolve_ports(frozenset({"V_SS"}), nets, corr, None, [], {})
    assert exc.value.code == "merged_pin_unresolved"


@pytest.mark.skipif(
    not all(shutil.which(p) for p in ("ngspice", "klayout")),
    reason="standalone ngspice and KLayout required",
)
def test_pinned_runset_measures_loading_at_the_declared_rail(tmp_path, capsys):
    deck = _pinned_runset("ihp-sg13g2")
    code, report, output = _pex(tmp_path, capsys, deck, pin="VSS", bench=True)
    assert code == 0 and report["status"] == "pass"
    _check_rail(report, output)
    (row,) = report["delta"]
    assert row["schematic_value"] == pytest.approx(1.0)
    assert row["extracted_value"] == pytest.approx(0.250178, rel=1e-4)


@pytest.mark.parametrize(
    "extra, gaps, taps",
    [
        ([_probe(2, "other", 2)], [], [("VSS", "SUB")]),  # body split
        ([_probe(3, "rail", 1)], [], [("VSS", "SUB")]),  # third fragment
        (
            [],
            [{"runset_cluster_id": 2, "reason": "unresolved_probe"}],
            [("VSS", "SUB")],
        ),
        ([], [], [("VSS", "SUB"), ("SUB", "VSS")]),  # conflicting rail identity
        ([], [], [("VSS", "other")]),  # a tap reaching only one endpoint
    ],
)
def test_tap_cannot_resolve_incomplete_or_ambiguous_geometry(extra, gaps, taps):
    corr = correspondence(
        _nets("VSS", "SUB", "other"),
        [_probe(1, "rail", 1), _probe(2, "rail", 1), *extra],
        [{"net_id": 1, "net": "rail"}],
        gaps,
        substrate_taps={ends: ["tap"] for ends in taps},
    )
    assert corr["matched"] == [] and corr["disagreements"][0]["kind"] == "merge"


@pytest.mark.parametrize("pad_cluster, attached", [(1, True), (2, False)])
def test_tap_attachment_follows_lone_outline_settlement(pad_cluster, attached):
    """A body pad gap settled by #12276 no longer withholds the tap attachment."""
    pad = {**_probe(2, "rail", pad_cluster), "name": "kltmaybe|metal1|2|7-0"}
    gap = {"runset_cluster_id": 2, "layer_index": 7, "reason": "ambiguous_layer"}
    corr = correspondence(
        _nets("VSS", "SUB"),
        [_probe(1, "rail", 1), _probe(2, "rail", 1), pad],
        [{"net_id": 1, "net": "rail"}],
        [{**gap, "lone_outline": True}],
        substrate_taps={("VSS", "SUB"): ["tap"]},
    )
    assert bool(corr["matched"]) is attached
    assert bool(corr["incomplete_geometry"]) is not attached


def test_tap_resolves_only_the_measured_cluster():
    nets = _nets("VSS", "SUB")
    probes = [_probe(1, "rail", 1), _probe(2, "rail", 1)]
    taps = {("VSS", "SUB"): ["tap1", "tap2"]}
    measured = correspondence(
        nets, probes, [{"net_id": 1, "net": "rail"}], substrate_taps=taps
    )
    (rail,) = measured["matched"]
    assert rail["runset"] == "VSS" and rail["retained_tap"]["instances"] == [
        "tap1",
        "tap2",
    ]
    unmeasured = correspondence(nets, probes, [], substrate_taps=taps)
    assert (
        unmeasured["matched"] == []
        and unmeasured["disagreements"][0]["kind"] == "merge"
    )


def test_only_sg13g2_resistor_class_ptap1_instances_supply_evidence():
    report = {
        "device_class_kinds": {"ptap1": "resistor"},
        "devices": [
            {"class": "ptap1", "name": "valid", "nets": {"tie": "R", "well": "B"}},
            {"class": "ptap1", "name": "open", "nets": {"tie": "R", "well": None}},
            {
                "class": "ptap1",
                "name": "third",
                "nets": {"tie": "R", "well": "B", "c": "C"},
            },
            {"class": "other", "name": "other", "nets": {"tie": "R", "well": "B"}},
        ],
    }
    assert substrate_taps("sg13g2", report) == {("R", "B"): ["valid"]}
    assert substrate_taps("sg13cmos5l", report) == {}
    report["device_class_kinds"]["ptap1"] = "diode"
    assert substrate_taps("sg13g2", report) == {}
