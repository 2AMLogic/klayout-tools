"""``verify_repair`` driven without OpenROAD (#9773, part B of #9751).

CI has Yosys but no OpenROAD, so every test in
``test_synthesize_preplacement_verify.py`` that opens a real session skips
there, and the merge queue's new-module coverage floor measured only the pure
comparisons (56% < 80%). These tests run the whole orchestration against a
recording session and a stubbed ``klt equiv``: which checks run, in which
order, and what each failure stops. The real engines stay with the live tier.
"""

import hashlib
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from klayout_tools import synthesize_preplacement_verify as verify
from klayout_tools._tcl import tcl_literal
from klayout_tools.equiv_errors import EquivError
from klayout_tools.synthesize_abc_stages import SynthesizeError
from klayout_tools.synthesize_preplacement_netlist import Library
from test_synthesize_preplacement_verify import _AFTER, _BEFORE, _LIBERTY, _check, _edit

_VIOLATORS = (
    "max slew\n\nPin   Limit  Slew  Slack\n------\n"
    "u0/X                 1.50    8.19   -6.69 (VIOLATED)\n"
)
_EQUIVALENT = {
    "status": "equivalent",
    "engine": "yosys-sequential",
    "engine_version": "0.67",
    "timeout_s": 30.0,
    "elapsed_s": 0.4,
    "artifacts": {"log_path": "equiv.log"},
}
# What the two analysis sessions measure: the repair costs area, buys arrival.
_METRICS = {
    "baseline": {
        "preplacement__area_um2": 100.0,
        "preplacement__worst_arrival_ns": 5.0,
    },
    "candidate": {
        "preplacement__area_um2": 112.5,
        "preplacement__worst_arrival_ns": 0.6,
        "preplacement__setup_slack_ns": 9.5,
    },
}


def _verilog(lines, ports="a, b, clk"):
    return (
        f"module top ({ports});\n input a;\n input b;\n input clk;\n"
        + "".join(f" {line}\n" for line in lines)
        + "endmodule\n"
    )


class _Flow:
    """Files on disk, a recording OpenROAD session and a stubbed proof."""

    def __init__(self, directory, monkeypatch):
        self.dir = directory
        self.liberty = str(directory / "tiny.lib")
        self.original = directory / "top_synth.v"
        self.repair_input = self.original
        self.candidate = directory / "top_preplacement.pending.v"
        self.violators = directory / "preplacement_repair.rpt"
        Path(self.liberty).write_text(_LIBERTY)
        self.original.write_text(_verilog(_BEFORE))
        self.candidate.write_text(_verilog(_AFTER))
        self.violators.write_text(_VIOLATORS)
        self.events = []  # session stages and "proof", in the order they ran
        self.sessions = {}  # stage -> netlist, repair commands, threads
        self.requests = []  # (klt equiv request, timeout_s) per proof
        self.verdict = _EQUIVALENT  # the report, or the error, the proof gives
        # The export each repeat run writes; None writes nothing.
        self.repeats = {1: self.candidate.read_text(), 2: self.candidate.read_text()}
        monkeypatch.setattr(verify, "run_equiv", self._run_equiv)
        monkeypatch.setattr(verify, "_write_flat_netlist", self._flat_reference)
        # Reading macro declarations is Yosys too (test_..._drivers.py runs it).
        monkeypatch.setattr(verify, "_declared_directions", lambda *args: {})

    def _flat_reference(self, source, top, suffix, command):
        assert (source, suffix, command) == (
            self.repair_input,
            "original",
            "splitnets -ports",
        )
        self.events.append("reference")
        return self.repair_input

    def _run_equiv(self, request_path, *, timeout_s):
        self.events.append("proof")
        self.requests.append((json.loads(Path(request_path).read_text()), timeout_s))
        if isinstance(self.verdict, Exception):
            raise self.verdict
        return self.verdict

    def run_session(self, stage, netlist, *, repair_commands, threads=None):
        self.events.append(stage)
        self.sessions[stage] = SimpleNamespace(
            netlist=netlist, commands=repair_commands, threads=threads
        )
        if stage in _METRICS:
            metrics = verify.session_files(netlist.parent, stage)[2]
            values = _METRICS[stage].copy()
            if not (self.dir / "preplacement_sinks.txt").read_text().splitlines():
                del values["preplacement__worst_arrival_ns"]
            metrics.write_text(json.dumps(values))
        elif self.repeats[threads] is not None:
            export = repair_commands[0].removeprefix("set candidate ")
            Path(export).write_text(self.repeats[threads])

    def run(self, **override):
        kwargs = {
            "run_session": self.run_session,
            "repair_commands": lambda export: [f"set candidate {export}"],
            "original": self.original,
            "repair_input": self.repair_input,
            "candidate": self.candidate,
            "violators": self.violators,
            "libraries": [self.liberty],
            "liberty_path": self.liberty,
            "macro_inputs": [],
            "top": "top",
            "equiv_timeout_s": None,
        }
        return verify.verify_repair(**{**kwargs, **override})


