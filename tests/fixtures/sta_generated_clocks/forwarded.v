module forwarded(input clk, input d, input fb, output clk_out, output q, output u);
  wire fb_q;
  sky130_fd_sc_hd__dfxtp_1 ff (.CLK(clk), .D(d), .Q(q));
  sky130_fd_sc_hd__dfxtp_1 fb_ff (.CLK(clk), .D(fb), .Q(fb_q));
  assign clk_out = clk;
  assign u = d;
endmodule
