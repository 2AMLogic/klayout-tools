"""Every driver must survive a repair export's assignments (#11770).

Pins and ports can keep their net while a reversed assignment cuts a driver
off. The publication tests run the real Yosys reference writer and macro
declaration reader; only the OpenROAD sessions and the proof are stubbed.
"""

import shutil

import pytest

from klayout_tools import synthesize_preplacement as preplacement
from klayout_tools import synthesize_preplacement_verify as verify
from klayout_tools.macros import blackbox_verilog_text
from klayout_tools.synthesize_abc_stages import SynthesizeError
from klayout_tools.synthesize_preplacement_netlist import (
    Library,
    check_repair,
    read_flat_netlist,
)
from test_synthesize_preplacement_verify import _AFTER, _BEFORE, _LIBERTY

_ANSI = "(* blackbox *)\nmodule rom (input D, output Q);\nendmodule\n"


def _declaration(source):
    """A caller's blackbox, or the stub synthesis generates from a LEF."""
    if source == "verilog_blackbox":
        return _ANSI
    pins = [{"name": "D", "direction": "INPUT"}, {"name": "Q", "direction": "OUTPUT"}]
    return blackbox_verilog_text({"cell": "rom", "lef": "rom.lef", "pins": pins})


def _design(macro_assign, pad_assign, cells):
    return (
        "module top (a, b, clk, s, pad, y, z);\n input a;\n input b;\n"
        " input clk;\n input signed s;\n inout pad;\n output y;\n output z;\n"
        " wire q;\n wire d;\n wire m;\n wire n;\n wire n1;\n wire n2;\n"
        " rom mem (.D(s), .Q(q));\n"
        " and2_1 drv (.A(a), .B(b), .X(d));\n"
        f" {macro_assign}\n {pad_assign}\n assign y = pad;\n"
        + "".join(f" {line}\n" for line in cells)
        + "endmodule\n"
    )


@pytest.mark.skipif(shutil.which("yosys") is None, reason="requires Yosys")
@pytest.mark.parametrize("source", ["verilog_blackbox", "lef"])
@pytest.mark.parametrize(
    ("damage", "message"),
    [
        pytest.param({}, None, id="intact"),
        pytest.param(
            {"macro": "assign q = z;"},
            "left 'z' undriven by 'mem/Q'",
            id="macro-output-reversed",
        ),
        pytest.param(
            {"pad": "assign d = pad;"},
            "left 'pad' undriven by 'drv/X'",
            id="inout-reversed",
        ),
    ],
)
def test_publication_keeps_every_driver(tmp_path, monkeypatch, source, damage, message):
    liberty = tmp_path / "cells.lib"
    liberty.write_text(_LIBERTY)
    declaration = tmp_path / "rom_blackbox.v"
    declaration.write_text(_declaration(source))
    mapped = tmp_path / "top_synth.v"
    mapped.write_text(_design("assign z = q;", "assign pad = d;", _BEFORE))
    after = _design(
        damage.get("macro", "assign z = q;"),
        damage.get("pad", "assign pad = d;"),
        _AFTER,
    )
    candidate = tmp_path / "top_preplacement.pending.v"
    published = tmp_path / "top_preplacement.v"
    proof = {
        "status": "equivalent",
        "engine": "stub",
        "engine_version": "0",
        "timeout_s": 1.0,
        "elapsed_s": 0.0,
        "artifacts": {},
    }
    monkeypatch.setattr(verify, "run_equiv", lambda *args, **kwargs: proof)

    def session(stage, netlist, **kwargs):
        if stage == "repair":
            candidate.write_text(after)
            row = "u0/X 1 2 -1 (VIOLATED)"
            verify.session_files(tmp_path, stage)[1].write_text(row)
            return row
        if stage.startswith("threads"):
            (tmp_path / f"top_preplacement.{stage}.v").write_text(after)
        elif stage in ("baseline", "candidate"):
            verify.session_files(tmp_path, stage)[2].write_text("{}")
        return None

    monkeypatch.setattr(preplacement, "_session", session)

    def repair():
        return preplacement.repair_fields(
            {"enabled": True},
            netlist_path=str(mapped),
            hdl_toplevel="top",
            liberty_path=str(liberty),
            lefs=(),
            clocks=[],
            macros=[],
            macro_inputs=[{"cell": "rom", "source": source, "path": str(declaration)}],
            dont_use=(),
            repo_root=str(tmp_path),
        )["preplacement_repair"]

    if message is None:
        assert repair()["status"] == "repaired"
        assert published.read_text() == after
    else:
        with pytest.raises(SynthesizeError, match=message):
            repair()
        assert not published.exists()


@pytest.mark.skipif(shutil.which("yosys") is None, reason="requires Yosys")
def test_the_reference_reader_accepts_signed_ports(tmp_path):
    source = tmp_path / "top_synth.v"
    source.write_text(
        "module top (s, v, y);\n input signed s;\n input signed [1:0] v;\n"
        " output signed [1:0] y;\n assign y = v;\nendmodule\n"
    )
    reference = verify._write_flat_netlist(
        source, "top", "original", "splitnets -ports"
    )

    flat = read_flat_netlist(reference, Library([]))

    assert "input signed s;" in reference.read_text()
    assert flat.directions["s"] == "input"
    assert flat.ports["y[1]"] == "v[1]"


def _netlists(tmp_path, library, before, after):
    result = []
    for name, body in (("before", before), ("after", after)):
        path = tmp_path / f"{name}.v"
        path.write_text(f"module top (pad, y);\n inout pad;\n output y;\n {body}\n")
        result.append(read_flat_netlist(path, library))
    return result


@pytest.fixture
def liberty(tmp_path):
    path = tmp_path / "tiny.lib"
    path.write_text(_LIBERTY)
    return str(path)


def test_an_export_may_name_the_cell_output_after_the_pad(tmp_path, liberty):
    """Merging the two names only widens what the pad's loads can see."""
    library = Library([liberty])
    before, after = _netlists(
        tmp_path,
        library,
        "wire n; inv_1 u (.A(y), .Y(n)); assign pad = n; endmodule",
        "inv_1 u (.A(y), .Y(pad)); endmodule",
    )
    # `y` itself has no driver on either side: only the wiring is compared.
    check_repair(before, after, library, [])


@pytest.mark.parametrize(
    ("port", "pin"),
    [
        pytest.param("Q", "q[0]", id="scalar"),
        pytest.param("Q", "{q[1], q[0]}", id="bus"),
    ],
)
def test_a_declared_macro_output_can_drive_a_buffer_tree(tmp_path, liberty, port, pin):
    library = Library([liberty], {"rom": {port: "output"}})
    netlists = []
    for name, body in (
        ("before", "assign y = q[0];"),
        ("after", "buf_1 b (.A(q[0]), .X(y));"),
    ):
        path = tmp_path / f"{name}.v"
        path.write_text(
            f"module top (y);\n output y;\n wire [1:0] q;\n rom mem (.Q({pin}));\n"
            f" {body}\nendmodule\n"
        )
        netlists.append(read_flat_netlist(path, library))

    violator = "mem/Q#1" if "{" in pin else "mem/Q"
    # A two-bit connection lists the MSB first, so bit 0 is its second member.
    diff = check_repair(*netlists, library, [violator])

    assert diff.summary["connectivity"]["inserted_buffers"] == 1
