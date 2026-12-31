"""Hierarchy pairing and the structural fallback of ``verify_repair`` (#11118).

No OpenROAD and no proof engine: the sessions are recorded and ``klt equiv``
is stubbed, as in ``test_synthesize_preplacement_verify_flow.py``. The real
engines are in ``test_synthesize_preplacement_hierarchy.py``.
"""

import shutil
from pathlib import Path

import pytest

from klayout_tools import synthesize_preplacement as preplacement
from klayout_tools import synthesize_preplacement_verify as verify
from klayout_tools.equiv_errors import EquivError
from klayout_tools.synthesize_abc_stages import SynthesizeError
from test_synthesize_preplacement_verify import _AFTER, _BEFORE, _LIBERTY, _edit
from test_synthesize_preplacement_verify_flow import _EQUIVALENT, _Flow, _verilog

_REASON = "cell 'u_mem_gate' instantiates 'sram', a declared blackbox"
_INCONCLUSIVE = {
    **_EQUIVALENT,
    "status": "inconclusive",
    "diagnostics": [
        {"severity": "info", "message": "dropped 3 wires as cut points"},
        {"severity": "error", "message": _REASON},
    ],
}


@pytest.fixture
def flow(tmp_path, monkeypatch):
    return _Flow(tmp_path, monkeypatch)


class _Hierarchical(_Flow):
    """The mapped netlist keeps ``u`` as an instance; the export is flat."""

    def __init__(self, directory, monkeypatch, top_body=""):
        super().__init__(directory, monkeypatch)
        ports = "a, b, clk"
        # Yosys declares every net it writes, so the fixture does too.
        bank = (
            f"module bank ({ports});\n input a;\n input b;\n input clk;\n"
            + " wire m;\n wire n;\n"
            + "".join(f" {line}\n" for line in _BEFORE)
            + "endmodule\n"
        )
        top = _verilog([top_body, "bank u (.a(a), .b(b), .clk(clk));"])
        self.original.write_text(bank + top)
        flat = [_flattened(line) for line in _BEFORE]
        self.repair_input = directory / "top_preplacement.flat.v"
        self.repair_input.write_text(_verilog(flat))
        export = _verilog([_flattened(line) for line in _AFTER])
        self.candidate.write_text(export)
        self.repeats = dict.fromkeys((1, 2), export)
        self.violators.write_text(self.violators.read_text().replace("u0/X", "u/u0/X"))


def _flattened(line):
    """One `cell name (.P(net), ...);` line as OpenROAD flattens it under `u`."""
    cell, name, connections = line.split(" ", 2)
    for net in ("n1", "n2", "n", "m"):
        connections = connections.replace(f"({net})", rf"(\u/{net} )")
    return rf"{cell} \u/{name}  {connections}"


def test_a_hierarchical_netlist_is_proven_with_the_flat_divider(tmp_path, monkeypatch):
    flow = _Hierarchical(tmp_path, monkeypatch)

    report = flow.run()

    ((request, _),) = flow.requests
    assert request["gold"]["flatten_separator"] == "/"
    assert request["gate"]["flatten_separator"] == "/"
    assert report["equivalence"] == _EQUIVALENT
    assert (tmp_path / "preplacement_sinks.txt").read_text().split() == [
        "u/ff0/D",
        "u/ff1/D",
        "u/ff2/D",
    ]


def test_a_flat_netlist_keeps_the_previous_request(flow):
    flow.run()
    ((request, _),) = flow.requests
    assert all("flatten_separator" not in request[side] for side in ("gold", "gate"))


@pytest.mark.parametrize("fallback", [False, True])
def test_a_colliding_hierarchy_fails_before_any_comparison(
    tmp_path, monkeypatch, fallback
):
    flow = _Hierarchical(tmp_path, monkeypatch, top_body=r"wire \u/m ;")
    with pytest.raises(SynthesizeError, match="are both 'u/m'"):
        flow.run(structural_fallback=fallback)
    assert flow.events == []


def test_an_inconclusive_proof_fails_by_default(flow):
    flow.verdict = _INCONCLUSIVE
    with pytest.raises(SynthesizeError, match="did not reach a verdict"):
        flow.run()
    assert flow.events == ["reference", "proof"]


def test_the_fallback_accepts_the_structural_checks_and_says_so(flow):
    flow.verdict = _INCONCLUSIVE

    report = flow.run(structural_fallback=True)

    proof = report["equivalence"]
    assert proof["status"] == "inconclusive"
    assert proof["accepted_on"] == ["connectivity", "scope"]
    assert proof["reason"] == _REASON
    assert proof["artifacts"] == _EQUIVALENT["artifacts"]
    assert report["connectivity"]["status"] == report["scope"]["status"] == "passed"
    # Every later check still runs.
    assert flow.events[-4:] == ["baseline", "candidate", "threads1", "threads2"]


