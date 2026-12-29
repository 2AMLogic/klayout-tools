"""Post-route instance pin connectivity from the DEF and final GDS (#6905)."""

import json
from dataclasses import replace
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import _bounded_call
from klayout_tools import place_and_route as flow
from klayout_tools import place_and_route_pin_connectivity as connectivity
from klayout_tools import place_and_route_reports as reports
from klayout_tools.cli import main
from klayout_tools.place_and_route_pin_connectivity import (
    apply_pin_connectivity,
    audit_pin_connectivity,
)
from test_place_and_route import (
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
)
from test_place_and_route_batch import _run, _status
from test_place_and_route_batch import fake as fake
from test_place_and_route_congestion import _wrap_route_stdout
from test_place_and_route_corners import CORNERS

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


@pytest.fixture(autouse=True, params=["forked", "in_process"])
def audit_process(request, monkeypatch):
    """Both ways the audit runs (issue #11743): in a forked child, and in this
    process where there is no ``os.fork``. Coverage sees only the second."""
    if request.param == "in_process":
        monkeypatch.setattr(_bounded_call, "CAN_LIMIT", False)
        monkeypatch.setattr(connectivity, "CAN_LIMIT", False)


DEFC = """VERSION 5.8 ;
DESIGN gcd ;
NETS 2 ;
- sig ( A I ) ( B I ) ( PIN INPUT ) + ROUTED met1 ( 0 0 ) ( 2000 0 ) ;
- unused ( A Y ) ;
END NETS
END DESIGN
"""


def _stream(path, *, connect, missing_pin=False, pairs=False, second="B"):
    layout = kdb.Layout()
    top = layout.create_cell("gcd")
    cell = layout.create_cell("logic_buf")
    metal = layout.layer(68, 20)
    label = layout.layer(68, 5)
    cell.shapes(metal).insert(kdb.Box(0, 0, 200, 200))
    if not missing_pin:
        cell.shapes(label).insert(kdb.Text("I", kdb.Trans(100, 100)))
    placements = [("A", 0), (second, 2000)]
    if pairs:
        placements += [("C", 4000), ("D", 6000)]
        top.shapes(metal).insert(kdb.Box(4050, 20, 6050, 180))
    for inst, x in placements:
        ref = top.insert(kdb.CellInstArray(cell.cell_index(), kdb.Trans(x, 0)))
        ref.set_property(1, inst)
    top.shapes(metal).insert(kdb.Box(-1000, 50, 2100 if connect else 100, 150))
    top.shapes(label).insert(kdb.Text("INPUT", kdb.Trans(-500, 100)))
    layout.write(str(path))


@pytest.mark.parametrize(
    "connect,unrouted,status,count,skipped_rule",
    [
        (False, 0, "failed", 1, ""),
        (True, 0, "ok", 0, ""),
        (True, 1, "failed", 0, ""),
        (
            True,
            1,
            "failed",
            0,
            '[WARNING ODB-0254] unsupported LEF58_SPACING property for layer met1 :"x"',
        ),
    ],
)
def test_public_route_verdict_uses_physical_islands(
    tmp_path, monkeypatch, capsys, connect, unrouted, status, count, skipped_rule
):
    request = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    _wrap_route_stdout(
        monkeypatch,
        "\n".join(
            [
                reports.ROUTING_COMPLETENESS_BEGIN,
                f"KLT_ROUTING_COMPLETENESS signal_nets={1 + unrouted} "
                f"unrouted={unrouted}",
                reports.ROUTING_COMPLETENESS_END,
                skipped_rule,
            ]
        ),
        {},
    )
    stub = flow._merge_def_to_gds

    def merge(**kwargs):
        info = stub(**kwargs)
        definition = DEFC
        if unrouted:
            definition = definition.replace("NETS 2 ;", "NETS 3 ;").replace(
                "END NETS", "- wholly_unrouted ( A Y ) ( B Y ) ;\nEND NETS"
            )
        Path(kwargs["def_path"]).write_text(definition)
        _stream(kwargs["out_path"], connect=connect)
        return info

    monkeypatch.setattr(flow, "_merge_def_to_gds", merge)
    assert main(["place-and-route", request, "--format", "json"]) == (
        0 if status == "ok" else 1
    )
    report = json.loads(capsys.readouterr().out)
    comp = report["congestion"]["completeness"]
    assert comp["unrouted_net_count"] == unrouted
    assert report["stages"][-1]["congestion"] == report["congestion"]
    assert report["status"] == status
    if skipped_rule:
        (warning,) = [w for w in report["warnings"] if "technology LEF rule" in w]
        assert "met1 LEF58_SPACING [ODB-0254]" in warning
        assert "status is ok_partial" not in warning
        assert "routed the block" not in warning
    assert comp["partially_routed_net_count"] == count
    assert comp["pin_connectivity"]["status"] == ("checked" if connect else "open")
    if not connect:
        assert comp["pin_connectivity"]["open_nets"][0]["affected_pins"] == [
            {"instance": "B", "pin": "I"}
        ]


