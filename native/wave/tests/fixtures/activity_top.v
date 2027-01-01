// The design behind `activity_top.vcd` / `activity_top.fst` (issue #12585):
// a behavioural twin of the sky130 netlist that the live `klt sta` test in
// tests/test_sta_activity_fst_live.py times, with the same net names under
// scope `tb/dut`. `na` toggles every cycle of the 2 ns clock; `nb` every
// fourth. See README.md for the commands.
`timescale 1ns/1ps
module top (input clk, input a, input b, output reg q_a, output reg q_b);
  wire na, nb;
  assign na = ~a;
  assign nb = ~b;
  always @(posedge clk) begin
    q_a <= na;
    q_b <= nb;
  end
endmodule

module tb;
  reg clk = 0, a = 0, b = 0;
  wire q_a, q_b;
  top dut (.clk(clk), .a(a), .b(b), .q_a(q_a), .q_b(q_b));
  always #1 clk = ~clk;
  always #2 a = ~a;
  always #8 b = ~b;
  initial begin
`ifdef FST
    $dumpfile("activity_top.fst");
`else
    $dumpfile("activity_top.vcd");
`endif
    $dumpvars(0, tb);
    #64 $finish;
  end
endmodule
