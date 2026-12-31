"""Pre-placement repair of a netlist with ``#(...)`` overrides (#11877).

OpenROAD cannot parse the overrides, so its sessions read a copy without them
and each netlist it exports gets them back before anything publishes it. CI has
no OpenROAD: the flow tests here stand in a recording engine for it, and the
live tests at the end skip without the real tools and the Sky130 PDK.
"""

# ruff: noqa: F401, F811  (imported pytest fixture is used as a test argument)

import hashlib
import json
from pathlib import Path

import pytest

from klayout_tools import _openroad_engine, post_route_sta, synthesize
from klayout_tools import synthesize_preplacement as preplacement
from klayout_tools import synthesize_preplacement_verify as verify
from klayout_tools.openroad_verilog import (
    parameter_override_blocks,
    restore_parameter_overrides,
    strip_parameter_overrides,
)
from klayout_tools.synthesize_abc_stages import SynthesizeError
from klayout_tools.synthesize_preplacement_names import flat_parameter_overrides
from klayout_tools.synthesize_preplacement_netlist import Library, read_flat_netlist
from test_synthesize_preplacement import sky130_views
from test_synthesize_preplacement_hierarchy import _MACRO_LEF

# One macro with a different value on each instance: at the top, and inside a
# submodule that is itself instantiated twice. `unused` is outside the design.
_MAPPED = """module bank(d, q);
  input d;
  output q;
  ram #(
    .P(-32'sd7),
    .S("a) ;#(b")
  ) u_ram (
    .D(d),
    .Q(q)
  );
endmodule

module top(d, q);
  input [2:0] d;
  output [2:0] q;
  ram #(
    .P(32'sd4)
  ) u0 (
    .D(d[0]),
    .Q(q[0])
  );
  bank u_a (
    .d(d[1]),
    .q(q[1])
  );
  bank \\g[1].u_b  (
    .d(d[2]),
    .q(q[2])
  );
endmodule

module unused(d, q);
  input d;
  output q;
  ram #(.P(1)) u_ram (.D(d), .Q(q));
endmodule
"""

_TOP_BLOCK = "#(\n    .P(32'sd4)\n  )"
_BANK_BLOCK = '#(\n    .P(-32\'sd7),\n    .S("a) ;#(b")\n  )'
_OVERRIDES = {
    "u0": ("ram", _TOP_BLOCK),
    "u_a/u_ram": ("ram", _BANK_BLOCK),
    "g[1].u_b/u_ram": ("ram", _BANK_BLOCK),
}

# OpenROAD's flat export of the same design: no overrides.
_EXPORT = """module top (d,
    q);
 input [2:0] d;
 output [2:0] q;

 ram u0 (.D(d[0]),
    .Q(q[0]));
 ram \\u_a/u_ram  (.D(d[1]),
    .Q(q[1]));
 ram \\g[1].u_b/u_ram  (.D(d[2]),
    .Q(q[2]));
endmodule
"""


def _write(path, text):
    path.write_text(text)
    return path


def _placed(path):
    """``{instance: (cell, block)}`` of a flat netlist on disk."""
    blocks = parameter_override_blocks(path.read_text())
    return {instance: value for (_, instance), value in blocks.items()}


def test_each_instance_of_the_hierarchy_gets_its_own_override(tmp_path):
    mapped = _write(tmp_path / "top_synth.v", _MAPPED)

    assert flat_parameter_overrides(mapped, "top") == _OVERRIDES


def test_a_netlist_without_overrides_is_not_parsed(tmp_path):
    # A statement the hierarchy reader rejects: it must not be reached.
    mapped = _write(tmp_path / "top_synth.v", "module top(); specify endmodule\n")

    assert flat_parameter_overrides(mapped, "top") == {}


