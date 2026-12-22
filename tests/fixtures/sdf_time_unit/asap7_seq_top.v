module top (input clk, input d, input rn, input sn, input en, input se, input si, input a, input b, output q1, output q2, output q3, output q4, output gclk, output y);
  DFFASRHQNx1_ASAP7_75t_R f1 (.CLK(clk), .D(d), .RESETN(rn), .SETN(sn), .QN(q1));
  DFFHQNx1_ASAP7_75t_R f2 (.CLK(clk), .D(d), .QN(q2));
  DHLx1_ASAP7_75t_R l1 (.CLK(clk), .D(d), .Q(q3));
  SDFHx1_ASAP7_75t_R s1 (.CLK(clk), .D(d), .SE(se), .SI(si), .QN(q4));
  ICGx1_ASAP7_75t_R g1 (.CLK(clk), .ENA(en), .SE(se), .GCLK(gclk));
  XOR2xp5_ASAP7_75t_R x1 (.A(a), .B(b), .Y(y));
endmodule
