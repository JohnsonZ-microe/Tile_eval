module tb_foundry_reject;
 logic clk=0;always #5 clk=~clk;
 logic we=0,re=0;logic [6:0] wa=0,ra=0;
 wire [1023:0] q;wire valid;
 pe4_sram #(.WIDTH(1024),.DEPTH(72),.LAT(2)) dut(
  .clk(clk),.we(we),.wbe('1),.waddr(wa),.wdata('0),.re(re),.raddr(ra),.rdata(q),.rvalid(valid));
 initial begin
  integer which_case;
  if(!$value$plusargs("CASE=%d",which_case))$fatal(1,"CASE required");
  repeat(5)@(negedge clk);
  if(which_case==0)begin we=1;wa=72;end
  else begin
   re=1;ra=0;@(negedge clk);re=0;we=1;wa=0;
  end
  repeat(4)@(negedge clk);
  $display("FAIL rejection did not fire");$finish;
 end
endmodule
