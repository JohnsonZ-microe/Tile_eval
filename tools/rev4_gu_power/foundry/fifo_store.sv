// Synchronous SRAM queue head adapter. Pointers/count remain in pe4_bus.
module pe4_foundry_fifo_store(
    input logic clk, rst_n,
    input logic wr,
    input logic [6:0] wa,
    input logic [533:0] wd,
    input logic advance,
    input logic nonempty_next,
    input logic [6:0] next_head,
    output wire [533:0] head
);
    wire select_new=rst_n && advance && nonempty_next;
    wire write_enable=rst_n && wr;
    wire bypass=select_new && write_enable && wa==next_head;
    wire read_enable=select_new && !bypass;
    logic use_bypass;
    logic [533:0] bypass_data;
    wire [543:0] macro_q;
    wire [543:0] padded={10'b0,wd};
    always_ff @(posedge clk) begin
        if (!rst_n) use_bypass <= 1'b0;
        else if (select_new) begin
            use_bypass <= bypass;
            if (bypass) bypass_data <= wd;
        end
    end
    for (genvar s=0;s<4;s++) begin : payload
        pe4_foundry_dp128x128 macro_i(
            .clk(clk),.wr(write_enable),.wa(wa),.wd(padded[128*s+:128]),
            .mask_n(128'b0),.rd(read_enable),.ra(next_head),.q(macro_q[128*s+:128]));
    end
    pe4_foundry_dp128x32 metadata(
        .clk(clk),.wr(write_enable),.wa(wa),.wd(padded[512+:32]),
        .mask_n(32'b0),.rd(read_enable),.ra(next_head),.q(macro_q[512+:32]));
    assign head=use_bypass ? bypass_data : macro_q[533:0];
endmodule