def _audit(tmp, definition, **stream_args):
    d, g, lef = tmp / "gcd.def", tmp / "gcd.gds", tmp / "cells.lef"
    d.write_text(definition)
    _stream(g, **stream_args)
    lef.write_text(
        "MACRO logic_buf\n PIN Y\n DIRECTION OUTPUT ;\n END Y\nEND logic_buf\n"
    )
    return audit_pin_connectivity(str(d), str(g), "gcd", "sky130", str(lef))


def test_open_net_is_reported_by_the_design_s_own_names(tmp_path):
    # A DEF `\\\\` is one literal backslash. Unescaping twice, as a pickled
    # name once did on its way out of the worker (issue #11743), loses it and
    # points at a net and an instance the design does not have.
    definition = DEFC.replace("- sig ", r"- signal\\name ")
    definition = definition.replace("( B I )", r"( B\\next I )")

    check = _audit(tmp_path, definition, connect=False, second="B\\next")

    (net,) = check["open_nets"]
    assert net["net"] == "signal\\name"
    assert net["affected_pins"] == [{"instance": "B\\next", "pin": "I"}]


# ``(terminal records, connect, status, abutted, partial)`` for one wireless
# net ``abut_n1`` beside the wired ``sig`` net (issue #10154). The shapes are
# controlled: no router runs, so nothing closes an open net's gap.
_WIRELESS_VERDICTS = {
    "shared_edge": (
        ["I1 met1 0 100 200 200", "I2 met1 200 100 400 200"],
        True,
        "ok",
        1,
        0,
    ),
    "gap": (["I1 met1 0 100 200 200", "I2 met1 201 100 400 200"], True, "failed", 0, 0),
    "projection_across_layers": (
        ["I1 met1 0 100 200 200", "I2 met2 200 100 400 200"],
        True,
        "failed",
        0,
        0,
    ),
    "shared_edge_confirmed_open": (
        ["I1 met1 0 100 200 200", "I2 met1 200 100 400 200"],
        False,
        "failed",
        1,
        1,
    ),
}


@pytest.mark.parametrize(
    "terminals,connect,status,abutted,partial",
    list(_WIRELESS_VERDICTS.values()),
    ids=_WIRELESS_VERDICTS.keys(),
)
def test_public_route_verdict_counts_abutted_nets_as_connected(
    tmp_path, monkeypatch, capsys, terminals, connect, status, abutted, partial
):
    """Issue #10154: a wireless net whose pins meet by contact passes with its
    own count, the wired DEF count still agrees, and an open stays a failure
    whether it is the wireless net or a confirmed physical open on ``sig``."""
    request = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    _wrap_route_stdout(
        monkeypatch,
        "\n".join(
            [
                reports.ROUTING_COMPLETENESS_BEGIN,
                "KLT_WIRELESS_NET 7 abut_n1",
                *[f"KLT_WIRELESS_TERMINAL 7 {record}" for record in terminals],
                "KLT_ROUTING_COMPLETENESS signal_nets=2 unrouted=1",
                reports.ROUTING_COMPLETENESS_END,
            ]
        ),
        {},
    )
    stub = flow._merge_def_to_gds

    def merge(**kwargs):
        info = stub(**kwargs)
        Path(kwargs["def_path"]).write_text(DEFC)
        _stream(kwargs["out_path"], connect=connect)
        return info

    monkeypatch.setattr(flow, "_merge_def_to_gds", merge)
    assert main(["place-and-route", request, "--format", "json"]) == (
        0 if status == "ok" else 1
    )
    report = json.loads(capsys.readouterr().out)
    comp = report["congestion"]["completeness"]
    assert report["stages"][-1]["congestion"] == report["congestion"]
    assert comp["signal_net_count"] == 2
    assert comp["abutted_net_count"] == abutted
    assert comp["unrouted_net_count"] == 1 - abutted
    assert comp["partially_routed_net_count"] == partial
    assert comp["pin_connectivity"]["status"] == ("open" if partial else "checked")
    assert report["status"] == status


