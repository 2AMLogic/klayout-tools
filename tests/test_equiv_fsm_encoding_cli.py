"""What ``klt equiv``'s public CLI says about an FSM encoding map it cannot
take at face value (issue #10176): a map added to a request whose committed
report never read one, and a map that is not UTF-8 text.

Only the last test needs an engine: it reproduces the ``--check`` transition
with real Yosys.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.equiv import _equiv_input_hash, _resolve_side
from klayout_tools.synthesize_abc import fsm_encoding_artifact
from test_equiv_fsm_encoding import _COUNTER_MAP, _COUNTER_RTL

AUX_FIELD = "provenance.input.aux_content_hash"

_LIB = 'library (demo) { cell (inv) { pin (Y) { function : "A\'"; } } }\n'


def _request(tmp_path: Path, request_extra: dict, gold_extra: dict) -> str:
    (tmp_path / "gold.v").write_text(_COUNTER_RTL, encoding="utf-8")
    (tmp_path / "gate.v").write_text(_COUNTER_RTL, encoding="utf-8")
    request = {
        "gold": {"sources": ["gold.v"], "top": "top", **gold_extra},
        "gate": {"sources": ["gate.v"], "top": "top"},
        "engine": "yosys-sequential",
        # Any existing executable: nothing below gets as far as running it.
        "yosys_binary": sys.executable,
        **request_extra,
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    return str(path)


def _report_without_a_digest(tmp_path: Path) -> str:
    """A committed envelope as a run of the map-less, liberty-less request
    leaves it, and as a pre-#9665 one did: no ``aux_content_hash``."""

    side = {"sources": ["gold.v"], "top": "top"}
    gold = _resolve_side(side, str(tmp_path), "gold")
    gate = _resolve_side({**side, "sources": ["gate.v"]}, str(tmp_path), "gate")
    report = tmp_path / "report.json"
    report.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "status": "equivalent",
                "provenance": {
                    "input": {
                        "content_hash": _equiv_input_hash(gold, gate),
                        "role": "source",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    return str(report)


def _json(capsys) -> dict:
    return json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("liberty", [False, True], ids=["map-only", "with-liberty"])
def test_a_map_the_report_never_read_is_drift_not_a_skip(tmp_path, capsys, liberty):
    """A report without the digest may predate it for a liberty, but no such
    report read a map: the digest and the map came in that order."""

    gold_extra = {}
    if liberty:
        (tmp_path / "cells.lib").write_text(_LIB, encoding="utf-8")
        gold_extra = {"liberty": "cells.lib"}
    (tmp_path / "map.enc").write_text(_COUNTER_MAP, encoding="utf-8")
    request = _request(tmp_path, {"fsm_encoding": "map.enc"}, gold_extra)
    report = _report_without_a_digest(tmp_path)

    assert main(["equiv", request, "--check", report, "--format", "json"]) == 3

    result = _json(capsys)
    assert result["status"] == "drifted"
    assert "skipped" not in result
    (drifted,) = [check for check in result["checks"] if not check["match"]]
    assert drifted["field"] == AUX_FIELD
    assert drifted["expected"] is None
    assert drifted["actual"].startswith("sha256:")


@pytest.mark.parametrize("mode", ["run", "check"])
def test_a_map_that_is_not_utf8_is_a_json_request_error(tmp_path, capsys, mode):
    (tmp_path / "map.enc").write_bytes(b"\xff\xfe")
    request = _request(tmp_path, {"fsm_encoding": "map.enc"}, {})
    argv = ["equiv", request, "--format", "json"]
    if mode == "check":
        argv += ["--check", _report_without_a_digest(tmp_path)]

    assert main(argv) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    message = json.loads(captured.err)["error"]["message"]
    assert "could not read request.fsm_encoding" in message
    assert "map.enc" in message


def test_synthesis_reports_a_map_it_cannot_decode_as_absent(tmp_path):
    """``synth`` has succeeded by then: the gate runs without the map."""

    (tmp_path / "top_fsm.enc").write_bytes(b".fsm top \xff\n.map 0 1\n")
    netlist = str(tmp_path / "top_netlist.v")

    assert fsm_encoding_artifact(netlist, "top", repo_root=None) == (None, None)


@pytest.mark.skipif(shutil.which("yosys") is None, reason="yosys is not installed")
def test_adding_a_map_to_a_proven_request_drifts_its_report(tmp_path, capsys):
    """The pair's initial values differ, which only the map-based proof looks
    at: the report from before the map must not verify the request with it."""

    for name, init in (("gold.v", "2'b00"), ("gate.v", "2'b11")):
        (tmp_path / name).write_text(
            f"module top(input clk, output done);\n  reg [1:0] state = {init};\n"
            "  always @(posedge clk) state <= state + 1;\n"
            "  assign done = (state == 2'd3);\nendmodule\n",
            encoding="utf-8",
        )
    request = {
        "gold": {"sources": ["gold.v"], "top": "top"},
        "gate": {"sources": ["gate.v"], "top": "top"},
        "engine": "yosys-sequential",
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    argv = ["equiv", str(path), "--format", "json"]
    assert main(argv) == 0
    report = tmp_path / "report.json"
    report.write_text(capsys.readouterr().out, encoding="utf-8")
    check = [*argv, "--check", str(report)]
    assert main(check) == 0
    capsys.readouterr()

    (tmp_path / "map.enc").write_text(
        ".fsm top state\n"
        + "".join(f".map {c} {c}\n" for c in ("00", "01", "10", "11")),
        encoding="utf-8",
    )
    path.write_text(json.dumps({**request, "fsm_encoding": "map.enc"}), "utf-8")

    assert main(argv) == 4
    assert [d["code"] for d in _json(capsys)["diagnostics"]] == ["fsm_reset_mismatch"]
    assert main(check) == 3
    assert [c["field"] for c in _json(capsys)["checks"] if not c["match"]] == [
        AUX_FIELD
    ]
