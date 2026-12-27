// Two registers and one combinational chain between them (issue #10955).
//
// ff_a/Q -> ff_b/D is the design's only register-to-register path, so it
// stays the worst path of its group whether or not an exception applies to
// it, and the path is slower than the port path into ff_a.
module top (clk, d_in, q);
  input clk, d_in;
  output q;
  wire n0, n1, n2, n3;
  sky130_fd_sc_hd__dfxtp_1 ff_a (.CLK(clk), .D(d_in), .Q(n0));
  sky130_fd_sc_hd__buf_1 b0 (.A(n0), .X(n1));
  sky130_fd_sc_hd__buf_1 b1 (.A(n1), .X(n2));
  sky130_fd_sc_hd__buf_1 b2 (.A(n2), .X(n3));
  sky130_fd_sc_hd__dfxtp_1 ff_b (.CLK(clk), .D(n3), .Q(q));
endmodule