@pytest.mark.parametrize(
    ("diagnostics", "reason"),
    [
        pytest.param(
            [{"severity": "info", "message": "only a note"}], "only a note", id="note"
        ),
        pytest.param([], "no diagnostic detail", id="none"),
    ],
)
def test_the_fallback_always_states_a_reason(flow, diagnostics, reason):
    flow.verdict = {**_INCONCLUSIVE, "diagnostics": diagnostics}
    report = flow.run(structural_fallback=True)
    assert report["equivalence"]["reason"] == reason


def test_the_fallback_leaves_a_proven_export_proven(flow):
    report = flow.run(structural_fallback=True)
    assert report["equivalence"] == _EQUIVALENT


@pytest.mark.parametrize(
    ("verdict", "message"),
    [
        pytest.param(
            {
                "status": "counterexample",
                "counterexample": {"diverging_outputs": ["y"]},
                "artifacts": {},
            },
            "NOT equivalent",
            id="counterexample",
        ),
        pytest.param(EquivError("yosys failed"), "could not be completed", id="error"),
        pytest.param(
            # What the engine reports for a model its replay did not reproduce.
            {**_INCONCLUSIVE, "counterexample": {"confirmed_by_simulation": False}},
            "found a difference that simulation did not reproduce",
            id="unreproduced-counterexample",
        ),
    ],
)
def test_the_fallback_accepts_only_an_inconclusive_proof(flow, verdict, message):
    flow.verdict = verdict
    with pytest.raises(SynthesizeError, match=message):
        flow.run(structural_fallback=True)


def test_the_fallback_does_not_excuse_a_failed_structural_check(flow):
    flow.verdict = _INCONCLUSIVE
    damaged = _edit(_AFTER, "dff_1 ff2", "dff_1 ff2 (.CLK(clk), .D(m), .Q());")
    flow.candidate.write_text(_verilog(damaged))
    with pytest.raises(SynthesizeError, match="changed connections beyond inserting"):
        flow.run(structural_fallback=True)


@pytest.mark.skipif(shutil.which("yosys") is None, reason="requires Yosys")
@pytest.mark.parametrize("alias", ["intact", "missing", "backwards"])
def test_fallback_checks_the_mapped_driver_before_publishing(
    tmp_path, monkeypatch, alias
):
    """Both OpenROAD exports can lose the same bit. Only the mapped input keeps it."""
    liberty = tmp_path / "cells.lib"
    liberty.write_text(_LIBERTY.rstrip().removesuffix("}") + _MACRO % "macro" + "}")
    mapped = tmp_path / "top_synth.v"
    ports = "a, b, clk, io, in_i, z_o"
    design = [
        "inout io;",
        "input [1:0] in_i;",
        "output [2:0] z_o;",
        "wire [2:0] bus;",
        "wire floating, macro_q, n, m;",
        "macro mem (.D(io), .Q(macro_q));",
        "and2_1 loads (.A(floating), .B(macro_q), .X());",
        "assign z_o = bus;",
    ]
    mapped.write_text(
        "module pass(p, q); input [1:0] p; output [2:0] q; "
        "assign q = {1'b1, p}; endmodule\n"
        + _verilog([*design, "pass p (.p(in_i), .q(bus));", *_BEFORE], ports)
    )
    connection = {
        "intact": "assign bus[0] = in_i[0];",
        "missing": "",
        "backwards": "assign in_i[0] = bus[0];",
    }[alias]
    exported = [
        *design,
        "assign bus[2] = 1'b1;",
        "assign bus[1] = in_i[1];",
        connection,
    ]
    after = _verilog([*exported, *_AFTER], ports)
    candidate = tmp_path / "top_preplacement.pending.v"
    published = tmp_path / "top_preplacement.v"
    monkeypatch.setattr(verify, "run_equiv", lambda *args, **kwargs: _INCONCLUSIVE)

    def session(stage, netlist, **kwargs):
        if stage == "repair":
            candidate.write_text(after)
            row = "u0/X 1 2 -1 (VIOLATED)"
            verify.session_files(tmp_path, stage)[1].write_text(row)
            return row
        if stage == "original":
            # What OpenROAD's unrepaired write_verilog would have written.
            (tmp_path / "top_preplacement.original.v").write_text(
                _verilog([*exported, *_BEFORE], ports)
            )
        elif stage.startswith("threads"):
            (tmp_path / f"top_preplacement.{stage}.v").write_text(after)
        elif stage in ("baseline", "candidate"):
            verify.session_files(tmp_path, stage)[2].write_text("{}")
        return None

    monkeypatch.setattr(preplacement, "_session", session)

    def repair():
        return preplacement.repair_fields(
            {"enabled": True, "structural_fallback": True},
            netlist_path=str(mapped),
            hdl_toplevel="top",
            liberty_path=str(liberty),
            lefs=(),
            clocks=[],
            macros=[],
            macro_inputs=[],
            dont_use=(),
            repo_root=str(tmp_path),
        )["preplacement_repair"]

    if alias == "intact":
        assert repair()["verification"]["equivalence"]["status"] == "inconclusive"
        assert published.read_text() == after
    else:
        message = "changed connections" if alias == "missing" else r"z_o\[0\].*undriven"
        with pytest.raises(SynthesizeError, match=message):
            repair()
        assert not published.exists()


