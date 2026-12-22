"""`klt pex --resistance-graph` echo fields for the graph's terminals and
pair-resistance matrix (issue #5894).

Split out of `tests/test_pex.py` (which sits at its per-file size ceiling)
alongside the other `tests/test_pex_*.py` modules; the strapped-layout
fixtures and helpers still come from that module.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.cli.pex_text import _print_text
from klayout_tools.pex import _resistance_graph_echo, run_pex
from test_extract_resistance_network import _run_pex_trunk
from test_extract_resistance_network_fingers import _parallel_fingers
from test_pex import _SKIP_NO_NGSPICE, _STRAP_GDS, _pex_strapped
from test_pex_multi_top import _make_two_top_resistor_layout, _two_top_request


def test_resistance_graph_echo_carries_terminals_and_pair_matrix():
    """Issue #5894: the echo copies the graph's `terminals` and full
    `pair_resistance_ohm` matrix verbatim from the extraction report --
    including a 3+ terminal `legacy` net (whose series-summed lumped total
    overstates any terminal-to-terminal path), a disconnected pair (`null`,
    carried as JSON `None`) and an `unsupported` net's empty lists."""
    parasitics = {
        "nets": [
            {
                "net": "TREE",
                "net_id": 3,
                "resistance_graph": {
                    "status": "ok",
                    "terminals": ["device@0,0", "device@2,0", "device@4,0"],
                    "pair_resistance_ohm": [
                        [0.0, 10.0, None],
                        [10.0, 0.0, 4.0],
                        [None, 4.0, 0.0],
                    ],
                    "legacy_resistance_ohm": 45.0,
                    "selected_resistance_ohm": 45.0,
                    "resistance_source": "legacy",
                    "resistance_source_reason": "terminal_count_not_two",
                },
            },
            {
                "net": "VIA_NET",
                "net_id": 4,
                "resistance_graph": {
                    "status": "unsupported",
                    "terminals": [],
                    "pair_resistance_ohm": [],
                    "legacy_resistance_ohm": 7.5,
                    "selected_resistance_ohm": 7.5,
                    "resistance_source": "legacy",
                    "resistance_source_reason": "graph_status_unsupported",
                },
            },
            {"net": "NO_GRAPH", "net_id": 5},
        ]
    }
    echo = _resistance_graph_echo(parasitics, 0.5)
    assert echo["r_cut_ohm"] == 0.5
    assert (echo["graph_derived_nets"], echo["legacy_nets"]) == (0, 2)
    tree, via_net = echo["nets"]
    assert tree["terminals"] == ["device@0,0", "device@2,0", "device@4,0"]
    assert tree["pair_resistance_ohm"] == [
        [0.0, 10.0, None],
        [10.0, 0.0, 4.0],
        [None, 4.0, 0.0],
    ]
    assert via_net["terminals"] == []
    assert via_net["pair_resistance_ohm"] == []
    # Nets without a graph block at all stay out of the echo.
    assert [entry["net"] for entry in echo["nets"]] == ["TREE", "VIA_NET"]


def test_resistance_graph_echo_carries_diagnostics():
    """Issue #10135: each net's echo entry carries the graph's ``diagnostics``
    -- with their structured ``detail`` -- verbatim from the extract report,
    and ``[]`` for a graph that produced none."""
    too_large = {
        "code": "graph_too_large",
        "message": "1432 terminals exceed the 64 cap",
        "detail": {
            "terminals": 110,
            "max_terminals": 64,
            "raw_terminals": 1432,
            "adjusted_terminals": 110,
        },
    }
    disconnected = {
        "code": "terminals_disconnected",
        "message": "terminals fall in 2 disconnected groups",
        "detail": {"groups": [["via@0,0"], ["device@1,1"]]},
    }
    parasitics = {
        "nets": [
            {
                "net": "OUT",
                "net_id": 1,
                "resistance_graph": {
                    "status": "unsupported",
                    "resistance_source": "legacy",
                    "resistance_source_reason": "graph_status_unsupported",
                    "diagnostics": [too_large],
                },
            },
            {
                "net": "ISO",
                "net_id": 2,
                "resistance_graph": {
                    "status": "ok",
                    "resistance_source": "legacy",
                    "resistance_source_reason": "terminal_count_not_two",
                    "diagnostics": [disconnected],
                },
            },
            {
                "net": "PLAIN",
                "net_id": 3,
                "resistance_graph": {"status": "ok", "diagnostics": []},
            },
        ]
    }
    echo = _resistance_graph_echo(parasitics, None)
    assert [net["diagnostics"] for net in echo["nets"]] == [
        [too_large],
        [disconnected],
        [],
    ]
    assert [net["fallback_reason"] for net in echo["nets"]] == [
        "graph_too_large",
        "terminal_count_not_two",
        None,
    ]


def _capture_extract_reports(monkeypatch) -> list:
    """Wrap the extracted leg's `run_extract` (still calling the real one)
    and keep every report it returns."""
    import klayout_tools.pex as pex_module

    real = pex_module.pex_runset.run_extract
    reports: list = []

    def _recording(*args, **kwargs):
        report = real(*args, **kwargs)
        reports.append(report)
        return report

    monkeypatch.setattr(pex_module.pex_runset, "run_extract", _recording)
    return reports


