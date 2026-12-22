"""Verification of the pre-placement repair export (#9773, part B of #9751)."""

# ruff: noqa: F401, F811  (imported pytest fixture is used as a test argument)

import re
import shutil
from functools import partial
from pathlib import Path

import pytest

from klayout_tools import _openroad_engine
from klayout_tools import synthesize_preplacement as preplacement
from klayout_tools import synthesize_preplacement_verify as verify
from klayout_tools.synthesize_abc_stages import SynthesizeError
from klayout_tools.synthesize_preplacement_netlist import (
    Library,
    check_repair,
    read_flat_netlist,
    violation_names,
)
from test_synthesize_preplacement import (
    _fixture_netlist,
    _repair,
    sky130_views,
)

_LIBERTY = """
library (tiny) {
  cell (buf_1) { pin (A) { direction : input; }
                 pin (X) { direction : output; function : "A"; } }
  cell (buf_2) { pin (A) { direction : input; }
                 pin (X) { direction : output; function : "(A)"; } }
  cell (inv_1) { pin (A) { direction : input; }
                 pin (Y) { direction : output; function : "!A"; } }
  cell (and2_1) { pin (A) { direction : input; } pin (B) { direction : input; }
                  pin (X) { direction : output; function : "(A&B)"; } }
  cell (and2_4) { pin (A) { direction : input; } pin (B) { direction : input; }
                  pin (X) { direction : output; function : "(A&B)"; } }
  cell (or2_1) { pin (A) { direction : input; } pin (B) { direction : input; }
                 pin (X) { direction : output; function : "(A|B)"; } }
  cell (dff_1) { pin (CLK) { direction : input; } pin (D) { direction : input; }
                 pin (Q) { direction : output; function : "IQ"; } }
}
"""

# One net `n` of three flops behind driver u0, and an untouched net `m`.
_BEFORE = [
    "and2_1 u0 (.A(a), .B(b), .X(n));",
    "and2_1 u1 (.A(b), .B(a), .X(m));",
    "dff_1 ff0 (.CLK(clk), .D(n), .Q());",
    "dff_1 ff1 (.CLK(clk), .D(n), .Q());",
    "dff_1 ff2 (.CLK(clk), .D(n), .Q());",
    "dff_1 ff3 (.CLK(clk), .D(m), .Q());",
]
# The same design after repair: u0 is resized and two buffers split `n`.
_AFTER = [
    "and2_4 u0 (.A(a), .B(b), .X(n));",
    "and2_1 u1 (.A(b), .B(a), .X(m));",
    "buf_2 fanout1 (.A(n), .X(n1));",
    "buf_2 fanout2 (.A(n), .X(n2));",
    "dff_1 ff0 (.CLK(clk), .D(n1), .Q());",
    "dff_1 ff1 (.CLK(clk), .D(n1), .Q());",
    "dff_1 ff2 (.CLK(clk), .D(n2), .Q());",
    "dff_1 ff3 (.CLK(clk), .D(m), .Q());",
]


def _flat(tmp_path, name, lines, library):
    path = tmp_path / f"{name}.v"
    path.write_text(
        "module top (a, b, clk);\n input a;\n input b;\n input clk;\n"
        + "".join(f" {line}\n" for line in lines)
        + "endmodule\n"
    )
    return read_flat_netlist(path, library)


@pytest.fixture
def library(tmp_path):
    path = tmp_path / "tiny.lib"
    path.write_text(_LIBERTY)
    return Library([str(path)])


def _check(tmp_path, library, after, before=_BEFORE, violations=("u0/X",)):
    return check_repair(
        _flat(tmp_path, "before", before, library),
        _flat(tmp_path, "after", after, library),
        library,
        list(violations),
    )


def _edit(lines, old, new=None):
    """``lines`` with the one entry starting ``old`` replaced, or removed."""
    hit = [line for line in lines if line.startswith(old)]
    assert len(hit) == 1, old
    return [new if line == hit[0] else line for line in lines if new or line != hit[0]]


