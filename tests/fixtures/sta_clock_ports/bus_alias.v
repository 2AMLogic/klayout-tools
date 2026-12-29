module top(clk, \clk[00] , d, q_plain, q_pad);
  input [0:0] clk;
  input \clk[00] ;
  input d;
  output q_plain, q_pad;
  sky130_fd_sc_hd__dfxtp_1 ff_plain (.CLK(clk[0]), .D(d), .Q(q_plain));
  sky130_fd_sc_hd__dfxtp_1 ff_pad (.CLK(\clk[00] ), .D(d), .Q(q_pad));
endmodule
