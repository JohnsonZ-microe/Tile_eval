"""Command-driven Y numerical/control/SRAM composition.

D buffer input is the upstream weighted FP32 result, not a modeled PE dot
product. Arithmetic sample times follow the current 4/7-stage RTL chain.
"""
from config_replay import uint
from fp32_bits import multiply,add
from y_drain_payload import fp32_to_bf16
from y_memory_replay import YMemoryReplay


class YNumericReplay(YMemoryReplay):
    def __init__(self):
        self.words={}
        super().__init__(self._take_write)
        self.dbuf=[[0]*4 for _ in range(80)]
        self.weights=(0,)*4;self.bias=(0,)*80;self.bias_enabled=False
        self.snapshot=(False,)*4;self.job=None;self.clock=0

    def _take_write(self,bank,address):
        key=(bank,address)
        if key not in self.words:raise ValueError('write before numerical result')
        return self.words.pop(key)

    def tick(self, *, load=None,commit=None,drain=None,ready=False,rst_n=True):
        command=None
        if commit is not None:
            if set(commit)!={'bank','mask','slots','weights','bias','bias_enabled'}:
                raise ValueError('explicit numeric COMMIT fields required')
            if len(commit['weights'])!=4 or len(commit['bias'])!=80:
                raise ValueError('four weights and 80 BF16 bias values required')
            for weight in commit['weights']:uint(weight,32)
            for bias in commit['bias']:uint(bias,16)
            if type(commit['bias_enabled']) is not bool:raise ValueError('boolean bias enable required')
            command={k:commit[k] for k in ('bank','mask','slots')}
        if load is not None:
            if set(load)!={'base','cen','data'}:raise ValueError('explicit load fields required')
            uint(load['base'],7);uint(load['cen'],8);uint(load['data'],1024)
        c=self.control.commit
        lane,row=c.lane,c.row
        accepting=rst_n and c.state=='idle' and command is not None
        stages=[]
        if rst_n and self.job is not None:
            job=self.job;age=self.clock-job['start'];lane,row=job['lane'],job['row']
            if age==1:
                job['wb']=[multiply(self.weights[lane],self.bias[8*row+i]<<16 if self.bias_enabled else 0) for i in range(8)]
                stages.append('multiply_sample')
            if age==4:
                job['old']=dict(self.memory[job['bank']].output)
                stages.append('old_y_capture')
            if age==6:
                job['term']=[fp32_to_bf16(add(self.dbuf[8*row+i][lane],job['wb'][i]))<<16 for i in range(8)]
                stages.append('bias_add_sample')
            if age==14:
                old=job['old']
                if self.snapshot[lane]:
                    if not old['valid'] or old['address']!=job['address'] or old['known_mask']!=(1<<256)-1:
                        raise ValueError('unknown or wrong-address old Y for valid snapshot')
                job['result']=sum(add((old['data']>>(32*i))&0xffffffff if self.snapshot[lane] else 0,job['term'][i])<<(32*i) for i in range(8))
                stages.append('y_add_sample')
            if age==20:
                self.words[(job['bank'],job['address'])]=job['result']
                self.job=None
                stages.append('y_add_result')
        event=super().tick(commit=command,drain=drain,ready=ready,rst_n=rst_n)
        if not rst_n:
            # super applies any pre-edge physical write before flushing state.
            self.words.clear();self.job=None;self.clock=0
            self.dbuf=[[0]*4 for _ in range(80)]
            self.snapshot=(False,)*4
        else:
            if accepting:
                self.weights=tuple(commit['weights']);self.bias=tuple(commit['bias'])
                self.bias_enabled=commit['bias_enabled'];self.snapshot=event['control']['commit_snapshot']
            request=event['control']['commit']['read']
            if request is not None:
                if self.job is not None:raise ValueError('overlapping numerical row jobs')
                self.job=dict(start=self.clock,bank=request[0],address=request[1],lane=c.lane,row=c.row)
            # Registered D-buffer writes occur after arithmetic input sampling.
            if load is not None:
                for i in range(8):
                    col=load['base']+i
                    if col<80 and load['cen']>>i&1:
                        self.dbuf[col]=[(load['data']>>(32*(i*4+l)))&0xffffffff for l in range(4)]
            self.clock+=1
        event['arithmetic_stages']=stages
        return event
