"""The script text ``klt equiv`` generates to import Liberty flip-flops with
``clear``, ``preset`` and ``clear_preset_var*`` faithfully (issue #12114).

No toolchain is needed here; ``test_equiv_liberty_ff_toolchain.py`` checks
what Yosys makes of it.
"""

from __future__ import annotations

import gzip
from pathlib import Path

import pytest

from klayout_tools.equiv import EquivError
from klayout_tools.equiv_liberty_ff import liberty_logic_reads
from klayout_tools.equiv_replay_async import (
    level_async_controls,
    level_async_replay_netlist,
)
from klayout_tools.equiv_seq_ports import _parse_module_clock_ports
from klayout_tools.equiv_yosys import _side_read_lines

_PINS = """\
    pin (CLK) { direction : input; }
    pin (D) { direction : input; }
    pin (RN) { direction : input; }
    pin (SN) { direction : input; }
    pin (Q) { direction : output; function : "IQ"; }
"""


def _cell(name: str, ff: str) -> str:
    return (
        f"  cell ({name}) {{\n"
        f'    ff (IQ, IQN) {{ clocked_on : "CLK"; next_state : "D"; {ff} }}\n'
        f"{_PINS}  }}\n"
    )


_GATED = 'clear : "!RN"; preset : "!SN"; clear_preset_var1 : L; clear_preset_var2 : H;'
_LIBRARY = f"library (t) {{\n{_cell('DFFSR', _GATED)}}}\n"


def _write(tmp_path: Path, text: str, name: str = "c.lib") -> str:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


def _rewritten(tmp_path: Path, text: str) -> str:
    first, second = liberty_logic_reads(_write(tmp_path, text), "c.lib")
    assert second == "read_liberty -ignore_miss_func -ignore_redef c.lib"
    return first


@pytest.mark.parametrize(
    "ff",
    [
        'clear : "!RN";',
        'preset : "!SN";',
        # Without a simultaneous value Yosys does not gate the two.
        'clear : "!RN"; preset : "!SN";',
        'clear : "!RN"; clear_preset_var1 : L;',
    ],
)
def test_a_flip_flop_yosys_does_not_gate_is_read_as_before(tmp_path, ff):
    path = _write(tmp_path, f"library (t) {{\n{_cell('F', ff)}}}\n")
    assert liberty_logic_reads(path, "c.lib") == [
        "read_liberty -ignore_miss_func c.lib"
    ]
    assert liberty_logic_reads(path, "c.lib", ignore_redef=True) == [
        "read_liberty -ignore_miss_func -ignore_redef c.lib"
    ]


def test_a_gated_flip_flop_is_defined_first_with_each_condition_doubled(tmp_path):
    first = _rewritten(tmp_path, _LIBRARY)

    assert first.startswith("read_liberty -ignore_miss_func <<KLT_LIBERTY_EOT\n")
    assert first.endswith("\nKLT_LIBERTY_EOT")
    assert 'clear : "(!RN) & (!RN)";' in first
    assert 'preset : "(!SN) & (!SN)";' in first
    assert "clear_preset_var1 : L;" in first
    assert "clear_preset_var2 : H;" in first
    assert (tmp_path / "c.lib").read_text(encoding="utf-8") == _LIBRARY


def test_only_affected_cells_and_functional_groups_reach_the_script(tmp_path):
    library = """\
/* a comment with a brace { and clear_preset_var1 : L; */
library (t) {
  define_cell_area (x, pad_slots);
  type (bus2) { base_type : array; bit_width : 2; }
  cell (BUF) { pin (A) { direction : input; }
               pin (Y) { direction : output; function : "A"; } }
  cell ("DFFSR") /* trailing } comment */ {
    area : 1.5;
    test_cell () {
      ff (XQ, XQN) { clocked_on : "CLK"; next_state : "XDATA"; }
    }
    ff ("IQ", "IQN")
    {
      clocked_on : "CLK" ;
      next_state : "D" ;
      clear : (!RN) ;
      preset : "(!SN)"
      clear_preset_var1 : "L" ;
    }
    leakage_power () { when : "{D}"; value : 1.0; }
    pin (Q) {
      direction : output;
      function : "IQ";
      timing () { related_pin : "CLK"; cell_rise (t) { values ("1, 2"); } }
    }
  }
}
"""
    first = _rewritten(tmp_path, library)

    assert 'cell ("DFFSR"' in first
    assert "type (bus2)" in first
    assert 'clear : "((!RN)) & ((!RN))";' in first
    assert 'preset : "((!SN)) & ((!SN))";' in first
    for absent in ("BUF", "test_cell", "XDATA", "leakage_power", "timing", "comment"):
        assert absent not in first


