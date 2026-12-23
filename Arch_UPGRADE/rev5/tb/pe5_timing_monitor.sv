// Testbench-only lightweight cycle capture. Never part of synthesizable RTL.
`timescale 1ns/1ps
module pe5_timing_monitor (
    input logic clk, rst_n,
    input logic [2:0] req_fire, rsp_valid, rsp_fire,
    input logic [7:0] detail [0:2],
    input logic [31:0] operation,
    input logic [7:0] stage,
    input logic [12:0] row,
    input logic lock_grant,
    input logic event_fire,
    input logic [7:0] event_kind,event_stage,
    input logic up_valid, down_valid,
    input logic [7:0] down_kind,
    input logic [31:0] down_operation,
    input logic [2:0] down_type,
    input logic [1:0] credit_return,
    input logic act_in,act_out,act_legacy
);
    integer fd=0,epoch=-1;
    longint unsigned edge_id=0,seq[0:2]='{default:0};
    longint unsigned pending_id[0:2],act_seq=0;
    logic [2:0] pending=0,visible=0;
    integer saved_op[0:2],saved_stage[0:2],saved_row[0:2],saved_detail[0:2];
    bit resetting=1,old_lock=0;
    longint unsigned act_ids[$];
    integer act_modes[$];
    longint unsigned popped_id;
    integer popped_mode;
    string destination;
    function automatic string channel(input integer p);
        case(p) 0:return "bank"; 1:return "math"; default:return "param"; endcase
    endfunction
    task automatic record(input string sample,ev,input longint signed ident,
                          input integer op,st,rr,dd);
        $fdisplay(fd,"%0d,%0d,%s,%s,%0d,%0d,%0d,%0d,%0d",epoch,edge_id,sample,ev,ident,op,st,rr,dd);
    endtask
    initial if($value$plusargs("TIMING_TRACE=%s",destination)) begin
        fd=$fopen(destination,"w");
        if(!fd) $fatal(1,"cannot open TIMING_TRACE");
        $fdisplay(fd,"epoch,cycle,sample,event,transaction,operation,stage,row,detail");
    end
    always @(posedge clk) if(fd) begin
        if(!rst_n) begin
            // A new epoch explicitly cancels old pending work.
            resetting=1;pending=0;visible=0;old_lock=0;
            act_ids.delete();act_modes.delete();
        end else begin
            if(resetting) begin
                epoch++;edge_id=0;resetting=0;act_seq=0;
                for(int p=0;p<3;p++) seq[p]=0;
                record("pre","reset",-1,-1,-1,-1,0);
            end
            for(int p=0;p<3;p++) begin
                if(rsp_fire[p]) begin
                    if(!pending[p] || !visible[p]) $fatal(1,"timing response without visible request p=%0d",p);
                    record("pre",{channel(p),"_rsp_fire"},pending_id[p],saved_op[p],saved_stage[p],saved_row[p],saved_detail[p]);
                    pending[p]=0;visible[p]=0;
                end
                if(req_fire[p]) begin
                    if(pending[p]) $fatal(1,"timing overlapping port request p=%0d",p);
                    pending[p]=1;visible[p]=0;pending_id[p]=seq[p];seq[p]++;
                    saved_op[p]=int'(operation);saved_stage[p]=int'(stage);saved_row[p]=int'(row);saved_detail[p]=int'(detail[p]);
                    record("pre",{channel(p),"_req"},pending_id[p],saved_op[p],saved_stage[p],saved_row[p],saved_detail[p]);
                end
            end
            if(event_fire) record("pre","event_fire",-1,int'(operation),int'(event_stage),int'(row),int'(event_kind));
            if(up_valid) record("pre","up_observed",-1,int'(operation),int'(stage),int'(row),0);
            if(down_valid) record("pre",down_type>=6 ? "down" : "legacy_down",-1,int'(down_operation),int'(down_type),int'(row),int'(down_kind));
            if(|credit_return) record("pre","credit",-1,int'(operation),int'(stage),int'(row),int'(credit_return));
            if(act_in) begin
                act_ids.push_back(act_seq);act_modes.push_back(act_legacy ? 24 : 64);
                record("pre","act_req",act_seq,int'(operation),-1,-1,act_legacy ? 24 : 64);act_seq++;
            end
            #1;
            for(int p=0;p<3;p++) if(pending[p] && rsp_valid[p] && !visible[p]) begin
                record("post",{channel(p),"_rsp_visible"},pending_id[p],saved_op[p],saved_stage[p],saved_row[p],saved_detail[p]);
                visible[p]=1;
            end
            if(lock_grant!=old_lock) begin
                record("post",lock_grant ? "lock_grant" : "lock_release",-1,int'(operation),int'(stage),-1,0);
                old_lock=lock_grant;
            end
            if(act_out) begin
                if(act_ids.size()==0) $fatal(1,"timing orphan ACT output");
                popped_id=act_ids.pop_front();popped_mode=act_modes.pop_front();
                record("post","act_rsp_visible",popped_id,int'(operation),-1,-1,popped_mode);
            end
            edge_id++;
        end
    end
    final if(fd) begin
        $fdisplay(fd,"%0d,%0d,post,trace_end,-1,-1,-1,-1,%0d",epoch,edge_id,int'(pending));
        $fclose(fd);
    end
endmodule
