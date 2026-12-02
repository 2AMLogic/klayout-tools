module top (A, X, VPWR, VGND);
  input A, VPWR, VGND;
  output X;
  sky130_fd_sc_hd__buf_1 u0 (
    .A(A), .VGND(VGND), .VNB(VGND), .VPB(VPWR), .VPWR(VPWR), .X(X)
  );
endmodule
