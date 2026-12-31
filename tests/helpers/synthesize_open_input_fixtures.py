"""Fixtures shared by the `klt synthesize` test modules for the
``structural`` open-input members (issue #11674)."""

#: What the open-input scan reports for a netlist with nothing to find --
#: the members every ``structural`` block carries.
CLEAN_OPEN_INPUTS = {
    "open_input_pins": 0,
    "undriven_nets": 0,
    "unchecked_cells": [],
    "open_inputs": [],
}
