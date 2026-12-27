"""Check that the route port audit binds renamed bus-bit nets (issue #10885)."""

from pathlib import Path

import pytest

from klayout_tools.place_and_route_base import PlaceAndRouteError
from klayout_tools.place_and_route_verilog import audit_verilog_port_bindings


def test_vector_bit_is_distinct_from_def_escaped_literal(tmp_path):
    deffile, verilog = tmp_path / "top.def", tmp_path / "top.v"
    deffile.write_text(
        "PINS 1 ;\n- z + NET " r"bus\[0\]" " + DIRECTION OUTPUT ;\nEND PINS\n"
    )
    verilog.write_text(
        "module top(z); output z; wire [1:0] bus; assign z = bus[0]; endmodule"
    )
    with pytest.raises(PlaceAndRouteError) as exc:
        audit_verilog_port_bindings(str(deffile), str(verilog), "top")
    assert r"z -> bus\[0\]" in str(exc.value)


_RENAMED_BUS_BIT = r"\b[0]7 "


@pytest.mark.parametrize("direction", ["OUTPUT", "INPUT"])
def test_bare_bracket_net_name_binds_bus_bit_port(tmp_path, direction):
    """A renamed net reaches the DEF with bare brackets (``b[0]7``) but the
    Verilog as an escaped identifier, so the two spellings must compare
    equal; scalar and ordinary vector-bit bindings keep working."""
    deffile, verilog = tmp_path / "top.def", tmp_path / "top.v"
    deffile.write_text(
        f"PINS 3 ;\n- c + NET c7 + DIRECTION {direction} ;\n"
        f"- d[1] + NET w[3] + DIRECTION {direction} ;\n"
        f"- b[0] + NET b[0]7 + DIRECTION {direction} ;\nEND PINS\n"
    )
    sinks = ("c", "d[1]", "b[0]")
    sources = ("c7", "w[3]", _RENAMED_BUS_BIT)
    if direction == "INPUT":
        sinks, sources = sources, sinks
    port = direction.lower()
    verilog.write_text(
        f"module top(c,d,b); {port} c; {port} [1:0] d; {port} [1:0] b;"
        f" wire c7; wire [3:0] w; wire {_RENAMED_BUS_BIT};"
        + "".join(f"assign {s} = {t};" for s, t in zip(sinks, sources, strict=True))
        + " endmodule\n"
    )
    audit_verilog_port_bindings(str(deffile), str(verilog), "top")


@pytest.mark.parametrize("direction", ["OUTPUT", "INPUT"])
@pytest.mark.parametrize(
    ("assignment", "connected"),
    [
        pytest.param("{port} = {net}", True, id="alias"),
        pytest.param("b[1] = {net}", False, id="missing"),
        pytest.param("{net} = {port}", False, id="reversed"),
        pytest.param(r"{port} = \b[0]8 ;", False, id="other-net"),
        pytest.param("{port} = b[1]", False, id="other-bit"),
    ],
)
def test_bare_bracket_net_needs_the_matching_alias(
    tmp_path, direction, assignment, connected
):
    deffile, verilog = tmp_path / "top.def", tmp_path / "top.v"
    deffile.write_text(
        f"PINS 1 ;\n- b[0] + NET b[0]7 + DIRECTION {direction} ;\nEND PINS\n"
    )
    port, net = ("b[0]", _RENAMED_BUS_BIT)
    if direction == "INPUT":
        port, net = net, port
    verilog.write_text(
        f"module top(b); {direction.lower()} [1:0] b;"
        rf" wire {_RENAMED_BUS_BIT}; wire \b[0]8 ;"
        f" assign {assignment.format(port=port, net=net)} endmodule\n"
    )
    if connected:
        audit_verilog_port_bindings(str(deffile), str(verilog), "top")
        return
    with pytest.raises(PlaceAndRouteError) as exc:
        audit_verilog_port_bindings(str(deffile), str(verilog), "top")
    assert "b[0] -> b[0]7" in str(exc.value)


@pytest.mark.parametrize("direction", ["OUTPUT", "INPUT"])
@pytest.mark.parametrize(
    ("def_net", "source", "connected"),
    [
        pytest.param("u1.w[3]", r"\u1.w [3]", True, id="dotted-base"),
        pytest.param("u1/w[3]", r"\u1/w [3]", True, id="hierarchical-base"),
        pytest.param("dp.lt$in0[10]", r"\dp.lt$in0 [10]", True, id="dollar-base"),
        pytest.param(r"m\[2\][3]", r"\m[2] [3]", True, id="escaped-2d-base"),
        pytest.param("m[2][3]", r"\m[2] [3]", True, id="bare-2d-base"),
        pytest.param(r"m\[2\][3]", r"\m[2][3] ", False, id="bit-is-not-scalar"),
    ],
)
def test_vector_bit_with_an_escaped_base(
    tmp_path, direction, def_net, source, connected
):
    r"""OpenROAD's ``write_verilog`` splits the trailing index off a net name
    and escapes the base alone, so ``u1.w[3]`` is bit 3 of ``\u1.w``."""
    deffile, verilog = tmp_path / "top.def", tmp_path / "top.v"
    deffile.write_text(
        f"PINS 1 ;\n- b[0] + NET {def_net} + DIRECTION {direction} ;\nEND PINS\n"
    )
    declaration = source.split()[0]
    packed = "[10:0] " if source.endswith("]") else ""
    sink, driver = ("b[0]", source)
    if direction == "INPUT":
        sink, driver = driver, sink
    verilog.write_text(
        f"module top(b); {direction.lower()} [0:0] b;"
        f" wire {packed}{declaration} ; assign {sink} = {driver}; endmodule\n"
    )
    if connected:
        audit_verilog_port_bindings(str(deffile), str(verilog), "top")
        return
    with pytest.raises(PlaceAndRouteError) as exc:
        audit_verilog_port_bindings(str(deffile), str(verilog), "top")
    assert f"b[0] -> {def_net}" in str(exc.value)


def test_openroad_renamed_bus_bit_net_is_bound():
    """Replay a real OpenROAD ``26Q3-1510-g6cb3f2b704`` pair: a net renamed
    in OpenDB to ``io_q[0]134`` leaves ``write_def`` with bare brackets and
    ``write_verilog`` as ``\\io_q[0]134`` (issue #10885)."""
    capture = Path(__file__).parent / "fixtures" / "place_and_route"
    stem = capture / "openroad_26Q3-1510_renamed_bus_bit"
    audit_verilog_port_bindings(f"{stem}.def", f"{stem}.v", "top", [f"{stem}.lef"])
