// Opcode values are user-confirmed. Tree types/subtypes are a WORKING DRAFT,
// not a frozen wire ABI; legacy receivers must not silently accept them.
package arch_upgrade_pkg;
    typedef enum logic [7:0] {
        ING_STEP=8'h01, ING_RMSNORM=8'h02, ING_LAYERNORM=8'h03, ING_ADD=8'h04
    } opcode_t;
    localparam logic [2:0] DOWN_VEC_CTRL = 3'd6, DOWN_VEC_DATA = 3'd7;
    localparam logic [1:0] UP_VEC = 2'd3;
    typedef enum logic [3:0] {
        VC_BEGIN=0, VC_PARAM_REF=1, VC_COEF=2, VC_RELEASE=3,
        VD_MAIN=4, VD_RESIDUAL=5,
        VU_STAT=8, VU_RESULT=9, VU_RESIDUAL=10, VU_ACK=11, VU_ERROR=12
    } vector_subtype_draft_t;
endpackage