@pytest.fixture
def flow(tmp_path, monkeypatch):
    return _Flow(tmp_path, monkeypatch)


def test_resize_only_repair_reports_sink_arrival(flow):
    after = _edit(_BEFORE, "and2_1 u0", "and2_4 u0 (.A(a), .B(b), .X(n));")
    flow.candidate.write_text(_verilog(after))
    flow.repeats = dict.fromkeys((1, 2), _verilog(after))

    report = flow.run()

    assert (flow.dir / "preplacement_sinks.txt").read_text().splitlines() == [
        "ff0/D",
        "ff1/D",
        "ff2/D",
    ]
    assert report["deltas"]["timing"]["worst_arrival_ns"] == {
        "before": 5.0,
        "after": 0.6,
        "delta": -4.4,
    }


@pytest.mark.parametrize(("old", "new"), [(0, 1), (1, 0)])
def test_unrelated_constant_polarity_cannot_change(flow, old, new):
    # u_pad/B can flip without changing the observable output a | (a & tie).
    # Spell the original tie through an alias to check the resolved net.
    off_tree = [
        "wire t, masked;",
        "output observed;",
        f"assign t = 1'b{old};",
        "and2_1 u_pad (.A(a), .B(t), .X(masked));",
        "or2_1 u_out (.A(a), .B(masked), .X(observed));",
    ]
    candidate = [
        *off_tree[:2],
        f"and2_1 u_pad (.A(a), .B(1'b{old}), .X(masked));",
        off_tree[-1],
    ]
    ports = "a, b, clk, observed"
    flow.original.write_text(_verilog(_BEFORE + off_tree, ports))
    unchanged = _verilog(_AFTER + candidate, ports)
    flow.candidate.write_text(unchanged)
    flow.repeats = dict.fromkeys((1, 2), unchanged)
    assert flow.run()["connectivity"]["status"] == "passed"

    candidate[2] = candidate[2].replace(f"1'b{old}", f"1'b{new}")
    flow.candidate.write_text(_verilog(_AFTER + candidate, ports))
    flow.events.clear()
    with pytest.raises(SynthesizeError, match=r"constant.*u_pad/B"):
        flow.run()
    assert flow.events == ["reference"]


