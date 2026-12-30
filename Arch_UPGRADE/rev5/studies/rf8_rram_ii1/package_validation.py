"""Create a source-bound VDI transfer package; never transfers or starts a job."""
import argparse,json,tarfile
from pathlib import Path
from prepare import HERE,digest
from run_vcs import verify_inputs

def pack(out):
    verify_inputs(HERE/'validation-inputs-v1')
    if out.exists():raise ValueError('new package filename required')
    files=list(HERE.glob('*.py'))+list(HERE.glob('*.sv'))+list(HERE.glob('*.md'))
    files += [HERE/'sources.json',HERE/'profiles.json']
    for directory in ('frozen','variants','validation-inputs-v1'):
        files.extend(p for p in (HERE/directory).rglob('*') if p.is_file() and '__pycache__' not in p.parts)
    manifest=dict(schema=1,scope='prepared inputs/source only; VCS not executed',
                  files={p.relative_to(HERE).as_posix():digest(p.read_bytes()) for p in sorted(files)})
    out.parent.mkdir(parents=True,exist_ok=True)
    with tarfile.open(out,'w:gz',format=tarfile.PAX_FORMAT) as tf:
        for path in sorted(files):tf.add(path,arcname='rf8_rram_ii1/'+path.relative_to(HERE).as_posix(),recursive=False)
    manifest['archive']=out.name;manifest['sha256']=digest(out.read_bytes());manifest['bytes']=out.stat().st_size
    out.with_suffix(out.suffix+'.json').write_text(json.dumps(manifest,indent=2),encoding='utf8')
    print(json.dumps(dict(archive=str(out),bytes=manifest['bytes'],sha256=manifest['sha256'],files=len(files))))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--out',type=Path,required=True)
    pack(p.parse_args().out)
