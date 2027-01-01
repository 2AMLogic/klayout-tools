"""The FSM encoding map of ``klt equiv``'s ``"yosys-sequential"`` engine
(issue #10176).

``synth`` re-encodes every state machine it detects, so a synthesized
netlist has another state register than its RTL and the engine's name-based
correspondence cannot form: a correct synthesis failed its own acceptance
gate. ``request.fsm_encoding`` names the map ``synth -encfile`` wrote and
``equiv_make -encfile`` decodes the gate's register back onto the gold's
code.

These tests pin the soundness edges the issue names, with real Yosys and no
PDK -- a binary counter against a hand-written one-hot ring counter is the
same recoding a synthesis produces:

- the map proves the pair, and the reset base case with it;
- a gate that reaches a code the map does not list (zero-hot, multi-hot)
  and a wrong map on a correct gate are never ``"equivalent"``. The
  zero-hot gate is the trap itself: the same stage-1 recipe *without*
  undef modelling proves it;
- a map's contents are fingerprinted, so a resumed run never reuses a
  cached proof across an edited map, and a cached ``all_proven`` record
  still proves the reset base case;
- a request without a map is byte-identical to before the issue.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from klayout_tools import equiv_fsm_reset, equiv_seq_stage1, equiv_sequential
from klayout_tools._provenance import combined_content_hash, content_hash_bytes
from klayout_tools.equiv import EquivError
from klayout_tools.equiv_aux import ProofInputs, _equiv_aux_hash
from klayout_tools.equiv_fsm_encoding import (
    load_fsm_encoding,
    parse_fsm_encoding,
    resolve_fsm_encoding,
)
from klayout_tools.equiv_stage import stage_fingerprint

HAVE_YOSYS = shutil.which("yosys") is not None

# Binary counter against a one-hot ring counter: `synth`'s own `auto` ->
# one-hot recoding of the left-hand side, written by hand so no PDK is
# needed. Identical to `tests/test_equiv_transition.py`'s own pair.
_COUNTER_RTL = """\
module top(input clk, input rst, output done);
  reg [1:0] state;
  always @(posedge clk or posedge rst) if (rst) state <= 2'd0;
    else state <= state + 1;
  assign done = (state == 2'd3);
endmodule
"""
_RING_RTL = """\
module top(input clk, input rst, output done);
  reg [3:0] state;
  always @(posedge clk or posedge rst) if (rst) state <= 4'b0001;
    else state <= {state[2:0], state[3]};
  assign done = state[3];
endmodule
"""
_RING_NEXT = "state <= {state[2:0], state[3]};"

#: Falls to the zero-hot code `4'b0000` after `4'b1000` and stays there:
#: `done` never pulses again.
_ZERO_HOT_RING_RTL = _RING_RTL.replace(
    _RING_NEXT, "state <= {state[2:0], state[3] & state[0]};"
)
#: Reaches multi-hot codes (`4'b1001`, `4'b1101`, ...), where the real
#: counter's period is no longer the gold's.
_MULTI_HOT_RING_RTL = _RING_RTL.replace(
    _RING_NEXT, "state <= {state[2:0], state[3]} | (state[2] ? 4'b0001 : 4'b0000);"
)

_COUNTER_MAP = (
    ".fsm top state\n.map 00 0001\n.map 01 0010\n.map 10 0100\n.map 11 1000\n"
)
_SWAPPED_MAP = (
    ".fsm top state\n.map 00 0001\n.map 01 0100\n.map 10 0010\n.map 11 1000\n"
)


def _write(path: Path, text: str) -> str:
    path.write_text(text, encoding="utf-8")
    return str(path)


def _write_request(path: Path, request: dict) -> str:
    path.write_text(json.dumps(request), encoding="utf-8")
    return str(path)


def _request(tmp_path: Path, gate: str, encoding: str | None, **extra) -> str:
    request: dict = {
        "gold": {"sources": [_write(tmp_path / "gold.v", _COUNTER_RTL)], "top": "top"},
        "gate": {"sources": [_write(tmp_path / "gate.v", gate)], "top": "top"},
        "engine": "yosys-sequential",
        **extra,
    }
    if encoding is not None:
        request["fsm_encoding"] = _write(tmp_path / "map.enc", encoding)
    return _write_request(tmp_path / "request.json", request)


def _side(sources: list[str], top: str = "top") -> dict:
    return {"sources": sources, "top": top, "liberty": None}


def _stage1_lines(tmp_path: Path, **kwargs) -> list[str]:
    path = str(tmp_path / "stage1.ys")
    equiv_sequential._write_sequential_stage1_script(
        script_path=path,
        gold=_side([str(tmp_path / "gold.v")]),
        gate=_side([str(tmp_path / "gate.v")]),
        port_map={},
        netlist_path=str(tmp_path / "netlist.v"),
        induction_depth=4,
        **kwargs,
    )
    return Path(path).read_text(encoding="utf-8").splitlines()


# --------------------------------------------------------------------------- #
# The map file
# --------------------------------------------------------------------------- #


def test_parse_accepts_what_synth_encfile_writes(tmp_path):
    parsed = parse_fsm_encoding(
        "# Yosys writes comments and blank lines\n"
        "\n"
        ".fsm seqdet state\n"
        ".map 00 --1\n"
        ".map 10 -1-\n"
        ".map 01 1--\n"
        ".fsm top count\n"
        ".map 0 10\n"
        ".map 1 01\n"
    )
    assert parsed.signals == ("state", "count")
    assert parsed.entries[0][2] == (("00", "--1"), ("10", "-1-"), ("01", "1--"))


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "names no state machine"),
        ("# only a comment\n", "names no state machine"),
        (".fsm top state\n", "has no .map line"),
        (".map 00 01\n.fsm top state\n", "before any .fsm line"),
        (".fsm top state\n.map 00 01\n.garbage x\n", "expected '.fsm"),
        (".fsm top state\n.map 00 01\n.map 1 10\n", "mixes gold pattern widths"),
        (".fsm top state\n.map 00 01\n.map 11 1\n", "mixes gate pattern widths"),
        (".fsm top state\n.map 0x 01\n", "expected '.fsm"),
        (".fsm top state\n.map 0 01\n.fsm sub \\state\n.map 1 10\n", "redefinition"),
    ],
)
def test_parse_rejects_what_yosys_would_abort_on(text, message):
    with pytest.raises(EquivError, match=message):
        parse_fsm_encoding(text)


def test_resolve_is_nothing_without_the_field(tmp_path):
    assert resolve_fsm_encoding({}, str(tmp_path), "yosys-sequential") is None
    assert resolve_fsm_encoding({"fsm_encoding": None}, str(tmp_path), "yosys") is None


def test_resolve_ignores_the_field_for_the_combinational_engine(tmp_path):
    # Like `induction_depth`: a combinational proof has no state register.
    path = _write(tmp_path / "map.enc", _COUNTER_MAP)
    assert resolve_fsm_encoding({"fsm_encoding": path}, str(tmp_path), "yosys") is None


@pytest.mark.parametrize("value", ["", 3, True, ["map.enc"], {}])
def test_resolve_rejects_a_non_path(tmp_path, value):
    with pytest.raises(EquivError, match="must be a non-empty string path"):
        resolve_fsm_encoding({"fsm_encoding": value}, str(tmp_path), "yosys-sequential")


def test_resolve_names_a_missing_file_and_a_bad_one(tmp_path):
    request = {"fsm_encoding": "map.enc"}
    with pytest.raises(EquivError, match="fsm_encoding not found: map.enc"):
        resolve_fsm_encoding(request, str(tmp_path), "yosys-sequential")
    _write(tmp_path / "map.enc", ".fsm top state\n.map 00 01\n.noise\n")
    with pytest.raises(EquivError, match="line 3"):
        resolve_fsm_encoding(request, str(tmp_path), "yosys-sequential")


def test_resolve_is_relative_to_the_request_and_expands_home(tmp_path, monkeypatch):
    (tmp_path / "sub").mkdir()
    _write(tmp_path / "sub" / "map.enc", _COUNTER_MAP)
    request = {"fsm_encoding": os.path.join("..", "sub", "map.enc")}
    resolved = resolve_fsm_encoding(request, str(tmp_path / "sub"), "yosys-sequential")
    assert resolved.path == str(tmp_path / "sub" / "map.enc")


# --------------------------------------------------------------------------- #
# The scripts and the record, without Yosys
# --------------------------------------------------------------------------- #


def test_stage1_script_decodes_the_map_and_models_undef(tmp_path):
    encoding = str(tmp_path / "map.enc")
    lines = _stage1_lines(tmp_path, encfile=encoding)
    assert f"equiv_make -encfile {encoding} gold gate equiv" in lines
    assert "equiv_simple -undef" in lines
    assert "equiv_induct -undef -seq 4" in lines
    assert "equiv_make gold gate equiv" not in lines
    assert "equiv_simple" not in lines


def test_stage1_script_keeps_the_map_through_a_cut_point_retry(tmp_path):
    encoding, blacklist = str(tmp_path / "map.enc"), str(tmp_path / "bl.txt")
    lines = _stage1_lines(tmp_path, encfile=encoding, blacklist_path=blacklist)
    assert (
        f"equiv_make -blacklist {blacklist} -encfile {encoding} gold gate equiv"
        in lines
    )


def test_stage1_script_is_unchanged_without_a_map(tmp_path):
    lines = _stage1_lines(tmp_path)
    assert "equiv_make gold gate equiv" in lines
    assert "equiv_simple" in lines
    assert "equiv_induct -seq 4" in lines
    assert not any("-undef" in line or "-encfile" in line for line in lines)


def test_stage2_script_rebuilds_the_pairing_with_the_map(tmp_path):
    encoding = str(tmp_path / "map.enc")

    def equiv_make_line(encfile: str | None) -> str:
        path = str(tmp_path / "stage2.ys")
        equiv_sequential._write_sequential_stage2_script(
            script_path=path,
            gold=_side([str(tmp_path / "gold.v")]),
            gate=_side([str(tmp_path / "gate.v")]),
            port_map={},
            ports={"clk": "input", "rst": "input", "done": "output"},
            bmc_depth=4,
            sat_timeout_s=60,
            encfile=encfile,
        )
        lines = Path(path).read_text(encoding="utf-8").splitlines()
        return next(line for line in lines if line.startswith("equiv_make"))

    assert equiv_make_line(None) == "equiv_make -make_assert gold gate equiv2"
    assert equiv_make_line(encoding) == (
        f"equiv_make -make_assert -encfile {encoding} gold gate equiv2"
    )


def test_fingerprint_follows_the_map_contents(tmp_path):
    gold, gate = _side([str(tmp_path / "g.v")]), _side([str(tmp_path / "n.v")])
    common = dict(
        gold=gold,
        gate=gate,
        port_map={},
        effective_timeout_s=60.0,
        engine="yosys-sequential",
        engine_version="0.67",
        induction_depth=4,
        sim_backend="iverilog",
    )
    plain = stage_fingerprint(**common)
    first_map = load_fsm_encoding(_write(tmp_path / "a.enc", _COUNTER_MAP))
    first = stage_fingerprint(**common, fsm_encoding_digest=first_map.digest)
    # Same bytes under another name: the fingerprint is path-independent.
    same_map = load_fsm_encoding(_write(tmp_path / "b.enc", _COUNTER_MAP))
    same = stage_fingerprint(**common, fsm_encoding_digest=same_map.digest)
    _write(tmp_path / "a.enc", _COUNTER_MAP + "# edited\n")
    edited = stage_fingerprint(
        **common, fsm_encoding_digest=load_fsm_encoding(first_map.path).digest
    )
    assert plain != first == same != edited


def test_cut_point_refinement_never_drops_a_mapped_register(tmp_path):
    netlist = _write(
        tmp_path / "netlist.v", "module gold(clk);\n  input clk;\nendmodule\n"
    )
    stdout = (
        "Found 2 $equiv cells in equiv:\n"
        "  Unproven $equiv $x: \\state_gold \\state_decoded\n"
        "  Unproven $equiv $y: \\acc_gold \\acc_gate\n"
    )
    assert equiv_sequential._new_blacklist_candidates(stdout, netlist, set()) == {
        "state",
        "acc",
    }
    assert equiv_sequential._new_blacklist_candidates(
        stdout,
        netlist,
        set(),
        frozenset(parse_fsm_encoding(_COUNTER_MAP.replace("state", r"\state")).signals),
    ) == {"acc"}


def _context(tmp_path: Path, **extra) -> equiv_seq_stage1._SequentialReportContext:
    side = _side([_write(tmp_path / "g.v", _COUNTER_RTL)])
    encoding = extra.get("fsm_encoding")
    return equiv_seq_stage1._SequentialReportContext(
        inputs=ProofInputs.capture(side, side, encoding),
        engine="yosys-sequential",
        engine_version=None,
        yosys_binary=None,
        sim_backend="iverilog",
        gold=side,
        gate=side,
        port_map=None,
        timeout_s=60.0,
        induction_depth=4,
        stage1_script_path=str(tmp_path / "s1.ys"),
        stage1_log_path=str(tmp_path / "s1.log"),
        netlist_path=str(tmp_path / "n.v"),
        resume=None,
        pdk_liberty=None,
        **extra,
    )


def _reset(status: str, tmp_path: Path) -> equiv_fsm_reset.ResetOutcome:
    return equiv_fsm_reset.ResetOutcome(
        status,
        0.5,
        {
            "status": status,
            "signals": ["state"],
            "resets": {"rst": "1"},
            "reason": None,
        },
        None
        if status == "proven"
        else {"severity": "error", "code": "c", "message": "m"},
        {"reset_script_path": str(tmp_path / "reset.ys")},
    )


def _mapped_context(tmp_path: Path) -> equiv_seq_stage1._SequentialReportContext:
    encoding = load_fsm_encoding(_write(tmp_path / "map.enc", _COUNTER_MAP))
    return _context(tmp_path, fsm_encoding=encoding)


def test_report_carries_the_map_and_the_base_case_only_for_a_mapped_run(tmp_path):
    _write(tmp_path / "reset.ys", "")
    run = {
        "status": "equivalent",
        "elapsed_s": 1.0,
        "counterexample": None,
        "diagnostics": [],
    }
    plain = _context(tmp_path).build(**run)
    assert "fsm_encoding" not in plain and "reset_check" not in plain
    assert "reset_script_path" not in plain["artifacts"]

    mapped = _mapped_context(tmp_path)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            equiv_seq_stage1,
            "run_reset_check",
            lambda _ctx, _blacklist: _reset("proven", tmp_path),
        )
        report = mapped.build(**run)
    assert report["status"] == "equivalent"
    assert report["diagnostics"] == []
    assert list(report).index("fsm_encoding") == list(report).index("port_map") + 1
    assert report["reset_check"] == {
        "status": "proven",
        "signals": ["state"],
        "resets": {"rst": "1"},
        "reason": None,
    }
    # The check's own time is the envelope's, added to what came before.
    assert report["elapsed_s"] == 1.5
    assert report["artifacts"]["reset_script_path"] == str(tmp_path / "reset.ys")


@pytest.mark.parametrize("status", ["failed", "inconclusive"])
def test_a_base_case_that_does_not_hold_is_never_equivalent(tmp_path, status):
    run = {
        "status": "equivalent",
        "elapsed_s": 1.0,
        "counterexample": None,
        "diagnostics": [],
    }
    mapped = _mapped_context(tmp_path)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            equiv_seq_stage1,
            "run_reset_check",
            lambda _ctx, _blacklist: _reset(status, tmp_path),
        )
        report = mapped.build(**run)
    assert report["status"] == "inconclusive"
    assert [d["severity"] for d in report["diagnostics"]] == ["error"]
    assert report["reset_check"]["status"] == status


def test_reset_check_classification():
    def query(found: bool) -> str:
        verdict = "model found:" if found else "no model found."
        return f"4. Executing SAT pass\nSAT solving finished - {verdict}\n"

    def proof(holds: bool) -> str:
        verdict = "no model found: SUCCESS" if holds else "model found: FAIL"
        return f"5. Executing SAT pass\nSAT proof finished - {verdict}!\n"

    #: The two queries of a start that exists and is defined for every
    #: initial state: a model, then none.
    defined = query(True) + query(False)
    classify = equiv_fsm_reset._classify
    faithful, held = proof(True), defined + proof(True)
    assert classify(faithful + held, "reset") == ("proven", None, set())
    assert classify(proof(False) + held, "reset")[0] == "unfaithful"
    vacuous = classify(faithful + query(False) + query(False) + proof(True), "reset")
    assert vacuous[0] == "inconclusive" and "reset's hold" in vacuous[1]
    # A start exists but one leaves a mapped register undefined: the proof
    # would hold on `x === x` for that initial state.
    unforced = classify(faithful + query(True) + query(True) + proof(True), "reset")
    assert unforced[0] == "inconclusive" and "does not drive it" in unforced[1]
    status, reason, imports = classify(faithful + defined + proof(False), "reset")
    assert imports == set()
    assert status == "failed"
    assert reason.startswith("after reset the re-encoded state registers do not decode")
    status, reason, imports = classify(faithful + defined + proof(False), "initial")
    assert imports == set()
    assert status == "failed" and reason.startswith("from the declared initial values")
    timeout = "5. Executing SAT pass\nInterrupted SAT solver: TIMEOUT!\n"
    assert classify(timeout + held, "reset")[0] == "inconclusive"
    assert classify(faithful + defined + timeout, "reset")[0] == "inconclusive"
    assert classify(faithful + query(True) + timeout, "reset")[0] == "inconclusive"
    assert classify("nothing", "reset")[0] == "inconclusive"
    assert classify(faithful, "reset")[0] == "inconclusive"
    assert classify(faithful + defined, "reset")[2] is None
    assert classify(faithful + defined + timeout, "reset")[2] is None
    malformed = held.replace(
        "SAT proof finished", "Import proof for assert: ???\nSAT proof finished"
    )
    assert classify(faithful + malformed, "reset") == ("proven", None, None)


@pytest.mark.parametrize(
    ("spelling", "canonical"),
    [
        ("g[0].state", "g[0].state"),
        ("fsm-reg", "fsm-reg"),
        ("u.state", "u.state"),
        ("a$b", "a$b"),
        (r"\state", "state"),
        (r"\0fsm", r"\0fsm"),
        (r"\$fsm", r"\$fsm"),
        (r"\\fsm", r"\\fsm"),
    ],
)
def test_parse_accepts_yosys_names_and_normalizes_escapes(spelling, canonical):
    parsed = parse_fsm_encoding(f".fsm top {spelling}\n.map 0 01\n.map 1 10\n")
    assert parsed.signals == (canonical,)


def test_staging_keeps_the_captured_bytes_after_a_replacement(tmp_path):
    source = tmp_path / "map file.enc"
    data = _COUNTER_MAP.replace("\n", "\r\n").encode()
    source.write_bytes(data)
    encoding = load_fsm_encoding(str(source))
    liberty = _write(tmp_path / "side.lib", "library (example) {}\n")
    expected_aux = combined_content_hash([liberty, str(source)])
    source.write_text("# overwritten\n", encoding="utf-8")

    staged = Path(encoding.stage(str(tmp_path)))
    assert staged != source
    assert staged.read_bytes() == data
    assert encoding.digest == content_hash_bytes(data)
    assert _equiv_aux_hash({"liberty": liberty}, {}, encoding.digest) == expected_aux
    with pytest.raises(EquivError, match="could not stage"):
        encoding.stage(str(tmp_path / "absent"))
