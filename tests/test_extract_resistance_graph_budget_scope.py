"""The per-net ``--resistance-graph`` time budget outside the graph build
(issue #11175): device-port preparation, the ``--resistance-network``
reduction, ``klt pex --submit-only`` / ``--attach`` and direct callers.
"""

from __future__ import annotations

import itertools
import json
from types import SimpleNamespace

import klayout.db as kdb
import pytest

import test_pex
from klayout_tools import (
    _time_budget,
    extract_declared_port_geometry,
    extract_declared_ports,
    extract_graph_budget,
    extract_graph_junctions,
    extract_graph_mesh,
    extract_graph_mos,
    extract_graph_ports,
    extract_graph_terminals,
    extract_resistance_network,
    extract_resistance_split,
)
from klayout_tools.cli import main
from test_extract_pin_split import AIN, PAD, _nmos, _Run
from test_extract_resistance_graph_budget import (
    CODE,
    FLAG,
    _assert_skipped,
    _cli,
    _nets,
    _slow_final_scan,
)
from test_extract_resistance_graph_budget import clock as clock
from test_extract_resistance_graph_budget import layout_path as layout_path

resistor_layout = test_pex.resistor_layout


def test_gate_grouping_stops_at_the_deadline(monkeypatch, clock):
    processed = []
    real = extract_graph_mos.device_face_port

    def port(*args, **kwargs):
        processed.append(args)
        clock.now += 11.0
        return real(*args, **kwargs)

    monkeypatch.setattr(extract_graph_mos, "device_face_port", port)
    boxes = [kdb.Box(i * 1000, 0, i * 1000 + 100, 100) for i in range(5)]
    cuts = kdb.Region(boxes).edges()
    gates = [(None, kdb.Region(box)) for box in boxes]

    with pytest.raises(_time_budget.TimeBudgetExceeded):
        with _time_budget.time_budget(10):
            extract_graph_mos.gate_face_ports(cuts, gates, 0.001)

    assert len(processed) == 1


def test_expiry_during_verification_matches_expiry_during_the_solve(
    tmp_path, monkeypatch, clock
):
    layout = _nmos(PAD, AIN)
    caps = {"max_net_seconds": 10}
    details, during_verify = [], []
    real = extract_resistance_network._verify_pair_resistances

    def verify(resistors, expected):
        if "PAD" in details[-1]:
            during_verify.append(details[-1])
            clock.now += 11.0
        return real(resistors, expected)

    for name in ("late", "early"):
        (tmp_path / name).mkdir()
    with monkeypatch.context() as patch:
        patch.setattr(extract_graph_budget, "stage_detail", details.append)
        patch.setattr(extract_resistance_network, "_verify_pair_resistances", verify)
        late = _Run(tmp_path / "late", layout, resistance_graph_caps=caps)
    with monkeypatch.context() as patch:
        _slow_final_scan(
            patch,
            clock,
            lambda terminals: any(n.startswith("pin:PAD@") for n, _ in terminals),
        )
        early = _Run(tmp_path / "early", layout, resistance_graph_caps=caps)

    assert len(during_verify) == 1
    assert during_verify[0].startswith("resistance graph on net 'AIN,PAD': ")
    assert details[-1] is None
    net = late.net("AIN|PAD")
    assert net["fallback_reason"] == CODE
    assert net["network"]["written"] == "legacy"
    assert net["network"]["pin_labels"]["separate_pins"] is False
    assert late.ports == ["AIN|PAD", "G", "S", "vsubs"]
    assert net == early.net("AIN|PAD")
    assert (late.ports, late.cards) == (early.ports, early.cards)


def _submit(tmp_path, monkeypatch, resistor_layout, *flags):
    """``--submit-only`` with the netlist at ``res.spice``; returns both the
    netlist and the manifest paths."""
    test_pex._fake_async_sim(monkeypatch, [])
    request = test_pex._async_inputs(tmp_path)
    netlist = tmp_path / "res.spice"
    flags = ("-o", str(netlist), *flags)
    assert test_pex._cli_submit(tmp_path, resistor_layout, request, *flags) == 0
    return netlist, tmp_path / "art" / "pex-submit.json"


