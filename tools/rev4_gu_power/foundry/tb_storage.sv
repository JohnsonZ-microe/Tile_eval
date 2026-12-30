// Differential storage tests. Actual vendor-model tests require complete views.
module pe4_memory_case #(parameter int W=32,D=8,L=2)(input logic clk,output logic done);
 logic we=0,re=0; logic [$clog2(D)-1:0] wa=0,ra=0;
 logic [W-1:0] wd='0; logic [W/8-1:0] be='0;
 wire [W-1:0] got,refq;wire gv,rv;integer checks=0,cycles=0;
 pe4_sram #(.WIDTH(W),.DEPTH(D),.LAT(L)) dut(clk,we,be,wa,wd,re,ra,got,gv);
 pe4_sram_reference #(.WIDTH(W),.DEPTH(D),.LAT(L)) refmem(clk,we,be,wa,wd,re,ra,refq,rv);
 always @(posedge clk) begin
  #2;cycles++;
  if(cycles>4) begin
   if(gv!==rv) $fatal(1,"latency mismatch W=%0d D=%0d L=%0d",W,D,L);
   if(rv) begin
    if(got!==refq) $fatal(1,"data mismatch W=%0d D=%0d L=%0d",W,D,L);
    checks++;
   end
  end
 end
 initial begin
  done=0;repeat(5) @(negedge clk);
  for(int i=0;i<D;i++) begin
   we=1;wa=$clog2(D)'(i);be='1;
   for(int b=0;b<W/8;b++) wd[b*8+:8]=8'(i*17+b);
   @(negedge clk);
  end
  we=0;repeat(3) @(negedge clk);
  for(int i=0;i<D*3+64;i++) begin
   re=1;ra=$clog2(D)'(i%D);
   @(negedge clk);
  end
  re=0;repeat(4) @(negedge clk);
  for(int i=0;i<256;i++) begin
   // Macro writes avoid both current/delayed reads. The two-row register
   // case deliberately writes concurrently, including read-old collisions.
   re=(i%5!=0);ra=$clog2(D)'(i%D);
   we=(i%3!=0);wa=$clog2(D)'((D==2)?(i%D):((i+3)%D));
   for(int b=0;b<W/8;b++) begin wd[b*8+:8]=8'(i^b);be[b]=(b%3!=i%3);end
   @(negedge clk);
  end
  re=0;we=0;repeat(5) @(negedge clk);
  if(checks<D) $fatal(1,"memory checks missing");
  done=1;
 end
endmodule

