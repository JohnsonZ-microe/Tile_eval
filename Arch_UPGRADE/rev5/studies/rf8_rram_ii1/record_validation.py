import json,re,tarfile
from pathlib import Path
from prepare import HERE,ROOT,digest

def read(p):return json.loads(p.read_text(encoding='utf8'))
def record():
    out=HERE/'validation/local-checks.json'
    if out.exists():raise ValueError('validation summary already exists')
    reports=ROOT/'reports/npu-animation/20261230-rf8-rram-ii1'
    unit=HERE/'validation/python-tests-v2.log'
    unit_text=unit.read_text(encoding='utf-8-sig');assert 'Ran 10 tests' in unit_text and '\nOK' in unit_text
    npm=reports/'npm-test.log';npm_text=npm.read_text(encoding='utf-8-sig')
    assert re.search(r'pass 404\b',npm_text) and re.search(r'fail 0\b',npm_text) and re.search(r'skipped 1\b',npm_text)
    browser=read(reports/'browser-checks.json');assert browser['passed']
    semantic=read(HERE/'validation/static-v1/checks.json');assert semantic['passed']
    audit=read(HERE/'validation/frozen-audit-v1.json');assert audit['source_freeze_matches_original']
    im=read(HERE/'validation-inputs-v1/manifest.json')
    package=HERE/'validation/vcs-rf8-ii1-package-v1.tgz'
    pm=read(package.with_suffix('.tgz.json'));assert digest(package.read_bytes())==pm['sha256']
    with tarfile.open(package,'r:gz') as tf:
        members=tf.getmembers();assert len(members)==len(pm['files'])
        for member in members:
            assert member.isfile() and member.name.startswith('rf8_rram_ii1/') and '..' not in Path(member.name).parts
            assert digest(tf.extractfile(member).read())==pm['files'][member.name[len('rf8_rram_ii1/'):]]
    references=[unit,npm,reports/'browser-checks.json',HERE/'validation/static-v1/checks.json',
                HERE/'validation/frozen-audit-v1.json',HERE/'validation-inputs-v1/manifest.json',package.with_suffix('.tgz.json')]
    result=dict(schema=1,python=dict(passed=10,failed=0),node=dict(passed=404,failed=0,skipped=1),
                browser=browser,static_rtl=dict(passed=True,variants=4,errors=0,tool='pyslang 12.2.0',
                     other_diagnostics={v['variant']:v['other_diagnostics'] for v in semantic['variants']}),
                original_sources_unchanged=True,existing_rev4_audit_pass=audit['existing_audit_pass'],
                golden_vectors=dict(prepared=True,seed=im['seed'],suite=im['suite'],tile=im['tile'],
                     array_coverage=im['arrays']['8']['coverage']),
                transfer_package=dict(name=package.name,bytes=pm['bytes'],sha256=pm['sha256'],verified=True,transferred=False),
                vcs=dict(status='not_run',reason='Current session has no Skydive / node_repl desktop runtime'),
                full_tile_calibrated=False,physical_timing='unverified',animation_default='historical',
                corrected_validation_issues=['Initial Python test used the Windows default text encoding; explicit UTF-8 fixed the test.',
                     'Initial browser download assertion used a relative URL; absolute resolution fixed the test.'],
                reference_hashes={str(p.relative_to(ROOT)).replace('\\','/'):digest(p.read_bytes()) for p in references})
    out.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps(dict(local_validation='passed',vcs='not_run',transfer_package_verified=True)))

if __name__=='__main__':record()
