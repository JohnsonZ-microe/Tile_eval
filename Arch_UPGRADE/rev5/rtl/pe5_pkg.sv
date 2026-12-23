package pe5_pkg;
    localparam logic [7:0] OP_RMS=2, OP_LN=3, OP_ADD=4;
    localparam logic [7:0] V_BEGIN=0, V_COEF=2, V_RELEASE=3, V_MAIN=4, V_RESIDUAL=5;
    localparam logic [7:0] U_STAT=8, U_RESULT=9, U_RESIDUAL=10, U_ACK=11, U_ERROR=12;
    localparam logic [7:0] ACK_BEGIN=1, ACK_MAIN_ROW=2, ACK_MAIN_READY=3,
        ACK_RES_ROW=4, ACK_SUM_READY=5, ACK_DONE=6, ACK_RELEASE=7;
    localparam logic [7:0] E_HEADER=1, E_PROTOCOL=2, E_NUMERIC=3, E_BANK=4, E_PARAM=5;
    typedef struct packed {
        logic [31:0] operation, token, group_id, epoch, d;
        logic [15:0] count;
        logic [7:0] tile, opcode, flags, dtypes;
        logic [31:0] gamma_base, beta_base, param_begin, param_limit;
        logic [31:0] epsilon, param_version, param_id, global_offset;
    } command_t;
    function automatic command_t decode_command(input logic [511:0] p);
        command_t c;
        c.opcode=p[23:16]; c.flags=p[31:24];
        c.operation=p[63:32]; c.token=p[95:64]; c.group_id=p[127:96]; c.epoch=p[159:128];
        c.d=p[191:160]; c.count=p[207:192]; c.tile=p[215:208]; c.dtypes=p[223:216];
        c.gamma_base=p[255:224]; c.beta_base=p[287:256]; c.param_begin=p[319:288];
        c.param_limit=p[351:320]; c.epsilon=p[383:352]; c.param_version=p[415:384];
        c.param_id=p[447:416]; c.global_offset=p[479:448];
        return c;
    endfunction
    function automatic logic finite32(input logic [31:0] x);
        return x[30:23] != 8'hff;
    endfunction
    // W8..W15 retain their existing CTX addresses.
    function automatic logic act_cfg_legal(input logic [31:0] c [0:7]);
        logic ok;
        ok=finite32(c[0])&&finite32(c[5])&&finite32(c[6])&&finite32(c[7]);
        ok=ok&&(!c[6][31]||c[6][30:0]==0)&&(!c[7][31]||c[7][30:0]==0);
        for (int k=1;k<=4;k++) ok=ok&&!pe4_pkg::fp32_is_nan(c[k]);
        return ok&&pe4_pkg::fp32_ge(c[2],c[1])&&pe4_pkg::fp32_ge(c[4],c[3]);
    endfunction
endpackage