# Two hard macros with the same pins and no output function.
_MACRO = "cell (%s) { pin (D) { direction : input; } pin (Q) { direction : output; } }"
_ROMS = "\n".join(_MACRO % name for name in ("rom_zero", "rom_one"))


class _Macro(_Flow):
    """A macro drives a flip-flop; repair buffers that net."""

    def __init__(self, directory, monkeypatch, master):
        super().__init__(directory, monkeypatch)
        liberty = _LIBERTY.rstrip().removesuffix("}") + _ROMS + "\n}\n"
        Path(self.liberty).write_text(liberty)
        self.original.write_text(
            _verilog(
                ["rom_zero mem (.D(a), .Q(q));", "dff_1 ff0 (.CLK(clk), .D(q), .Q());"]
            )
        )
        export = _verilog(
            [
                f"{master} mem (.D(a), .Q(q));",
                "buf_2 fanout1 (.A(q), .X(q1));",
                "dff_1 ff0 (.CLK(clk), .D(q1), .Q());",
            ]
        )
        self.candidate.write_text(export)
        self.repeats = dict.fromkeys((1, 2), export)
        self.violators.write_text(self.violators.read_text().replace("u0/X", "mem/Q"))
        self.verdict = _INCONCLUSIVE


def test_the_fallback_accepts_a_macro_that_keeps_its_master(tmp_path, monkeypatch):
    report = _Macro(tmp_path, monkeypatch, "rom_zero").run(structural_fallback=True)

    assert report["equivalence"]["accepted_on"] == ["connectivity", "scope"]
    assert report["deltas"]["driver_resizes"] == []


def test_the_fallback_rejects_a_swapped_macro(tmp_path, monkeypatch):
    flow = _Macro(tmp_path, monkeypatch, "rom_one")

    with pytest.raises(SynthesizeError, match="'mem' went from rom_zero to rom_one"):
        flow.run(structural_fallback=True)
    assert flow.events == ["reference", "proof"]


@pytest.mark.parametrize(
    ("config", "accepted"),
    [
        ({"enabled": True}, False),
        ({"enabled": True, "structural_fallback": True}, True),
    ],
)
def test_the_stage_passes_the_option_and_discloses_an_unproven_export(
    tmp_path, monkeypatch, config, accepted
):
    calls = []

    def session(stage, netlist, **kwargs):
        if stage == "repair":
            (tmp_path / "top_preplacement.pending.v").write_text("")
            return "u0/X 1 2 -1 (VIOLATED)"
        return None

    def verify_repair(**kwargs):
        calls.append(kwargs["structural_fallback"])
        marker = {"accepted_on": ["connectivity", "scope"]} if accepted else {}
        return {"equivalence": {"status": "inconclusive", **marker}}

    monkeypatch.setattr(preplacement, "_session", session)
    monkeypatch.setattr(preplacement, "verify_repair", verify_repair)
    (tmp_path / "top_synth.v").write_text("module top(); endmodule\n")

    stage = preplacement.repair_fields(
        config,
        netlist_path=str(tmp_path / "top_synth.v"),
        hdl_toplevel="top",
        liberty_path="lib",
        lefs=(),
        clocks=[],
        macros=[],
        macro_inputs=[],
        dont_use=(),
        repo_root=str(tmp_path),
    )["preplacement_repair"]

    assert calls == [accepted]
    assert ("Equivalence was NOT proven" in stage["disclosure"]) is accepted


def test_rerun_comparison_drops_the_unproven_reason():
    def report(reason):
        proof = {"status": "inconclusive", "reason": reason}
        stage = {"verification": {"equivalence": proof}}
        return preplacement.without_run_evidence({"preplacement_repair": stage})

    assert report("run one") == report("run two")