@pytest.mark.parametrize(
    ("name", "text", "message"),
    [
        ("top", None, "cannot read netlist"),
        ("other", _MAPPED, "no module 'other'"),
        (
            "top",
            # The override scan finds one in a module the reader calls otherwise.
            "module top(); ram #(1) u0 (); endmodule\n"
            "module /*x*/ top2(); ram #(1) u1 (); endmodule\n",
            "instance 'u1' in module",
        ),
    ],
)
def test_an_override_that_cannot_be_tied_to_an_instance_fails(
    tmp_path, monkeypatch, name, text, message
):
    mapped = tmp_path / "top_synth.v"
    if text is not None:
        mapped.write_text(text)
    if "top2" in (text or ""):
        monkeypatch.setattr(
            "klayout_tools.synthesize_preplacement_names.parameter_override_blocks",
            lambda _: {("elsewhere", "u1"): ("ram", "#(1)")},
        )

    with pytest.raises(SynthesizeError, match=message):
        flat_parameter_overrides(mapped, name)


def test_restoring_undoes_stripping(tmp_path):
    export = _write(tmp_path / "export.v", _EXPORT)

    restore_parameter_overrides(str(export), _OVERRIDES, error_cls=ValueError)

    assert _placed(export) == _OVERRIDES
    stripped, _ = strip_parameter_overrides(export.read_text())
    assert stripped.split() == _EXPORT.split()


def test_nothing_is_read_or_written_without_overrides(tmp_path):
    restore_parameter_overrides(str(tmp_path / "absent.v"), {}, error_cls=ValueError)

    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    ("export", "count"),
    [
        (_EXPORT.replace("ram u0", "ram u9"), 0),
        (_EXPORT.replace("ram u0", "other u0"), 0),
        (_EXPORT.replace("endmodule", " ram u0 ();\nendmodule"), 2),
    ],
    ids=["missing", "another-cell", "twice"],
)
def test_an_override_that_cannot_be_placed_fails(tmp_path, export, count):
    path = _write(tmp_path / "export.v", export)

    with pytest.raises(ValueError, match=rf"'u0' \(ram\).* has {count} such"):
        restore_parameter_overrides(str(path), _OVERRIDES, error_cls=ValueError)

    assert path.read_text() == export


def test_an_unreadable_export_fails(tmp_path):
    with pytest.raises(ValueError, match="could not restore parameter overrides"):
        restore_parameter_overrides(str(tmp_path), _OVERRIDES, error_cls=ValueError)


def test_the_structural_reader_ignores_overrides(tmp_path):
    plain = _write(tmp_path / "plain.v", _EXPORT)
    restored = _write(tmp_path / "restored.v", _EXPORT)
    restore_parameter_overrides(str(restored), _OVERRIDES, error_cls=ValueError)

    assert read_flat_netlist(restored, Library([])) == read_flat_netlist(
        plain, Library([])
    )


# --- the stage, with a recording engine ------------------------------------- #


def _word(lines, command):
    """The path ``command`` names in a session script; the temporary paths
    here need no Tcl escapes."""
    return next((x.removeprefix(command) for x in lines if x.startswith(command)), None)


def _stub_engine(monkeypatch, export, *, violating=True):
    """Stand in for OpenROAD; return ``[(stage, netlist text it read)]``."""
    read = []

    def run(script_path, metrics_path, **kwargs):
        script = Path(script_path)
        lines = script.read_text().splitlines()
        netlist = _word(lines, "read_verilog ")
        stage = script.stem.removeprefix("preplacement_")
        read.append((stage, Path(netlist).read_text()))
        if violating and stage == "repair":
            script.with_suffix(".rpt").write_text("u0/Q 1.0 2.0 -1.0 (VIOLATED)\n")
        else:
            script.with_suffix(".rpt").write_text("")
        candidate = _word(lines, "set candidate ")
        if candidate and violating:
            Path(candidate).write_text(export)
        return _openroad_engine.OpenRoadResult(0, "", "", {})

    monkeypatch.setattr(_openroad_engine, "run_openroad", run)
    return read