@pytest.mark.parametrize(
    ("bus_type", "first_bit", "other_bit"),
    [
        ("bit_width : 2; downto : true;", 1, 0),
        ("bit_width : 2; bit_from : 3; bit_to : 4; downto : false;", 3, 4),
        ('bit_range : "[7:6]";', 7, 6),
    ],
)
def test_bus_load_is_a_sink_and_can_name_the_violating_net(
    tmp_path, bus_type, first_bit, other_bit
):
    macro_lib = tmp_path / "mem.lib"
    macro_lib.write_text(
        f"library (mem_lib) {{ type (data) {{ {bus_type} }} "
        "cell (memory) { bus (D) { bus_type : data; direction : input; } } }"
    )
    stdcell_lib = tmp_path / "stdcell.lib"
    stdcell_lib.write_text(_LIBERTY)
    library = Library([str(macro_lib), str(stdcell_lib)])
    before = [*_BEFORE, "wire n;", "memory mem (.D({n, b}));"]
    after = [
        *_AFTER,
        "wire n2;",
        rf"memory mem (.\D[{first_bit}] (n2), .\D[{other_bit}] (b));",
    ]
    for violator in ("u0/X", f"mem/D[{first_bit}]"):
        diff = _check(tmp_path, library, after, before=before, violations=(violator,))
        assert diff.sinks == ["ff0/D", "ff1/D", "ff2/D", f"mem/D[{first_bit}]"]


def test_bus_members_can_declare_their_own_direction_and_names(tmp_path):
    liberty = tmp_path / "custom.lib"
    liberty.write_text(
        _LIBERTY.rstrip().removesuffix("}")
        + 'bus_naming_style : "%s<%d>"; '
        + "cell (memory) { type (data) { bit_from : 7; bit_to : 6; } "
        + 'bus (D) { bus_type : data; pin ("D<7:6>") { direction : input; } } } }'
    )
    library = Library([str(liberty)])
    before = [*_BEFORE, "wire n;", "memory mem (.D({n, b}));"]
    after = [*_AFTER, "wire n2;", "memory mem (.D({n2, b}));"]

    diff = _check(tmp_path, library, after, before=before, violations=("mem/D<7>",))
    assert diff.sinks == ["ff0/D", "ff1/D", "ff2/D", "mem/D<7>"]

    after[-1] = "memory mem (.D(n2));"
    with pytest.raises(SynthesizeError, match=r"bus 'D' has 1 connected bit"):
        _check(tmp_path, library, after, before=before)


@pytest.mark.parametrize(
    ("style", "bits", "grouped"),
    [
        (None, ("D[1]", "D[0]"), ("D[1]", "D[0]")),
        ("%s[%d]", ("D[1]", "D[0]"), ("D[1]", "D[0]")),
        ("%s<%d>", ("D<1>", "D<0>"), ("D<1>", "D<0>")),
        ("%s_%d", ("D_1", "D_0"), ("D[1]", "D[0]")),
        ("p_%s_%d_q", ("p_D_1_q", "p_D_0_q"), ("D[1]", "D[0]")),
    ],
)
def test_bus_naming_style_names_the_bits_and_the_sink(tmp_path, style, bits, grouped):
    macro_lib = tmp_path / "mem.lib"
    attribute = f'bus_naming_style : "{style}";' if style else ""
    macro_lib.write_text(
        f"library (mem_lib) {{ {attribute} type (data) {{ bit_from : 1; bit_to : 0; }} "
        "cell (memory) { bus (D) { bus_type : data; direction : input; } } }"
    )
    stdcell_lib = tmp_path / "stdcell.lib"
    stdcell_lib.write_text(_LIBERTY)
    library = Library([str(macro_lib), str(stdcell_lib)])
    assert library.bus_pins("memory", "D") == bits

    before = [*_BEFORE, "wire n;", "memory mem (.D({n, b}));"]
    # A grouped port follows OpenSTA's bus style. An explicit port in an
    # export supplies its own spelling, including a Liberty-style identifier.
    for connections, sink in [
        (".D({n2, b})", grouped[0]),
        (rf".\{grouped[0]} (n2), .\{grouped[1]} (b)", grouped[0]),
        (rf".\{bits[0]} (n2), .\{bits[1]} (b)", bits[0]),
    ]:
        after = [*_AFTER, "wire n2;", f"memory mem ({connections});"]
        diff = _check(
            tmp_path, library, after, before=before, violations=[f"mem/{grouped[0]}"]
        )
        assert diff.original_sinks == ["ff0/D", "ff1/D", "ff2/D", f"mem/{grouped[0]}"]
        assert diff.sinks == ["ff0/D", "ff1/D", "ff2/D", f"mem/{sink}"]


