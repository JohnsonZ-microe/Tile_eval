"""Freeze native Rev4 dependencies and derive isolated, reproducible variants."""
import argparse
import hashlib
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = next(p for p in HERE.parents if (p/'NPU_eval').is_dir())
VARIANTS = {
    'baseline': (36, False), 'rf8': (8, False),
    'rram_ii1': (36, True), 'rf8_rram_ii1': (8, True),
}
def digest(data): return hashlib.sha256(data).hexdigest()
def replace_once(source, old, new, count=1):
    if source.count(old) != count:
        raise ValueError('unreviewed source structure: '+old[:100])
    return source.replace(old, new)
def config(name):
    interval, continuous = VARIANTS[name]
    return dict(schema=1, variant=name, rf_reaccept_cycles=interval,
                pe_commit_delay=35, rram_latency=3, rram_ii=1 if continuous else None,
                rram_credits=3, rq_depth=4, same_edge_credit=continuous,
                same_edge_pop_push=continuous, traversal='k_outer_group_inner')
def derive(relative, source, name):
    interval, continuous = VARIANTS[name]
    if relative == 'Tile_eval/rev3/rtl/tile_pe_v3.sv' and interval == 8:
        start=source.index('            if (metadata[COMMIT_DELAY-1].valid')
        end=source.index('\n        end',start)
        block=source[start:end]
        block=replace_once(block,'metadata[COMMIT_DELAY-1]','metadata[6]',6)
        source=source[:start]+block+source[end:]
    if relative == 'Tile_eval/rev4/rtl/pe4_sram.sv' and continuous:
        source=replace_once(source,
            "assign rd_ready = (outstanding < 2'(RRAM_CREDITS));",
            "assign rd_ready = rst_n && ((outstanding < 2'(RRAM_CREDITS)) || rd_valid);")
    if relative == 'Tile_eval/rev4/rtl/pe4_sched.sv' and continuous:
        source=replace_once(source,"rq_cnt < 3'd4", "(rq_cnt < 3'd4 || cons_fire)",2)
    return source
def prepare():
    frozen=HERE/'frozen'
    manifest=HERE/'sources.json'
    if not manifest.exists():
        if frozen.exists(): raise ValueError('incomplete freeze; use a new study directory')
        prefixes=['Tile_eval/rev3/rtl','Tile_eval/rev3/model','Tile_eval/rev3/docs','Tile_eval/rev3/tb','Tile_eval/rev3/syn',
                  'Tile_eval/rev4/rtl','Tile_eval/rev4/model','Tile_eval/rev4/tb',
                  'Tile_eval/rev4/scripts','Tile_eval/rev4/docs','Tile_eval/rev4/syn',
                  'Tile_eval/model','NPU_eval/generic','NPU_eval/rev4',
                  'NPU_eval/af','NPU_eval/animation']
        sources={}
        allowed={'.py','.sv','.svh','.hex','.f','.tcl','.sh','.md','.json'}
        for prefix in prefixes:
            for p in (ROOT/prefix).rglob('*'):
                if not p.is_file() or p.suffix not in allowed: continue
                rel=p.relative_to(ROOT)
                if any(x in rel.parts for x in ('__pycache__','audit','results','logs','vectors','tests')): continue
                data=p.read_bytes(); target=frozen/rel
                target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(data)
                sources[rel.as_posix()]=digest(data)
        manifest.write_text(json.dumps(dict(schema=1,sources=sources),indent=2),encoding='utf8')
    sources=json.loads(manifest.read_text(encoding='utf8'))['sources']
    for rel,sha in sources.items():
        if digest((frozen/rel).read_bytes())!=sha: raise ValueError('frozen source changed: '+rel)
    for name in VARIANTS:
        out=HERE/'variants'/name
        out.mkdir(parents=True,exist_ok=True)
        outputs={}
        # Keep original module names inside disjoint compile roots for original benches.
        for rel,sha in sources.items():
            if not rel.startswith('Tile_eval/'): continue
            data=(frozen/rel).read_bytes()
            if rel.endswith('.sv'):
                data=derive(rel,data.decode('utf8'),name).encode('utf8')
            target=out/rel; target.parent.mkdir(parents=True,exist_ok=True)
            if target.exists() and target.read_bytes()!=data: raise ValueError('variant changed: '+str(target))
            target.write_bytes(data);outputs[rel]=digest(data)
        (out/'manifest.json').write_text(json.dumps(dict(config=config(name),sources_sha256=digest(manifest.read_bytes()),files=outputs),indent=2),encoding='utf8')
    (HERE/'profiles.json').write_text(json.dumps({n:config(n) for n in VARIANTS},indent=2),encoding='utf8')
    print(json.dumps(dict(frozen_files=len(sources),variants=list(VARIANTS))))
if __name__=='__main__': prepare()
