// Datatype boundary only; packet framing, valid lanes and handshakes belong
// to the caller. BF16 input uses payload[127:0] as eight consecutive values;
// FP32 input uses the full 256 bits. Internal y-bank words stay FP32-width.
module pe4_vec_unpack (
    input logic is_bf16,
    input logic [255:0] payload,
    output logic [255:0] fp32_row
);
    always_comb begin
        for (int i = 0; i < 8; i++)
            fp32_row[32*i +: 32] = is_bf16 ?
                {payload[16*i +: 16],16'b0} : payload[32*i +: 32];
    end
endmodule

module pe4_vec_pack (
    input logic is_bf16,
    input logic [255:0] fp32_row,
    output logic [255:0] payload
);
    import pe4_pkg::*;
    always_comb begin
        payload = 0;
        for (int i = 0; i < 8; i++)
            if (is_bf16) payload[16*i +: 16] = fp32_to_bf16(fp32_row[32*i +: 32]);
            else payload[32*i +: 32] = fp32_row[32*i +: 32];
    end
endmodule
