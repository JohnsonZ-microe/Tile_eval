"""LAT=2 behavioral pe4_sram data after an idle validity-priming edge.

No reset port: contents persist; controller reset must not reset this object.
Unwritten bytes remain unknown via known_mask. Physical macros may differ.
"""
from config_replay import uint


class Lat2SramData:
    def __init__(self, width=256, depth=640):
        if type(width) is not int or width<=0 or width%8:raise ValueError('byte-aligned width required')
        if type(depth) is not int or depth<=0:raise ValueError('positive depth required')
        self.width,self.depth=width,depth
        self.memory={};self.address=None;self.valid=False
        self.output=dict(valid=False,data=0,known_mask=0,address=None)

    def _address(self,address):
        if type(address) is not int or not 0<=address<self.depth:raise ValueError('SRAM address outside depth')
        return address

    def tick(self, *, read=None, write=None):
        if read is not None:self._address(read)
        if write is not None:
            if not isinstance(write,tuple) or len(write)!=3:raise ValueError('write=(address,data,byte_enable) required')
            address,data,enable=write
            self._address(address);uint(data,self.width);uint(enable,self.width//8)
        before=dict(self.output)
        # rdata updates from the old registered address even without rvalid.
        data,known=self.memory.get(self.address,(0,0))
        self.output=dict(valid=self.valid,data=data,known_mask=known,address=self.address)
        if write is not None:
            address,value,enable=write
            old,known=self.memory.get(address,(0,0))
            mask=sum(255<<(8*i) for i in range(self.width//8) if enable>>i&1)
            self.memory[address]=((old&~mask)|(value&mask),known|mask)
        if read is not None:self.address=read
        self.valid=read is not None
        return dict(pre=before,post=dict(self.output))
