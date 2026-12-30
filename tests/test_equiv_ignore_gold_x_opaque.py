"""``request.ignore_gold_x`` (#11742) together with the opaque-instance check
(#10887): both act on the combinational run, so a request with a declared
blackbox has to get both."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools.equiv import run_equiv

pytestmark = pytest.mark.skipif(
    not (shutil.which("yosys") and shutil.which("iverilog")),
    reason="yosys and iverilog are not both installed on this machine",
)

_STUB = "(* blackbox *)\nmodule macro(input i, output o);\nendmodule\n"
_GATE = "module t(input a, input s, output y);\n  assign y = a;\nendmodule\n"


def _run_with_stub(tmp_path: Path, gold_body: str) -> dict:
    """A relaxed run whose two sides both declare the ``macro`` stub."""
    (tmp_path / "bb.v").write_text(_STUB, encoding="utf-8")
    (tmp_path / "gold.v").write_text(
        f"module t(input a, input s, output y);\n  {gold_body}\nendmodule\n",
        encoding="utf-8",
    )
    (tmp_path / "gate.v").write_text(_GATE, encoding="utf-8")
    side = {"top": "t", "blackbox_verilog": ["bb.v"]}
    request = tmp_path / "r.json"
    request.write_text(
        json.dumps(
            {
                "gold": {"sources": ["gold.v"], **side},
                "gate": {"sources": ["gate.v"], **side},
                "ignore_gold_x": True,
            }
        ),
        encoding="utf-8",
    )
    return run_equiv(str(request))


def test_unused_stub_keeps_the_x_mask_on_the_inspected_designs(tmp_path):
    report = _run_with_stub(tmp_path, "assign y = s ? 1'bx : a;")

    assert report["status"] == "equivalent"
    assert report["gold_x_outputs"] == ["y"]
    script = Path(report["artifacts"]["script_path"]).read_text(encoding="utf-8")
    assert "read_rtlil" in script
    assert "-ignore_gold_x" in script


def test_opaque_instance_stops_before_the_proof_and_the_scan(tmp_path):
    report = _run_with_stub(tmp_path, "macro u(.i(a), .o());\n  assign y = a;")

    assert report["status"] == "inconclusive"
    assert [diag["code"] for diag in report["diagnostics"]] == [
        "opaque_cell_unprovable"
    ]
    assert report["ignore_gold_x"] is True
    assert report["gold_x_outputs"] is None
    assert report["artifacts"]["netlist_path"] is None
