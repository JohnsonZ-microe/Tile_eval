"""PE transaction error classification from accepted input bits.

Matches tile_pe_v3 decode metadata, not floating-point arithmetic exceptions.
No timing, sticky register or operand fetch is inferred by this function.
"""
from config_replay import uint


def classify(*, fmt, col_base, token_mask, weights, activations, wscales, ascales):
    for value,width in ((fmt,3),(col_base,7),(token_mask,4),(weights,1024),
                        (activations,1024),(wscales,256),(ascales,32)):
        uint(value,width)
    ncols=(8,4,4,4,8,2,0,0)[fmt]
    if fmt>5 or col_base+ncols>80 or token_mask==0:
        return 2  # malformed transactions bypass numeric decode
    numeric=False
    if 1<=fmt<=3:
        numeric=any(((weights>>(8*i))&127)==127 for i in range(ncols*32))
    if fmt in (0,1):
        numeric |= any(((wscales>>(32*c))&255)==255 for c in range(ncols))
    for lane in range(4):
        if token_mask & (1<<lane):
            numeric |= ((ascales>>(8*lane))&255)==255
            numeric |= any(((activations>>(256*lane+8*i))&127)==127 for i in range(32))
    return int(numeric)
