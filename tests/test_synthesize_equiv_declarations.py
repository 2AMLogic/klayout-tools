"""`klt synthesize --verify-equivalence` carries the declarations synthesis
carries (issue #9652).

The gate used to build its equivalence problem from the RTL sources alone, so
a request the synthesis script accepts -- RTL instantiating a
``pdk.cell_library`` cell by name (#4205), or a macro declared by ``macros[]``
(#2635/#5612) -- failed to elaborate (``Module ... is not part of the design``)
instead of getting a verdict. The `klt equiv` side fields it relies on are
covered by ``test_equiv_declared_modules.py``.

Request-plumbing unit tests first (no Yosys), then live ``klt synthesize`` runs
on the real PDK, gated exactly like ``test_synthesize_equiv_gate.py``.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from klayout_tools import synthesize
from klayout_tools.liberty_parse import parse_liberty
from klayout_tools.synthesize import SynthesizeError, run_synthesize
from klayout_tools.synthesize_equiv_declarations import (
    equiv_declarations,
    rtl_mentions_library_cell,
)
from test_equiv_declared_modules import (
    _BLACKBOX,
    _MACRO_COMB,
    _MACRO_SEQ,
    _mini_liberty,
)
from test_synthesize_equiv_gate import _REAL_CELL_LIBRARY, _write, _write_request

needs_yosys = pytest.mark.skipif(
    shutil.which("yosys") is None, reason="yosys is not installed"
)
needs_pdk = pytest.mark.skipif(
    _REAL_CELL_LIBRARY is None, reason="no real standard-cell liberty resolves"
)


def test_rtl_mention_scan_ignores_comments(tmp_path):
    cells = frozenset({"mini__and2"})
    commented = _write(tmp_path / "c.v", "// mini__and2 u();\n/* mini__and2 */\n")
    used = _write(tmp_path / "u.v", "module m; mini__and2 u (); endmodule\n")
    assert not rtl_mentions_library_cell([commented], cells)
    assert rtl_mentions_library_cell([commented, used], cells)


def test_declarations_are_empty_for_a_design_with_neither(tmp_path):
    rtl = _write(
        tmp_path / "m.v", "module m (input a, output y); assign y = a; endmodule\n"
    )
    gold, gate = equiv_declarations(
        sources=[rtl], liberty_path=_mini_liberty(tmp_path), macro_inputs=()
    )
    assert (gold, gate) == ({}, {})


def test_declarations_name_the_library_on_gold_only(tmp_path):
    liberty = _mini_liberty(tmp_path)
    rtl = _write(tmp_path / "m.v", "module m; mini__or2 u (); endmodule\n")
    gold, gate = equiv_declarations(
        sources=[rtl], liberty_path=liberty, macro_inputs=()
    )
    assert gold == {"liberty_fallback": liberty}
    assert gate == {}


def test_declarations_put_every_macro_on_both_sides(tmp_path):
    rtl = _write(tmp_path / "m.v", "module m; endmodule\n")
    macros = (
        {"cell": "a", "source": "verilog_blackbox", "path": "/a_bb.v"},
        {"cell": "b", "source": "lef", "path": "/b_blackbox.v"},
        {"cell": "c", "source": "liberty", "path": "/c.lib"},
    )
    gold, gate = equiv_declarations(
        sources=[rtl], liberty_path=_mini_liberty(tmp_path), macro_inputs=macros
    )
    expected = {
        "blackbox_verilog": ["/a_bb.v", "/b_blackbox.v"],
        "blackbox_liberty": ["/c.lib"],
    }
    assert gold == gate == expected


def _gate_request(monkeypatch, tmp_path, rtl_text, **kwargs):
    """The equivalence request `_verify_synthesis_equivalence` writes."""
    seen: dict = {}

    def fake_run_equiv(path, *, timeout_s):
        seen.update(json.loads(Path(path).read_text(encoding="utf-8")))
        return {
            "status": "equivalent",
            "engine": "yosys",
            "engine_version": "x",
            "timeout_s": 1,
            "elapsed_s": 0,
            "artifacts": {},
        }

    monkeypatch.setattr(synthesize, "run_equiv", fake_run_equiv)
    rtl = _write(tmp_path / "m.v", rtl_text)
    liberty = _mini_liberty(tmp_path)
    synthesize._verify_synthesis_equivalence(
        synthesize_output_dir=str(tmp_path),
        resolved_sources=[rtl],
        hdl_toplevel="m",
        netlist_path="/net.v",
        liberty_path=liberty,
        timeout_s=None,
        **kwargs,
    )
    return seen, rtl, liberty


def test_gate_request_is_unchanged_without_cells_or_macros(monkeypatch, tmp_path):
    request, rtl, liberty = _gate_request(
        monkeypatch, tmp_path, "module m (input a, output y); assign y = a; endmodule\n"
    )
    assert request == {
        "gold": {"sources": [rtl], "top": "m"},
        "gate": {"sources": ["/net.v"], "top": "m", "liberty": liberty},
    }


def test_gate_request_carries_cells_and_macros(monkeypatch, tmp_path):
    macro = {"cell": "sram", "source": "verilog_blackbox", "path": "/bb.v"}
    request, _rtl, liberty = _gate_request(
        monkeypatch,
        tmp_path,
        "module m; mini__and2 u (); endmodule\n",
        macro_inputs=(macro,),
    )
    assert request["gold"]["liberty_fallback"] == liberty
    assert "liberty_fallback" not in request["gate"]
    for side in ("gold", "gate"):
        assert request[side]["blackbox_verilog"] == ["/bb.v"]


# --- live `klt synthesize` on the real PDK ----------------------------------


def _and2_cell(liberty_path: str) -> tuple[str, list[str], str]:
    """``(cell, input pins, output pin)`` of a 2-input AND of the real liberty."""
    library = parse_liberty(liberty_path)
    for cell in library.children("cell"):
        name = cell.args[0]
        if not re.search(r"and2_\d$", name):
            continue
        pins = {
            pin.args[0]: pin.attributes.get("direction", "").strip().strip('"').lower()
            for pin in cell.children("pin")
        }
        inputs = [pin for pin, direction in pins.items() if direction == "input"]
        outputs = [pin for pin, direction in pins.items() if direction == "output"]
        if len(inputs) == 2 and len(outputs) == 1:
            return name, inputs, outputs[0]
    pytest.skip("the resolved liberty has no 2-input AND cell")


@pytest.fixture
def _pdk(monkeypatch):
    root, variant, cell_library, corner = _REAL_CELL_LIBRARY
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)
    liberty, _corner, _info = synthesize._resolve_liberty(
        cell_library, corner, variant=variant, root=root
    )
    return {"cell_library": cell_library, "corner": corner}, liberty


def _synth_request(directory: Path, top: str, rtl: str, pdk: dict, **extra) -> str:
    directory.mkdir(exist_ok=True)
    _write(directory / f"{top}.v", rtl)
    return _write_request(
        directory / "synth.json",
        {"sources": [f"{top}.v"], "hdl_toplevel": top, "pdk": pdk, **extra},
    )


@needs_yosys
@needs_pdk
@pytest.mark.parametrize("engine", [None, "yosys-sequential"])
def test_gate_proves_rtl_that_instantiates_a_library_cell(tmp_path, _pdk, engine):
    pdk, liberty = _pdk
    cell, (in0, in1), out = _and2_cell(liberty)
    # The sequential engine gets a registered output, the default one a
    # combinational wrapper (it rejects sequential designs outright).
    if engine is None:
        y_decl, y_drive = "wire", "assign y = t;"
    else:
        y_decl, y_drive = "reg", "always @(posedge clk) y <= t;"
    rtl = f"""\
