// One case per register-to-register rule of issue #10955 (klt sta tests).
//
//   ff2/Q -> u_mac/D       a hard macro that is a register, as the endpoint
//   ff5/Q -> ff_rst/RESET_B  an asynchronous reset launched by a register
//   rst_n -> ff_prst/RESET_B  the same check launched by a port
//   slow_in -> ff3/D        a port path that is the session's worst setup path
module top (clk, rst_n, d_in, slow_in, q4, q_rst);
  input clk, rst_n, d_in, slow_in;
  output q4, q_rst;
  wire n1, n2, mac_q, rst_q;
  sky130_fd_sc_hd__dfxtp_1 ff1 (.CLK(clk), .D(d_in), .Q(n1));
  sky130_fd_sc_hd__dfxtp_1 ff2 (.CLK(clk), .D(n1), .Q(n2));
  sky130_fd_sc_hd__dfxtp_1 ff3 (.CLK(clk), .D(slow_in), .Q());
  sky130_fd_sc_hd__dfxtp_1 ff5 (.CLK(clk), .D(n1), .Q(rst_q));
  toy_reg u_mac (.CLK(clk), .D(n2), .Q(mac_q));
  sky130_fd_sc_hd__dfxtp_1 ff4 (.CLK(clk), .D(mac_q), .Q(q4));
  sky130_fd_sc_hd__dfrtp_1 ff_rst (.CLK(clk), .D(n2), .RESET_B(rst_q), .Q(q_rst));
  sky130_fd_sc_hd__dfrtp_1 ff_prst (.CLK(clk), .D(n1), .RESET_B(rst_n), .Q());
endmodule
