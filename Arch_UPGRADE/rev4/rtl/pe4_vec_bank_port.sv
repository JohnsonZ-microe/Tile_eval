// Arch_UPGRADE v0.2: bounded raw-row portal, one request in flight.
// Connect to the EXISTING two y banks under a whole-bank exclusive lease.
// No arithmetic, datatype conversion or token ownership is hidden here.
module pe4_vec_bank_port (
    input logic clk, rst_n,
    input logic leased,
    input logic req_valid,
    output logic req_ready,
    input logic req_write, req_bank,
    input logic [9:0] req_row,
    input logic [255:0] req_data,
    input logic [31:0] req_be,
    output logic rsp_valid,
    input logic rsp_ready,
    output logic [255:0] rsp_data,
    output logic rsp_error,
    output logic idle,
    output logic mem_we, mem_re, mem_bank,
    output logic [9:0] mem_row,
    output logic [255:0] mem_data,
    output logic [31:0] mem_be,
    input logic [255:0] bank0_data, bank1_data,
    input logic bank0_valid, bank1_valid
);
    logic pending, pending_bank, fire;
    assign idle = !pending && !rsp_valid;
    assign req_ready = rst_n && leased && idle;
    assign fire = req_valid && req_ready;
    assign mem_we = fire && req_write && (req_row < 10'd640);
    assign mem_re = fire && !req_write && (req_row < 10'd640);
    assign mem_bank = req_bank;
    assign mem_row = req_row;
    assign mem_data = req_data;
    assign mem_be = req_be;
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            pending <= 0; pending_bank <= 0;
            rsp_valid <= 0; rsp_error <= 0; rsp_data <= 0;
        end else begin
            if (rsp_valid && rsp_ready) rsp_valid <= 0;
            if (fire) begin
                rsp_error <= (req_row >= 10'd640);
                rsp_data <= 0;
                if (req_row >= 10'd640 || req_write) begin
                    // Write is committed on this same edge by the SRAM.
                    rsp_valid <= 1;
                end else begin
                    pending <= 1;
                    pending_bank <= req_bank;
                end
            end
            if (pending && (pending_bank ? bank1_valid : bank0_valid)) begin
                rsp_data <= pending_bank ? bank1_data : bank0_data;
                rsp_error <= 0;
                rsp_valid <= 1;
                pending <= 0;
            end
        end
    end
endmodule