@pytest.mark.parametrize("change", ["missing_via", "extra_label"])
def test_inconsistent_extraction_stack_is_unchecked(tmp_path, monkeypatch, change):
    deck = connectivity.get_extraction_deck("sky130")
    if change == "missing_via":
        malformed = replace(deck, vias=deck.vias[:-1])
    else:
        malformed = replace(deck, metal_labels=(*deck.metal_labels, (999, 1)))
    monkeypatch.setattr(connectivity, "get_extraction_deck", lambda name: malformed)
    check = _audit(tmp_path, DEFC, connect=True)
    assert check["status"] == "unchecked"
    assert "via per adjacent metal pair" in check["reason"]


def test_two_pairs_on_separate_islands(tmp_path):
    defs = DEFC.replace("( PIN INPUT )", "( C I ) ( D I )")
    check = _audit(tmp_path, defs, connect=True, pairs=True)
    assert check["checked_net_count"] == 1
    (net,) = check["open_nets"]
    assert [[t["instance"] for t in group] for group in net["islands"]] == [
        ["A", "B"],
        ["C", "D"],
    ]
    assert len(net["affected_pins"]) == 4


def test_port_only_peer_and_incomplete_evidence_retain_known_open(tmp_path):
    defs = DEFC.replace("( A I ) ", "").replace(
        "- unused ( A Y ) ;", "- missing ( A Q ) ( B Q ) + ROUTED met1 ( 0 0 ) ;"
    )
    check = _audit(tmp_path, defs, connect=False)
    assert check["status"] == "unchecked"
    assert check["open_nets"][0]["affected_pins"] == [{"instance": "B", "pin": "I"}]
    assert check["unresolved_nets"][0]["net"] == "missing"
    stage = {}
    assert apply_pin_connectivity(stage, check)
    congestion = stage["congestion"]
    assert congestion["completeness"]["partially_routed_net_count"] is None
    assert (
        congestion["null_reasons"]["completeness.partially_routed_net_count"]
        == check["reason"]
    )


@pytest.mark.parametrize(
    "definition",
    [
        DEFC.replace("END NETS", ""),
        DEFC.replace("NETS 2", "NETS 3"),
        DEFC.replace("( B I )", "( B )"),
    ],
)
def test_incomplete_def_cannot_pass(tmp_path, definition):
    assert _audit(tmp_path, definition, connect=True)["status"] == "unchecked"


@pytest.mark.parametrize("bridge, expected", [(True, "checked"), (False, "open")])
def test_alternate_access_pad_requires_physical_internal_connection(
    tmp_path, bridge, expected
):
    from klayout_tools.decks import get_extraction_deck

    layout = kdb.Layout()
    deck = get_extraction_deck("gf180mcu")
    top = layout.create_cell("gcd")
    cell = layout.create_cell("inverter")
    metal = layout.layer(*deck.metals[0])
    label = layout.layer(*deck.metal_labels[0])
    contact = layout.layer(*deck.contact)
    poly = layout.layer(*deck.poly)
    for x in [0, 2000]:
        cell.shapes(metal).insert(kdb.Box(x, 0, x + 200, 200))
        cell.shapes(contact).insert(kdb.Box(x + 50, 50, x + 150, 150))
    cell.shapes(poly).insert(kdb.Box(50, 40, 2150 if bridge else 150, 160))
    cell.shapes(label).insert(kdb.Text("I", kdb.Trans(2100, 100)))
    ref = top.insert(kdb.CellInstArray(cell.cell_index(), kdb.Trans()))
    ref.set_property(1, "B")
    top.shapes(metal).insert(kdb.Box(-1000, 50, 100, 150))
    top.shapes(label).insert(kdb.Text("INPUT", kdb.Trans(-500, 100)))
    gds, definition, lef = (
        tmp_path / name for name in ("gcd.gds", "gcd.def", "cell.lef")
    )
    layout.write(str(gds))
    definition.write_text(DEFC.replace("( A I ) ", ""))
    lef.write_text("")
    check = audit_pin_connectivity(
        str(definition), str(gds), "gcd", "gf180mcu", str(lef)
    )
    assert check["status"] == expected