module tb_foundry_storage;
 logic clk=0;always #5 clk=~clk;
 wire [4:0] done;
 pe4_memory_case #(.W(512),.D(2),.L(2)) x(clk,done[0]);
 pe4_memory_case #(.W(1024),.D(72),.L(2)) h(clk,done[1]);
 pe4_memory_case #(.W(256),.D(640),.L(2)) y(clk,done[2]);
 pe4_memory_case #(.W(32),.D(8),.L(2)) small2(clk,done[3]);
 pe4_memory_case #(.W(32),.D(8),.L(3)) small3(clk,done[4]);
 logic [15:0] code[0:3];wire [31:0] q[0:3];logic [31:0] gold[0:65535];
 logic rom_done=0,fifo_done=0;
 integer rom_checks=0;
 for(genvar t=0;t<4;t++) begin:rom_lanes
  pe4_sigmoid_rom rom(.clk(clk),.code(code[t]),.value(q[t]));
 end
 initial begin
  string file;
  if(!$value$plusargs("SIGMOID_HEX=%s",file)) $fatal(1,"SIGMOID_HEX required");
  $readmemh(file,gold);
  for(int t=0;t<4;t++)code[t]=0;
  @(negedge clk);
  for(int i=0;i<65536;i++) begin
   for(int t=0;t<4;t++)code[t]=16'((i+16381*t)&65535);
   @(posedge clk);#2;
   for(int t=0;t<4;t++)begin
    if(q[t]!==gold[code[t]]) $fatal(1,"ROM lane=%0d code=%h got=%h expected=%h",t,code[t],q[t],gold[code[t]]);
    rom_checks++;
   end
   @(negedge clk);
  end
  rom_done=1;
 end
 logic rst_n=0,dn_valid=0,pop=0;
 logic [511:0] payload='0;logic [31:0] side='0;
 wire [533:0] head[0:1];wire [7:0] level[0:1];
 wire empty[0:1],overflow[0:1],sync0[0:1];
  pe4_bus bus0(
 .clk(clk),.rst_n(rst_n),.dn_valid(dn_valid),.dn_payload(payload),.dn_sideband(side),
 .xfifo_pop(pop),.xfifo_out_data(head[0][511:0]),.xfifo_out_kind(head[0][512]),
 .xfifo_out_idx(head[0][522:513]),.xfifo_out_lane(head[0][525:523]),.xfifo_out_pass(head[0][533:526]),
 .xfifo_empty(empty[0]),.xfifo_level(level[0]),.xfifo_ovf(overflow[0]),.sync0(sync0[0]),
 .up_credit(2'b0),.hup_valid(1'b0),.hup_payload(128'b0),.hup_last(1'b0),.hup_src(8'b0),.hup_tag(8'b0),
 .ysrc_valid(1'b0),.ysrc_payload(128'b0),.ysrc_last(1'b0),.ysrc_segment(2'b0),.ysrc_tag(8'b0),.ysrc_src(8'b0),
 .st_valid(1'b0),.st_payload(128'b0),.st_tag(8'b0),.st_src(8'b0),.cmd_valid(),.cmd_payload(),.cmd_pass(),.xfifo_push(),.xfifo_kind(),.xfifo_in_lane(),.xfifo_in_idx(),.xfifo_in_data(),.h_valid(),.h_lane(),.h_idx(),.h_pass(),.h_data(),.ctrl_valid(),.ctrl_op(),.ctrl_target(),.ctrl_addr(),.ctrl_data(),.ctrl_tag(),.dn_reserved(),.up_valid(),.up_payload(),.up_sideband(),.up_credit_err(),.credit_stall(),.hup_ready(),.ysrc_ready(),.st_ready());
 pe4_bus_reference bus1(
 .clk(clk),.rst_n(rst_n),.dn_valid(dn_valid),.dn_payload(payload),.dn_sideband(side),
 .xfifo_pop(pop),.xfifo_out_data(head[1][511:0]),.xfifo_out_kind(head[1][512]),
 .xfifo_out_idx(head[1][522:513]),.xfifo_out_lane(head[1][525:523]),.xfifo_out_pass(head[1][533:526]),
 .xfifo_empty(empty[1]),.xfifo_level(level[1]),.xfifo_ovf(overflow[1]),.sync0(sync0[1]),
 .up_credit(2'b0),.hup_valid(1'b0),.hup_payload(128'b0),.hup_last(1'b0),.hup_src(8'b0),.hup_tag(8'b0),
 .ysrc_valid(1'b0),.ysrc_payload(128'b0),.ysrc_last(1'b0),.ysrc_segment(2'b0),.ysrc_tag(8'b0),.ysrc_src(8'b0),
 .st_valid(1'b0),.st_payload(128'b0),.st_tag(8'b0),.st_src(8'b0),.cmd_valid(),.cmd_payload(),.cmd_pass(),.xfifo_push(),.xfifo_kind(),.xfifo_in_lane(),.xfifo_in_idx(),.xfifo_in_data(),.h_valid(),.h_lane(),.h_idx(),.h_pass(),.h_data(),.ctrl_valid(),.ctrl_op(),.ctrl_target(),.ctrl_addr(),.ctrl_data(),.ctrl_tag(),.dn_reserved(),.up_valid(),.up_payload(),.up_sideband(),.up_credit_err(),.credit_stall(),.hup_ready(),.ysrc_ready(),.st_ready());
 integer fifo_checks=0;
 always @(posedge clk) begin
  #2;
  if(rst_n) begin
   if(level[0]!==level[1] || empty[0]!==empty[1] || overflow[0]!==overflow[1] || sync0[0]!==sync0[1])
    $fatal(1,"FIFO status/cycle mismatch");
   if(!empty[0] && head[0]!==head[1]) $fatal(1,"FIFO head mismatch");
   fifo_checks++;
  end
 end
 task automatic drive(input bit push_value,input bit pop_value,input int value);
  dn_valid=push_value;pop=pop_value;
  side='0;side[2:0]=value[0]?pe4_pkg::FT_X:pe4_pkg::FT_XS;
  side[10:3]=8'(value);side[13:11]=3'(value>>2);side[23:14]=10'(value);
  for(int j=0;j<16;j++)payload[32*j+:32]=32'(value*31+j);
  @(negedge clk);
 endtask
 initial begin
  repeat(4) @(negedge clk);rst_n=1;
  drive(1,0,1); // empty -> first word
  repeat(20) drive(1,1,2); // single-item replacement
  drive(0,1,3);drive(0,1,4); // empty underflow ignored
  for(int i=0;i<140;i++)drive(1,0,i); // fill and overflow
  repeat(16)drive(1,1,77); // full simultaneous push/pop retains rejection rule
  repeat(150)drive(0,1,0);
  for(int i=0;i<4096;i++)drive((i%7)!=0,(i%11)!=0,i);
  rst_n=0;dn_valid=0;pop=0;repeat(3) @(negedge clk);rst_n=1;
  drive(1,0,81);drive(0,0,0);drive(0,1,0);
  dn_valid=0;pop=0;fifo_done=1;
 end
 initial begin
  wait((&done) && rom_done && fifo_done);
  $display("PASS foundry_storage rom_checks=%0d fifo_checks=%0d memory_cases=5",rom_checks,fifo_checks);
  $finish;
 end
 initial begin #2000000;$fatal(1,"foundry storage watchdog");end
endmodule
