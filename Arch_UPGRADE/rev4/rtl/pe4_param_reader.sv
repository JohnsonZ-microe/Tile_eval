// RAW_FP32 parameter reader: 128 B = 32 IEEE FP32 values, no scale decode.
// External arbiter grants exclusive RRAM ownership AFTER MAC prefetch drains.
// One outstanding RRAM read and one 128-B holding register bound buffering.
// param_word_limit is an exclusive 22-bit limit; legal word range is
// [param_word_begin, param_word_limit), within the physical RRAM map.
module pe4_param_reader (
    input logic clk, rst_n,
    input logic start_valid,
    output logic start_ready,
    input logic rram_lease,
    input logic [20:0] start_word, param_word_begin,
    input logic [21:0] param_word_limit,
    input logic [12:0] element_count,
    output logic busy, done, error,
    output logic rr_req,
    input logic rr_ready,
    output logic [20:0] rr_addr,
    input logic rr_valid,
    input logic [1023:0] rr_data,
    output logic out_valid,
    input logic out_ready,
    output logic [1023:0] out_data,
    output logic [5:0] out_count,
    output logic [12:0] out_offset,
    output logic out_last
);
    typedef enum logic [1:0] {IDLE, ISSUE, WAIT_R, HOLD} state_t;
    state_t state;
    logic [20:0] address;
    logic [12:0] remaining, offset;
    logic [21:0] start_end;
    assign start_end = {1'b0, start_word} +
                       ((22'(element_count) + 22'd31) >> 5);
    assign start_ready = rst_n && (state == IDLE) && rram_lease;
    assign busy = (state != IDLE);
    assign rr_req = rst_n && (state == ISSUE) && rram_lease;
    assign rr_addr = address;
    assign out_valid = (state == HOLD);
    assign out_count = remaining >= 13'd32 ? 6'd32 : 6'(remaining);
    assign out_offset = offset;
    assign out_last = remaining <= 13'd32;
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            state <= IDLE; address <= 0; remaining <= 0; offset <= 0;
            done <= 0; error <= 0; out_data <= 0;
        end else begin
            done <= 0; error <= 0;
            case (state)
                IDLE: if (start_valid && start_ready) begin
                    if (element_count > 13'd5120 ||
                        {1'b0, start_word} < {1'b0, param_word_begin} ||
                        start_end > param_word_limit ||
                        param_word_limit > 22'h200000) begin
                        error <= 1; done <= 1;
                    end else if (element_count == 0) begin
                        done <= 1;
                    end else begin
                        address <= start_word; remaining <= element_count;
                        offset <= 0; state <= ISSUE;
                    end
                end
                ISSUE: if (rr_req && rr_ready) state <= WAIT_R;
                WAIT_R: if (rr_valid) begin
                    out_data <= rr_data; state <= HOLD;
                end
                HOLD: if (out_valid && out_ready) begin
                    if (out_last) begin state <= IDLE; done <= 1; end
                    else begin
                        remaining <= remaining - 13'd32;
                        offset <= offset + 13'd32;
                        address <= address + 21'd1;
                        state <= ISSUE;
                    end
                end
                default: begin state <= IDLE; done <= 1; error <= 1; end
            endcase
        end
    end
endmodule
