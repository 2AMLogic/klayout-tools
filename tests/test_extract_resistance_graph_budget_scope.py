"""The per-net ``--resistance-graph`` time budget outside the graph build
(issue #11175): device-port preparation, the ``--resistance-network``
reduction, ``klt pex --submit-only`` / ``--attach`` and direct callers.
"""

from __future__ import annotations

import itertools
import json

import klayout.db as kdb
import pytest

import test_pex
from klayout_tools import (
    _time_budget,
    extract_graph_budget,
    extract_graph_mos,
    extract_graph_ports,
    extract_resistance_network,
)
from klayout_tools.cli import main
from test_extract_pin_split import AIN, PAD, _nmos, _Run
from test_extract_resistance_graph_budget import CODE, FLAG, _slow_final_scan
from test_extract_resistance_graph_budget import clock as clock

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
