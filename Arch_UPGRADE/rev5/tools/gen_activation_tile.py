"""Full CTRL/GU/ACT/HUP/D/Y replay with nonzero bias-driven activations.
Matrix weights are zero: expected GU is independently known, avoiding an
ACT model inside the matrix oracle. All traffic uses real Tile interfaces.
"""
from pathlib import Path
import sys,importlib.util,json,hashlib
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from model.activation import PRESETS,configurations,activation,bits
spec=importlib.util.spec_from_file_location('old_vector_helpers',str(ROOT/'baseline/Tile_eval/rev4/model/vectors.py'))
v=importlib.util.module_from_spec(spec);spec.loader.exec_module(v)

def generate(out):
    out.mkdir(parents=True,exist_ok=True);image={};flits=[];expect=[]
    configs=[('swiglu',PRESETS['swiglu']),('oai',PRESETS['oai']),('situ',PRESETS['situ']),('clamp10',PRESETS['clamp10']),configurations()[4]]
    configs.append(('situ_again',PRESETS['situ']))
    for n,(name,cfg) in enumerate(configs):
        ctx=n%2;base=64+4096*n;tag=20+n;bank=n%2;slots=[n*4+l for l in range(4)]
        weights=[bits(0.5),bits(1),bits(1.5),bits(-1)]
        ref=v.TileRef(image,0,True)
        for address in range(base,base+ref.gu_words+ref.d_words+3):image[address]=0
        gates=[bits(x)>>16 for x in (0.25,2,8,-2,12,-12,4,0.5,-0.5)]*4
        ups=[bits(x)>>16 for x in (1,8,25,-8,40,-40,0.5,-1,4)]*4
        codes=gates+ups+[0]*80
        for j,code in enumerate(codes):image[base+ref.gu_words+ref.d_words+j//64]|=code<<(16*(j%64))
        ctxw=v.make_ctx_words(0,base,True);ctxw[8:]=cfg
        for k,word in enumerate(ctxw):flits.append(v.ctrl_line(0,1,0x100+0x80*ctx+4*k,word))
        flits.append(v.ctrl_line(0,1,0x140+0x80*ctx,0))
        def cmd(phase):return v.cmd_payload(phase,4,base,bank,bank,slots,weights,n)|(ctx<<11)
        flits.append(v.dn_line('CMD',tag,0,0,cmd(0)))
        for grp in range(3):
            for lane in range(4):flits.append(v.dn_line('XS',tag,lane,grp,int.from_bytes(bytes([127]*64),'little')))
            for j in range(16 if grp==2 else 32):
                for lane in range(4):flits.append(v.dn_line('X',tag,lane,32*grp+j,0))
        h=[[activation(0,0,weights[l],cfg,gates[j],ups[j]) for j in range(36)] for l in range(4)]
        expect.extend(ref.hup_beats(h,4,tag))
        flits.append(v.dn_line('CMD',tag,0,0,cmd(1)))
        for lane in range(4):
            for idx in range(72):
                payload=sum((h[lane][idx*32+j] if idx*32+j<36 else 0)<<(16*j) for j in range(32))
                flits.append(v.dn_line('H',tag,lane,idx,payload))
        for lane in range(4):
            ref.v[bank].add(slots[lane])
            for j in range(80):ref.y[(bank,slots[lane],j)]=0
            expect.extend(ref.drain_beats(bank,slots[lane],0,80,0,True,(bank<<7)|(slots[lane]<<1)))
            flits.append(v.ctrl_line(0,0,(bank<<6)|slots[lane],(1<<16)|(80<<8)))
    (out/'flits.txt').write_text('\n'.join(flits)+'\n')
    (out/'expect.txt').write_text('\n'.join('U %d %02x %d %d %032x'%(b['type'],b['tag'],b['last'],b['segment'],b['payload']) for b in expect)+'\n')
    (out/'rram.hex').write_text('\n'.join('%08x %0256x'%(a,image[a]) for a in sorted(image))+'\n')
    (out/'checks.txt').write_text('%d %d %d %d 0\n'%(len(flits),len(expect),len(configs)*2,len(configs)*4))
    for p in out.glob('*.txt'):p.write_bytes(p.read_text().encode('ascii'))
    for p in out.glob('*.hex'):p.write_bytes(p.read_text().encode('ascii'))
    info={'contract':'ACT-FIXED-ROM-1','configurations':[n for n,c in configs],'ctx_sequence':[n%2 for n in range(len(configs))],
          'flits':len(flits),'beats':len(expect),'sync1':len(configs)*2,'files':{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(out.glob('*.txt'))}}
    info['files']['rram.hex']=hashlib.sha256((out/'rram.hex').read_bytes()).hexdigest()
    (out/'manifest.json').write_text(json.dumps(info,indent=2)+'\n');print(json.dumps(info))
if __name__=='__main__':generate(ROOT/'tests/activation_tile_vectors')
