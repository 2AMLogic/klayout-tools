"""Global substrate diagnostics in the characterization response and CLI."""

import json
from pathlib import Path

import pytest

from klayout_tools import characterize_netlist, sim
from klayout_tools.characterize_netlist import GlobalNodes
from klayout_tools.cli import main
from test_characterize import _inverter_request, _write_request
from test_characterize_global_nets import _ANCHOR, _inverter


def _stub_run_sim(path, **_kwargs):
    with open(path, encoding="utf-8") as handle:
        request = json.load(handle)
    return {
        "corners": [
            {
                "corner_id": "c0",
                "status": "pass",
                "runtime_s": 1.0,
                "measurements": [
                    {"name": m["name"], "value": 1e-12} for m in request["measurements"]
                ],
            }
        ],
        "environment": {},
    }


def _run_cli(tmp_path, monkeypatch, capsys, netlist_text):
    monkeypatch.setattr(sim, "run_sim", _stub_run_sim)
    netlist = tmp_path / "extracted.spice"
    netlist.write_text(netlist_text)
    request = _inverter_request(tmp_path)
    request["cell"]["netlist"] = str(netlist)
    path = _write_request(tmp_path, request)
    code = main(
        ["characterize", str(path), "--outdir", str(tmp_path / "out")]
        + ["--format", "json"]
    )
    captured = capsys.readouterr()
    assert code == 0, captured.out + captured.err
    report = json.loads(captured.out)
    deck = Path(report["simulation"]["testbench"]).read_text()
    return report, deck, captured.err


def test_tie_is_reported_in_the_response(tmp_path, monkeypatch, capsys):
    report, deck, err = _run_cli(tmp_path, monkeypatch, capsys, _inverter())
    assert report["simulation"]["tied_global_nodes"] == ["vsubs"]
    assert report["cells"][0]["simulation"]["tied_global_nodes"] == ["vsubs"]
    assert "warnings" not in report
    assert "Vklt_gtie0 vsubs 0 DC 0" in deck
    assert "floating" not in err


@pytest.mark.parametrize(
    "netlist_text",
    [_inverter(tail="Vtie vsubs 0 0\n"), _inverter(head="")],
    ids=["already-driven", "no-global-card"],
)
def test_nothing_is_added_or_reported_otherwise(
    tmp_path, monkeypatch, capsys, netlist_text
):
    report, deck, err = _run_cli(tmp_path, monkeypatch, capsys, netlist_text)
    assert "tied_global_nodes" not in report["simulation"]
    assert "warnings" not in report
    assert "Vklt_gtie" not in deck
    assert "WARNING" not in err


@pytest.mark.parametrize(
    ("body", "reason", "suggest_tie"),
    [
        ("", "no DC bias connection", True),
        ("Rsub vsubs 0 10k\n", "smallest resistor to ground is 10000 ohm", False),
        (
            _ANCHOR + "Rnet vsubs tap 20\n",
            "`Rnet` (20 ohm) connects to a non-ground node",
            False,
        ),
        (
            "Rsub vsubs 0 {rsub}\n",
            "resistance of `Rsub` to ground is not a known number",
            False,
        ),
        (_ANCHOR + "Rsub 0 vsubs {rsub}\n", "resistance of `Rsub`", False),
        ("Vprobe vsubs tap 0\n", "no path to a rail", False),
        (".include missing.spice\n", "include could not be read", False),
    ],
)
def test_floating_node_warns_in_json_and_on_stderr(
    tmp_path, monkeypatch, capsys, body, reason, suggest_tie
):
    report, deck, err = _run_cli(tmp_path, monkeypatch, capsys, _inverter(body))
    [warning] = report["warnings"]
    assert warning["category"] == "floating_global_node"
    assert warning["count"] == 1
    assert "'vsubs' of cell(s) inv_demo" in warning["text"]
    assert reason in warning["text"]
    assert ("Vtie vsubs 0 0" in warning["text"]) is suggest_tie
    assert ("--substrate-tie-ohms 0" in warning["text"]) is suggest_tie
    assert f"WARNING: {warning['text']}" in err
    assert "Vklt_gtie" not in deck


def test_one_warning_covers_every_cell_sharing_a_node():
    cells = [
        {
            "name": f"c{index}",
            "global_nodes": GlobalNodes(floating=(("vsubs", "why"),)),
        }
        for index in range(7)
    ]
    [warning] = characterize_netlist.warning_report(cells)["warnings"]
    assert warning["count"] == 7
    assert "c0, c1, c2, c3, c4, +2 more" in warning["text"]
