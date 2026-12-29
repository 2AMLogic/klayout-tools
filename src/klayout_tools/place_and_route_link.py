"""Read and link the mapped netlist for the ``floorplan`` stage."""

from __future__ import annotations

from ._tcl import tcl_literal

# Issue #11804. OpenROAD's ``write_verilog`` declares ``assign <port> = <net>``
# for an *output* port whose net has another name, but nothing for an input
# port, so every load on such a net is left undriven. Linking a hierarchical
# (or ``assign``-aliased) netlist can merge an input port's net with the wire it
# feeds and keep the wire's name. Giving the net the port's name, before any
# stage reads a net name, keeps the DEF, the as-built netlist, SPEF and STA in
# agreement. Instance names are untouched. ``findNet`` also answers for a net
# already carrying the port's name, so an unaliased design is not modified.
# Two input ports on one net still leave one of them renamed, which
# ``audit_verilog_port_bindings`` refuses.
_PORT_NET_NAME_LINES = (
    "set klt_block [ord::get_db_block]",
    "foreach klt_bterm [$klt_block getBTerms] {",
    "  set klt_port [$klt_bterm getName]",
    "  set klt_net [$klt_bterm getNet]",
    '  if {[$klt_bterm getIoType] ne "OUTPUT" && $klt_net ne "NULL"',
    '      && [$klt_block findNet $klt_port] eq "NULL"} {',
    "    $klt_net rename $klt_port",
    "  }",
    "}",
)


def link_design_lines(netlist_path: str, hdl_toplevel: str) -> list[str]:
    """Tcl that links ``netlist_path`` with input-port nets named after ports."""
    return [
        f"read_verilog {tcl_literal(netlist_path)}",
        f"link_design {tcl_literal(hdl_toplevel)}",
        *_PORT_NET_NAME_LINES,
    ]
