"""Create immutable Rev5 dependencies without touching Rev4 or its results."""
from pathlib import Path
import hashlib, json
ROOT=Path(__file__).resolve().parents[1]
SOURCE=Path('C:/Users/Administrator/Dropbox/LNS_DSE/Tile_eval')
def sha(p): return hashlib.sha256(p.read_bytes()).hexdigest()
def main():
    for name in ('rtl','model','tests','tb','docs','results','scripts'):
        (ROOT/name).mkdir(parents=True,exist_ok=True)
    entries=[]
    areas=['rev4/rtl','rev4/model','rev4/tb','rev4/scripts','rev4/docs','rev4/syn','rev3/rtl','model']
    for area in areas:
        for src in sorted((SOURCE/area).rglob('*')):
            if not src.is_file() or '__pycache__' in src.parts or src.suffix not in ('.sv','.hex','.py','.json','.md','.sh','.f','.tcl'):
                continue
            dst=ROOT/'baseline/Tile_eval'/src.relative_to(SOURCE)
            dst.parent.mkdir(parents=True,exist_ok=True)
            if not dst.exists(): dst.write_bytes(src.read_bytes())
            if sha(dst)!=sha(src): raise RuntimeError('baseline changed: '+str(src))
            entries.append({'source':str(src),'copy':dst.relative_to(ROOT).as_posix(),'sha256':sha(src)})
    old=ROOT.parent/'rev4'
    for area in ('rtl','tools','model','tests'):
        for src in sorted((old/area).glob('*')):
            if not src.is_file() or src.suffix not in ('.sv','.py'): continue
            dst=ROOT/'baseline/extension'/src.relative_to(old)
            dst.parent.mkdir(parents=True,exist_ok=True)
            if not dst.exists(): dst.write_bytes(src.read_bytes())
            if sha(dst)!=sha(src): raise RuntimeError('extension baseline changed')
            entries.append({'source':str(src),'copy':dst.relative_to(ROOT).as_posix(),'sha256':sha(src)})
    preserved={p.relative_to(old).as_posix():sha(p) for p in old.rglob('*')
               if p.is_file() and '.deps' not in p.parts and '__pycache__' not in p.parts}
    manifest={'revision':'rev5','scope':'immutable original dependencies and preserved prior prototype',
              'files':entries,'previous_rev4_prototype':preserved}
    dst=ROOT/'source_manifest.json'
    if dst.exists():
        before=json.loads(dst.read_text())
        if before['previous_rev4_prototype']!=preserved or any(x not in entries for x in before['files']):
            raise RuntimeError('source manifest would change existing evidence')
    dst.write_text(json.dumps(manifest,indent=2),encoding='utf-8')
    print('frozen dependencies:',len(entries),'preserved prototype files:',len(preserved))
if __name__=='__main__': main()