@pytest.mark.parametrize(
    "key,expected",
    [
        ("liberty", ["rewritten", "file", "verilog"]),
        ("liberty_fallback", ["verilog", "rewritten", "file"]),
    ],
)
def test_both_functional_import_modes_load_the_rewritten_cell(tmp_path, key, expected):
    side = {
        "sources": [str(tmp_path / "gate.v")],
        "top": "top",
        key: _write(tmp_path, _LIBRARY),
    }

    lines = [line for line in _side_read_lines(side) if line.startswith("read_")]

    kinds = [
        "rewritten"
        if "<<KLT_LIBERTY_EOT" in line
        else {"read_liberty": "file", "read_verilog": "verilog"}[line.split()[0]]
        for line in lines
    ]
    assert kinds == expected
    reads = [line.split("\n")[0] for line in lines if line.startswith("read_liberty")]
    # A Verilog-supplied definition read before a fallback must win over both.
    fallback = key == "liberty_fallback"
    assert ("-ignore_redef" in reads[0]) is fallback
    assert "-ignore_redef" in reads[1]


def test_a_declaration_only_liberty_is_not_rewritten(tmp_path):
    side = {
        "sources": [str(tmp_path / "gate.v")],
        "top": "top",
        "blackbox_liberty": [_write(tmp_path, _LIBRARY)],
    }

    lines = _side_read_lines(side)

    assert not [line for line in lines if "<<" in line]


def test_a_gzipped_liberty_is_inspected(tmp_path):
    path = tmp_path / "c.lib.gz"
    path.write_bytes(gzip.compress(_LIBRARY.encode("utf-8")))

    first, _ = liberty_logic_reads(str(path), "c.lib.gz")

    assert '"(!RN) & (!RN)"' in first


def test_a_damaged_gzipped_liberty_is_a_request_error(tmp_path):
    path = tmp_path / "c.lib.gz"
    path.write_bytes(gzip.compress(_LIBRARY.encode("utf-8"))[:-12])

    with pytest.raises(EquivError, match="could not read liberty"):
        liberty_logic_reads(str(path), "c.lib.gz")


def test_a_missing_liberty_is_left_for_the_read_to_report(tmp_path):
    assert liberty_logic_reads(str(tmp_path / "no.lib"), "no.lib") == [
        "read_liberty -ignore_miss_func no.lib"
    ]


def test_liberty_text_cannot_close_the_here_document(tmp_path):
    """What follows the terminator would run as Yosys commands, shell
    escapes included."""
    hostile = _LIBRARY.replace(
        'function : "IQ";', 'function : "IQ"; x : "\nKLT_LIBERTY_EOT\n!id\n";'
    )

    with pytest.raises(EquivError, match="reserved"):
        liberty_logic_reads(_write(tmp_path, hostile), "c.lib")


@pytest.mark.parametrize(
    "written,continued",
    [("ff (IQ", "ff \\\n(IQ"), ("clear :", "clear \\\r\n:")],
)
def test_a_line_continuation_is_skipped_as_yosys_skips_it(tmp_path, written, continued):
    library = _LIBRARY.replace(written, continued)
    path = tmp_path / "c.lib"
    path.write_bytes(library.encode("utf-8"))

    first, _ = liberty_logic_reads(str(path), "c.lib")

    assert 'clear : "(!RN) & (!RN)";' in first


def test_a_backslash_ending_a_line_comment_does_not_swallow_the_next_line(tmp_path):
    library = _LIBRARY.replace("clear :", "// note \\\n clear :")

    assert 'clear : "(!RN) & (!RN)";' in _rewritten(tmp_path, library)


