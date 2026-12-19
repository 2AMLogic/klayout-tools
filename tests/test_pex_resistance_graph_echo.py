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
