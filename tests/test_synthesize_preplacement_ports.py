"""Which top-level ports may drive a buffered net of a repair export (#11118).

No EDA tools: only the netlist comparison of ``check_repair`` runs.
"""

import pytest

from klayout_tools.synthesize_abc_stages import SynthesizeError
from klayout_tools.synthesize_preplacement_netlist import (
    Library,
    check_repair,
    read_flat_netlist,
)
from test_synthesize_preplacement_verify import _LIBERTY


def _check(tmp_path, after, *, direction="output", violations=("mem/D",)):
    """``check_repair`` of ``after`` against an input ``a`` assigned to ``y``."""
    liberty = tmp_path / "tiny.lib"
    liberty.write_text(_LIBERTY)
    library = Library([str(liberty)])
    netlists = []
    for name, declared, body in (
        ("before", "output", "assign y = a;"),
        ("after", direction, after),
    ):
        path = tmp_path / f"{name}.v"
        path.write_text(
            "module top (a, clk, y);\n input a;\n input clk;\n"
            f" {declared} y;\n {body}\n"
            " dff_1 mem (.CLK(clk), .D(a), .Q());\nendmodule\n"
        )
        netlists.append(read_flat_netlist(path, library))
    return check_repair(*netlists, library, list(violations))


def test_a_buffer_from_an_input_port_to_an_output_port_passes(tmp_path):
    diff = _check(tmp_path, "buf_1 fanout (.A(a), .X(y));")

    assert diff.summary["connectivity"]["inserted_buffers"] == 1


def test_a_buffer_driving_the_input_port_fails(tmp_path):
    """``y`` is left undriven: an output port cannot be the root of a net."""
    with pytest.raises(SynthesizeError, match="is not at the root"):
        _check(tmp_path, "buf_1 backwards (.A(y), .X(a));")


def test_a_changed_port_direction_fails(tmp_path):
    with pytest.raises(SynthesizeError, match="changed the direction of port 'y'"):
        _check(tmp_path, "assign y = a;", direction="inout", violations=())


def test_macro_inout_can_drive_a_buffer_tree(tmp_path):
    liberty = tmp_path / "tiny.lib"
    liberty.write_text(
        _LIBERTY.rstrip().removesuffix("}")
        + "cell (pad) { pin (IO) { direction : inout; } } }"
    )
    library = Library([str(liberty)])
    netlists = []
    for name, connection in (
        ("before", "assign y = n;"),
        ("after", "buf_1 b (.A(n), .X(y));"),
    ):
        path = tmp_path / f"{name}.v"
        path.write_text(
            "module top(y); output y; wire n; pad p (.IO(n)); "
            + connection
            + " endmodule\n"
        )
        flat = read_flat_netlist(path, library)
        assert all(flat.reaching_drivers().values())
        netlists.append(flat)

    diff = check_repair(*netlists, library, ["p/IO"])
    assert diff.summary["connectivity"]["inserted_buffers"] == 1