module wrap (input wire clk, input wire a, input wire b, output {y_decl} y);
  wire t;
  {cell} u_and (.{in0}(a), .{in1}(b), .{out}(t));
  {y_drive}
endmodule
"""
    request = _synth_request(tmp_path, "wrap", rtl, pdk)

    report = run_synthesize(request, verify_equivalence=True, equiv_engine=engine)

    assert report["equivalence"]["status"] == "equivalent"
    assert report["equivalence"]["engine"] == (engine or "yosys")


@needs_yosys
@needs_pdk
@pytest.mark.parametrize(
    ("top", "rtl", "engine"),
    [("comb", _MACRO_COMB, None), ("seq", _MACRO_SEQ, "yosys-sequential")],
)
def test_gate_reports_inconclusive_for_a_lef_less_macro(
    tmp_path, _pdk, top, rtl, engine
):
    pdk, _liberty = _pdk
    _write(tmp_path / "bb.v", _BLACKBOX)
    request = _synth_request(
        tmp_path, top, rtl, pdk, macros=[{"verilog_blackbox": "bb.v"}]
    )

    assert run_synthesize(request)["macro_instance_counts_by_type"] == {
        "sram_256x32": 1
    }
    with pytest.raises(SynthesizeError) as raised:
        run_synthesize(request, verify_equivalence=True, equiv_engine=engine)

    message = str(raised.value)
    assert "'inconclusive'" in message
    assert "'sram_256x32'" in message
    assert "is not part of the design" not in message


@needs_yosys
@needs_pdk
def test_gate_still_proves_a_design_that_declares_an_unused_macro(tmp_path, _pdk):
    pdk, _liberty = _pdk
    _write(tmp_path / "bb.v", _BLACKBOX)
    rtl = """\
module top (input wire a, input wire b, output wire y);
  assign y = a ^ b;
endmodule
"""
    request = _synth_request(
        tmp_path, "top", rtl, pdk, macros=[{"verilog_blackbox": "bb.v"}]
    )

    report = run_synthesize(request, verify_equivalence=True)

    assert report["equivalence"]["status"] == "equivalent"
