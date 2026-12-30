"""Build original, common numerical inputs locally; remote runner needs stdlib only."""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
from prepare import HERE, config

def sha(path): return hashlib.sha256(path.read_bytes()).hexdigest()

def generate(out, suite):
    if out.exists(): raise ValueError('new validation input directory required')
    out.mkdir(parents=True)
    # Load the frozen source only, never installed/user-working-tree modules.
    import candidate
    from rf8_vectors import BASE, schedule
    spec=importlib.util.spec_from_file_location('frozen_tile_vectors',HERE/'frozen/Tile_eval/rev4/model/vectors.py')
    tile=importlib.util.module_from_spec(spec);spec.loader.exec_module(tile)
    samples,coverage=BASE.stimuli(817,suite)
    arrays={}
    for interval in (36,8):
        dest=out/('array'+str(interval));dest.mkdir()
        rows,rf,stats=schedule(samples,interval)
        inputs='rst valid fmt weights activations ascales wscales mask base first last tag'.split()
        outputs='valid done tag mask colmask base error sticky results busy ready'.split()
        with (dest/'array.txt').open('w',encoding='ascii',newline='\n') as f:
            for sample,expected in rows:
                f.write(' '.join(format(sample[k],'x') for k in inputs)+' '+' '.join(format(expected[k],'x') for k in outputs)+'\n')
        with (dest/'rf.txt').open('w',encoding='ascii',newline='\n') as f:
            for col in range(80):
                for lane in range(4): f.write('%x %x %08x\n'%(col,lane,rf[col][lane]))
        arrays[str(interval)]=dict(stats,coverage=coverage)
        print('Prepared array',interval,stats,flush=True)
    tile_stats=tile.main_wrapper(out/'tile',817,suite)
    files={p.relative_to(out).as_posix():sha(p) for p in out.rglob('*') if p.is_file()}
    manifest=dict(schema=1,suite=suite,seed=817,arrays=arrays,tile=tile_stats,files=files,
                  sources_sha256=sha(HERE/'sources.json'),generator_sha256=sha(Path(__file__)),
                  scope='expected numerical inputs only; not RTL evidence')
    (out/'manifest.json').write_text(json.dumps(manifest,indent=2),encoding='utf8')
    print(json.dumps(dict(output=str(out),tile=tile_stats)),flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--out',type=Path,required=True)
    p.add_argument('--suite',choices=['smoke','full'],default='full')
    a=p.parse_args();generate(a.out,a.suite)