def _repair(mapped):
    return preplacement.repair_fields(
        {"enabled": True},
        netlist_path=str(mapped),
        hdl_toplevel="top",
        liberty_path="cells.lib",
        lefs=(),
        clocks=[],
        macros=[],
        macro_inputs=[],
        dont_use=(),
        repo_root=None,
    )["preplacement_repair"]


def _record_verification(monkeypatch):
    """Skip flattening and the checks; return what they were given."""
    seen = {}

    def checked(**kwargs):
        seen.update(kwargs, published=kwargs["candidate"].read_text())
        return {}

    monkeypatch.setattr(preplacement, "prepare_repair_input", lambda path, top: path)
    monkeypatch.setattr(preplacement, "verify_repair", checked)
    return seen


def test_openroad_reads_copies_and_the_publication_keeps_the_values(
    tmp_path, monkeypatch
):
    mapped = _write(tmp_path / "top_synth.v", _MAPPED)
    read = _stub_engine(monkeypatch, _EXPORT)
    seen = _record_verification(monkeypatch)

    stage = _repair(mapped)

    assert stage["status"] == "repaired"
    assert [name for name, _ in read] == ["repair", "reload"]
    assert all(not parameter_override_blocks(text) for _, text in read)
    published = tmp_path / "top_preplacement.v"
    assert _placed(published) == _OVERRIDES
    # The checks see the very bytes that are published.
    assert published.read_text() == seen["published"]
    assert seen["overrides"] == _OVERRIDES
    assert mapped.read_text() == _MAPPED


def test_a_skipped_stage_reads_a_copy_and_publishes_nothing(tmp_path, monkeypatch):
    mapped = _write(tmp_path / "top_synth.v", _MAPPED)
    read = _stub_engine(monkeypatch, _EXPORT, violating=False)
    _record_verification(monkeypatch)

    assert _repair(mapped)["status"] == "skipped"
    assert not parameter_override_blocks(read[0][1])
    assert not (tmp_path / "top_preplacement.v").exists()


def test_a_netlist_without_overrides_is_read_and_published_unchanged(
    tmp_path, monkeypatch
):
    mapped = _write(tmp_path / "top_synth.v", _EXPORT)
    read = _stub_engine(monkeypatch, _EXPORT)
    _record_verification(monkeypatch)

    _repair(mapped)

    assert (tmp_path / "top_preplacement.v").read_text() == _EXPORT
    script = (tmp_path / "preplacement_repair.tcl").read_text()
    assert f"read_verilog {mapped}\n" in script
    assert read[0][1] == _EXPORT
    assert not list(tmp_path.glob("*.engine.v"))


def test_an_override_the_export_cannot_take_publishes_nothing(tmp_path, monkeypatch):
    mapped = _write(tmp_path / "top_synth.v", _MAPPED)
    _stub_engine(monkeypatch, _EXPORT.replace("ram u0", "ram u9"))
    _record_verification(monkeypatch)

    with pytest.raises(SynthesizeError, match="cannot restore .* 'u0'"):
        _repair(mapped)

    assert not (tmp_path / "top_preplacement.v").exists()


def test_repeat_runs_are_compared_and_hashed_with_the_values(tmp_path):
    candidate = _write(tmp_path / "top_preplacement.pending.v", _EXPORT)
    restore_parameter_overrides(str(candidate), _OVERRIDES, error_cls=ValueError)

    def run_session(stage, netlist, *, repair_commands, threads):
        Path(repair_commands[0]).write_text(_EXPORT)

    record = verify._repeat_repairs(
        run_session,
        lambda export: [str(export)],
        tmp_path / "mapped.v",
        candidate,
        top="top",
        overrides=_OVERRIDES,
    )

    assert record["sha256"] == hashlib.sha256(candidate.read_bytes()).hexdigest()


# --- the real tools --------------------------------------------------------- #

_RAM = """(* blackbox *)
module ram #(parameter P = 1) (input D, output Q);
endmodule
"""