@pytest.mark.parametrize("submit_slow", [False, True], ids=["in-time", "expired"])
def test_bare_attach_repeats_the_submitted_budget_decisions(
    tmp_path, monkeypatch, clock, resistor_layout, capsys, submit_slow
):
    """The attach host is as much slower, or faster, as it can be."""
    slow = [submit_slow]
    real = extract_graph_ports.build_admitted_graph

    def build(*args, **kwargs):
        clock.now += 11.0 if slow[0] else 0.0
        return real(*args, **kwargs)

    monkeypatch.setattr(extract_graph_ports, "build_admitted_graph", build)
    netlist, manifest = _submit(
        tmp_path, monkeypatch, resistor_layout, "--resistance-graph", FLAG, "10"
    )
    submitted = netlist.read_bytes()
    saved = json.loads(manifest.read_text())
    assert saved["request"]["resistance_graph_max_net_seconds"] == 10
    assert bool(saved["graph_time_budget_skips"]) is submit_slow
    capsys.readouterr()

    slow[0] = not submit_slow
    assert main(["pex", "--attach", str(manifest), "--format", "json"]) == 0

    echo = json.loads(capsys.readouterr().out)["extraction"]["resistance_graph"]
    assert echo["caps"]["max_net_seconds"] == 10
    assert any(n["fallback_reason"] == CODE for n in echo["nets"]) is submit_slow
    assert netlist.read_bytes() == submitted


def test_refused_attach_leaves_the_netlist_as_it_was(
    tmp_path, monkeypatch, resistor_layout, capsys
):
    netlist, manifest = _submit(tmp_path, monkeypatch, resistor_layout)
    saved = json.loads(manifest.read_text())
    assert "graph_time_budget_skips" not in saved
    saved["extracted_netlist_sha256"] = "0" * 64
    manifest.write_text(json.dumps(saved))
    netlist.write_bytes(b"* the submitted netlist\n")
    capsys.readouterr()

    assert main(["pex", "--attach", str(manifest), "--format", "json"]) == 1

    assert "resume_fingerprint_mismatch" in capsys.readouterr().err
    assert netlist.read_bytes() == b"* the submitted netlist\n"


def test_direct_graph_report_is_held_to_its_budget(monkeypatch):
    roles = [("metal0", 12.8, kdb.Region(kdb.Box(0, 0, 10_000, 170)), None)]
    contacts = kdb.Region([kdb.Box(x, 0, x + 170, 170) for x in (0, 9_830)])
    build = extract_graph_ports.resistance_graph_report
    args = (roles, contacts, [], 0.001, 100.0, 1.0)
    assert build(*args)["status"] == "ok"
    monkeypatch.setattr(_time_budget, "clock", itertools.count().__next__)

    report = build(*args, caps={"max_net_seconds": 0.5})

    assert report["status"] == "unsupported"
    assert [d["code"] for d in report["diagnostics"]] == [CODE]
    assert report["selected_resistance_ohm"] == 100.0


BIG_PORTS = tuple(
    f"--resistance-port=name={name},net=BIG,layer=metal0,edge={edge}"
    for name, edge in (("west", "left"), ("east", "right"))
)


