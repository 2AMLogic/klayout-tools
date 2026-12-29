"""The ``resistance_subcircuit`` report block and the ``klt extract
--resistance-subcircuit`` plumbing (issue #10677): what is refused and when,
what a net that cannot be exported reports, the paths, the engines, the text
output, the request document, and the documented example under ngspice.
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
from pathlib import Path

import pytest

import test_extract_batch as teb
from helpers.port_network import (
    LOST,
    VSS_PORTS,
    body,
    extract,
    graph_of,
    rail_layout,
    two_rails,
)
from helpers.tool_probes import NGSPICE_BINARY, SKIP_NO_NGSPICE
from klayout_tools._provenance import sha256_file
from klayout_tools._report_verify import (
    EXTRACT_PATH_ONLY_PATHS,
    strip_path_only_keys,
)
from klayout_tools.cli import main
from klayout_tools.extract import ExtractError, run_extract
from klayout_tools.extract_batch import _LOCAL_ONLY_FIELDS
from klayout_tools.extract_netlist_target import OutputPathError
from klayout_tools.extract_output_paths import scope_output_paths
from klayout_tools.extract_runset_flags import (
    REFUSED_FLAG_BY_PARAM,
    refuse_unsupported,
)
from test_extract_resistance_ports import EAST, WEST

DOC = Path(__file__).parents[1] / "docs" / "cli" / "extract.md"

# pytest finds fixtures by module attribute name.
repo = teb.repo
fake = teb.fake


@pytest.fixture
def rail(tmp_path) -> str:
    return rail_layout(tmp_path)


def test_an_incomplete_measurement_writes_no_block_and_says_why(tmp_path):
    """A port that misses the metal leaves ``null`` pairs under an ``ok``
    status: that net gets no ``.SUBCKT``, the other net is still written, and
    the report names the port."""
    deck = tmp_path / "net" / "rails.spice"
    report = extract(two_rails(tmp_path), [WEST, LOST, EAST, *VSS_PORTS], deck)
    vdd, vss = report["resistance_subcircuit"]["subcircuits"]
    assert graph_of(report)["status"] == "ok"
    assert (vdd["status"], vdd["reason"], vdd["resistors"]) == (
        "not_written",
        "pair_resistance_unavailable",
        [],
    )
    assert vdd["pins"] == ["west", "lost", "east"]
    assert "'lost'" in vdd["message"] and "null" in vdd["message"]
    assert vss["status"] == "written"
    assert [line for line in body(deck.read_text()) if line.startswith(".SUBCKT")] == [
        ".SUBCKT VSS_RAIL lo hi"
    ]
    (warning,) = report["warnings"]
    assert warning == (
        "--resistance-subcircuit: net 'VDD' not written "
        f"(pair_resistance_unavailable) -- {vdd['message']}"
    )


def test_a_skipped_graph_leaves_no_artifact(tmp_path):
    deck = tmp_path / "net" / "none.spice"
    report = extract(two_rails(tmp_path), [WEST, LOST], deck)
    (vdd,) = report["resistance_subcircuit"]["subcircuits"]
    assert (vdd["status"], vdd["reason"], vdd["message"]) == (
        "not_written",
        "too_few_terminals",
        "1 terminal(s); at least 2 are needed",
    )
    assert report["resistance_subcircuit"]["path"] is None
    assert report["resistance_subcircuit"]["sha256"] is None
    assert not deck.exists()
    (warning,) = report["warnings"]
    assert "too_few_terminals" in warning


@pytest.mark.parametrize(
    ("ports", "offending"),
    [
        (["name=0,net=VDD,layer=metal0,edge=left", EAST], "'0'"),
        (["name=gnd,net=VDD,layer=metal0,edge=left", EAST], "'gnd'"),
        (["name=GND,net=VDD,layer=metal0,edge=left", EAST], "'GND'"),
        (["name=my pin,net=VDD,layer=metal0,edge=left", EAST], "'my pin'"),
        (["name=1v8,net=VDD,layer=metal0,edge=left", EAST], "'1v8'"),
        (
            [
                "name=A,net=VDD,layer=metal0,edge=left",
                "name=a,net=VDD,layer=metal0,edge=right",
            ],
            "'A'",
        ),
    ],
)
def test_port_names_that_are_not_distinct_spice_pins_are_refused(
    rail, tmp_path, ports, offending
):
    deck = tmp_path / "rail.spice"
    with pytest.raises(ExtractError, match=re.escape(offending)) as info:
        extract(rail, ports, deck)
    assert str(info.value).startswith("--resistance-subcircuit: port")
    assert not deck.exists()
    plain = run_extract(
        rail, "gf180mcu", parasitics=True, resistance_graph=True, resistance_ports=ports
    )
    assert graph_of(plain)["terminals"] == [
        p.removeprefix("name=").split(",")[0] for p in ports
    ]


def test_runs_without_the_export_are_unchanged(tmp_path):
    path = two_rails(tmp_path)
    plain = run_extract(
        path,
        "gf180mcu",
        output=str(tmp_path / "a.spice"),
        parasitics=True,
        resistance_graph=True,
        resistance_ports=[WEST, EAST],
    )
    assert "resistance_subcircuit" not in plain
    exported = extract(
        path, [WEST, EAST], tmp_path / "net.spice", output=tmp_path / "b.spice"
    )
    assert (tmp_path / "b.spice").read_bytes() == (tmp_path / "a.spice").read_bytes()
    assert exported["netlist_sha256"] == plain["netlist_sha256"]
    for key in ("parasitics", "devices", "nets", "warnings", "metrics"):
        assert exported[key] == plain[key]


def test_flag_refusals_and_the_engines_that_cannot_run_it(rail, tmp_path):
    with pytest.raises(
        ExtractError, match="--resistance-subcircuit requires --resistance-port"
    ):
        run_extract(rail, "gf180mcu", parasitics=True, resistance_subcircuit="x.spice")
    assert REFUSED_FLAG_BY_PARAM["resistance_subcircuit"] == "--resistance-subcircuit"
    with pytest.raises(ExtractError, match="--resistance-subcircuit"):
        refuse_unsupported({"resistance_subcircuit": "x.spice"})
    assert "resistance_subcircuit" in _LOCAL_ONLY_FIELDS
    with pytest.raises(OutputPathError, match="cannot create output directory") as info:
        extract(rail, [WEST, EAST], Path(rail) / "rail.spice")
    assert info.value.carried and info.value.carried[0].endswith("rail.gds")
    report = run_extract(
        rail,
        "gf180mcu",
        no_netlist=True,
        parasitics=True,
        resistance_graph=True,
        resistance_ports=[WEST, EAST],
        resistance_subcircuit=str(tmp_path / "rail.spice"),
    )
    assert report["netlist_path"] is None
    assert (tmp_path / "rail.spice").exists()


def test_the_report_block_names_the_deck_and_its_digest(rail, tmp_path):
    deck = tmp_path / "net" / "rail.spice"
    report = extract(rail, [WEST, EAST], deck)
    block = report["resistance_subcircuit"]
    assert block["path"] == str(deck)
    assert block["sha256"] == sha256_file(deck)
    (sub,) = block["subcircuits"]
    pair = graph_of(report)["pair_resistance_ohm"][0][1]
    assert {k: v for k, v in sub.items() if k != "resistors"} == {
        "net": "VDD",
        "name": "VDD_RAIL",
        "pins": ["west", "east"],
        "status": "written",
        "reason": None,
        "message": None,
        "instance_line": "XVDD_RAIL west east VDD_RAIL",
    }
    assert sub["resistors"] == [
        {"a": "west", "b": "east", "resistance_ohm": pytest.approx(pair, rel=1e-12)}
    ]
    assert report["warnings"] == []


def test_the_path_is_scoped_and_stripped_like_the_other_output_paths(rail, tmp_path):
    report = extract(rail, [WEST, EAST], tmp_path / "rail.spice")
    block = report["resistance_subcircuit"]
    full = scope_output_paths(report, rail)
    scoped = full["resistance_subcircuit"]
    assert set(scoped["path"]) == {"path", "scope"}
    assert scoped["sha256"] == block["sha256"]
    assert ("resistance_subcircuit", "path") in EXTRACT_PATH_ONLY_PATHS
    stripped = strip_path_only_keys(full, "extract")["resistance_subcircuit"]
    assert "path" not in stripped
    assert stripped["sha256"] == block["sha256"]
    assert stripped["subcircuits"] == block["subcircuits"]


def test_text_output_and_the_request_document(rail, tmp_path, capsys):
    argv = [
        "extract",
        rail,
        "--deck",
        "gf180mcu",
        "--top",
        "RAIL",
        "--parasitics",
        "--resistance-graph",
        "--resistance-port",
        WEST,
        "--resistance-port",
        EAST,
        "--output",
        str(tmp_path / "cell.spice"),
    ]
    assert main([*argv, "--format", "text"]) == 0
    assert "resistance_subcircuit" not in capsys.readouterr().out

    deck = tmp_path / "net" / "rail.spice"
    assert main([*argv, "--resistance-subcircuit", str(deck), "--format", "text"]) == 0
    text = capsys.readouterr().out
    assert "resistance_subcircuit:" in text
    assert "VDD_RAIL (net VDD): written" in text
    assert "pins: west east  resistors: 1" in text
    assert "    XVDD_RAIL west east VDD_RAIL" in text.splitlines()

    request = {
        "schema": "klt.extract.request/1",
        "file": rail,
        "deck": "gf180mcu",
        "top": "RAIL",
        "parasitics": True,
        "resistance_graph": True,
        "resistance_ports": [WEST, EAST],
        "resistance_subcircuit": "out/rail.spice",
        "output": "cell.spice",
    }
    (tmp_path / "request.json").write_text(json.dumps(request))
    assert main(["extract", str(tmp_path / "request.json"), "--format", "json"]) == 0
    block = json.loads(capsys.readouterr().out)["resistance_subcircuit"]
    assert set(block["path"]) == {"path", "scope"}
    assert body((tmp_path / "out" / "rail.spice").read_text()) == body(deck.read_text())


def test_a_not_written_net_shows_its_reason_in_text(tmp_path, capsys):
    deck = tmp_path / "rail.spice"
    argv = [
        "extract",
        two_rails(tmp_path),
        "--deck",
        "gf180mcu",
        "--top",
        "RAIL",
        "--parasitics",
        "--resistance-graph",
        "--output",
        str(tmp_path / "cell.spice"),
        "--resistance-port",
        WEST,
        "--resistance-port",
        LOST,
        "--resistance-port",
        EAST,
        "--resistance-subcircuit",
        str(deck),
        "--format",
        "text",
    ]
    assert main(argv) == 0
    text = capsys.readouterr().out
    assert "resistance_subcircuit: not written" in text
    assert "VDD_RAIL (net VDD): not_written" in text
    assert "pair_resistance_unavailable" in text and "'lost'" in text
    assert not deck.exists()


def test_batch_backend_refuses_the_export_before_any_runner_call(
    repo, fake, tmp_path, capsys
):
    doc = teb._request_doc(repo, tmp_path, resistance_subcircuit="out/rail.spice")
    assert teb._run_doc(doc) == 1
    assert teb._error(capsys)["message"].startswith(
        "resistance_subcircuit cannot apply to --backend batch"
    )
    assert fake.calls == []


@SKIP_NO_NGSPICE
def test_ngspice_instantiates_the_deck_beside_the_schematic_cell(rail, tmp_path):
    """The layout's own netlist (``.SUBCKT RAIL``) and the export are included
    in one deck and both instantiated: no name clash, and the 1 kohm load
    reads the rail's 0.9 ohm in series."""
    deck = tmp_path / "rail.spice"
    report = extract(rail, [WEST, EAST], deck)
    (sub,) = report["resistance_subcircuit"]["subcircuits"]
    (tmp_path / "tb.spice").write_text(
        "* rail in series with the schematic cell\n"
        f'.include "{deck.name}"\n'
        f'.include "{Path(report["netlist_path"]).name}"\n'
        "VDD west 0 3.72\n"
        f"{sub['instance_line']}\n"
        "XDUT east RAIL\n"
        "RLOAD east 0 1k\n"
        ".op\n"
        ".control\nrun\nprint v(east)\n.endc\n.end\n"
    )
    run = subprocess.run(
        [NGSPICE_BINARY, "-b", "tb.spice"], cwd=tmp_path, capture_output=True, text=True
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert "redefinition" not in (run.stdout + run.stderr).lower()
    (reading,) = re.findall(r"v\(east\) = (\S+)", run.stdout)
    assert float(reading) == pytest.approx(3.72 * 1000 / 1000.9, rel=1e-5)


def test_documented_example_runs(tmp_path, monkeypatch, capsys):
    """The commands, the deck, the JSON and the testbench reading the docs
    show under the flag."""
    section = DOC.read_text().split("### Declared-port resistor network export", 1)[1]
    section = section.split("\n### ", 1)[0]
    commands = (
        re.search(r"```bash\n(.*?)```", section, re.S).group(1).replace("\\\n", " ")
    )
    shown_deck, shown_tb = re.findall(r"```spice\n(.*?)```", section, re.S)
    shown = json.loads(re.search(r"```json\n(.*?)```", section, re.S).group(1))
    monkeypatch.chdir(tmp_path)
    for command in commands.strip().splitlines():
        words = shlex.split(command)
        assert words[0] == "klt"
        assert main(words[1:]) == 0
        output = capsys.readouterr().out
    block = json.loads(output)["resistance_subcircuit"]
    assert block["subcircuits"] == shown["subcircuits"]
    deck = Path(re.search(r"--resistance-subcircuit (\S+)", commands).group(1))
    assert deck.read_text().strip() == shown_deck.strip()
    if NGSPICE_BINARY is not None:
        (tmp_path / "tb.spice").write_text(shown_tb)
        run = subprocess.run(
            [NGSPICE_BINARY, "-b", "tb.spice"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
        )
        assert run.returncode == 0, run.stdout + run.stderr
        (reading,) = re.findall(r"v\(vdd_cell\) = (\S+)", run.stdout)
        shown_v = float(re.search(r"reads ([\d.]+) V", section).group(1))
        assert float(reading) == pytest.approx(shown_v, rel=1e-4)
