// The design behind the `activity*` fixtures (issue #12585): one Icarus
// simulation recorded as VCD and as FST. See README.md for the commands.
//
// Under scope `tb/dut` it has a vector (`d`, `q`), an escaped name
// (`\u/n1`), nets that alias one another through a port (`w` and `u1/a`,
// `y` and `u1/y`), and signals that pass through `x` (`d[1]` at 42 ns and
// what it drives). Scope `tb/idle` holds one net that is never 0 or 1.
`timescale 1ns/1ps
module leaf(input a, input b, output y);
  assign y = a & b;
endmodule

module dut(input clk, input rst, input [1:0] d, output reg [1:0] q, output y);
  wire \u/n1 ;
  wire w;
  reg late;
  assign \u/n1 = d[0] ^ d[1];
  assign w = \u/n1 ;
  leaf u1(.a(w), .b(q[0]), .y(y));
  always @(posedge clk) begin
    if (rst) q <= 2'b00; else q <= d;
    late <= d[1];
  end
endmodule

module idle;
  wire floating;
endmodule

module tb;
  reg clk = 0;
  reg rst = 1;
  reg [1:0] d = 2'b00;
  wire [1:0] q;
  wire y;
  dut dut(.clk(clk), .rst(rst), .d(d), .q(q), .y(y));
  idle idle();
  always #5 clk = ~clk;
  initial begin
`ifdef FST
    $dumpfile("activity.fst");
`else
    $dumpfile("activity.vcd");
`endif
    $dumpvars(0, tb);
    #12 rst = 0;
    #10 d = 2'b01;
    #10 d = 2'b10;
    #10 d = 2'bx1;
    #10 d = 2'b11;
`ifdef DUMPOFF
    // 55 ns is a clock edge: the edge and the `$dumpoff` share a time step.
    #3
`ifdef DUMPALL
    // What `$dumpall` records counts, though it shares the `$dumpoff`'s time.
    d = 2'b00; $dumpall;
`endif
    $dumpoff;
    #20 d = 2'b00;
    #14 $dumpon;
`endif
    #10 d = 2'b01;
    #20 d = 2'b10;
    #17 $finish;
  end
endmodule