def test_each_analysis_reads_the_pin_names_of_its_own_export(flow):
    macro = flow.dir / "mem.lib"
    macro.write_text(
        'library (mem) { bus_naming_style : "%s_%d"; '
        "type (data) { bit_from : 1; bit_to : 0; } cell (memory) { "
        'bus (D) { bus_type : data; pin ("D_1:0") { direction : input; } } } }'
    )
    flow.original.write_text(
        _verilog([*_BEFORE, "wire n;", "memory mem (.D({n, b}));"])
    )
    candidate = _verilog([*_AFTER, "memory mem (.D_1(n2), .D_0(b));"])
    flow.candidate.write_text(candidate)
    flow.repeats = dict.fromkeys((1, 2), candidate)
    flow.violators.write_text(_VIOLATORS.replace("u0/X", "mem/D[1]"))

    flow.run(libraries=[flow.liberty, str(macro)])

    for stage, path, pin in [
        ("baseline", flow.dir / "preplacement_original_sinks.txt", "mem/D[1]"),
        ("candidate", flow.dir / "preplacement_sinks.txt", "mem/D_1"),
    ]:
        assert (
            flow.sessions[stage].commands[0]
            == f"set sinks_path {tcl_literal(str(path))}"
        )
        assert path.read_text().splitlines() == ["ff0/D", "ff1/D", "ff2/D", pin]


@pytest.mark.parametrize("style", ["%s", "%d", "%d_%s", "%s%%d", "%s_%d_%d", "bus"])
def test_an_unreadable_bus_naming_style_is_named_not_replaced_by_brackets(
    tmp_path, style
):
    liberty = tmp_path / "odd.lib"
    liberty.write_text(
        f'library (odd) {{ bus_naming_style : "{style}"; '
        "type (data) { bit_from : 1; bit_to : 0; } "
        "cell (memory) { bus (D) { bus_type : data; direction : input; } } "
        "cell (plain) { pin (A) { direction : input; } } }"
    )
    library = Library([str(liberty)])

    # Asked twice: a failed read must not leave a bracket-named cell behind.
    for _ in range(2):
        with pytest.raises(
            SynthesizeError, match=re.escape(f"bus_naming_style '{style}'")
        ):
            library.bus_pins("memory", "D")
    # A cell with no bus never needed the style.
    assert library.pins("plain") == {"A": ("input", "")}


def test_every_check_runs_cheapest_first_and_is_reported(flow):
    macros = [{"source": "verilog", "path": "macro_bb.v"}]
    report = flow.run(macro_inputs=macros, equiv_timeout_s=30.0)

    # The comparison and the proof come before the timing runs and the repeats.
    assert flow.events == [
        "reference",
        "proof",
        "baseline",
        "candidate",
        "threads1",
        "threads2",
    ]
    assert report["connectivity"]["status"] == report["scope"]["status"] == "passed"
    assert report["connectivity"]["sinks"] == 3
    assert report["equivalence"] == _EQUIVALENT
    deltas = report["deltas"]
    assert (deltas["instances"]["before"], deltas["instances"]["after"]) == (6, 8)
    assert deltas["area_um2"] == {"before": 100.0, "after": 112.5, "delta": 12.5}
    assert deltas["timing"]["worst_arrival_ns"]["delta"] == -4.4
    assert deltas["driver_resizes"] == [
        {"instance": "u0", "from": "and2_1", "to": "and2_4"}
    ]
    digest = hashlib.sha256(flow.candidate.read_bytes()).hexdigest()
    assert report["determinism"] == {
        "status": "identical",
        "threads": [1, 2],
        "sha256": digest,
    }

    # The proof compares the mapped netlist with the export; a declared macro
    # is the same opaque module on both sides.
    ((request, timeout),) = flow.requests
    assert timeout == 30.0
    assert request["engine"] == "yosys-sequential"
    for side, path in (("gold", flow.original), ("gate", flow.candidate)):
        assert request[side] == {
            "sources": [str(path)],
            "top": "top",
            "liberty": flow.liberty,
            "blackbox_verilog": ["macro_bb.v"],
        }

    # Both analyses read the sink list the comparison produced, the baseline
    # on the mapped netlist and the candidate on the export; the repeats
    # rebuild the repair from the mapped netlist at fixed thread counts.
    sinks = flow.dir / "preplacement_sinks.txt"
    assert sinks.read_text().split() == ["ff0/D", "ff1/D", "ff2/D"]
    for stage, netlist in (("baseline", flow.original), ("candidate", flow.candidate)):
        session = flow.sessions[stage]
        assert session.netlist == netlist
        assert session.commands == [
            f"set sinks_path {tcl_literal(str(sinks))}",
            verify._ANALYSIS,
        ]
    for threads in (1, 2):
        session = flow.sessions[f"threads{threads}"]
        assert (session.netlist, session.threads) == (flow.original, threads)
    # The repeat exports leave nothing beside the published one.
    assert not list(flow.dir.glob("*.threads*.v"))