def test_completed_open_route_retains_diagnostics_and_artifacts(request):
    runner = request.getfixturevalue("fake")
    corner = CORNERS[0]
    outputs = runner.default_outputs(corner)
    report = json.loads(outputs["report.json"])
    check = {
        "status": "open",
        "open_nets": [
            {"net": "data", "affected_pins": [{"instance": "U2", "pin": "I"}]}
        ],
    }
    report.update(
        status="failed",
        stage_reached="route",
        congestion={
            "completeness": {"unrouted_net_count": 0, "pin_connectivity": check}
        },
    )
    outputs["report.json"] = json.dumps(report)
    outputs["artifacts/gcd.gds"] = "retained routed stream"
    runner.outputs[corner] = outputs
    runner.status[corner] = _status("failed", exit_code="1")

    result = _run(runner)
    failed, clean = result["corner_runs"]
    assert result["status"] == failed["status"] == "failed"
    assert failed["congestion"]["completeness"]["pin_connectivity"] == check
    assert (
        Path(failed["output_dir"]) / "gcd.gds"
    ).read_text() == "retained routed stream"
    assert clean["status"] == "ok"


def test_def_and_router_count_disagreement_stays_unchecked(tmp_path):
    check = _audit(tmp_path, DEFC, connect=True)
    stage = {
        "congestion": {
            "completeness": {"signal_net_count": 2, "unrouted_net_count": 0},
            "null_reasons": {},
        }
    }
    assert not apply_pin_connectivity(stage, check)
    comp = stage["congestion"]["completeness"]
    assert comp["pin_connectivity"]["status"] == "unchecked"
    assert "OpenDB counted 2" in comp["pin_connectivity"]["reason"]
    assert comp["partially_routed_net_count"] is None


def test_def_wired_count_agrees_once_abutted_nets_are_left_out(tmp_path):
    """Issue #10154: an abutted net has no wire in the DEF either, so the
    one wired ``sig`` net matches ``2 - 0 - 1``; counting it as wired does
    not."""
    check = _audit(tmp_path, DEFC, connect=True)
    assert check["def_wired_signal_net_count"] == 1
    completeness = {
        "signal_net_count": 2,
        "unrouted_net_count": 0,
        "abutted_net_count": 1,
        "abutted_nets": ["abut_n1"],
    }
    stage = {"congestion": {"completeness": completeness, "null_reasons": {}}}
    assert not apply_pin_connectivity(stage, check)
    comp = stage["congestion"]["completeness"]
    assert comp["pin_connectivity"]["status"] == "checked"
    assert comp["partially_routed_net_count"] == 0
    completeness["abutted_net_count"] = 0
    stage = {"congestion": {"completeness": completeness, "null_reasons": {}}}
    apply_pin_connectivity(stage, _audit(tmp_path, DEFC, connect=True))
    comp = stage["congestion"]["completeness"]
    assert comp["pin_connectivity"]["status"] == "unchecked"
    assert "OpenDB counted 2" in comp["pin_connectivity"]["reason"]


@pytest.mark.parametrize(
    "geometry", ["label_over_parent_wire", "duplicate_isolated_labels"]
)
def test_ambiguous_master_pin_cannot_be_proved_by_parent_route(tmp_path, geometry):
    gds = tmp_path / "gcd.gds"
    _stream(gds, connect=True)
    layout = kdb.Layout()
    layout.read(str(gds))
    cell = layout.cell("logic_buf")
    metal, label = layout.find_layer(68, 20), layout.find_layer(68, 5)
    if geometry == "label_over_parent_wire":
        cell.shapes(metal).clear()
    else:
        cell.shapes(metal).insert(kdb.Box(500, 0, 700, 200))
        cell.shapes(label).insert(kdb.Text("I", kdb.Trans(600, 100)))
    layout.write(str(gds))
    definition, lef = tmp_path / "gcd.def", tmp_path / "cells.lef"
    definition.write_text(DEFC)
    lef.write_text("")
    result = audit_pin_connectivity(
        str(definition), str(gds), "gcd", "sky130", str(lef)
    )
    assert result["status"] == "unchecked"
    assert result["unresolved_nets"][0]["net"] == "sig"
