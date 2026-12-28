module top (io_qr,
    io_read,
    io_addr,
    io_q);
 output io_qr;
 input io_read;
 input [1:0] io_addr;
 output [1:0] io_q;

 wire \io_q[0]134 ;

 BUF u0a (.A(io_addr[0]),
    .Y(\io_q[0]134 ));
 BUF u0l0 (.A(\io_q[0]134 ));
 BUF u0l1 (.A(\io_q[0]134 ));
 BUF u0l2 (.A(\io_q[0]134 ));
 BUF u0l3 (.A(\io_q[0]134 ));
 BUF u0l4 (.A(\io_q[0]134 ));
 BUF u0l5 (.A(\io_q[0]134 ));
 BUF u0l6 (.A(\io_q[0]134 ));
 BUF u1a (.A(io_addr[1]),
    .Y(io_q[1]));
 BUF u1l0 (.A(io_q[1]));
 BUF u1l1 (.A(io_q[1]));
 BUF u1l2 (.A(io_q[1]));
 BUF u1l3 (.A(io_q[1]));
 BUF u1l4 (.A(io_q[1]));
 BUF u1l5 (.A(io_q[1]));
 BUF u1l6 (.A(io_q[1]));
 BUF ur (.A(io_read),
    .Y(io_qr));
 BUF url0 (.A(io_qr));
 BUF url1 (.A(io_qr));
 BUF url2 (.A(io_qr));
 BUF url3 (.A(io_qr));
 BUF url4 (.A(io_qr));
 BUF url5 (.A(io_qr));
 BUF url6 (.A(io_qr));
 assign io_q[0] = \io_q[0]134 ;
endmodule
