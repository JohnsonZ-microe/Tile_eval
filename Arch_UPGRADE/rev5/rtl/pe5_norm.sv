// Row-serial vector controller. All FP arithmetic goes through pe5_yacc's
// physical rowmath cells; this module contains no FP adder/multiplier/IP.
module pe5_norm #(
    parameter int TILE_INDEX=0, RRAM_WORDS=8192
) (
    input logic clk, rst_n,
    input logic cmd_valid,
    output logic cmd_ready,
    input pe5_pkg::command_t cmd,
    input logic protocol_fault,
    output logic busy, lock_req,
    input logic lock_grant, ports_idle,
    input logic data_valid,
    output logic data_ready,
    input logic [7:0] data_kind, data_count,
    input logic [31:0] data_op, data_epoch, data_offset,
    input logic [255:0] data_payload,
    input logic coef_valid,
    output logic coef_ready,
    input logic [7:0] coef_stage,
    input logic [31:0] coef_op, coef_epoch, coef_value,
    input logic release_valid,
    input logic [31:0] release_op, release_epoch,
    output logic bank_req_valid,
    input logic bank_req_ready,
    output logic bank_req_write, bank_req_bank,
    output logic [9:0] bank_req_row,
    output logic [255:0] bank_req_data,
    output logic [31:0] bank_req_be,
    input logic bank_rsp_valid,
    output logic bank_rsp_ready,
    input logic [255:0] bank_rsp_data,
    input logic bank_rsp_error,
    output logic math_req_valid,
    input logic math_req_ready,
    output logic [1:0] math_req_op,
    output logic [255:0] math_req_a, math_req_b,
    input logic math_rsp_valid,
    output logic math_rsp_ready,
    input logic [255:0] math_rsp_data,
    output logic param_start_valid,
    input logic param_start_ready,
    output logic [20:0] param_start_word,
    output logic [12:0] param_count,
    output logic [20:0] param_begin,
    output logic [21:0] param_limit,
    input logic param_busy, param_error,
    input logic param_out_valid,
    output logic param_out_ready,
    input logic [1023:0] param_out_data,
    output logic event_valid,
    input logic event_ready,
    output logic [7:0] event_kind, event_stage, event_count,
    output logic [31:0] event_op, event_epoch, event_offset,
    output logic [255:0] event_data,
    output logic event_bf16,
    output logic [7:0] error_code
);
    import pe5_pkg::*;
    import pe4_pkg::fp32_to_bf16;
    typedef enum logic [5:0] {IDLE, ACQUIRE, SEND_EVENT, MAIN_IN, MAIN_WRITE, MAIN_ACK,
        RES_IN, ADD_READ, ADD_READ_ACK, ALU_REQ, ALU_ACK, SUM_WRITE, SUM_ACK,
        SCAN_READ, SCAN_ACK, WAIT_COEF, OUT_READ, OUT_ACK, GAMMA_REQ, GAMMA_WAIT,
        BETA_REQ, BETA_WAIT, OUT_WRITE, OUT_WRITE_ACK, EXPORT_READ, EXPORT_ACK,
        FINISH, WAIT_RELEASE, RELEASING, ABORT_DRAIN} state_t;
    typedef enum logic [3:0] {A_ADD,A_CENTER_SCAN,A_SQUARE,A_RED0,A_RED1,A_RED2,A_ACC,
        A_CENTER_OUT,A_SCALE,A_GAMMA,A_BETA} action_t;
    state_t state, after_event;
    action_t action;
    command_t cfg;
    logic [12:0] offset;
    logic [3:0] lanes;
    logic [255:0] row_value, residual_row, write_row;
    logic [1023:0] gamma_word, beta_word;
    logic [31:0] accumulator, mean_value, scale_value;
    logic scan_mean, work_bank, output_bank, export_residual;
    logic [7:0] ev_kind, ev_stage, ev_count;
    logic [31:0] ev_offset;
    logic [255:0] ev_data;
    logic ev_bf16;
    logic last_row, bad_input, bad_math, bad_round, bad_export, header_ok;
    logic [255:0] incoming, masked_bank, rounded_row;
    logic [31:0] width_calc, offset_calc, count_calc, words_calc;
    logic [32:0] gamma_end, beta_end;

    assign width_calc = (cmd.d+32'd63)>>6;
    assign offset_calc = width_calc*32'(TILE_INDEX);
    assign count_calc = offset_calc >= cmd.d ? 0 :
                        cmd.d-offset_calc >= width_calc ? width_calc : cmd.d-offset_calc;
    assign words_calc = (32'(cmd.count)+31)>>5;
    assign gamma_end={1'b0,cmd.gamma_base}+{1'b0,words_calc};
    assign beta_end={1'b0,cmd.beta_base}+{1'b0,words_calc};
    always_comb begin
        header_ok = cmd.tile==8'(TILE_INDEX) && cmd.d>0 && cmd.d<=327680 &&
            cmd.count==count_calc && cmd.global_offset==offset_calc && cmd.count<=5120 &&
            (cmd.opcode==OP_ADD || cmd.opcode==OP_RMS || cmd.opcode==OP_LN) &&
            cmd.flags[7:4]==0 && cmd.dtypes[7:4]==0 && cmd.flags[3] &&
            (cmd.opcode!=OP_ADD || (cmd.flags[0] && !cmd.flags[1] && !cmd.flags[2])) &&
            (!cmd.flags[1] || cmd.flags[0]) && (!cmd.flags[2] || cmd.opcode==OP_LN);
        if (cmd.opcode!=OP_ADD) header_ok = header_ok && finite32(cmd.epsilon) &&
            !cmd.epsilon[31] && cmd.epsilon[30:0]!=0 &&
            cmd.param_limit<=RRAM_WORDS && cmd.param_limit<=32'h200000 &&
            cmd.param_begin<=cmd.param_limit && cmd.gamma_base>=cmd.param_begin &&
            gamma_end<={1'b0,cmd.param_limit} &&
            (!cmd.flags[2] || (cmd.beta_base>=cmd.param_begin && beta_end<={1'b0,cmd.param_limit}));
    end
    assign busy = state!=IDLE;
    assign lock_req = state!=IDLE && state!=RELEASING &&
        !(state==SEND_EVENT && ev_kind==U_ACK && ev_stage==ACK_RELEASE);
    assign cmd_ready = rst_n && state==IDLE;
    assign lanes = cfg.count>offset+13'd8 ? 4'd8 : 4'(cfg.count-offset);
    assign last_row = offset+13'd8>=cfg.count;
    assign data_ready = state==MAIN_IN || state==RES_IN || state==ABORT_DRAIN;
    assign coef_ready = state==WAIT_COEF || state==ABORT_DRAIN;
    always_comb begin
        incoming=0; masked_bank=0; rounded_row=0; bad_input=0; bad_math=0; bad_round=0; bad_export=0;
        for (int i=0;i<8;i++) begin
            if (i<lanes) begin
                incoming[32*i +: 32] = (state==MAIN_IN ? cfg.dtypes[0] : cfg.dtypes[1]) ?
                    {data_payload[16*i +: 16],16'b0} : data_payload[32*i +: 32];
                masked_bank[32*i +: 32]=bank_rsp_data[32*i +: 32];
                rounded_row[32*i +: 32]=cfg.dtypes[2] ?
                    {fp32_to_bf16(row_value[32*i +: 32]),16'b0} : row_value[32*i +: 32];
                bad_input |= !finite32(incoming[32*i +: 32]);
                bad_round |= !finite32({fp32_to_bf16(math_rsp_data[32*i +: 32]),16'b0});
                bad_export |= !finite32(masked_bank[32*i +: 32]) ||
                    ((export_residual ? cfg.dtypes[3] : cfg.dtypes[2]) &&
                    !finite32({fp32_to_bf16(masked_bank[32*i +: 32]),16'b0}));
            end
            bad_math |= !finite32(math_rsp_data[32*i +: 32]);
        end
    end
    always_comb begin
        bank_req_valid=cfg.count!=0 && (state==MAIN_WRITE || state==ADD_READ || state==SUM_WRITE ||
            state==SCAN_READ || state==OUT_READ || state==OUT_WRITE || state==EXPORT_READ);
        bank_req_write=state==MAIN_WRITE || state==SUM_WRITE || state==OUT_WRITE;
        bank_req_bank=0;
        if (state==SUM_WRITE) bank_req_bank=1;
        if (state==SCAN_READ || state==OUT_READ) bank_req_bank=work_bank;
        if (state==OUT_WRITE) bank_req_bank=output_bank;
        if (state==EXPORT_READ) bank_req_bank=export_residual ? work_bank : output_bank;
        bank_req_row=10'(offset>>3);
        bank_req_data=write_row;
        bank_req_be=0;
        for (int i=0;i<8;i++) if (i<lanes) bank_req_be[4*i +: 4]=4'hf;
        bank_rsp_ready=state==MAIN_ACK || state==ADD_READ_ACK || state==SUM_ACK ||
            state==SCAN_ACK || state==OUT_ACK || state==OUT_WRITE_ACK ||
            state==EXPORT_ACK || state==ABORT_DRAIN;
        math_req_valid=state==ALU_REQ;
        math_req_op=1; math_req_a=0; math_req_b=0;
        for (int i=0;i<8;i++) begin
            case (action)
                A_ADD: begin math_req_op=2; math_req_a[32*i +: 32]=row_value[32*i +: 32]; math_req_b[32*i +: 32]=residual_row[32*i +: 32]; end
                A_CENTER_SCAN,A_CENTER_OUT: if (i<lanes) begin math_req_a[32*i +: 32]=row_value[32*i +: 32]; math_req_b[32*i +: 32]={~mean_value[31],mean_value[30:0]}; end
                A_SQUARE: begin math_req_op=0; math_req_a[32*i +: 32]=row_value[32*i +: 32]; math_req_b[32*i +: 32]=row_value[32*i +: 32]; end
                A_RED0: if(i<4) begin math_req_a[32*i +: 32]=row_value[64*i +: 32]; math_req_b[32*i +: 32]=row_value[64*i+32 +: 32]; end
                A_RED1: if(i<2) begin math_req_a[32*i +: 32]=row_value[64*i +: 32]; math_req_b[32*i +: 32]=row_value[64*i+32 +: 32]; end
                A_RED2: if(i==0) begin math_req_a[31:0]=row_value[31:0]; math_req_b[31:0]=row_value[63:32]; end
                A_ACC: if(i==0) begin math_req_op=2; math_req_a[31:0]=accumulator; math_req_b[31:0]=row_value[31:0]; end
                A_SCALE: if(i<lanes) begin math_req_op=0; math_req_a[32*i +: 32]=row_value[32*i +: 32]; math_req_b[32*i +: 32]=scale_value; end
                A_GAMMA: if(i<lanes) begin math_req_op=0; math_req_a[32*i +: 32]=row_value[32*i +: 32]; math_req_b[32*i +: 32]=gamma_word[32*(int'(offset[4:0])+i) +: 32]; end
                A_BETA: if(i<lanes) begin math_req_a[32*i +: 32]=row_value[32*i +: 32]; math_req_b[32*i +: 32]=beta_word[32*(int'(offset[4:0])+i) +: 32]; end
                default: ;
            endcase
        end
        math_rsp_ready=state==ALU_ACK || state==ABORT_DRAIN;
        param_start_valid=state==GAMMA_REQ || state==BETA_REQ;
        param_start_word=21'((state==BETA_REQ ? cfg.beta_base : cfg.gamma_base)+(32'(offset)>>5));
        param_count=cfg.count-offset>=32 ? 13'd32 : 13'(cfg.count-offset);
        param_begin=21'(cfg.param_begin); param_limit=22'(cfg.param_limit);
        param_out_ready=state==GAMMA_WAIT || state==BETA_WAIT || state==ABORT_DRAIN;
    end
    assign event_valid=state==SEND_EVENT;
    assign event_kind=ev_kind; assign event_stage=ev_stage; assign event_count=ev_count;
    assign event_op=cfg.operation; assign event_epoch=cfg.epoch; assign event_offset=ev_offset;
    assign event_data=ev_data; assign event_bf16=ev_bf16;
    task automatic emit(input logic [7:0] kind,stage,n,input logic [31:0] at,
                        input logic [255:0] value,input logic bf,input state_t next_state);
        ev_kind<=kind; ev_stage<=stage; ev_count<=n; ev_offset<=at;
        ev_data<=value; ev_bf16<=bf; after_event<=next_state; state<=SEND_EVENT;
    endtask
    task automatic fail(input logic [7:0] code);
        error_code<=code; state<=ABORT_DRAIN;
    endtask
    task automatic start_scan();
        offset<=0; accumulator<=0;
        scan_mean<=cfg.opcode==OP_LN;
        if(cfg.count==0) emit(U_STAT,cfg.opcode==OP_LN ? 8'd0 : 8'd1,0,0,0,0,WAIT_COEF);
        else state<=SCAN_READ;
    endtask
    task automatic start_output_math();
        action<=cfg.opcode==OP_LN ? A_CENTER_OUT : A_SCALE; state<=ALU_REQ;
    endtask
    always_ff @(posedge clk) begin
        if(!rst_n) begin
            state<=IDLE; after_event<=IDLE; action<=A_ADD; cfg<='0;
            offset<=0; row_value<=0; residual_row<=0; write_row<=0;
            accumulator<=0; mean_value<=0; scale_value<=0; gamma_word<=0; beta_word<=0;
            scan_mean<=0; work_bank<=0; output_bank<=0; export_residual<=0;
            ev_kind<=0; ev_stage<=0; ev_count<=0; ev_offset<=0; ev_data<=0; ev_bf16<=0;
            error_code<=0;
        end else begin
            case(state)
                IDLE: if(cmd_valid && cmd_ready) begin
                    cfg<=cmd; error_code<=0; offset<=0; accumulator<=0; mean_value<=0;
                    gamma_word<=0; beta_word<=0; export_residual<=0;
                    work_bank<=cmd.flags[0]; output_bank<=cmd.opcode==OP_ADD ? 1'b1 : !cmd.flags[0];
                    if(!header_ok) fail(E_HEADER); else state<=ACQUIRE;
                end
                ACQUIRE: if(lock_grant) begin
                    scan_mean<=cfg.opcode==OP_LN;
                    emit(U_ACK,cfg.count==0 ? ACK_MAIN_READY : ACK_BEGIN,0,0,0,0,
                        cfg.count==0 ? (cfg.flags[0] ? RES_IN : SCAN_READ) : MAIN_IN);
                end
                SEND_EVENT: if(event_valid && event_ready) state<=after_event;
                MAIN_IN: if(data_valid && data_ready) begin
                    if(data_op!=cfg.operation || data_epoch!=cfg.epoch || data_kind!=V_MAIN ||
                       data_offset!=32'(offset) || data_count!=8'(lanes)) fail(E_PROTOCOL);
                    else if(bad_input) fail(E_NUMERIC);
                    else begin write_row<=incoming; state<=MAIN_WRITE; end
                end
                MAIN_WRITE: if(bank_req_valid && bank_req_ready) state<=MAIN_ACK;
                MAIN_ACK: if(bank_rsp_valid) begin
                    if(bank_rsp_error) fail(E_BANK);
                    else if(last_row) begin
                        offset<=0;
                        emit(U_ACK,ACK_MAIN_READY,0,0,0,0,cfg.flags[0] ? RES_IN : SCAN_READ);
                        accumulator<=0; scan_mean<=cfg.opcode==OP_LN;
                    end else begin
                        offset<=offset+13'd8;
                        emit(U_ACK,ACK_MAIN_ROW,0,32'(offset+13'd8),0,0,MAIN_IN);
                    end
                end
                RES_IN: if(cfg.count==0) begin
                    if(cfg.opcode==OP_ADD) emit(U_ACK,ACK_DONE,0,0,0,0,WAIT_RELEASE);
                    else start_scan();
                end else if(data_valid && data_ready) begin
                    if(data_op!=cfg.operation || data_epoch!=cfg.epoch || data_kind!=V_RESIDUAL ||
                       data_offset!=32'(offset) || data_count!=8'(lanes)) fail(E_PROTOCOL);
                    else if(bad_input) fail(E_NUMERIC);
                    else begin residual_row<=incoming; state<=ADD_READ; end
                end
                ADD_READ: if(bank_req_valid && bank_req_ready) state<=ADD_READ_ACK;
                ADD_READ_ACK: if(bank_rsp_valid) begin
                    if(bank_rsp_error) fail(E_BANK);
                    else begin row_value<=masked_bank; action<=A_ADD; state<=ALU_REQ; end
                end
                ALU_REQ: if(math_req_valid && math_req_ready) state<=ALU_ACK;
                ALU_ACK: if(math_rsp_valid) begin
                    if(bad_math || (bad_round && cfg.dtypes[2] &&
                        ((action==A_ADD && cfg.opcode==OP_ADD) ||
                         (action==A_GAMMA && !cfg.flags[2]) || action==A_BETA))) fail(E_NUMERIC);
                    else begin
                        row_value<=math_rsp_data;
                        state<=ALU_REQ;
                        case(action)
                            A_ADD: begin
                                for(int i=0;i<8;i++) write_row[32*i +: 32]<=cfg.opcode==OP_ADD && cfg.dtypes[2] ?
                                    {fp32_to_bf16(math_rsp_data[32*i +: 32]),16'b0} : math_rsp_data[32*i +: 32];
                                state<=SUM_WRITE;
                            end
                            A_CENTER_SCAN: action<=A_SQUARE;
                            A_SQUARE: action<=A_RED0;
                            A_RED0: action<=A_RED1;
                            A_RED1: action<=A_RED2;
                            A_RED2: action<=A_ACC;
                            A_ACC: begin
                                accumulator<=math_rsp_data[31:0];
                                if(last_row) emit(U_STAT,scan_mean ? 8'd0 : 8'd1,0,0,
                                    {208'b0,cfg.count,math_rsp_data[31:0]},0,WAIT_COEF);
                                else begin offset<=offset+13'd8; state<=SCAN_READ; end
                            end
                            A_CENTER_OUT: action<=A_SCALE;
                            A_SCALE: action<=A_GAMMA;
                            A_GAMMA: if(cfg.flags[2]) action<=A_BETA;
                                else begin
                                    for(int i=0;i<8;i++) write_row[32*i +: 32]<=cfg.dtypes[2] ?
                                        {fp32_to_bf16(math_rsp_data[32*i +: 32]),16'b0} : math_rsp_data[32*i +: 32];
                                    state<=OUT_WRITE;
                                end
                            A_BETA: begin
                                for(int i=0;i<8;i++) write_row[32*i +: 32]<=cfg.dtypes[2] ?
                                    {fp32_to_bf16(math_rsp_data[32*i +: 32]),16'b0} : math_rsp_data[32*i +: 32];
                                state<=OUT_WRITE;
                            end
                            default: fail(E_PROTOCOL);
                        endcase
                    end
                end
                SUM_WRITE: if(bank_req_valid && bank_req_ready) state<=SUM_ACK;
                SUM_ACK: if(bank_rsp_valid) begin
                    if(bank_rsp_error) fail(E_BANK);
                    else if(last_row) begin
                        offset<=0;
                        if(cfg.opcode==OP_ADD) state<=EXPORT_READ;
                        else start_scan();
                    end else begin
                        offset<=offset+13'd8;
                        emit(U_ACK,ACK_RES_ROW,0,32'(offset+13'd8),0,0,RES_IN);
                    end
                end
                SCAN_READ: if(cfg.count==0) begin
                    scan_mean<=cfg.opcode==OP_LN;
                    emit(U_STAT,cfg.opcode==OP_LN ? 8'd0 : 8'd1,0,0,0,0,WAIT_COEF);
                end else if(bank_req_valid && bank_req_ready) state<=SCAN_ACK;
                SCAN_ACK: if(bank_rsp_valid) begin
                    if(bank_rsp_error) fail(E_BANK);
                    else begin row_value<=masked_bank; action<=scan_mean ? A_RED0 :
                        cfg.opcode==OP_LN ? A_CENTER_SCAN : A_SQUARE; state<=ALU_REQ; end
                end
                WAIT_COEF: if(coef_valid && coef_ready) begin
                    if(coef_op!=cfg.operation || coef_epoch!=cfg.epoch || coef_stage!=(scan_mean ? 0 : 1)) fail(E_PROTOCOL);
                    else if(!finite32(coef_value) || (!scan_mean && (coef_value[31] || coef_value[30:0]==0))) fail(E_NUMERIC);
                    else begin
                        offset<=0; accumulator<=0;
                        if(scan_mean) begin
                            mean_value<=coef_value; scan_mean<=0;
                            if(cfg.count==0) emit(U_STAT,1,0,0,0,0,WAIT_COEF);
                            else state<=SCAN_READ;
                        end else begin
                            scale_value<=coef_value;
                            if(cfg.count==0) emit(U_ACK,ACK_DONE,0,0,0,0,WAIT_RELEASE);
                            else state<=OUT_READ;
                        end
                    end
                end
                OUT_READ: if(bank_req_valid && bank_req_ready) state<=OUT_ACK;
                OUT_ACK: if(bank_rsp_valid) begin
                    if(bank_rsp_error) fail(E_BANK);
                    else begin
                        row_value<=masked_bank;
                        if(offset[4:0]==0) state<=GAMMA_REQ; else start_output_math();
                    end
                end
                GAMMA_REQ: if(param_start_valid && param_start_ready) state<=GAMMA_WAIT;
                GAMMA_WAIT: if(param_error) fail(E_PARAM);
                    else if(param_out_valid) begin
                        gamma_word<=param_out_data;
                        if(cfg.flags[2]) state<=BETA_REQ; else start_output_math();
                    end
                BETA_REQ: if(param_start_valid && param_start_ready) state<=BETA_WAIT;
                BETA_WAIT: if(param_error) fail(E_PARAM);
                    else if(param_out_valid) begin beta_word<=param_out_data; start_output_math(); end
                OUT_WRITE: if(bank_req_valid && bank_req_ready) state<=OUT_WRITE_ACK;
                OUT_WRITE_ACK: if(bank_rsp_valid) begin
                    if(bank_rsp_error) fail(E_BANK);
                    else if(last_row) begin offset<=0; state<=EXPORT_READ; end
                    else begin offset<=offset+13'd8; state<=OUT_READ; end
                end
                EXPORT_READ: if(bank_req_valid && bank_req_ready) state<=EXPORT_ACK;
                EXPORT_ACK: if(bank_rsp_valid) begin
                    if(bank_rsp_error) fail(E_BANK);
                    else if(bad_export) fail(E_NUMERIC);
                    else begin
                        emit(export_residual ? U_RESIDUAL : U_RESULT,0,8'(lanes),32'(offset),
                            masked_bank,export_residual ? cfg.dtypes[3] : cfg.dtypes[2],EXPORT_READ);
                        if(last_row) begin
                            offset<=0;
                            if(!export_residual && cfg.flags[1]) export_residual<=1;
                            else after_event<=FINISH;
                        end else offset<=offset+13'd8;
                    end
                end
                FINISH: emit(U_ACK,ACK_DONE,0,0,0,0,WAIT_RELEASE);
                WAIT_RELEASE: if(release_valid) begin
                    if(release_op!=cfg.operation || release_epoch!=cfg.epoch) fail(E_PROTOCOL);
                    else if(ports_idle && !param_busy) state<=RELEASING;
                end
                RELEASING: if(!lock_grant) begin
                    emit(U_ACK,ACK_RELEASE,0,0,0,0,IDLE);
                    // SEND_EVENT after release must not reacquire the lease.
                end
                ABORT_DRAIN: if(ports_idle && !param_busy)
                    emit(U_ERROR,error_code,0,0,0,0,WAIT_RELEASE);
                default: fail(E_PROTOCOL);
            endcase
            if(protocol_fault && state!=IDLE && state!=ABORT_DRAIN &&
               !(state==SEND_EVENT && ev_kind==U_ERROR)) fail(E_PROTOCOL);
            if(release_valid && state!=IDLE && state!=WAIT_RELEASE && state!=ABORT_DRAIN) fail(E_PROTOCOL);
        end
    end
endmodule