def test_buffered_net_and_resized_driver_pass(tmp_path, library):
    diff = _check(tmp_path, library, _AFTER)
    assert diff.summary["connectivity"] == {
        "status": "passed",
        "repaired_nets": 1,
        "inserted_buffers": 2,
        "sinks": 3,
        # 17 endpoints (11 instance pins, 3 ports) less the 4 on net `n`.
        "unchanged_endpoints": 13,
    }
    assert diff.summary["scope"] == {
        "status": "passed",
        "violating_nets": 1,
        "inserted_buffers": 2,
        "resized_drivers": 1,
    }
    assert diff.resizes == [{"instance": "u0", "from": "and2_1", "to": "and2_4"}]
    assert diff.sinks == ["ff0/D", "ff1/D", "ff2/D"]


def test_a_driver_resize_alone_passes(tmp_path, library):
    after = _edit(_BEFORE, "and2_1 u0", "and2_4 u0 (.A(a), .B(b), .X(n));")
    diff = _check(tmp_path, library, after)
    assert diff.summary["connectivity"]["repaired_nets"] == 1
    assert diff.summary["connectivity"]["inserted_buffers"] == 0
    assert diff.summary["scope"]["resized_drivers"] == 1
    assert diff.sinks == ["ff0/D", "ff1/D", "ff2/D"]


def test_a_clean_export_reports_nothing_changed(tmp_path, library):
    diff = _check(tmp_path, library, _BEFORE, violations=())
    assert diff.summary["scope"]["resized_drivers"] == 0
    assert diff.resizes == []


@pytest.mark.parametrize(
    ("after", "message"),
    [
        pytest.param(
            _edit(_AFTER, "dff_1 ff2"), "removed 1 instance", id="a-dropped-sink"
        ),
        pytest.param(
            _edit(_AFTER, "dff_1 ff2", "dff_1 ff2 (.CLK(clk), .D(m), .Q());"),
            "changed connections beyond inserting buffers",
            id="a-swapped-connection",
        ),
        pytest.param(
            _edit(_AFTER, "dff_1 ff2", "dff_1 ff2 (.CLK(clk), .Q());"),
            "changed connections beyond inserting buffers",
            id="a-disconnected-sink-pin",
        ),
        pytest.param(
            _edit(_AFTER, "and2_1 u1", "or2_1 u1 (.A(b), .B(a), .X(m));"),
            "changed 'u1' from and2_1 to or2_1",
            id="a-changed-gate-off-the-violating-net",
        ),
        pytest.param(
            _edit(_AFTER, "and2_4 u0", "or2_1 u0 (.A(a), .B(b), .X(n));"),
            "changed 'u0' from and2_1 to or2_1",
            id="a-changed-driver-function",
        ),
        pytest.param(
            _edit(_AFTER, "dff_1 ff0", "buf_1 ff0 (.A(n1), .X());"),
            "changed connections beyond inserting buffers",
            id="a-changed-sink-cell",
        ),
        pytest.param(
            [*_AFTER, "inv_1 extra (.A(n), .Y(n3));"],
            r"'extra' \(inv_1\), which is not a buffer",
            id="an-inserted-inverter",
        ),
        pytest.param(
            [*_AFTER, "buf_1 stray (.A(w1), .X(w2));"],
            "'stray' is connected to no original pin",
            id="a-floating-buffer",
        ),
        pytest.param(
            [
                "and2_4 u0 (.A(a), .B(b), .X(n));",
                "and2_1 u1 (.A(b), .B(a), .X(m));",
                "buf_2 fanout1 (.A(n), .X(n1));",
                "buf_2 fanout2 (.A(n), .X(n1));",
                *[f"dff_1 ff{i} (.CLK(clk), .D(n1), .Q());" for i in range(3)],
                "dff_1 ff3 (.CLK(clk), .D(m), .Q());",
            ],
            "not one tree below a single net",
            id="two-buffers-on-one-net",
        ),
    ],
)
def test_damaged_export_fails_the_matching_check(tmp_path, library, after, message):
    with pytest.raises(SynthesizeError, match=message):
        _check(tmp_path, library, after)