@pytest.mark.parametrize(
    "caps",
    [{"max_terminals": 3}, {"max_edges": 4}],
    ids=["terminal_cap", "edge_cap"],
)
def test_pex_echo_diagnostics_match_the_extract_report(tmp_path, monkeypatch, caps):
    """Issue #10135: per net, the envelope's ``diagnostics`` equal ``klt
    extract``'s own ``resistance_graph.diagnostics`` -- for a terminal-cap
    refusal with both counts, for a non-terminal cap, and ``[]`` for a solved
    graph -- while ``fallback_reason`` and ``network`` keep their fields."""
    reports = _capture_extract_reports(monkeypatch)
    report, _ = _run_pex_trunk(
        tmp_path,
        "echo_diagnostics",
        _parallel_fingers(),
        resistance_graph=True,
        resistance_network=True,
        resistance_graph_caps=caps,
    )
    extracted = {
        entry["net"]: entry["resistance_graph"]["diagnostics"]
        for entry in reports[0]["parasitics"]["nets"]
    }
    echo = report["extraction"]["resistance_graph"]["nets"]
    assert sorted(extracted) == sorted(net["net"] for net in echo)
    for net in echo:
        assert net["diagnostics"] == extracted[net["net"]], net["net"]
        if net["network"]["written"] == "legacy":
            assert net["fallback_reason"] == "graph_too_large"
            assert net["network"] == {
                "written": "legacy",
                "resistor_count": None,
                "fallback_reason": "graph_too_large",
            }
    if caps == {"max_terminals": 3}:
        (drain,) = [net for net in echo if net["net"] == "D"]
        assert drain["diagnostics"] == [
            {
                "code": "graph_too_large",
                "message": "4 terminals exceed the 3 cap",
                "detail": {
                    "terminals": 4,
                    "max_terminals": 3,
                    "raw_terminals": 6,
                    "adjusted_terminals": 4,
                },
            }
        ]
        (source,) = [net for net in echo if net["net"] == "S"]
        assert source["diagnostics"] == []
        assert source["network"]["written"] == "reduced"
        assert source["network"]["fallback_reason"] is None
        assert source["terminals"] == [
            "device@0.2500,0.2500",
            "device@4.2500,0.2500",
            "pin:S@2.0000,-0.9000",
        ]
    else:
        assert all(net["fallback_reason"] == "graph_too_large" for net in echo)


def test_run_pex_resistance_graph_echo_carries_graph_terminals(tmp_path):
    """Integration (issue #5894): the strapped net's echo carries the graph's
    terminals and pair matrix verbatim, and the path R between the two
    terminals is the selected scalar the netlist used."""
    graph, _ = _pex_strapped(
        tmp_path,
        "strapped",
        "echo_graph",
        resistance_graph=True,
        resistance_graph_r_cut_ohm=0.0,
    )
    (net,) = graph["extraction"]["resistance_graph"]["nets"]
    assert net["resistance_source"] == "graph"
    assert net["diagnostics"] == []
    assert len(net["terminals"]) == 2
    assert len(net["pair_resistance_ohm"]) == 2
    assert net["pair_resistance_ohm"][0][1] == pytest.approx(
        net["selected_resistance_ohm"]
    )
    assert net["pair_resistance_ohm"][1][0] == pytest.approx(
        net["selected_resistance_ohm"]
    )


def test_cli_pex_resistance_graph_json_echoes_graph_fields(tmp_path, capsys):
    """The CLI JSON report carries the echo fields too (issue #5894)."""
    out = tmp_path / "cli.spice"
    code = main(
        [
            "pex",
            str(_STRAP_GDS / "strapped.gds"),
            "--deck",
            "sky130",
            "--extract-only",
            "--resistance-graph",
            "--resistance-graph-r-cut",
            "0",
            "-o",
            str(out),
            "--outdir",
            str(tmp_path / "art"),
            "--format",
            "json",
        ]
    )
    assert code == 4  # extract-only: nothing checked
    report = json.loads(capsys.readouterr().out)
    (net,) = report["extraction"]["resistance_graph"]["nets"]
    assert net["resistance_source"] == "graph"
    assert len(net["terminals"]) == 2
    assert net["pair_resistance_ohm"][0][1] == net["selected_resistance_ohm"]


@_SKIP_NO_NGSPICE
@pytest.mark.parametrize("network", [False, True])
def test_mixed_coverage_per_top_and_combined(tmp_path, capsys, network):
    layout = _make_two_top_resistor_layout()
    # RESA's first head has a pin and two open landings on its long li1 lead.
    a = layout.cell("RESA")
    a.shapes(layout.layer(67, 20)).insert(kdb.Box(-2100, 200, 1500, 800))
    for x in (-2000, 500):
        a.shapes(layout.layer(67, 44)).insert(kdb.Box(x, 450, x + 170, 620))
    # RESB's RC pin has two possible label sites and keeps its legacy R.
    layout.cell("RESB").shapes(layout.layer(67, 5)).insert(kdb.Text("RC", 1750, 500))
    gds = tmp_path / "both.gds"
    layout.write(str(gds))
    report = run_pex(
        str(gds),
        [str(_two_top_request(tmp_path))],
        "sky130",
        top=["RESA", "RESB"],
        output=str(tmp_path / "both.spice"),
        artifacts_dir=str(tmp_path / "art"),
        backend="local",
        resistance_graph=True,
        resistance_network=network,
    )
    combined, first, second = [
        r["extraction"]["resistance_graph"] for r in [report, *report["tops"]]
    ]
    assert combined["nets"] == first["nets"] + second["nets"]
    assert first["nets"][0]["resistance_source"] == "legacy"
    if network:
        assert [n["network"]["written"] for n in combined["nets"]] == [
            "reduced",
            "scalar",
            "legacy",
            "scalar",
        ]
    counts = [
        (g["graph_derived_nets"], g["legacy_nets"]) for g in (combined, first, second)
    ]
    assert counts == ([(3, 1), (2, 0), (1, 1)] if network else [(2, 2), (1, 1), (1, 1)])
    _print_text(report)
    out = capsys.readouterr().out
    for derived, legacy in counts:
        assert f"graph_nets={derived}/{derived + legacy}  legacy_nets={legacy}" in out
