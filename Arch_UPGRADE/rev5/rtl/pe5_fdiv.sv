// FP32 RNE division, 29 registered stages, II=1. No reciprocal approximation.
module pe5_fdiv (
    input logic clk, rst_n, in_valid,
    input logic [31:0] a, b,
    output logic out_valid,
    output logic [31:0] result
);
    import pe4_pkg::*;
    logic [31:0] rounded;
    logic v0, v1, vr;
    logic [31:0] a0, b0, special1, packed27;
    logic sign1, exceptional1;
    logic [23:0] na, nb;
    logic signed [12:0] ea, eb;
    logic [24:0] valid_q, sign_q, exceptional_q;
    logic [23:0] denominator [0:24], remainder_q [0:24];
    logic [24:0] quotient [0:24];
    logic signed [12:0] exponent_q [0:24];
    logic [31:0] special_q [0:24];
    function automatic logic [23:0] norm_sig(input logic [31:0] x);
        int lead;
        if (x[30:23] != 0) return {1'b1,x[22:0]};
        lead=0;
        for (int j=0;j<23;j++) if (x[j]) lead=j;
        return {1'b0,x[22:0]} << (23-lead);
    endfunction
    function automatic logic signed [12:0] norm_exp(input logic [31:0] x);
        int lead;
        if (x[30:23] != 0) return 13'(int'(x[30:23])-127);
        lead=0;
        for (int j=0;j<23;j++) if (x[j]) lead=j;
        return 13'(lead-149);
    endfunction
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            v0<=0; v1<=0; vr<=0; out_valid<=0; result<=0;
            valid_q[0]<=0; a0<=0; b0<=0; packed27<=0;
        end else begin
            v0<=in_valid; v1<=v0; valid_q[0]<=v1;
            vr<=valid_q[24]; out_valid<=vr;
            if (in_valid) begin a0<=a; b0<=b; end
            if (v0) begin
                na<=norm_sig(a0); nb<=norm_sig(b0);
                ea<=norm_exp(a0); eb<=norm_exp(b0);
                sign1<=a0[31]^b0[31];
                exceptional1<=fp32_is_nan(a0)||fp32_is_nan(b0)||
                    a0[30:0]==0||b0[30:0]==0||
                    a0[30:0]==31'h7f800000||b0[30:0]==31'h7f800000;
                if (fp32_is_nan(a0)||fp32_is_nan(b0)||
                    (a0[30:0]==0&&b0[30:0]==0)||
                    (a0[30:0]==31'h7f800000&&b0[30:0]==31'h7f800000)) special1<=CANON_NAN;
                else if (b0[30:0]==0||a0[30:0]==31'h7f800000)
                    special1<={a0[31]^b0[31],8'hff,23'b0};
                else special1<={a0[31]^b0[31],31'b0};
            end
            if (v1) begin
                denominator[0]<=nb; quotient[0]<=25'd1;
                if (na>=nb) begin remainder_q[0]<=na-nb; exponent_q[0]<=ea-eb; end
                else begin remainder_q[0]<=24'(({1'b0,na}<<1)-{1'b0,nb}); exponent_q[0]<=ea-eb-13'sd1; end
                sign_q[0]<=sign1; exceptional_q[0]<=exceptional1; special_q[0]<=special1;
            end
            if (valid_q[24]) packed27<=rounded;
            if (vr) result<=packed27;
        end
    end
    for (genvar k=1;k<=24;k++) begin : digits
        wire [24:0] twice_remainder={remainder_q[k-1],1'b0};
        wire take_bit=twice_remainder>={1'b0,denominator[k-1]};
        always_ff @(posedge clk) begin
            if (!rst_n) valid_q[k]<=0;
            else begin
                valid_q[k]<=valid_q[k-1];
                if (valid_q[k-1]) begin
                    denominator[k]<=denominator[k-1];
                    remainder_q[k]<=24'(take_bit ? twice_remainder-{1'b0,denominator[k-1]} : twice_remainder);
                    quotient[k]<={quotient[k-1][23:0],take_bit};
                    exponent_q[k]<=exponent_q[k-1]; sign_q[k]<=sign_q[k-1];
                    exceptional_q[k]<=exceptional_q[k-1]; special_q[k]<=special_q[k-1];
                end
            end
        end
    end
    logic [25:0] kept;
    logic guard_bit, sticky_bit;
    int shift_count, final_exp;
    always_comb begin
        rounded={sign_q[24],31'b0}; kept=0; guard_bit=0; sticky_bit=0;
        final_exp=int'(exponent_q[24]);
        shift_count=final_exp>=-126 ? 1 : -125-final_exp;
        if (exceptional_q[24]) rounded=special_q[24];
        else if (final_exp>127) rounded={sign_q[24],8'hff,23'b0};
        else if (shift_count<=25) begin
            kept={1'b0,quotient[24]}>>shift_count;
            guard_bit=quotient[24][shift_count-1];
            sticky_bit=(remainder_q[24]!=0)||
                ((quotient[24]&((25'd1<<(shift_count-1))-25'd1))!=0);
            if (guard_bit&&(sticky_bit||kept[0])) kept=kept+26'd1;
            if (final_exp>=-126) begin
                if (kept[24]) begin kept=kept>>1; final_exp=final_exp+1; end
                if (final_exp>127) rounded={sign_q[24],8'hff,23'b0};
                else rounded={sign_q[24],8'(final_exp+127),kept[22:0]};
            end else if (kept[23]) rounded={sign_q[24],8'h01,23'b0};
            else rounded={sign_q[24],8'h00,kept[22:0]};
        end
    end
endmodule