# `bank` is parameterised too, so the two instances of it carry different
# values of the macro's parameter. `_LOAD` is what makes a net need repair.
_RTL = """
module top(input clk, input rst_n, input [127:0] d, output [127:0] q,
           output [2:0] m);
  ram #(.P(4)) u0(.D(d[0]), .Q(m[0]));
  bank #(.K(5)) u_a(.clk(clk), .rst_n(rst_n), .d(d[63:0]), .q(q[63:0]),
                    .m(m[1]));
  bank #(.K(-7)) u_b(.clk(clk), .rst_n(rst_n), .d(d[127:64]), .q(q[127:64]),
                     .m(m[2]));
endmodule
module bank #(parameter K = 0) (input clk, input rst_n, input [63:0] d,
                                output reg [63:0] q, output m);
  _LOAD
  ram #(.P(K)) u_ram(.D(d[1]), .Q(m));
endmodule
"""
_NEEDS_REPAIR = """reg r0, rsync_n;
  always @(posedge clk or negedge rst_n)
    if (!rst_n) {rsync_n, r0} <= 0; else {rsync_n, r0} <= {r0, 1'b1};
  always @(posedge clk or negedge rsync_n)
    if (!rsync_n) q <= 0; else q <= d ^ {q[0], q[63:1]};"""
_CLEAN = "always @(posedge clk) q <= d;"


def _synthesize(directory, load):
    (directory / "d.v").write_text(_RTL.replace("_LOAD", load))
    (directory / "ram.v").write_text(_RAM)
    (directory / "ram.lef").write_text(_MACRO_LEF.replace("hard_macro", "ram"))
    path = directory / "request.json"
    path.write_text(
        json.dumps(
            {
                "sources": ["d.v"],
                "hdl_toplevel": "top",
                "pdk": {"name": "sky130A", "cell_library": "sky130_fd_sc_hd"},
                "constraints": {"clocks": [{"port": "clk", "period_ns": 20}]},
                "preplacement_repair": {"enabled": True, "structural_fallback": True},
                "macros": [{"lef": "ram.lef", "verilog_blackbox": "ram.v"}],
            }
        )
    )
    response = synthesize.run_synthesize(str(path))
    (run,) = directory.glob(".klt/synthesize/run-*")
    return response["preplacement_repair"], run


def _values(netlist, top="top"):
    """``{flat instance: parameter value text}`` below ``top``."""
    return {
        name: " ".join(block.split())
        for name, (_, block) in flat_parameter_overrides(netlist, top).items()
    }


def test_live_repair_publishes_every_instance_value(tmp_path, sky130_views):
    stage, run = _synthesize(tmp_path, _NEEDS_REPAIR)

    assert stage["status"] == "repaired"
    published = run / "top_preplacement.v"
    values = _values(published)
    assert values == _values(run / "top_synth.v")
    assert values == {
        "u0": "#( .P(32'sd4) )",
        "u_a/u_ram": "#( .P(32'sd5) )",
        "u_b/u_ram": "#( .P(-32'sd7) )",
    }
    determinism = stage["verification"]["determinism"]
    assert determinism["sha256"] == hashlib.sha256(published.read_bytes()).hexdigest()

    # `klt sta` takes the publication as it is.
    (tmp_path / "sta.json").write_text(
        json.dumps(
            {
                "verilog": str(published),
                "hdl_toplevel": "top",
                "pdk": {"cell_library": "sky130_fd_sc_hd"},
                "constraints": {"clocks": [{"port": "clk", "period_ns": 20}]},
                "macros": [{"lef": "ram.lef"}],
            }
        )
    )
    report = post_route_sta.run_sta(str(tmp_path / "sta.json"), pdk_variant="sky130A")
    assert len(report["engine_netlist"]["removed_parameter_overrides"]) == 3


def test_live_skipped_stage_accepts_overrides(tmp_path, sky130_views):
    stage, run = _synthesize(tmp_path, _CLEAN)

    assert stage["status"] == "skipped"
    assert len(_values(run / "top_synth.v")) == 3
    assert not (run / "top_preplacement.v").exists()
