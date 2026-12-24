`timescale 1ns/1ps
// Driver uses external ports and clock fences only; hierarchy is observation.
module tb_gu_mapping;
 logic clk=0,rst_n=0,dn_valid=0,up_valid,sync0,sync1,err_line;
 logic [511:0] dn_payload=0;logic [31:0] dn_sideband=0;
 logic [127:0] up_payload;logic [23:0] up_sideband;logic [1:0] up_credit=0;
 logic sim_load=0;logic [20:0] sim_addr=0;logic [1023:0] sim_data=0;
 tile_ffn_v5 #(.RRAM_WORDS(8192)) dut(.*);
 always #5 clk=~clk;
 integer cyc=0,debt=0,timer=0,xfcredit=128,dones=0,ys=0,beats=0,case_id=-1;
 integer efd,fd,rfd,cfd,tfd,rc,addr,nwait,wait_sync=0,wait_y=0;
 integer expected_cases,expected_beats,expected_ys,quiets=0,stalls=0,takes=0,releases=0;
 integer phase=0,requests=0,returns=0,pe_accepts=0,pe_commits=0,guard_checks=0;
 logic [23:0] expected_sb;logic [127:0] expected_data,stalled_data;
 logic [511:0] pay;logic [31:0] sb;logic [1023:0] word_data;
 bit stalled=0;string vecdir,line,path;
 task automatic trace(input string ev,input integer val);
  $fdisplay(tfd,"%0d,%0d,%s,%0d",case_id,cyc,ev,val);
 endtask
 always @(posedge clk) if(rst_n) begin
  cyc++;
  if(cyc>4000000)$fatal(1,"mapping timeout");
  if(err_line)$fatal(1,"mapping error case=%0d status=%h",case_id,dut.err_status_q);
  if(sync0)xfcredit++;
  if(sync1)begin dones++;trace("sync1",dones);end
  if(dut.hbuf_take)begin takes++;trace("H_take",takes);end
  if(dut.hbuf_release)begin releases++;trace("H_release",releases);end
  if(dut.rram_req&&dut.rram_ready)requests++;
  if(dut.rram_valid)returns++;
  if(dut.sched_u.pe_accept)pe_accepts++;
  if(dut.pe_out_valid)pe_commits++;
  if(stalled&&(!dut.hup_valid||dut.hup_payload!==stalled_data))$fatal(1,"HUP changed under stall");
  stalled=dut.hup_valid&&!dut.hup_ready;
  if(stalled)begin stalled_data=dut.hup_payload;stalls++;end
  if(dn_valid&&dn_sideband[2:0]==0)begin phase=dn_payload[1:0];trace(phase==0?"GU_cmd":"D_cmd",dn_sideband[10:3]);end
  if(up_valid)begin
   rc=$fscanf(efd,"%h %h",expected_sb,expected_data);
   if(rc!=2||up_sideband!==expected_sb||up_payload!==expected_data)
    $fatal(1,"mapping beat=%0d case=%0d sb=%h/%h data=%h/%h",beats,case_id,up_sideband,expected_sb,up_payload,expected_data);
   beats++;debt++;
   if(up_sideband[1:0]==1&&up_sideband[17])begin ys++;trace("Y_last",ys);end
   if(up_sideband[1:0]==0&&up_sideband[17])trace("H_last",beats);
  end
 end
 always @(negedge clk)begin
  up_credit=0;
  if(rst_n&&debt>0)begin timer++;if(timer>=19)begin up_credit=1;debt--;timer=0;end end
 end
 task automatic send(input logic [511:0] p,input logic [31:0] s);
  if(s[2:0]==1||s[2:0]==2)begin while(xfcredit<=0)@(negedge clk);xfcredit--;end
  @(negedge clk);dn_valid=1;dn_payload=p;dn_sideband=s;
  @(negedge clk);dn_valid=0;
 endtask
 initial begin
  if(!$value$plusargs("VECTORS=%s",vecdir))$fatal(1,"VECTORS required");
  tfd=$fopen({vecdir,"/timing.csv"},"w");$fdisplay(tfd,"case,cycle,event,value");
  efd=$fopen({vecdir,"/expect.txt"},"r");fd=$fopen({vecdir,"/script.txt"},"r");
  cfd=$fopen({vecdir,"/checks.txt"},"r");rc=$fscanf(cfd,"%d %d %d",expected_cases,expected_beats,expected_ys);$fclose(cfd);
  if(!efd||!fd||rc!=3)$fatal(1,"bad inputs");
  repeat(5)@(negedge clk);rst_n=1;repeat(5)@(negedge clk);
  while($fgets(line,fd))begin
   if($sscanf(line,"L %d",case_id)==1)begin
    if(dut.sched_u.run_active_any||dut.yacc_busy||dut.hbuf_owner_valid!=0)$fatal(1,"not idle before programming");
    path=$sformatf("%s/image-%02d.hex",vecdir,case_id);rfd=$fopen(path,"r");if(!rfd)$fatal(1,"image missing");
    while($fscanf(rfd,"%h %h",addr,word_data)==2)begin
     if(addr<0||addr>=8192)$fatal(1,"image capacity");
     @(negedge clk);sim_load=1;sim_addr=21'(addr);sim_data=word_data;
    end
    @(negedge clk);sim_load=0;$fclose(rfd);trace("image_ready",0);
   end else if($sscanf(line,"F %h %h",sb,pay)==2)send(pay,sb);
   else if($sscanf(line,"T %d",nwait)==1)begin
    repeat(nwait)@(negedge clk);
    if(dut.yacc_busy||dut.hbuf_owner_valid!=0)$fatal(1,"D commit exceeded guard");
    guard_checks++;trace("guard_complete",nwait);
   end else if(line.substr(0,0)=="S")begin wait_sync++;while(dones<wait_sync)@(negedge clk);end
   else if(line.substr(0,0)=="U")begin wait_y++;while(ys<wait_y)@(negedge clk);end
   else if(line.substr(0,0)=="Q")begin
    repeat(8)@(negedge clk);
    if(dut.sched_u.run_active_any||dut.yacc_busy||dut.hbuf_owner_valid!=0||dut.hup_valid||up_valid)$fatal(1,"leaked live operation");
    for(int b=0;b<2;b++)for(int s=0;s<64;s++)if(dut.yacc_u.vbit[b][s])$fatal(1,"Y valid leak");
    quiets++;trace("quiescent",quiets);
   end else $fatal(1,"bad script %s",line);
  end
  repeat(30)@(negedge clk);
  if(beats!=expected_beats||ys!=expected_ys||dones!=2*expected_cases||quiets!=expected_cases||takes!=expected_cases||releases!=expected_cases||stalls==0||guard_checks!=expected_cases)
   $fatal(1,"coverage beats=%0d ys=%0d done=%0d quiet=%0d take=%0d release=%0d stalls=%0d",beats,ys,dones,quiets,takes,releases,stalls);
  if(requests!=expected_cases*4494||returns!=requests||pe_accepts!=expected_cases*4320||pe_commits!=pe_accepts)
   $fatal(1,"transaction conservation req=%0d ret=%0d accept=%0d commit=%0d",requests,returns,pe_accepts,pe_commits);
  if($fscanf(efd,"%h %h",expected_sb,expected_data)==2)$fatal(1,"missing output");
  $fclose(tfd);$fclose(efd);$fclose(fd);
  $display("GU_MAPPING_PASS cases=%0d phits=%0d phases=%0d reusable=%0d stalls=%0d requests=%0d pe=%0d",quiets,beats,dones,quiets,stalls,requests,pe_accepts);
  $finish;
 end
endmodule
