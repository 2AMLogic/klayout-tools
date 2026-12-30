"""The structural-netlist geometry source of a ``klt sta`` session
(``request.verilog``, issue #1825), the counterpart of
:mod:`klayout_tools.post_route_sta`'s routed-DEF one.
"""

from __future__ import annotations

from dataclasses import dataclass

from . import _sta_wire_load
from ._tcl import tcl_literal


@dataclass(frozen=True, kw_only=True)
class NetlistStaInput:
    """Link the structural netlist after loading its cell and macro libraries."""

    verilog_path: str
    hdl_toplevel: str
    wire_load_model: str | None
    wire_load_mode: str | None

    def load_lines(self, lefs: list[str], liberties: list[str]) -> list[str]:
        return [
            *liberties,
            *lefs,
            f"read_verilog {tcl_literal(self.verilog_path)}",
            f"link_design {tcl_literal(self.hdl_toplevel)}",
        ]

    def parasitic_lines(self, _clock_ports: list[str]) -> list[str]:
        """Apply the wire-load estimate and record the engine build."""
        lines: list[str] = []
        if self.wire_load_mode is not None:
            lines.append(f"set_wire_load_mode {self.wire_load_mode}")
        if self.wire_load_model is not None:
            lines.append(f"set_wire_load_model -name {{{self.wire_load_model}}}")
        lines.append(_sta_wire_load.SESSION_MARKER_TCL)
        return lines

    def deferred_sdf_lines(self) -> list[str]:
        """A linked netlist exports no SDF."""
        return []
