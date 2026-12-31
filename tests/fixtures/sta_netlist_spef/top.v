module inv_pair(input a, output z);
  wire mid;
  sky130_fd_sc_hd__inv_1 first (.A(a), .Y(mid));
  sky130_fd_sc_hd__inv_1 second (.A(mid), .Y(z));
endmodule

module top(input clk, input a, output z);
  inv_pair b (.a(a), .z(z));
endmodule