def test_driver_behind_its_buffers_fails(tmp_path, library):
    """The same pins on the same nets, with the buffer pointing at the driver."""
    after = [
        "and2_4 u0 (.A(a), .B(b), .X(n1));",
        "and2_1 u1 (.A(b), .B(a), .X(m));",
        "buf_2 fanout1 (.A(n), .X(n1));",
        *[f"dff_1 ff{i} (.CLK(clk), .D(n), .Q());" for i in range(3)],
        "dff_1 ff3 (.CLK(clk), .D(m), .Q());",
    ]
    with pytest.raises(SynthesizeError, match="not at the root of its inserted"):
        _check(tmp_path, library, after)


def test_buffers_on_a_net_no_violation_names_fail(tmp_path, library):
    with pytest.raises(SynthesizeError, match="which no violation names"):
        _check(tmp_path, library, _AFTER, violations=("u1/X",))


def test_a_resize_needs_the_violating_net_to_be_its_own(tmp_path, library):
    after = _edit(_BEFORE, "and2_1 u1", "and2_4 u1 (.A(b), .B(a), .X(m));")
    with pytest.raises(SynthesizeError, match="not a resize of a violating net"):
        _check(tmp_path, library, after)


def test_an_unknown_violating_pin_fails(tmp_path, library):
    with pytest.raises(SynthesizeError, match="'u9/X' is not in the original"):
        _check(tmp_path, library, _AFTER, violations=("u9/X",))


def test_hierarchical_export_is_refused(tmp_path, library):
    path = tmp_path / "two.v"
    path.write_text(
        "module a (x);\n input x;\nendmodule\nmodule b (y);\n input y;\nendmodule\n"
    )
    with pytest.raises(SynthesizeError, match="one flat module"):
        read_flat_netlist(path, library)


def test_violation_names_reads_the_report_rows(tmp_path):
    report = tmp_path / "rows.rpt"
    report.write_text(
        "max slew\n\nPin   Limit  Slew  Slack\n------\n"
        "u0/X                 1.50    8.19   -6.69 (VIOLATED)\n"
        "d\\[3\\]            1.50    1.20    0.30 (MET)\n"
        "\\ff_1/DE            1.50    8.19   -6.69 (VIOLATED)\n"
    )
    assert violation_names(report) == ["u0/X", "ff_1/DE"]
    report.write_text("not a row (VIOLATED)\n")
    with pytest.raises(SynthesizeError, match="cannot read electrical violation"):
        violation_names(report)


# --- deltas, determinism -----------------------------------------------------


def test_deltas_list_only_what_changed_and_keep_unconstrained_slack_null(
    tmp_path, library
):
    before = _flat(tmp_path, "b", _BEFORE, library)
    after = _flat(tmp_path, "a", _AFTER, library)
    old = {"preplacement__area_um2": 100.0, "preplacement__worst_arrival_ns": 5.0}
    new = {
        "preplacement__area_um2": 112.5,
        "preplacement__worst_arrival_ns": 0.6,
        "preplacement__setup_slack_ns": 9.5,
    }
    deltas = verify._deltas(before, after, [], old, new)
    assert deltas["instances"] == {
        "before": 6,
        "after": 8,
        "by_type": {
            "and2_1": {"before": 2, "after": 1},
            "and2_4": {"before": 0, "after": 1},
            "buf_2": {"before": 0, "after": 2},
        },
    }
    assert deltas["area_um2"] == {"before": 100.0, "after": 112.5, "delta": 12.5}
    assert deltas["timing"]["worst_arrival_ns"]["delta"] == -4.4
    # One side constrained, the other not: both are reported, no delta.
    assert deltas["timing"]["setup_slack_ns"] == {
        "before": None,
        "after": 9.5,
        "delta": None,
    }
    assert deltas["timing"]["hold_slack_ns"]["after"] is None