def test_a_damaged_export_fails_before_the_proof_and_every_analysis(flow):
    damaged = _edit(_AFTER, "dff_1 ff2", "dff_1 ff2 (.CLK(clk), .D(m), .Q());")
    flow.candidate.write_text(_verilog(damaged))
    with pytest.raises(SynthesizeError, match="changed connections beyond inserting"):
        flow.run()
    assert flow.events == ["reference"]


@pytest.mark.parametrize(
    ("verdict", "message"),
    [
        pytest.param(
            {
                "status": "counterexample",
                "counterexample": {
                    "diverging_outputs": ["y"],
                    "confirmed_by_simulation": True,
                },
                "artifacts": {},
            },
            r"NOT equivalent to the mapped netlist.*diverging outputs: y",
            id="counterexample",
        ),
        pytest.param(
            {
                "status": "inconclusive",
                "diagnostics": [{"message": "solver timed out"}],
                "artifacts": {},
            },
            r"did not reach a verdict.*'inconclusive'.*solver timed out",
            id="inconclusive-is-not-a-pass",
        ),
        pytest.param(
            EquivError("yosys is not installed"),
            "could not be completed: yosys is not installed",
            id="the-proof-cannot-run",
        ),
    ],
)
def test_a_proof_that_does_not_pass_stops_before_any_timing_analysis(
    flow, verdict, message
):
    flow.verdict = verdict
    with pytest.raises(SynthesizeError, match=message):
        flow.run()
    assert flow.events == ["reference", "proof"]


def test_an_unwritable_proof_request_is_a_refusal_not_a_crash(flow):
    (flow.dir / "preplacement_equiv").write_text("a file where a directory goes")
    with pytest.raises(SynthesizeError, match="could not be completed"):
        flow.run()
    assert flow.events == ["reference"]


def test_an_unwritable_sink_list_is_a_refusal_not_a_crash(flow):
    (flow.dir / "preplacement_sinks.txt").mkdir()
    with pytest.raises(SynthesizeError, match="could not write the sink list"):
        flow.run()
    assert flow.events == ["reference", "proof"]


@pytest.mark.parametrize("threads", [1, 2])
def test_a_repeat_run_that_exports_nothing_is_not_deterministic(flow, threads):
    flow.repeats[threads] = None
    with pytest.raises(
        SynthesizeError, match=rf"not deterministic.*-threads {threads}"
    ):
        flow.run()


def test_an_analysis_that_leaves_no_metrics_names_its_stage(flow):
    def silent(stage, netlist, *, repair_commands):
        """A session that exits cleanly but writes no metrics file."""

    with pytest.raises(SynthesizeError, match="expected preplacement baseline metrics"):
        verify._analyse(silent, "baseline", flow.original, flow.dir / "sinks.txt")
