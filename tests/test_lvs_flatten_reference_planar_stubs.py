"""Issue #11937: on a planar deck a ``gate-level-verilog`` reference writes
every library cell as an empty stub, so a stub with nothing but supply pins (or
no pins) is no evidence that its master is empty. A boolean
``options.flatten_reference`` therefore keeps it whenever the layout declares
the master, and a missing instance is still reported.
"""

from __future__ import annotations

import pytest

from test_lvs_flatten_reference_abstracted_stubs import (
    _BLOCK,
    _LAYOUT,
    _LIBRARY,
    _lvs,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: A decap: supply pins only, yet not empty. The planar conversion reads pin
#: orders alone, so its stub is written without the device.
_DECAP = ".subckt mylib__decap_1 VPWR VGND\nC1 VPWR VGND 1p\n.ends\n"
_DECAP_VERILOG = """
module top(in, mid, out, VPWR, VGND);
  input in;
  inout VPWR, VGND;
  output mid;
  output out;
  mylib__inv_1 u1 (.A(in), .Y(mid));
  mylib__buf_1 u2 (.A(mid), .Y(out));
  mylib__decap_1 d0 (.VPWR(VPWR), .VGND(VGND));
endmodule
"""


@pytest.mark.parametrize("placed", [True, False], ids=["called", "uncalled"])
def test_a_planar_supply_only_master_the_layout_never_instantiates_is_reported(
    tmp_path, placed
):
    """A planar stub is no evidence that its master is empty: a decap the
    layout declares and never calls is still a missing instance."""
    call = "Xd0 VPWR VGND mylib__decap_1\n"
    layout = _LAYOUT.replace(".ends", call + ".ends", 1) if placed else _LAYOUT
    report = _lvs(
        tmp_path,
        _DECAP_VERILOG,
        "top",
        layout=layout + ".subckt mylib__decap_1 VPWR VGND\n.ends\n",
        cells=_LIBRARY + _DECAP,
        flatten_reference=True,
    )
    assert report["status"] == ("match" if placed else "mismatch"), report["mismatches"]


@pytest.mark.parametrize("placed", [True, False], ids=["called", "uncalled"])
def test_a_planar_connectionless_instance_still_needs_its_layout_call(tmp_path, placed):
    """A logic instance with no connections gets a pinless planar stub, which
    says nothing about its master either."""
    verilog = _BLOCK.replace("(.A(mid), .Y(out))", "()")
    call = "X2 mid out VGND VPWR mylib__buf_1\n"
    layout = _LAYOUT if placed else _LAYOUT.replace(call, "")
    report = _lvs(tmp_path, verilog, "top", layout=layout, flatten_reference=True)
    assert report["status"] == ("match" if placed else "mismatch"), report["mismatches"]