@pytest.mark.parametrize("bad_threads", [1, 2])
def test_an_export_that_differs_between_runs_fails(tmp_path, bad_threads):
    original, candidate = tmp_path / "mapped.v", tmp_path / "top_preplacement.pending.v"
    candidate.write_text("module top(); endmodule\n")
    seen = []

    def run_session(stage, netlist, *, repair_commands, threads):
        seen.append(threads)
        export = Path(repair_commands[0].removeprefix("set candidate "))
        export.write_text(
            "module other(); endmodule\n"
            if threads == bad_threads
            else candidate.read_text()
        )

    with pytest.raises(
        SynthesizeError, match=rf"not deterministic.*-threads {bad_threads}"
    ):
        verify._repeat_repairs(
            run_session,
            lambda export: [f"set candidate {export}"],
            original,
            candidate,
            top="top",
        )
    assert seen[-1] == bad_threads
    assert (tmp_path / f"top_preplacement.threads{bad_threads}.v").exists()  # kept


# --- the real tools ---------------------------------------------------------


def _session_for(tmp_path, views, clocks=({"port": "clk", "period_ns": 10.0},)):
    liberty, lefs = views
    return partial(
        preplacement._session,
        libraries=[liberty],
        lefs=list(lefs),
        top="top",
        clocks=list(clocks),
        repo_root=str(tmp_path),
    )


def test_analysis_reports_area_slack_and_sink_arrival(tmp_path, sky130_views):
    netlist = tmp_path / "top_synth.v"
    netlist.write_text(
        "module top (clk, d, q);\n input clk;\n input d;\n output q;\n"
        " wire n1;\n wire n2;\n"
        " sky130_fd_sc_hd__dfxtp_1 ff1 (.CLK(clk), .D(d), .Q(n1));\n"
        " sky130_fd_sc_hd__buf_1 b1 (.A(n1), .X(n2));\n"
        " sky130_fd_sc_hd__dfxtp_1 ff2 (.CLK(clk), .D(n2), .Q(q));\n"
        "endmodule\n"
    )
    sinks = tmp_path / "sinks.txt"
    sinks.write_text("ff2/D\n")
    metrics = verify._analyse(
        _session_for(tmp_path, sky130_views), "baseline", netlist, sinks
    )
    assert 40 < metrics["preplacement__area_um2"] < 50
    assert 9 < metrics["preplacement__setup_slack_ns"] < 10  # 10 ns clock
    assert 0 < metrics["preplacement__hold_slack_ns"] < 1
    assert 0 < metrics["preplacement__worst_arrival_ns"] < 1


def test_analysis_leaves_unconstrained_timing_out(tmp_path, sky130_views):
    """An unconstrained design reports infinity, which is not a slack."""
    netlist = tmp_path / "top_synth.v"
    netlist.write_text(_fixture_netlist(256))
    sinks = tmp_path / "sinks.txt"
    sinks.write_text("u_bank0/ff_0/DE\n")
    metrics = verify._analyse(
        _session_for(tmp_path, sky130_views), "baseline", netlist, sinks
    )
    assert "preplacement__worst_arrival_ns" in metrics
    assert not [key for key in metrics if key.endswith("_slack_ns")]


def test_verified_repair_reports_every_check(tmp_path, sky130_views):
    stage = _repair(tmp_path, sky130_views, 256)
    report = stage["verification"]
    assert report["connectivity"]["status"] == report["scope"]["status"] == "passed"
    assert report["connectivity"]["repaired_nets"] == 1
    assert report["connectivity"]["sinks"] == 256
    assert report["scope"]["violating_nets"] == 1
    assert report["scope"]["resized_drivers"] == 1
    assert report["equivalence"]["status"] == "equivalent"
    assert report["determinism"]["status"] == "identical"
    assert report["determinism"]["threads"] == [1, 2]
    published = tmp_path / "top_preplacement.v"
    assert verify._digest(published) == report["determinism"]["sha256"]
    deltas = report["deltas"]
    assert deltas["instances"]["after"] - deltas["instances"]["before"] == sum(
        row["after"] - row["before"] for row in deltas["instances"]["by_type"].values()
    )
    assert deltas["area_um2"]["delta"] > 0
    assert deltas["driver_resizes"] == [
        {
            "instance": "u_en",
            "from": "sky130_fd_sc_hd__and2_1",
            "to": "sky130_fd_sc_hd__and2_4",
        }
    ]
    arrival = deltas["timing"]["worst_arrival_ns"]
    assert arrival["after"] < arrival["before"]
    # The repeat runs leave no export beside the published one.
    assert not list(tmp_path.glob("*.threads*.v"))
    # `klt equiv` keeps its evidence apart from synthesis's own.
    assert (tmp_path / "preplacement_equiv" / ".klt" / "equiv").is_dir()


