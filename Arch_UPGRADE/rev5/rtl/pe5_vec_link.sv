// Rev5 vector packet adapter. Down is broadcast WITHOUT ready: one row slot,
// explicitly credited by ACK events. Control coefficients have a separate slot.
module pe5_vec_link #(parameter int TILE_INDEX=0, SOURCE_ID=16) (
    input logic clk,rst_n,
    input logic dn_valid,
    input logic [511:0] dn_payload,
    input logic [31:0] dn_sideband,
    input logic operation_busy, can_begin,
    output logic protocol_fault,
    output logic cmd_valid,
    input logic cmd_ready,
    output pe5_pkg::command_t cmd,
    output logic data_valid,
    input logic data_ready,
    output logic [7:0] data_kind,data_count,
    output logic [31:0] data_op,data_epoch,data_offset,
    output logic [255:0] data_payload,
    output logic coef_valid,
    input logic coef_ready,
    output logic [7:0] coef_stage,
    output logic [31:0] coef_op,coef_epoch,coef_value,
    output logic release_valid,
    output logic [31:0] release_op,release_epoch,
    input logic event_valid,
    output logic event_ready,
    input logic [7:0] event_kind,event_stage,event_count,
    input logic [31:0] event_op,event_epoch,event_offset,
    input logic [255:0] event_data,
    input logic event_bf16,
    output logic up_valid,
    input logic up_ready,
    output logic [127:0] up_payload,
    output logic [23:0] up_sideband,
    output logic idle
);
    import pe5_pkg::*;
    import pe4_pkg::fp32_to_bf16;
    logic tx_busy,reject_pending,row_credit,coef_credit;
    logic [383:0] packet;
    logic [1:0] tx_index,tx_length;
    logic [31:0] tx_op,reject_op,reject_epoch;
    logic [127:0] header;
    logic [255:0] packed_data;
    command_t decoded;
    assign decoded=decode_command(dn_payload);
    assign header={event_offset,event_epoch,event_op,event_count,event_stage,8'd1,event_kind};
    always_comb begin
        packed_data=event_data;
        if(event_bf16) begin
            packed_data=0;
            for(int i=0;i<8;i++) if(i<event_count)
                packed_data[16*i +: 16]=fp32_to_bf16(event_data[32*i +: 32]);
        end
    end
    assign event_ready=!tx_busy && !reject_pending;
    assign up_valid=tx_busy;
    assign up_payload=packet[128*tx_index +: 128];
    assign up_sideband={4'b0,2'b0,(tx_index+2'd1==tx_length),tx_op[7:0],7'(SOURCE_ID),2'd3};
    assign idle=!tx_busy && !cmd_valid && !data_valid && !coef_valid && !reject_pending;
    always_ff @(posedge clk) begin
        if(!rst_n) begin
            cmd_valid<=0; cmd<='0; data_valid<=0; coef_valid<=0;
            data_kind<=0; data_count<=0; data_op<=0; data_epoch<=0; data_offset<=0; data_payload<=0;
            coef_stage<=0; coef_op<=0; coef_epoch<=0; coef_value<=0;
            release_valid<=0; release_op<=0; release_epoch<=0; protocol_fault<=0;
            tx_busy<=0; packet<=0; tx_index<=0; tx_length<=0; tx_op<=0;
            reject_pending<=0; reject_op<=0; reject_epoch<=0; row_credit<=0; coef_credit<=0;
        end else begin
            protocol_fault<=0; release_valid<=0;
            if(cmd_valid && cmd_ready) cmd_valid<=0;
            if(data_valid && data_ready) data_valid<=0;
            if(coef_valid && coef_ready) coef_valid<=0;
            if(dn_valid && dn_sideband[2:0]==6 && dn_payload[215:208]==8'(TILE_INDEX)) begin
                case(dn_payload[7:0])
                    V_BEGIN: begin
                        if(operation_busy || cmd_valid || !can_begin) begin
                            if(operation_busy) protocol_fault<=1;
                            else if(!reject_pending) begin
                                reject_pending<=1; reject_op<=dn_payload[63:32]; reject_epoch<=dn_payload[159:128];
                            end else protocol_fault<=1;
                        end else begin
                            cmd<=decoded; cmd_valid<=1; row_credit<=0; coef_credit<=0;
                            if(dn_payload[15:8]!=1 || dn_payload[511:480]!=0 || dn_sideband[31:3]!=0)
                                cmd.flags[7]<=1; // controller produces ordered header error
                        end
                    end
                    V_COEF: if(!operation_busy || !coef_credit || coef_valid || dn_payload[15:8]!=1 || dn_sideband[31:3]!=0 ||
                        dn_payload[95:64]!=cmd.token || dn_payload[127:96]!=cmd.group_id)
                        protocol_fault<=1;
                    else begin
                        coef_credit<=0;
                        coef_valid<=1; coef_op<=dn_payload[63:32]; coef_epoch<=dn_payload[159:128];
                        coef_stage<=dn_payload[199:192]; coef_value<=dn_payload[191:160];
                    end
                    V_RELEASE: if(!operation_busy || dn_payload[15:8]!=1 || dn_sideband[31:3]!=0 ||
                        dn_payload[95:64]!=cmd.token || dn_payload[127:96]!=cmd.group_id) protocol_fault<=1;
                    else begin release_valid<=1; release_op<=dn_payload[63:32]; release_epoch<=dn_payload[159:128]; end
                    default: protocol_fault<=1;
                endcase
            end
            if(dn_valid && dn_sideband[2:0]==7 && dn_payload[23:16]==8'(TILE_INDEX)) begin
                if(!operation_busy || !row_credit || data_valid || dn_payload[15:8]!=1 || dn_sideband[31:3]!=0 ||
                    dn_payload[511:384]!=0 || (dn_payload[7:0]!=V_MAIN && dn_payload[7:0]!=V_RESIDUAL))
                    protocol_fault<=1;
                else begin
                    row_credit<=0; data_valid<=1; data_kind<=dn_payload[7:0]; data_count<=dn_payload[31:24];
                    data_op<=dn_payload[63:32]; data_epoch<=dn_payload[95:64];
                    data_offset<=dn_payload[127:96]; data_payload<=dn_payload[383:128];
                end
            end
            if(!tx_busy) begin
                if(reject_pending) begin
                    packet<={256'b0,32'b0,reject_epoch,reject_op,8'b0,E_PROTOCOL,8'd1,U_ERROR};
                    tx_busy<=1; tx_index<=0; tx_length<=1; tx_op<=reject_op; reject_pending<=0;
                end else if(event_valid && event_ready) begin
                    packet<={packed_data,header}; tx_busy<=1; tx_index<=0; tx_op<=event_op;
                    if(event_kind==U_RESULT || event_kind==U_RESIDUAL) tx_length<=event_bf16 ? 2 : 3;
                    else if(event_kind==U_STAT) tx_length<=2;
                    else tx_length<=1;
                end
            end else if(up_valid && up_ready) begin
                if(tx_index+2'd1==tx_length) begin
                    tx_busy<=0;
                    if(packet[7:0]==U_STAT) coef_credit<=1;
                    if(packet[7:0]==U_ACK &&
                        (packet[23:16]==ACK_BEGIN || packet[23:16]==ACK_MAIN_ROW ||
                         packet[23:16]==ACK_RES_ROW ||
                         (packet[23:16]==ACK_MAIN_READY && cmd.flags[0] && cmd.count!=0))) row_credit<=1;
                    if(packet[7:0]==U_ERROR || (packet[7:0]==U_ACK && packet[23:16]==ACK_RELEASE)) begin
                        row_credit<=0; coef_credit<=0;
                    end
                end
                else tx_index<=tx_index+2'd1;
            end
        end
    end
endmodule
