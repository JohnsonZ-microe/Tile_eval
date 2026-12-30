"""Logical GU operand selection from raw X/XS flits.

Requires already validated ordering/ownership. This is not a physical SRAM
or FIFO timing model. Missing active-lane data is rejected, never zero-filled.
Inactive lanes are canonicalized to zero for masked PE error classification.
"""
from config_replay import uint


def select_gu_operands(flits, *, pass_id, tokens, kb):
    uint(pass_id,8)
    if type(tokens) is not int or not 1 <= tokens <= 4:
        raise ValueError('tokens must be 1..4')
    if type(kb) is not int or not 0 <= kb < 160:
        raise ValueError('native GU block required')
    needed={(kind,lane,index) for kind,index in ((1,kb//2),(2,kb//64)) for lane in range(tokens)}
    found={}
    for row in flits:
        if row['event']!='down':raise ValueError('raw down inputs only')
        sb=uint(row['sideband'],32)
        if (sb>>3)&255 != pass_id:continue
        key=(sb&7,(sb>>11)&7,(sb>>14)&1023)
        if key not in needed:continue
        if key in found:raise ValueError('duplicate operand identity')
        payload=uint(int(row['payload'],16),512)
        found[key]=payload
    if set(found)!=needed:raise ValueError('missing active-lane X/XS operand')
    acts=scales=0
    for lane in range(tokens):
        acts |= ((found[(1,lane,kb//2)]>>(256*(kb%2)))&((1<<256)-1))<<(256*lane)
        scales |= ((found[(2,lane,kb//64)]>>(8*(kb%64)))&255)<<(8*lane)
    return dict(activations=acts,ascales=scales)
