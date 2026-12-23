// Four lanes; legacy latency 24, general latency 64, II=1 in both modes.
// Configuration is constant until the current ACT batch drains.
module pe5_act (
    input logic clk, rst_n, in_valid,
    input logic [31:0] g [0:3], u [0:3], w [0:3],
    input logic [15:0] gb, ub,
    input logic [31:0] cfg [0:7],
    output logic out_valid,
    output logic [15:0] h [0:3]
);
    import pe4_pkg::*;
    logic [31:0] cfg_q [0:7];
    logic legacy;
    logic [63:0] v;
    wire pipe_busy=legacy ? (|v[22:0]) : (|v[62:0]);
    logic [31:0] gr [0:3], ur [0:3], ag [0:3], au [0:3];
    logic [15:0] gbr, ubr;
    logic [3:0] av, uv, mv;
    logic [31:0] qg [0:3], qu [0:3];
    logic [31:0] gd [0:34][0:3], ud [0:34][0:3], wd [0:58][0:3];
    logic [31:0] ar [0:3], dg [0:3], du [0:3], tg [0:3], tu [0:3];
    logic [15:0] scode [0:3], tgcode [0:3], tucode [0:3];
    logic [31:0] sig [0:3], gs [0:3], us [0:3], up_offset [0:3];
    logic [31:0] sd [0:35][0:3], gsd [0:6][0:3], bd [0:3][0:3];
    logic [31:0] m1 [0:3], m2 [0:3], m3 [0:3];
    always_comb begin
        legacy=1;
        for (int k=0;k<8;k++) if (cfg_q[k]!=V41_ACT[k]) legacy=0;
    end
    for (genvar t=0;t<4;t++) begin : lane
        pe3_add addg(.clk,.rst_n,.in_valid(v[0]),.bypass(1'b0),
            .left_value(gr[t]),.right_value({gbr,16'b0}),.out_valid(av[t]),.result(ag[t]),.commit_value());
        pe3_add addu(.clk,.rst_n,.in_valid(v[0]),.bypass(1'b0),
            .left_value(ur[t]),.right_value({ubr,16'b0}),.out_valid(uv[t]),.result(au[t]),.commit_value());
        pe4_fmul alpha_mul(.clk,.rst_n,.in_valid(!legacy&&v[8]),
            .a(qg[t]),.b(cfg_q[0]),.out_valid(),.result(ar[t]));
        pe5_fdiv divg(.clk,.rst_n,.in_valid(!legacy&&v[8]&&(|cfg_q[6][30:0])),
            .a(qg[t]),.b(cfg_q[6]),.out_valid(),.result(dg[t]));
        pe5_fdiv divu(.clk,.rst_n,.in_valid(!legacy&&v[8]&&(|cfg_q[7][30:0])),
            .a(qu[t]),.b(cfg_q[7]),.out_valid(),.result(du[t]));
        pe4_sigmoid_rom sigmoid(.clk,.code(scode[t]),.value(sig[t]));
        pe5_tanh_rom tanhg(.clk,.code(tgcode[t]),.value(tg[t]));
        pe5_tanh_rom tanhu(.clk,.code(tucode[t]),.value(tu[t]));
        pe4_fmul scaleg(.clk,.rst_n,.in_valid(!legacy&&v[39]&&(|cfg_q[6][30:0])),
            .a(tg[t]),.b(cfg_q[6]),.out_valid(),.result(gs[t]));
        pe4_fmul scaleu(.clk,.rst_n,.in_valid(!legacy&&v[39]&&(|cfg_q[7][30:0])),
            .a(tu[t]),.b(cfg_q[7]),.out_valid(),.result(us[t]));
        pe3_add offsetu(.clk,.rst_n,.in_valid(!legacy&&v[43]),.bypass(cfg_q[5][30:0]==0),
            .left_value(cfg_q[5]),.right_value(cfg_q[7][30:0]==0 ? ud[34][t] : us[t]),
            .out_valid(),.result(up_offset[t]),.commit_value());
        pe4_fmul mul1(.clk,.rst_n,.in_valid(legacy?v[10]:v[50]),
            .a(legacy?gd[1][t]:gsd[6][t]),.b(legacy?sig[t]:sd[35][t]),.out_valid(),.result(m1[t]));
        pe4_fmul mul2(.clk,.rst_n,.in_valid(legacy?v[14]:v[54]),
            .a(m1[t]),.b(legacy?ud[5][t]:bd[3][t]),.out_valid(),.result(m2[t]));
        pe4_fmul mul3(.clk,.rst_n,.in_valid(legacy?v[18]:v[58]),
            .a(m2[t]),.b(legacy?wd[18][t]:wd[58][t]),.out_valid(mv[t]),.result(m3[t]));
    end
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            v<=0; out_valid<=0; gbr<=0; ubr<=0;
            for (int k=0;k<8;k++) cfg_q[k]<=V41_ACT[k];
            for (int t=0;t<4;t++) begin gr[t]<=0; ur[t]<=0; qg[t]<=0; qu[t]<=0; h[t]<=0; end
        end else begin
            v<=legacy ? {40'b0,v[22:0],in_valid} : {v[62:0],in_valid}; out_valid<=mv[0];
            if (in_valid) begin
                if (!pipe_busy) for (int k=0;k<8;k++) cfg_q[k]<=cfg[k];
                gbr<=gb; ubr<=ub;
                for (int t=0;t<4;t++) begin gr[t]<=g[t]; ur[t]<=u[t]; wd[0][t]<=w[t]; end
            end
            for (int t=0;t<4;t++) begin
                if (av[t]) begin
                    qg[t]<=fp32_clamp({fp32_to_bf16(ag[t]),16'b0},cfg_q[1],cfg_q[2]);
                    qu[t]<=fp32_clamp({fp32_to_bf16(au[t]),16'b0},cfg_q[3],cfg_q[4]);
                end
                scode[t]<=legacy?qg[t][31:16]:fp32_to_bf16(ar[t]);
                tgcode[t]<=fp32_to_bf16(dg[t]); tucode[t]<=fp32_to_bf16(du[t]);
                gd[0][t]<=qg[t]; ud[0][t]<=qu[t];
                for (int k=1;k<=34;k++) begin gd[k][t]<=gd[k-1][t]; ud[k][t]<=ud[k-1][t]; end
                for (int k=1;k<=58;k++) wd[k][t]<=wd[k-1][t];
                sd[0][t]<=sig[t]; for (int k=1;k<=35;k++) sd[k][t]<=sd[k-1][t];
                gsd[0][t]<=cfg_q[6][30:0]==0 ? gd[34][t] : gs[t];
                for (int k=1;k<=6;k++) gsd[k][t]<=gsd[k-1][t];
                bd[0][t]<=up_offset[t]; for (int k=1;k<=3;k++) bd[k][t]<=bd[k-1][t];
                if (mv[t]) h[t]<=fp32_to_bf16(m3[t]);
            end
        end
    end
`ifndef SYNTHESIS
    always @(posedge clk) if (rst_n&&in_valid&&pipe_busy)
        for (int k=0;k<8;k++) assert(cfg[k]===cfg_q[k]) else $fatal(1,"ACT configuration changed before drain");
`endif
endmodule
