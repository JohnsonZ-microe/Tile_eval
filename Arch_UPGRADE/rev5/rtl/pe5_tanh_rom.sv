// BF16 -> FP32 tanh. Odd symmetry; identity below 2^-12, saturation at 16.
// 2048 x 32 bits, synchronous one-cycle response including all bypasses.
module pe5_tanh_rom #(parameter HEXFILE="pe5_tanh_rom.hex") (
    input logic clk,
    input logic [15:0] code,
    output logic [31:0] value
);
    wire [14:0] magnitude=code[14:0];
    wire [10:0] address=11'(magnitude-15'h3980);
    logic sign_q, nan_q, small_q, large_q;
    logic [31:0] identity_q, table_value;
`ifdef PE4_MEM_BLACKBOX
    pe4_bb_rom #(.DEPTH(2048),.WIDTH(32)) bb_i(.clk(clk),.code(address),.value(table_value));
`else
    logic [31:0] rom [0:2047];
    initial begin
        string path;
        if (!$value$plusargs("TANH_HEX=%s",path)) path=HEXFILE;
        $readmemh(path,rom);
    end
    always_ff @(posedge clk) table_value<=rom[address];
`endif
    always_ff @(posedge clk) begin
        sign_q<=code[15]; nan_q<=magnitude>15'h7f80;
        small_q<=magnitude<15'h3980; large_q<=magnitude>=15'h4180;
        identity_q<={code,16'b0};
    end
    always_comb begin
        if (nan_q) value=32'h7fc00000;
        else if (small_q) value=identity_q;
        else if (large_q) value={sign_q,31'h3f800000};
        else value={sign_q,table_value[30:0]};
    end
endmodule