@pytest.mark.parametrize("slow", [False, True], ids=["in-time", "expired"])
def test_budget_covers_a_net_with_declared_ports(
    monkeypatch, capsys, clock, layout_path, slow
):
    """A declared-port net (issue #10675) takes its own collector path."""
    details = []
    real = extract_declared_ports.build_resistance_graph

    def build(*args, **kwargs):
        clock.now += 11.0 if slow else 0.0
        return real(*args, **kwargs)

    monkeypatch.setattr(extract_declared_ports, "build_resistance_graph", build)
    monkeypatch.setattr(extract_graph_budget, "stage_detail", details.append)

    nets = _nets(_cli(capsys, layout_path, *BIG_PORTS, FLAG, "10")[0])

    assert "resistance graph on net 'BIG': 2 terminals" in details
    assert nets["SMALL"]["resistance_graph"]["status"] == "ok"
    graph = nets["BIG"]["resistance_graph"]
    if slow:
        _assert_skipped(nets["BIG"], 10)
        assert "declared_ports" not in graph
    else:
        assert graph["status"] == "ok"
        assert graph["terminals"] == ["west", "east"]
        assert [p["name"] for p in graph["declared_ports"]] == ["west", "east"]


def _junction_sizes():
    wire_into_plate = kdb.Polygon(
        [kdb.Point(*xy) for xy in ((0, 0), (10, 0), (10, 10), (0, 10))]
        + [kdb.Point(*xy) for xy in ((0, 6), (-10, 6), (-10, 4), (0, 4))]
    )
    lines = [-10, 0, 10], [0, 4, 6, 10]
    return extract_graph_junctions.junction_sizes(
        wire_into_plate, *lines, kdb.Region(wire_into_plate)
    )


def _in_plane_resistances():
    piece = SimpleNamespace(node_id="m:0", box=kdb.Box(0, 0, 10, 10))
    grids = {("m", 0): {(0, 0): piece}}
    return extract_graph_mesh.in_plane_resistances(grids, {"m": 1.0}, set())


def _declared_electrodes():
    port = extract_declared_ports.ResistancePort("a", "N", "m", edge="left")
    return extract_declared_port_geometry.declared_electrodes(
        {}, [port], kdb.Box(), 0.001
    )


def _resistor_heads():
    net = SimpleNamespace(each_terminal=lambda: iter([object()]))
    return extract_graph_terminals.resistor_heads(
        None, net, 0.001, {("r", 0, 0): None}, frozenset()
    )


def _resistor_cut_owners():
    head = SimpleNamespace(has_end_term=True)
    return extract_graph_terminals.resistor_ends([head], [object()], {}, 0.001)


def _resistor_end_ports():
    head = SimpleNamespace(has_end_term=False, faces=(), role="poly")
    return extract_graph_terminals.resistor_ends([head], [], {}, 0.001)


@pytest.mark.parametrize(
    "work",
    [
        _junction_sizes,
        _in_plane_resistances,
        _declared_electrodes,
        _resistor_heads,
        _resistor_cut_owners,
        _resistor_end_ports,
    ],
)
def test_mesh_and_declared_port_loops_stop_at_the_deadline(clock, work):
    with _time_budget.time_budget(10):
        clock.now = 11.0
        with pytest.raises(_time_budget.TimeBudgetExceeded):
            result = work()
            list(result)
        clock.now = 0.0  # So that the raise above is the work's own.


@pytest.mark.parametrize("slow_step", ["solve", "split"])
def test_terminal_pair_loops_stop_at_the_deadline(clock, slow_step):
    """Both the per-terminal solves and the per-pair sheet/cut split."""
    done = []

    def step(name, result):
        done.append(name)
        clock.now += 11.0 if name == slow_step else 0.0
        return result

    names = ["a", "b", "c"]
    factored = SimpleNamespace(
        transfer=lambda source, targets: step("solve", [0.0] * len(targets))
    )
    cuts = SimpleNamespace(
        edges=(),
        drops=lambda volts: [],
        split=lambda total, a, b: step("split", (total, 0.0)),
    )

    with pytest.raises(_time_budget.TimeBudgetExceeded):
        with _time_budget.time_budget(10):
            extract_resistance_split.component_pairs(
                names,
                {name: name for name in names},
                factored,
                cuts,
                {name: i for i, name in enumerate(names)},
                [[None] * 3 for _ in names],
                [[None] * 3 for _ in names],
            )

    assert done.count(slow_step) == 1
