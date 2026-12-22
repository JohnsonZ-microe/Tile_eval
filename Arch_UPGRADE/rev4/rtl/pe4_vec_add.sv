// Row-serial ADD prototype. Inputs are eight *already widened* FP32 lanes;
// the boundary unpacker applies BF16/FP32 selection and branch rounding.
// Main vector completely loads bank A before any GPU residual is accepted.
// Output goes to B. Set out_bf16=0 when B feeds a fused Norm.
// Connect req/rsp to pe4_yacc_upgrade while holding its exclusive lease.
module pe4_vec_add (
    input logic clk, rst_n,
    input logic start_valid, bank_lease,
    output logic start_ready,
    input logic [12:0] element_count,
    input logic out_bf16,
    input logic main_valid,
    output logic main_ready,
    input logic [255:0] main_data,
    input logic residual_valid,
    output logic residual_ready,
    input logic [255:0] residual_data,
    output logic busy, done, error, main_loaded,
    output logic req_valid,
    input logic req_ready,
    output logic req_write, req_bank,
    output logic [9:0] req_row,
    output logic [255:0] req_data,
    output logic [31:0] req_be,
    input logic rsp_valid,
    output logic rsp_ready,
    input logic [255:0] rsp_data,
    input logic rsp_error
);
    import pe4_pkg::*;
    typedef enum logic [3:0] {IDLE, MAIN_IN, MAIN_REQ, MAIN_ACK,
        RES_IN, READ_REQ, READ_ACK, ADD_FIRE, ADD_WAIT, WRITE_REQ, WRITE_ACK} state_t;
    state_t state;
    logic [12:0] count, offset;
    logic [9:0] row;
    logic bf16_output;
    logic [255:0] main_row, residual_row, result_row;
    logic [31:0] sum [0:7];
    logic [7:0] sum_valid;
    logic fire_add, last_row;
    assign start_ready = rst_n && bank_lease && state == IDLE;
    assign busy = state != IDLE;
    assign main_ready = state == MAIN_IN;
    assign residual_ready = state == RES_IN;
    assign last_row = (offset + 13'd8 >= count);
    assign fire_add = state == ADD_FIRE;
    for (genvar i = 0; i < 8; i++) begin : add_lane
        pe3_add adder (.clk, .rst_n, .in_valid(fire_add), .bypass(1'b0),
            .left_value(main_row[32*i +: 32]),
            .right_value(residual_row[32*i +: 32]),
            .out_valid(sum_valid[i]), .result(sum[i]), .commit_value());
    end
    always_comb begin
        req_valid = state == MAIN_REQ || state == READ_REQ || state == WRITE_REQ;
        req_write = state != READ_REQ;
        req_bank = state == WRITE_REQ;
        req_row = row;
        req_data = state == WRITE_REQ ? result_row : main_row;
        req_be = 0;
        for (int i = 0; i < 8; i++)
            if (14'(offset) + 14'($unsigned(i)) < 14'(count)) req_be[4*i +: 4] = 4'hf;
        rsp_ready = state == MAIN_ACK || state == READ_ACK || state == WRITE_ACK;
    end
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            state <= IDLE; count <= 0; offset <= 0; row <= 0;
            bf16_output <= 0; main_row <= 0; residual_row <= 0; result_row <= 0;
            done <= 0; error <= 0; main_loaded <= 0;
        end else begin
            done <= 0; error <= 0;
            case (state)
                IDLE: if (start_valid && start_ready) begin
                    main_loaded <= 0;
                    if (element_count > 13'd5120) begin done <= 1; error <= 1; end
                    else if (element_count == 0) begin done <= 1; main_loaded <= 1; end
                    else begin
                        count <= element_count; offset <= 0; row <= 0;
                        bf16_output <= out_bf16; state <= MAIN_IN;
                    end
                end
                MAIN_IN: if (main_valid && main_ready) begin
                    main_row <= main_data; state <= MAIN_REQ;
                end
                MAIN_REQ: if (req_valid && req_ready) state <= MAIN_ACK;
                MAIN_ACK: if (rsp_valid && rsp_ready) begin
                    if (rsp_error) begin state <= IDLE; error <= 1; done <= 1; end
                    else if (last_row) begin
                        offset <= 0; row <= 0; main_loaded <= 1; state <= RES_IN;
                    end
                    else begin offset <= offset+13'd8; row <= row+10'd1; state <= MAIN_IN; end
                end
                RES_IN: if (residual_valid && residual_ready) begin
                    residual_row <= residual_data; state <= READ_REQ;
                end
                READ_REQ: if (req_valid && req_ready) state <= READ_ACK;
                READ_ACK: if (rsp_valid && rsp_ready) begin
                    if (rsp_error) begin state <= IDLE; error <= 1; done <= 1; end
                    else begin main_row <= rsp_data; state <= ADD_FIRE; end
                end
                ADD_FIRE: state <= ADD_WAIT;
                ADD_WAIT: if (&sum_valid) begin
                    for (int i = 0; i < 8; i++)
                        result_row[32*i +: 32] <= bf16_output ?
                            {fp32_to_bf16(sum[i]),16'b0} : sum[i];
                    state <= WRITE_REQ;
                end
                WRITE_REQ: if (req_valid && req_ready) state <= WRITE_ACK;
                WRITE_ACK: if (rsp_valid && rsp_ready) begin
                    if (rsp_error) begin state <= IDLE; error <= 1; done <= 1; end
                    else if (last_row) begin state <= IDLE; done <= 1; end
                    else begin offset <= offset+13'd8; row <= row+10'd1; state <= RES_IN; end
                end
                default: begin state <= IDLE; done <= 1; error <= 1; end
            endcase
        end
    end
endmodule