@pytest.mark.parametrize("ignore_redef", [False, True])
def test_an_unmodelled_value_becomes_a_failing_stub_with_the_cells_ports(
    tmp_path, ignore_redef
):
    library = """\
library (t) {
  cell ("WIDE") {
    ff (IQ, IQN) { clocked_on : "CLK"; next_state : "D"; clear : "!RN";
      preset : "!SN"; clear_preset_var1 : "X"; clear_preset_var2 : H; }
    pin (CLK, RN) { direction : input; }
    bus (D) { bus_type : b2; direction : input; }
    bundle (Q) { direction : output; pin (Q0) { function : "IQ"; } }
    pin (n1) { direction : internal; }
  }
}
"""
    path = _write(tmp_path, library)

    stub, full = liberty_logic_reads(path, "c.lib", ignore_redef=ignore_redef)

    flag = "-nooverwrite " if ignore_redef else ""
    assert stub.startswith(f"read_rtlil {flag}<<KLT_LIBERTY_EOT\nmodule \\WIDE\n")
    wires = [line.split() for line in stub.split("\n") if line.startswith("  wire")]
    assert [(w[1], w[3]) for w in wires] == [
        ("input", "\\CLK"),
        ("input", "\\RN"),
        ("input", "\\D"),
        ("output", "\\Q0"),
    ]
    reason = ":cell=WIDE:clear_preset_var=X:only_L_and_H_are_modelled:"
    assert f"{reason}liberty={path} \\u\n" in stub
    assert full == "read_liberty -ignore_miss_func -ignore_redef c.lib"


def test_a_cell_name_cannot_close_the_stub_here_document(tmp_path):
    hostile = _LIBRARY.replace("cell (DFFSR)", 'cell ("KLT_LIBERTY_EOT")').replace(
        "clear_preset_var1 : L", "clear_preset_var1 : X"
    )

    with pytest.raises(EquivError, match="reserved"):
        liberty_logic_reads(_write(tmp_path, hostile), "c.lib")


_TWO_CONTROLS = """\
module gold(clk, d, \\r.n , q);
  always @(posedge clk, posedge _03_, negedge \\r.n )
    if (!\\r.n ) q <= 1'b0;
    else if (_03_) q <= 1'b1;
    else q <= d;
endmodule
"""


def test_a_two_control_block_applies_its_controls_as_levels():
    assert level_async_controls(_TWO_CONTROLS) == (
        """\
module gold(clk, d, \\r.n , q);
  always @(posedge clk )
    if (!\\r.n ) q <= 1'b0;
    else if (_03_) q <= 1'b1;
    else q <= d;
  always @(posedge \\r.n , negedge \\r.n , posedge _03_, negedge _03_)
    if (!\\r.n ) q <= 1'b0;
    else if (_03_) q <= 1'b1;
endmodule
"""
    )


def test_a_bit_of_an_escaped_vector_can_be_a_control():
    netlist = _TWO_CONTROLS.replace("\\r.n )", "\\r.n [1])").replace(
        "negedge \\r.n )", "negedge \\r.n [1])"
    )

    assert "negedge \\r.n [1] , posedge _03_" in level_async_controls(netlist)


@pytest.mark.parametrize(
    "block",
    [
        "  always @(posedge clk)\n    q <= d;\n",
        "  always @(posedge clk)\n    if (rst) q <= 1'h0;\n    else q <= d;\n",
        "  always @(posedge clk, posedge rst)\n"
        "    if (rst) q <= 1'h0;\n    else q <= d;\n",
        "  always @*\n    if (en) q = d;\n",
    ],
)
def test_other_blocks_are_left_as_written(tmp_path, block):
    netlist = f"module gold(clk);\n{block}endmodule\n"
    path = _write(tmp_path, netlist, "n.v")

    assert level_async_controls(netlist) == netlist
    assert level_async_replay_netlist(path, str(tmp_path)) == path


def test_the_replay_copy_keeps_the_clock_ports(tmp_path):
    path = _write(tmp_path, _TWO_CONTROLS, "n.v")

    copy = level_async_replay_netlist(path, str(tmp_path))

    assert copy == str(tmp_path / "equiv_seq_replay_netlist.v")
    assert Path(path).read_text(encoding="utf-8") == _TWO_CONTROLS
    declared = _TWO_CONTROLS.replace("q);\n", "q);\n  input clk;\n  input \\r.n ;\n", 1)
    netlist = _write(tmp_path, level_async_controls(declared), "declared.v")
    assert _parse_module_clock_ports(netlist, "gold") == {"clk"}


def test_replay_netlist_errors(tmp_path):
    missing = str(tmp_path / "missing.v")
    assert level_async_replay_netlist(missing, str(tmp_path)) == missing

    path = _write(tmp_path, _TWO_CONTROLS, "n.v")
    with pytest.raises(EquivError, match="could not write replay netlist"):
        level_async_replay_netlist(path, str(tmp_path / "no-such-dir"))
