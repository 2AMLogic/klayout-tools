// The design behind `activity_flush.vcd` / `activity_flush.fst` (issue
// #12585): one signal, with `$dumpflush` splitting the FST into two
// value-change blocks (0 to 8 ns and 8 to 20 ns). See README.md.
`timescale 1ns/1ns
module tb;
  reg d = 0;
  initial begin
`ifdef FST
    $dumpfile("activity_flush.fst");
`else
    $dumpfile("activity_flush.vcd");
`endif
    $dumpvars(0, tb);
    #5 d = 1;
    #2 $dumpflush;
    #1 d = 0;
    #1 $dumpflush;
    #1 d = 1;
    #10 $finish;
  end
endmodule
