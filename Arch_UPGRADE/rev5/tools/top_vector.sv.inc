    // ---- Rev5 vector integration: single physical YACC and RRAM ----
    logic vec_busy, vec_lock_req, vec_lock_grant, vec_resources_free, vec_conflict;
    logic vector_ports_idle, legacy_storage_idle, legacy_bus_quiet, pe_busy;
    logic v_cmd_valid,v_cmd_ready,protocol_fault,combined_fault;
    pe5_pkg::command_t v_cmd;
    logic data_valid,data_ready,coef_valid,coef_ready,release_valid;
    logic [7:0] data_kind,data_count,coef_stage;
    logic [31:0] data_op,data_epoch,data_offset,coef_op,coef_epoch,coef_value,release_op,release_epoch;
    logic [255:0] data_payload;
    logic bank_req_valid,bank_req_ready,bank_req_write,bank_req_bank,bank_rsp_valid,bank_rsp_ready,bank_rsp_error;
    logic [9:0] bank_req_row;
    logic [255:0] bank_req_data,bank_rsp_data;
    logic [31:0] bank_req_be;
    logic math_req_valid,math_req_ready,math_rsp_valid,math_rsp_ready;
    logic [1:0] math_req_op;
    logic [255:0] math_req_a,math_req_b,math_rsp_data;
    logic param_start_valid,param_start_ready,param_busy,param_error,param_out_valid,param_out_ready;
    logic [20:0] param_start_word,param_begin;
    logic [21:0] param_limit;
    logic [12:0] param_count;
    logic [1023:0] param_out_data;
    logic event_valid,event_ready,event_bf16,vec_up_valid,vec_up_ready,vec_link_idle;
    logic [7:0] event_kind,event_stage,event_count,vec_error_code;
    logic [31:0] event_op,event_epoch,event_offset;
    logic [255:0] event_data;
    logic [127:0] vec_up_payload;
    logic [23:0] vec_up_sideband;
    logic rr_phys_req,rr_phys_ready,rr_phys_valid,param_rr_req,param_rr_ready,param_rr_valid;
    logic [20:0] rr_phys_addr,param_rr_addr;
    logic [2:0] rr_outstanding;
    assign rr_phys_req=vec_lock_grant ? param_rr_req : rram_req;
    assign rr_phys_addr=vec_lock_grant ? param_rr_addr : rram_addr;
    assign rram_ready=!vec_lock_grant && rr_phys_ready;
    assign param_rr_ready=vec_lock_grant && rr_phys_ready;
    assign rram_valid=!vec_lock_grant && rr_phys_valid;
    assign param_rr_valid=vec_lock_grant && rr_phys_valid;
    always_ff @(posedge clk) begin
        if(!rst_n) rr_outstanding<=0;
        else case({rr_phys_req && rr_phys_ready,rr_phys_valid})
            2'b10: rr_outstanding<=rr_outstanding+1'b1;
            2'b01: rr_outstanding<=rr_outstanding-1'b1;
            default: ;
        endcase
    end
    assign vec_resources_free=!run_active && !pe_busy && !pe_in_valid && !pe_out_valid &&
        !yacc_load_valid && !yacc_commit_trigger &&
        (vec_lock_grant || (rr_outstanding==0 && legacy_bus_quiet));
    assign combined_fault=protocol_fault || (vec_busy && dn_valid && dn_sideband[2:0]<6);
    pe5_vec_link #(.TILE_INDEX(TILE_INDEX),.SOURCE_ID(int'(SRC_ID))) vec_link_u (
        .clk,.rst_n,.dn_valid,.dn_payload,.dn_sideband,.operation_busy(vec_busy),
        .can_begin(vec_resources_free && legacy_storage_idle),.protocol_fault,
        .cmd_valid(v_cmd_valid),.cmd_ready(v_cmd_ready),.cmd(v_cmd),
        .data_valid,.data_ready,.data_kind,.data_count,.data_op,.data_epoch,.data_offset,.data_payload,
        .coef_valid,.coef_ready,.coef_stage,.coef_op,.coef_epoch,.coef_value,
        .release_valid,.release_op,.release_epoch,
        .event_valid,.event_ready,.event_kind,.event_stage,.event_count,.event_op,.event_epoch,
        .event_offset,.event_data,.event_bf16,
        .up_valid(vec_up_valid),.up_ready(vec_up_ready),.up_payload(vec_up_payload),
        .up_sideband(vec_up_sideband),.idle(vec_link_idle));
    pe5_norm #(.TILE_INDEX(TILE_INDEX),.RRAM_WORDS(RRAM_WORDS)) norm_u (
        .clk,.rst_n,.cmd_valid(v_cmd_valid),.cmd_ready(v_cmd_ready),.cmd(v_cmd),
        .protocol_fault(combined_fault),.busy(vec_busy),.lock_req(vec_lock_req),
        .lock_grant(vec_lock_grant),.ports_idle(vector_ports_idle),
        .data_valid,.data_ready,.data_kind,.data_count,.data_op,.data_epoch,.data_offset,.data_payload,
        .coef_valid,.coef_ready,.coef_stage,.coef_op,.coef_epoch,.coef_value,
        .release_valid,.release_op,.release_epoch,
        .bank_req_valid,.bank_req_ready,.bank_req_write,.bank_req_bank,.bank_req_row,.bank_req_data,.bank_req_be,
        .bank_rsp_valid,.bank_rsp_ready,.bank_rsp_data,.bank_rsp_error,
        .math_req_valid,.math_req_ready,.math_req_op,.math_req_a,.math_req_b,
        .math_rsp_valid,.math_rsp_ready,.math_rsp_data,
        .param_start_valid,.param_start_ready,.param_start_word,.param_count,.param_begin,.param_limit,
        .param_busy,.param_error,.param_out_valid,.param_out_ready,.param_out_data,
        .event_valid,.event_ready,.event_kind,.event_stage,.event_count,.event_op,.event_epoch,
        .event_offset,.event_data,.event_bf16,.error_code(vec_error_code));
    pe5_param_reader param_u (
        .clk,.rst_n,.start_valid(param_start_valid),.start_ready(param_start_ready),
        .rram_lease(vec_lock_grant),.start_word(param_start_word),
        .param_word_begin(param_begin),.param_word_limit(param_limit),.element_count(param_count),
        .busy(param_busy),.done(),.error(param_error),.rr_req(param_rr_req),
        .rr_ready(param_rr_ready),.rr_addr(param_rr_addr),.rr_valid(param_rr_valid),.rr_data(rram_rdata),
        .out_valid(param_out_valid),.out_ready(param_out_ready),.out_data(param_out_data),
        .out_count(),.out_offset(),.out_last());
