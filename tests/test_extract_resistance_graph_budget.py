"""Per-net time budget and heartbeat of the ``--resistance-graph`` pass
(issue #11175), for ``klt extract`` and ``klt pex``.

The layout has two li1 nets: ``BIG`` with three licon1 terminals and ``SMALL``
with two. No test depends on host speed: the budget's clock is replaced by one
that moves only where a test moves it, so a net is over budget exactly when the
test makes its build or its solve "slow".
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

import test_pex
from klayout_tools import (
    _time_budget,
    extract_graph_mos,
    extract_graph_ports,
    extract_progress,
    extract_resistance_graph,
    ir_factor,
)
from klayout_tools.cli import main
from klayout_tools.extract import ExtractError, run_extract
from klayout_tools.extract_resistance_graph_caps import (
    effective_resistance_graph_caps,
    validate_resistance_graph_caps,
)
from klayout_tools.extract_runset_flags import refused_flags
from test_extract_pin_split import AIN, PAD, _label, _nmos, _Run
from test_extract_resistance_network_plates import _bottom_plate_bus

resistor_layout = test_pex.resistor_layout

UM = 1000
LI1, LI1_LABEL, LICON1 = (67, 20), (67, 5), (66, 44)  # sky130 layers
FLAG = "--resistance-graph-max-net-seconds"
CODE = "graph_time_budget_exceeded"


class _Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock(monkeypatch):
    fake = _Clock()
    monkeypatch.setattr(_time_budget, "clock", fake)
    return fake


@pytest.fixture
def layout_path(tmp_path):
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    li1, label, licon = (layout.layer(*spec) for spec in (LI1, LI1_LABEL, LICON1))
    for name, y, terminals in (("BIG", 0, 3), ("SMALL", 10 * UM, 2)):
        length = (terminals - 1) * 5 * UM + 170
        top.shapes(li1).insert(kdb.Box(0, y, length, y + 170))
        top.shapes(label).insert(kdb.Text(name, kdb.Trans(UM, y + 85)))
        for index in range(terminals):
            x = index * 5 * UM
            top.shapes(licon).insert(kdb.Box(x, y, x + 170, y + 170))
    path = tmp_path / "two_nets.gds"
    layout.write(str(path))
    return str(path)


def _slow_build(monkeypatch, clock, seconds):
    """Advance the clock by ``seconds[<port count>]`` before each build of
    the net with that many ports."""
    real = extract_graph_ports.build_admitted_graph

    def build(roles, ports, *args, **kwargs):
        clock.now += seconds.get(len(ports), 0.0)
        return real(roles, ports, *args, **kwargs)

    monkeypatch.setattr(extract_graph_ports, "build_admitted_graph", build)


def _slow_final_scan(monkeypatch, clock, matches):
    """Spend 11 s on the final solver scan for the graph under test."""
    real = extract_resistance_graph._floating_components

    def scan(graph, *args):
        diagnostic = real(graph, *args)
        if matches(graph.terminals):
            clock.now += 11.0
        return diagnostic

    monkeypatch.setattr(extract_resistance_graph, "_floating_components", scan)


def _cli(capsys, path, *flags, graph=True):
    argv = ["extract", path, "--deck", "sky130", "--parasitics", "--format", "json"]
    if graph:
        argv.append("--resistance-graph")
    assert main([*argv, *flags]) == 0
    captured = capsys.readouterr()
    return json.loads(captured.out), captured.err


def _nets(report):
    return {entry["net"]: entry for entry in report["parasitics"]["nets"]}


def _assert_skipped(entry, budget):
    graph = entry["resistance_graph"]
    assert graph["status"] == "unsupported"
    assert [d["code"] for d in graph["diagnostics"]] == [CODE]
    assert graph["diagnostics"][0]["detail"] == {"max_net_seconds": budget}
    assert graph["terminals"] == [] and graph["pair_resistance_ohm"] == []
    assert (graph["nodes"], graph["edges"]) == (0, 0)
    assert graph["resistance_source"] == "legacy"
    assert graph["resistance_source_reason"] == "graph_status_unsupported"
    assert graph["selected_resistance_ohm"] == entry["resistance_ohm"]


def test_net_over_budget_falls_back_and_the_other_net_is_solved(
    monkeypatch, capsys, clock, layout_path
):
    unbudgeted = _nets(_cli(capsys, layout_path)[0])
    assert unbudgeted["BIG"]["resistance_graph"]["status"] == "ok"
    _slow_build(monkeypatch, clock, {3: 100.0, 2: 1.0})

    report, err = _cli(capsys, layout_path, FLAG, "10")

    nets = _nets(report)
    _assert_skipped(nets["BIG"], 10.0)
    assert nets["SMALL"] == unbudgeted["SMALL"]
    assert err == ""


def test_budget_interrupts_factorisation_between_pivots(
    monkeypatch, capsys, clock, layout_path
):
    """Charge one second per eliminated node, before any terminal injection."""
    real = ir_factor._eliminate
    pivots = []

    class TimedRows(dict):
        def pop(self, node):
            pivots.append(node)
            clock.now += 1.0
            return super().pop(node)

    def eliminate(rows, ground, last):
        return real(TimedRows(rows), ground, last)

    monkeypatch.setattr(ir_factor, "_eliminate", eliminate)

    nets = _nets(_cli(capsys, layout_path, FLAG, "1.5")[0])

    _assert_skipped(nets["BIG"], 1.5)
    _assert_skipped(nets["SMALL"], 1.5)
    # Each net stops after two pivots, well before the whole graph is factored.
    assert len(pivots) == 4


@pytest.mark.parametrize("slow_net", ["BIG", "SMALL"])
def test_budget_is_per_net_and_covers_the_build_and_the_solve_together(
    monkeypatch, capsys, clock, layout_path, slow_net
):
    """Both nets spend 6 s building. One spends another 6 s on its first
    injection, so it exceeds the 10 s budget even when that is its only one."""
    slow_terminals = 3 if slow_net == "BIG" else 2
    _slow_build(monkeypatch, clock, {3: 6.0, 2: 6.0})
    real = ir_factor.FactoredNetwork.transfer
    injections = []

    def transfer(self, source, targets):
        injections.append(len(targets))
        if len(targets) == slow_terminals:
            clock.now += 6.0
        return real(self, source, targets)

    monkeypatch.setattr(ir_factor.FactoredNetwork, "transfer", transfer)

    nets = _nets(_cli(capsys, layout_path, FLAG, "10")[0])

    _assert_skipped(nets[slow_net], 10.0)
    other = "SMALL" if slow_net == "BIG" else "BIG"
    assert nets[other]["resistance_graph"]["status"] == "ok"
    # BIG must stop before its second injection if it is the slow net.
    assert injections.count(3) == (1 if slow_net == "BIG" else 2)


def test_without_the_flag_the_clock_is_never_read_and_output_is_unchanged(
    monkeypatch, capsys, tmp_path, layout_path
):
    out = tmp_path / "out.spice"
    plain, _ = _cli(capsys, layout_path, "-o", str(out))
    netlist = out.read_bytes()
    generous, _ = _cli(capsys, layout_path, "-o", str(out), FLAG, "1e9")
    assert generous["parasitics"] == plain["parasitics"]
    assert generous["schema_version"] == plain["schema_version"]
    assert out.read_bytes() == netlist

    def unexpected():
        raise AssertionError("no budget was asked for")

    monkeypatch.setattr(_time_budget, "clock", unexpected)
    again, _ = _cli(capsys, layout_path, "-o", str(out))
    assert again["parasitics"] == plain["parasitics"]
    assert out.read_bytes() == netlist


def test_request_document_carries_a_fractional_budget(
    monkeypatch, capsys, clock, tmp_path, layout_path
):
    _slow_build(monkeypatch, clock, {3: 100.0})
    request = tmp_path / "extract.json"
    document = {
        "schema": "klt.extract.request/1",
        "file": "two_nets.gds",
        "deck": "sky130",
        "parasitics": True,
        "resistance_graph": True,
        "resistance_graph_max_net_seconds": 2.5,
    }
    request.write_text(json.dumps(document))
    assert main(["extract", str(request), "--format", "json"]) == 0
    _assert_skipped(_nets(json.loads(capsys.readouterr().out))["BIG"], 2.5)


@pytest.mark.parametrize("value", [0, -1, float("nan"), float("inf"), True, "3"])
def test_budget_must_be_a_positive_finite_number(value):
    with pytest.raises(ExtractError, match=f"{FLAG} must be a positive number"):
        validate_resistance_graph_caps(True, {"max_net_seconds": value})


def test_budget_requires_the_graph_and_is_refused_by_the_runset_engine(layout_path):
    with pytest.raises(ExtractError, match=f"{FLAG} requires --resistance-graph"):
        run_extract(
            layout_path,
            "sky130",
            parasitics=True,
            resistance_graph_caps={"max_net_seconds": 1.0},
            no_netlist=True,
        )
    given = {"resistance_graph_caps": {"max_net_seconds": 1.0}}
    assert refused_flags(given) == [FLAG]


def test_echoed_caps_name_the_budget_only_when_it_was_set():
    assert "max_net_seconds" not in effective_resistance_graph_caps({"max_cells": 9})
    echo = effective_resistance_graph_caps({"max_net_seconds": 5.0})
    assert echo["max_net_seconds"] == 5.0
    assert echo["max_terminals"] == 64


# ---------------------------------------------------------------------------
# Progress: the heartbeat names the net the graph pass is on
# ---------------------------------------------------------------------------


def _record_heartbeats(monkeypatch):
    """The heartbeat line as it would read during each graph factorisation."""
    real = ir_factor._eliminate
    lines = []

    def eliminate(rows, ground, last):
        timer = extract_progress._active.get()
        if timer is not None and timer._progress:
            lines.append(f"{timer._label}: {timer._heartbeat_line()}")
        return real(rows, ground, last)

    monkeypatch.setattr(ir_factor, "_eliminate", eliminate)
    return lines


def test_heartbeat_names_the_net_with_its_terminal_and_node_counts(
    monkeypatch, capsys, layout_path
):
    lines = _record_heartbeats(monkeypatch)

    report, err = _cli(capsys, layout_path, "--progress")

    for name, entry in _nets(report).items():
        graph = entry["resistance_graph"]
        counts = f"{len(graph['terminals'])} terminals, {graph['nodes']} nodes"
        suffix = f" -- resistance graph on net '{name}': {counts}"
        assert any(line.endswith(suffix) for line in lines), (suffix, lines)
    assert all(line.startswith("klt extract: parasitics_compute ") for line in lines)
    # Stage start/finish lines are the same as before the net was named.
    assert "parasitics_compute finished" in err
    assert "resistance graph on net" not in err


def test_heartbeat_stops_naming_the_net_once_its_graph_is_done(
    monkeypatch, capsys, layout_path
):
    seen = []
    real = extract_graph_ports.ResistanceGraphCollector.attach

    def attach(self, entry, net, dbu):
        real(self, entry, net, dbu)
        seen.append(extract_progress._active.get()._heartbeat_line())

    monkeypatch.setattr(extract_graph_ports.ResistanceGraphCollector, "attach", attach)
    _cli(capsys, layout_path, "--progress")
    assert len(seen) == 2
    assert not any("resistance graph on net" in line for line in seen)


def _pex(capsys, path, *flags):
    argv = ["pex", path, "--deck", "sky130", "--extract-only", "--format", "json"]
    # Nothing is measured, so the run is `not_checked`: exit 4.
    assert main([*argv, *flags]) == 4
    captured = capsys.readouterr()
    return json.loads(captured.out), captured.err


def test_pex_late_budget_expiry_keeps_legacy_resistance(
    monkeypatch, capsys, clock, tmp_path, layout_path
):
    monkeypatch.chdir(tmp_path)
    flag = "--resistance-graph"
    unbudgeted, _ = _pex(capsys, layout_path, flag)
    baseline = {
        net["net"]: net for net in unbudgeted["extraction"]["resistance_graph"]["nets"]
    }
    assert baseline["SMALL"]["resistance_source"] == "graph"
    _slow_final_scan(monkeypatch, clock, lambda terminals: len(terminals) == 2)

    report, _ = _pex(capsys, layout_path, flag, FLAG, "10")

    nets = {net["net"]: net for net in report["extraction"]["resistance_graph"]["nets"]}
    small = nets["SMALL"]
    assert small["fallback_reason"] == CODE
    assert small["resistance_source"] == "legacy"
    assert (
        small["selected_resistance_ohm"] == baseline["SMALL"]["legacy_resistance_ohm"]
    )
    assert small["pair_resistance_ohm"] == []
    assert [d["code"] for d in small["diagnostics"]] == [CODE]
    assert nets["BIG"] == baseline["BIG"]


def test_pex_late_budget_expiry_keeps_pin_labels_joined(tmp_path, monkeypatch, clock):
    layout = _nmos(PAD, AIN)
    baseline = _Run(tmp_path, layout)
    assert baseline.net("AIN|PAD")["network"]["written"] == "reduced"
    assert baseline.ports == ["AIN", "G", "S", "vsubs", "PAD"]
    _slow_final_scan(
        monkeypatch,
        clock,
        lambda terminals: any(name.startswith("pin:PAD@") for name, _ in terminals),
    )

    run = _Run(tmp_path, layout, resistance_graph_caps={"max_net_seconds": 10})

    net = run.net("AIN|PAD")
    assert net["fallback_reason"] == CODE
    assert net["resistance_source"] == "legacy"
    assert net["selected_resistance_ohm"] == net["legacy_resistance_ohm"]
    assert net["pair_resistance_ohm"] == []
    assert net["network"]["written"] == "legacy"
    assert net["network"]["fallback_reason"] == CODE
    assert net["network"]["pin_labels"] == {
        "labels": ["AIN", "PAD"],
        "separate_pins": False,
        "reason": CODE,
        "pins": [],
    }
    assert run.ports == ["AIN|PAD", "G", "S", "vsubs"]


@pytest.mark.parametrize("port_count", [1, 3], ids=["ordinary", "split"])
def test_budget_expiry_keeps_admitted_labels(tmp_path, monkeypatch, clock, port_count):
    # One device port in the ordinary build, plus two labels in the split build.
    _slow_build(monkeypatch, clock, {port_count: 2.0})
    run = _Run(tmp_path, _nmos(PAD, AIN), resistance_graph_caps={"max_net_seconds": 1})
    network = run.net("AIN|PAD")["network"]
    assert network["fallback_reason"] == CODE
    assert network["pin_labels"] == {
        "labels": ["AIN", "PAD"],
        "separate_pins": False,
        "reason": network["fallback_reason"],
        "pins": [],
    }
    assert run.ports == ["AIN|PAD", "G", "S", "vsubs"]
    assert "pin_labels" not in run.net("G")["network"]


def test_plate_decomposition_timeout_keeps_admitted_labels(
    tmp_path, monkeypatch, clock
):
    layout = _bottom_plate_bus()
    _label(layout.top_cell(), "AIN", 1000, 1650)
    baseline = _Run(tmp_path, layout)
    assert baseline.labels("AIN|G")["separate_pins"]
    patches = extract_graph_mos._plate_patches

    def slow_patches(region, metal):
        clock.now += 11.0
        return patches(region, metal)

    monkeypatch.setattr(extract_graph_mos, "_plate_patches", slow_patches)
    run = _Run(tmp_path, layout, resistance_graph_caps={"max_net_seconds": 10})
    net = run.net("AIN|G")
    assert net["network"]["written"] == "legacy"
    assert net["network"]["fallback_reason"] == CODE
    assert net["selected_resistance_ohm"] == net["legacy_resistance_ohm"]
    assert run.labels("AIN|G") == {
        "labels": ["AIN", "G"],
        "separate_pins": False,
        "reason": CODE,
        "pins": [],
    }
    assert "AIN|G" in run.ports
    assert "AIN" not in run.ports and "G" not in run.ports


@pytest.mark.parametrize("budget", [None, 2.5])
def test_batch_submit_and_bare_attach_preserve_budget(
    tmp_path, monkeypatch, resistor_layout, capsys, budget
):
    test_pex._fake_async_sim(monkeypatch, [])
    request = test_pex._async_inputs(tmp_path)
    flags = [] if budget is None else ["--resistance-graph", FLAG, str(budget)]
    assert test_pex._cli_submit(tmp_path, resistor_layout, request, *flags) == 0
    capsys.readouterr()
    manifest = tmp_path / "art" / "pex-submit.json"
    saved = json.loads(manifest.read_text())["request"]
    if budget is None:
        assert "resistance_graph_max_net_seconds" not in saved
    else:
        assert saved["resistance_graph_max_net_seconds"] == budget

    assert main(["pex", "--attach", str(manifest), "--format", "json"]) == 0
    extraction = json.loads(capsys.readouterr().out)["extraction"]
    if budget is None:
        assert "resistance_graph" not in extraction
    else:
        assert extraction["resistance_graph"]["caps"]["max_net_seconds"] == budget


def test_pex_heartbeat_and_over_budget_fallback_reason(
    monkeypatch, capsys, clock, tmp_path, layout_path
):
    monkeypatch.chdir(tmp_path)
    lines = _record_heartbeats(monkeypatch)
    _slow_build(monkeypatch, clock, {3: 100.0})

    flags = ("--resistance-graph", "--resistance-network", FLAG, "10")
    report, err = _pex(capsys, layout_path, *flags)

    echo = report["extraction"]["resistance_graph"]
    reasons = {net["net"]: net["fallback_reason"] for net in echo["nets"]}
    assert reasons == {"BIG": CODE, "SMALL": None}
    networks = {net["net"]: net["network"] for net in echo["nets"]}
    assert networks["BIG"]["written"] == "legacy"
    assert networks["BIG"]["fallback_reason"] == CODE
    assert echo["caps"]["max_net_seconds"] == 10.0
    assert lines and all(line.startswith("klt pex: ") for line in lines)
    assert any("resistance graph on net 'SMALL': 2 terminals" in line for line in lines)
    assert err == ""


@pytest.mark.parametrize(
    ("flags", "tty"), [((), False), (("--resistance-graph",), True)]
)
def test_pex_stays_silent_without_the_graph_or_on_a_terminal(
    monkeypatch, capsys, tmp_path, layout_path, flags, tty
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stderr.isatty", lambda: tty)
    narrating = []
    real = extract_progress.StageTimer.start

    def start(self):
        narrating.append(self._progress)
        real(self)

    monkeypatch.setattr(extract_progress.StageTimer, "start", start)
    _, err = _pex(capsys, layout_path, *flags)
    assert narrating and not any(narrating)
    assert err == ""
