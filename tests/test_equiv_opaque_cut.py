"""The opt-in named opaque-instance cut of ``klt equiv`` (issue #10869):
request validation, script, fingerprint and ``--check`` plumbing.

``request.opaque_cut`` names one instance of a declared blackbox; a list of
names is ``tests/test_equiv_opaque_cut_multi.py``. Before any proof is built,
one planning pass elaborates each side and compares the two declarations; a
mismatch is an ``EquivError``. The proofs live in ``..._cut_proof.py``.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools import equiv, equiv_opaque
from klayout_tools.equiv_opaque_interface import DesignDump, read_side
from klayout_tools.equiv_stage import stage_fingerprint
from klayout_tools.equiv_yosys import _side_prep_lines, _YosysRunResult
from test_synthesize_equiv_gate import _write, _write_request

needs_yosys = pytest.mark.skipif(
    shutil.which("yosys") is None, reason="yosys is not installed"
)

_SEQ = """\
module seq (input wire clk, input wire [3:0] d, output reg [3:0] y);
  reg [3:0] r;
  wire [3:0] q;
  sram_256x32 u_sram (.A(r), .clk(clk), .Q(q));
  always @(posedge clk) begin
    r <= d;
    y <= q;
  end
endmodule
"""

#: The gate logic *feeding* a macro input, changed.
_SEQ_INPUT_MUTATED = _SEQ.replace("r <= d;", "r <= d ^ 4'hf;")
#: The gate logic *consuming* a macro output, changed.
_SEQ_OUTPUT_MUTATED = _SEQ.replace("y <= q;", "y <= q ^ {4{d[0]}};")

#: A second declared macro, left unselected by the tests that use it.
_ROM_BLACKBOX = """\
(* blackbox *)
module rom_256x8 (input wire [7:0] addr, output wire [7:0] data);
endmodule
"""

_BASE_PORTS = "input wire [3:0] A, input wire clk, output wire [3:0] Q"

_CUT_PORTS = {
    "A": {"direction": "input", "width": 4},
    "Q": {"direction": "output", "width": 4},
    "clk": {"direction": "input", "width": 1},
}
_CUT_ECHO = {
    "instance": "u_sram",
    "module": "sram_256x32",
    "ports": _CUT_PORTS,
    "assumes_same_macro": True,
}


def _plan(echo: dict, design: str = "/run/x.il", sha256: str = "a" * 64):
    return equiv_opaque.CutPlan(echo, design, sha256)


def _macro(ports: str) -> str:
    return f"(* blackbox *)\nmodule sram_256x32 ({ports});\nendmodule\n"


def _request(
    tmp_path: Path,
    *,
    gold_bb: str | None = None,
    gate_bb: str | None = None,
    rtl: str = _SEQ,
    gate_rtl: str | None = None,
    extra_blackboxes: str = "",
    name: str = "eq.json",
    **extra,
) -> str:
    """A sequential request whose two sides declare ``sram_256x32`` with the
    given ports (a side left ``None`` takes gold's); ``extra`` carries
    top-level fields (``None`` drops one)."""
    _write(tmp_path / "gold_bb.v", extra_blackboxes + _macro(gold_bb or _BASE_PORTS))
    _write(
        tmp_path / "gate_bb.v",
        extra_blackboxes + _macro(gate_bb or gold_bb or _BASE_PORTS),
    )
    _write(tmp_path / "gold.v", rtl)
    _write(tmp_path / "gate.v", gate_rtl or rtl)
    request = {
        "engine": "yosys-sequential",
        **{k: v for k, v in extra.items() if v is not None},
    }
    for label in ("gold", "gate"):
        request[label] = {
            "sources": [f"{label}.v"],
            "top": "seq",
            "blackbox_verilog": [f"{label}_bb.v"],
        }
    return _write_request(tmp_path / name, request)


def _commit(tmp_path: Path, report: dict) -> str:
    return _write(tmp_path / "report.json", json.dumps(report))


def _stage1_script(tmp_path: Path) -> Path:
    return tmp_path / ".klt" / "equiv" / "equiv_seq_stage1.ys"


# --- script and fingerprint plumbing (no Yosys) --------------------------------


def test_proof_stashes_the_validated_cut_design():
    side = {
        "top": "t",
        "sources": ["/a.v"],
        "liberty": None,
        "opaque_cut": _plan(_CUT_ECHO, design="/run/ready_gate.il"),
    }
    assert _side_prep_lines("gate", side, {}, extra_opt=True) == [
        "read_rtlil /run/ready_gate.il",
        "design -stash gate_design",
    ]
    with pytest.raises(equiv.EquivError, match="needs a prepared sequential proof"):
        _side_prep_lines("gate", side, {})


def test_stage_fingerprint_follows_the_selection_and_the_design(tmp_path):
    source = _write(tmp_path / "a.v", "module a; endmodule\n")
    plain = {"top": "t", "sources": [source], "liberty": None}

    def fingerprint(gold):
        return stage_fingerprint(
            gold=gold,
            gate=plain,
            port_map={},
            effective_timeout_s=1,
            engine="yosys-sequential",
            engine_version=None,
            induction_depth=1,
            sim_backend="iverilog",
        )

    echo = {**_CUT_ECHO, "instance": "u_a.u_sram"}
    cut = {**plain, "opaque_cut": _plan(echo)}
    assert fingerprint(plain) != fingerprint(cut)
    # The selection and the proof design are keyed, not the rest of the echo
    # or where the design was written.
    same = _plan({**echo, "module": "other", "ports": {}}, design="/else/y.il")
    assert fingerprint(cut) == fingerprint({**plain, "opaque_cut": same})
    for other in (
        _plan({**echo, "instance": "u_b.u_sram"}),
        _plan(echo, sha256="b" * 64),
    ):
        assert fingerprint(cut) != fingerprint({**plain, "opaque_cut": other})


@pytest.mark.parametrize(
    ("recorded", "selected", "expected"),
    [
        (None, None, None),
        ({"instance": "u_sram"}, "u_sram", "u_sram"),
        ({"instance": "u_sram"}, "u_rom", "u_sram"),
        ({"instance": "u_sram"}, None, "u_sram"),
        (None, "u_sram", None),
    ],
)
def test_check_compares_the_echoed_selection(recorded, selected, expected):
    committed = {label: {"opaque_cut": recorded} for label in ("gold", "gate")}
    for label in ("gold", "gate"):
        if recorded is None:
            del committed[label]["opaque_cut"]
    request = {} if selected is None else {"opaque_cut": selected}
    checks = equiv_opaque.opaque_cut_checks(committed, request)
    if expected is None and selected is None:
        assert checks == []
        return
    [gold_check, gate_check] = checks
    assert gold_check["field"] == "gold.opaque_cut"
    assert gold_check["expected"] == expected
    assert gold_check["actual"] == selected
    assert gold_check["match"] == (expected == selected)
    assert gate_check == {**gold_check, "field": "gate.opaque_cut"}


@pytest.mark.parametrize(
    "document",
    [
        [],
        {"modules": []},
        {"modules": {"seq": []}},
        {"modules": {"seq": {"cells": []}}},
        {"modules": {"seq": {"cells": {"u_sram": {"type": "logic"}}}, "logic": {}}},
        {
            "modules": {
                "seq": {"cells": {"u_sram": {"type": "bb"}}},
                "bb": {"attributes": {"blackbox": "1"}, "ports": {}},
            }
        },
    ],
    ids=[
        "not-an-object",
        "modules-not-an-object",
        "top-not-an-object",
        "cells-not-an-object",
        "module-without-declaration",
        "blackbox-without-ports",
    ],
)
def test_unusable_plan_json_is_a_request_error(tmp_path, document):
    path = _write(tmp_path / "plan.json", json.dumps(document))
    with pytest.raises(equiv.EquivError, match="request.opaque_cut 'u_sram'"):
        read_side(DesignDump((path, "unused.il"), "gold"), "seq", "u_sram")


# --- request validation --------------------------------------------------------


_EN_IN = _BASE_PORTS + ", input wire en"


@needs_yosys
@pytest.mark.parametrize(
    "selection",
    ["", "u_s*", "u_sram ", "u_sram\n", 3, ".u_sram", "u_sram.", {}],
)
def test_bad_selection_is_a_request_error(tmp_path, selection):
    with pytest.raises(equiv.EquivError, match=r"request\.opaque_cut must be"):
        equiv.run_equiv(_request(tmp_path, opaque_cut=selection))


@needs_yosys
@pytest.mark.parametrize("engine", [None, "yosys"], ids=["default", "explicit"])
def test_the_combinational_engine_rejects_the_cut(tmp_path, engine):
    request = json.loads(
        Path(_request(tmp_path, opaque_cut="u_sram", engine=engine)).read_text(
            encoding="utf-8"
        )
    )
    request.pop("engine")
    if engine:
        request["engine"] = engine
    with pytest.raises(equiv.EquivError, match='requires engine "yosys-sequential"'):
        equiv.run_equiv(_write_request(tmp_path / "comb.json", request))
    assert not _stage1_script(tmp_path).exists()


def test_a_cut_with_an_fsm_encoding_map_is_a_request_error(tmp_path):
    """The map's reset proof and `--check` re-elaboration do not plan a cut."""
    _write(tmp_path / "seq.enc", ".fsm seq state\n.map 0 1\n.map 1 0\n")
    request = _request(tmp_path, opaque_cut="u_sram", fsm_encoding="seq.enc")
    with pytest.raises(
        equiv.EquivError, match=r"cannot be combined with request\.fsm_encoding"
    ):
        equiv.run_equiv(request)
    assert not _stage1_script(tmp_path).exists()


@needs_yosys
def test_a_misspelt_name_is_rejected_naming_what_is_there(tmp_path):
    with pytest.raises(
        equiv.EquivError, match="no instance named 'u_sramm' in gold .*: 'u_sram'"
    ):
        equiv.run_equiv(_request(tmp_path, opaque_cut="u_sramm"))


@needs_yosys
@pytest.mark.parametrize(
    ("gold_bb", "gate_bb", "gate_rtl", "message"),
    [
        (
            None,
            None,
            _SEQ.replace("u_sram", "u_mem"),
            "no instance named 'u_sram' in gate",
        ),
        (None, _EN_IN, None, "gate declares port 'en', which gold does not"),
        (_EN_IN, _BASE_PORTS, None, "gold declares port 'en', which gate does not"),
        (
            _EN_IN,
            _BASE_PORTS + ", input wire [3:0] en",
            None,
            "port 'en' is 1 bit wide on gold but 4 on gate",
        ),
        (
            _EN_IN,
            _BASE_PORTS + ", output wire en",
            None,
            "port 'en' is an input on gold but an output on gate",
        ),
        (
            None,
            _BASE_PORTS + ", inout wire bidir",
            None,
            "inout port 'bidir' on gate.*input and output ports only",
        ),
        (
            _BASE_PORTS + ", inout wire bidir",
            None,
            None,
            "inout port 'bidir' on gold.*input and output ports only",
        ),
    ],
    ids=[
        "missing-on-gate",
        "port-added",
        "port-dropped",
        "width",
        "direction",
        "inout-on-gate",
        "inout-on-gold",
    ],
)
def test_incompatible_declarations_are_rejected_before_any_proof(
    tmp_path, gold_bb, gate_bb, gate_rtl, message
):
    """The two sides disagree about the module the selection names: an
    ``EquivError`` raised before any proof script exists, so no verdict can
    come of it."""
    request = _request(
        tmp_path,
        gold_bb=gold_bb,
        gate_bb=gate_bb,
        gate_rtl=gate_rtl,
        opaque_cut="u_sram",
    )
    with pytest.raises(equiv.EquivError, match=message):
        equiv.run_equiv(request)
    assert not _stage1_script(tmp_path).exists()


_PARAMETERIZED_MACRO = """\
(* blackbox *)
module sram_256x32 #(parameter W = 4, parameter MODE = 0, parameter [7:0] INIT = 5)
  (input wire [W-1:0] A, input wire clk, output wire [W-1:0] Q);
endmodule
"""


def _parameterized_request(
    tmp_path: Path, gold: str, gate: str, *, gate_bb: str = _PARAMETERIZED_MACRO
) -> str:
    """A cut request over the parameterized stub, whose two sides give the
    instance the ``#(...)`` overrides ``gold`` / ``gate``."""
    request = _request(
        tmp_path,
        rtl=_SEQ.replace("sram_256x32 u_sram", f"sram_256x32 {gold} u_sram"),
        gate_rtl=_SEQ.replace("sram_256x32 u_sram", f"sram_256x32 {gate} u_sram"),
        opaque_cut="u_sram",
    )
    _write(tmp_path / "gold_bb.v", _PARAMETERIZED_MACRO)
    _write(tmp_path / "gate_bb.v", gate_bb)
    return request


@needs_yosys
@pytest.mark.parametrize(
    ("gold", "gate", "gate_bb", "message"),
    [
        (
            "#(.MODE(0))",
            "#(.MODE(1))",
            _PARAMETERIZED_MACRO,
            "parameter 'MODE' of 'sram_256x32' is 0 on gold but 1 on gate",
        ),
        (
            "",
            "#(3'd4, 3)",
            _PARAMETERIZED_MACRO,
            "parameter 'MODE' of 'sram_256x32' is 0 on gold but 3 on gate",
        ),
        (
            "",
            "",
            _PARAMETERIZED_MACRO.replace("INIT = 5", "INIT = 6"),
            "'INIT' of 'sram_256x32' is 8'b00000101 on gold but 8'b00000110 on gate",
        ),
    ],
    ids=["overridden", "positional", "declared-default"],
)
def test_different_macro_parameters_are_rejected(
    tmp_path, gold, gate, gate_bb, message
):
    request = _parameterized_request(tmp_path, gold, gate, gate_bb=gate_bb)

    with pytest.raises(equiv.EquivError, match=message):
        equiv.run_equiv(request)
    assert not _stage1_script(tmp_path).exists()


@needs_yosys
def test_a_written_out_default_parameter_is_the_default(tmp_path):
    request = _parameterized_request(tmp_path, "", "#(.W(4), .MODE(0), .INIT(5))")

    assert equiv.run_equiv(request)["status"] == "equivalent"


@needs_yosys
@pytest.mark.parametrize("port", ["A", "Q"], ids=["input", "output"])
def test_an_instance_port_wider_than_declared_is_rejected(tmp_path, port):
    """``[W-1:0]`` at ``#(.W(8))``: the cut would expose, and so compare, only
    the four bits of the default width."""
    ports = _BASE_PORTS.replace(f"[3:0] {port}", f"[W-1:0] {port}")
    stub = _macro(ports).replace(
        "module sram_256x32 (", "module sram_256x32 #(parameter W = 4) ("
    )
    gold_rtl = _SEQ.replace("sram_256x32 u_sram", "sram_256x32 #(.W(8)) u_sram")
    gold_rtl = gold_rtl.replace("[3:0] q;", "[7:0] q;").replace(
        "reg [3:0] r;", "reg [7:0] r;"
    )
    gate_rtl = gold_rtl.replace("r <= d;", "r <= d ^ 8'hf0;")
    request = _request(tmp_path, rtl=gold_rtl, gate_rtl=gate_rtl, opaque_cut="u_sram")
    for name in ("gold_bb.v", "gate_bb.v"):
        _write(tmp_path / name, stub)

    with pytest.raises(
        equiv.EquivError,
        match=f"port '{port}' is 8 bits wide on gold's instance.*declares it 4 wide",
    ):
        equiv.run_equiv(request)
    assert not _stage1_script(tmp_path).exists()


@needs_yosys
def test_an_instance_port_narrower_than_declared_is_proven(tmp_path):
    request = _parameterized_request(tmp_path, "#(.W(2))", "#(.W(2))")

    assert equiv.run_equiv(request)["status"] == "equivalent"


@needs_yosys
@pytest.mark.parametrize("attributes", ["keep_hierarchy", "keep_hierarchy, blackbox=0"])
def test_a_kept_module_with_logic_cannot_be_cut(tmp_path, attributes):
    """Only a blackbox may be cut: a ``keep_hierarchy`` module survives
    ``flatten`` as an instance too, and cutting it would drop its logic --
    whether it lacks the ``blackbox`` attribute or sets it false."""
    kept = f"""\
(* {attributes} *)
module sram_256x32 (input wire [3:0] A, input wire clk, output wire [3:0] Q);
  assign Q = A;
endmodule
"""
    request = _request(tmp_path, opaque_cut="u_sram")
    for name in ("gold_bb.v", "gate_bb.v"):
        _write(tmp_path / name, "")
    for name in ("gold.v", "gate.v"):
        _write(tmp_path / name, kept + _SEQ)

    with pytest.raises(equiv.EquivError, match="has no blackbox declaration"):
        equiv.run_equiv(request)
    assert not _stage1_script(tmp_path).exists()


@needs_yosys
def test_a_different_module_on_one_side_is_rejected(tmp_path):
    _write(
        tmp_path / "other.v", _SEQ.replace("sram_256x32 u_sram", "sram_other u_sram")
    )
    _write(
        tmp_path / "other_bb.v",
        _macro(_BASE_PORTS).replace("sram_256x32", "sram_other"),
    )
    request = json.loads(Path(_request(tmp_path)).read_text(encoding="utf-8"))
    request.update(opaque_cut="u_sram")
    request["gate"] = {
        "sources": ["other.v"],
        "top": "seq",
        "blackbox_verilog": ["other_bb.v"],
    }

    with pytest.raises(
        equiv.EquivError,
        match=r"gold instantiates 'sram_256x32' but gate instantiates 'sram_other'",
    ):
        equiv.run_equiv(_write_request(tmp_path / "other.json", request))


@needs_yosys
def test_plan_pass_failures_are_request_errors(tmp_path, monkeypatch):
    request = _request(tmp_path, opaque_cut="u_sram")
    outcomes = [
        (_YosysRunResult(True, None, "", "", 1.5), "planning.*process killed"),
        (_YosysRunResult(False, 1, "", "ERROR: boom", 0.1), "boom"),
        (
            _YosysRunResult(False, 0, "", "", 0.1),
            "malformed Yosys input dependencies",
        ),
    ]
    for run, message in outcomes:
        monkeypatch.setattr(equiv_opaque, "_run_yosys_subprocess", lambda *a, r=run: r)
        with pytest.raises(equiv.EquivError, match=message):
            equiv.run_equiv(request)
        assert not _stage1_script(tmp_path).exists()
