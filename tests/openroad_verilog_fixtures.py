"""A netlist with parameter overrides, shared by the issue #11854 tests."""

from __future__ import annotations

import hashlib

# The shape `write_verilog -noattr` gives instances of a parameterised black box.
NETLIST = r"""module top(clk, a, b, y, z, w);
  input clk;
  input a;
  input b;
  output y;
  output z;
  output w;
  wire r0;
  wire r1;
  ram #(
    .P(32'sd4),
    .S("a)#(\"b")
  ) u0 (
    .clk(clk),
    .a(a),
    .y(r0)
  );
  ram #(
    .P(-32'sd9)
  ) \u1.x[0]  (
    .clk(clk),
    .a(b),
    .y(r1)
  );
  ram u2 (
    .clk(clk),
    .a(a),
    .y(w)
  );
  sky130_fd_sc_hd__dfxtp_1 _0_ (
    .CLK(clk),
    .D(r0),
    .Q(y)
  );
  sky130_fd_sc_hd__dfxtp_1 _1_ (
    .CLK(clk),
    .D(r1),
    .Q(z)
  );
endmodule
"""

REMOVED = [
    {
        "module": "top",
        "instance": "u0",
        "cell": "ram",
        "parameters": [
            {"name": "P", "value": "32'sd4"},
            {"name": "S", "value": r'"a)#(\"b"'},
        ],
    },
    {
        "module": "top",
        "instance": "u1.x[0]",
        "cell": "ram",
        "parameters": [{"name": "P", "value": "-32'sd9"}],
    },
]


def sha256(path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
