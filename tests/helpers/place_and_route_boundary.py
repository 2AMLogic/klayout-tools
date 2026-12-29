"""Request values shared by the boundary data constraint tests (issue
#11785): ``test_place_and_route_boundary.py`` and
``test_place_and_route_boundary_sessions.py``."""

from __future__ import annotations

from klayout_tools.place_and_route_clock import ClockConstraints
from klayout_tools.place_and_route_request import _validate_constraints

CLOCKS = [{"port": "clk_slow", "period_ns": 40}, {"port": "clk_fast", "period_ns": 10}]
BUF = {"cell": "sky130_fd_sc_hd__buf_2", "pin": "X"}
INV = {"cell": "sky130_fd_sc_hd__inv_2", "pin": "Y", "input_pin": "A"}
FIELDS = (
    "input_transition_ns",
    "input_transitions",
    "driving_cell",
    "driving_cells",
    "output_load_pf",
    "output_loads",
)
#: A bus-bit driver override, an explicit transition the default driver must
#: skip, a zero load default and I/O delays beside them.
MIXED = {
    "clocks": CLOCKS,
    "input_delay_ns": 1,
    "output_delay_ns": 2,
    "input_delays": {"data[0]": {"max_ns": 1.5, "clock": "clk_fast"}},
    "output_delays": {"q": {"max_ns": 0.4}},
    "driving_cell": BUF,
    "driving_cells": {"data[0]": INV},
    "input_transitions": {"rst_n": 0},
    "output_load_pf": 0,
    "output_loads": {"q": 0.2},
}


def _clocks(constraints) -> ClockConstraints:
    return _validate_constraints(constraints)[0]