_DAMAGE = {
    "a-dropped-sink": (
        lambda text: re.sub(r"\n\s*\.DE\([^)]*\),", "", text, count=1),
        "changed connections beyond inserting buffers",
    ),
    "a-swapped-connection": (
        lambda text: re.sub(
            r"(\\u_bank0/ff_0\s+\(.*?\.DE\()[^)]*(\))",
            r"\1en_lo\2",
            text,
            count=1,
            flags=re.S,
        ),
        "changed connections beyond inserting buffers",
    ),
    "a-changed-gate": (
        lambda text: text.replace(
            "sky130_fd_sc_hd__and2_1 u_en_lo", "sky130_fd_sc_hd__or2_1 u_en_lo", 1
        ),
        "changed 'u_en_lo' from sky130_fd_sc_hd__and2_1 to sky130_fd_sc_hd__or2_1",
    ),
}


@pytest.mark.parametrize("damage", sorted(_DAMAGE))
def test_a_damaged_export_is_never_published(
    tmp_path, monkeypatch, sky130_views, damage
):
    edit, message = _DAMAGE[damage]
    real = _openroad_engine.run_openroad

    def run(script_path, metrics_path, **kwargs):
        result = real(script_path, metrics_path, **kwargs)
        script = Path(script_path)
        export = script.parent / "top_preplacement.pending.v"
        if script.stem == "preplacement_repair":
            damaged = edit(export.read_text())
            assert damaged != export.read_text()
            export.write_text(damaged)
        return result

    monkeypatch.setattr(_openroad_engine, "run_openroad", run)
    with pytest.raises(SynthesizeError, match=message):
        _repair(tmp_path, sky130_views, 256)
    assert not (tmp_path / "top_preplacement.v").exists()


@pytest.mark.skipif(shutil.which("yosys") is None, reason="requires Yosys")
def test_equivalence_rejects_a_changed_gate(tmp_path, sky130_views):
    """The proof is a backstop for what the structural checks cannot see."""

    def netlist(name, gate, *, buffered):
        path = tmp_path / name
        path.write_text(
            "module top (a, b, y);\n input a;\n input b;\n output y;\n"
            " wire n;\n wire n2;\n"
            f" sky130_fd_sc_hd__{gate} u (.A(a), .B(b), .X(n));\n"
            + (" sky130_fd_sc_hd__buf_2 f (.A(n), .X(n2));\n" if buffered else "")
            + f" sky130_fd_sc_hd__buf_1 ub (.A({'n2' if buffered else 'n'}), .X(y));\n"
            "endmodule\n"
        )
        return path

    mapped = netlist("top_synth.v", "and2_1", buffered=False)
    resized = netlist("resized.v", "and2_4", buffered=True)
    changed = netlist("changed.v", "or2_1", buffered=False)
    liberty = sky130_views[0]
    proof = verify._prove_equivalent(
        mapped,
        resized,
        top="top",
        liberty_path=liberty,
        macro_inputs=[],
        timeout_s=None,
    )
    assert proof["status"] == "equivalent"
    with pytest.raises(SynthesizeError, match="NOT equivalent"):
        verify._prove_equivalent(
            mapped,
            changed,
            top="top",
            liberty_path=liberty,
            macro_inputs=[],
            timeout_s=None,
        )
