// One member of each path class of issue #11747 (klt sta tests).
//
//   d_in  -> ff_a/D          an input port launching a register data path
//   rst_n -> ff_b/RESET_B    an input port launching a recovery/removal check
//   ff_a/Q -> b0 -> ff_b/D   a register launching a register data path
//   ff_b/Q -> q              a register launching an output port
module top (clk, rst_n, d_in, q);
  input clk, rst_n, d_in;
  output q;
  wire n1, n2;
  sky130_fd_sc_hd__dfxtp_1 ff_a (.CLK(clk), .D(d_in), .Q(n1));
  sky130_fd_sc_hd__buf_1 b0 (.A(n1), .X(n2));
  sky130_fd_sc_hd__dfrtp_1 ff_b (.CLK(clk), .D(n2), .RESET_B(rst_n), .Q(q));
endmodule
