"""Conservative whole-record reuse: every measured operation must be unchanged.

Never rescales timing. A changed EP topology requires a new measurement record.
The original record and both visit descriptions remain available for audit.
"""
import copy
from composition import fingerprint

EXECUTION_FIELDS=('implementation_sha256','physical_state_sha256','transport_sha256','storage_policy','attention_policy','input_contract_sha256')

def execution_signature(value):
    if not isinstance(value,dict) or set(value)!=set(EXECUTION_FIELDS):
        raise ValueError('complete execution contract required for semantic campaign reuse')
    if any(not isinstance(value[k],str) or not value[k] for k in EXECUTION_FIELDS):raise ValueError('empty execution contract field')
    for k in EXECUTION_FIELDS:
        if k.endswith('_sha256') and (len(value[k])!=64 or any(c not in '0123456789abcdef' for c in value[k])):
            raise ValueError('invalid execution contract hash')
    return copy.deepcopy(value)

def operation_signature(visits):
    result=[]
    for visit in visits:
        m=visit['mapping']
        result.append(dict(kind=visit['kind'],layer_count=visit['layer_count'],
            hidden=m['hidden'],header_bytes=m['header_bytes'],chip_count=m['chip_count'],
            output_partial=m['output_partial'],
            classes=[{k:c[k] for k in ('cls','count','inter','chunks')} for c in m['classes']],
            placement=[[{k:e[k] for k in ('cls','expert')} for e in chip['experts']] for chip in m['chips']],
            work=[{k:w[k] for k in ('cls','expert','tokens','chunk','chip','bias_enabled','weight_placement','vacc_fp32')} for w in visit['worklist']]))
    return result

def derive(record, source_row, target_row, source_visits, target_visits, target_binding, target_execution_contract=None):
    old=copy.deepcopy(source_row['metadata']);new=copy.deepcopy(target_row['metadata'])
    old.pop('chip_formats');new.pop('chip_formats')
    if old!=new:raise ValueError('non-format model semantics changed')
    for key in ('model','batch','initial_context','decode_steps','gpu_precision','bias','partition','route_policy'):
        if record['binding'][key]!=target_binding[key]:raise ValueError('GPU workload changed: '+key)
    signature=operation_signature(source_visits)
    if signature!=operation_signature(target_visits):raise ValueError('GPU operation shape, routing, copies or EP topology changed; collect new evidence')
    execution=None
    if record.get('execution_contract') is not None or target_execution_contract is not None:
        execution=execution_signature(record.get('execution_contract'))
        if execution!=execution_signature(target_execution_contract):raise ValueError('source, state, transport, attention or storage policy changed; collect new evidence')
    result=copy.deepcopy(record)
    result['binding']=target_binding
    if 'binding_sha256' in result:result['binding_sha256']=fingerprint(target_binding)
    result['format_reuse']=dict(schema=1,policy='all-measured-operations-identical-v1',
        source_record=record,source_sha256=fingerprint(record),target_binding_sha256=fingerprint(target_binding),
        source_visits=source_visits,signature=signature,
        operations=['prefix','gpu_before','gpu_ffn','gpu_after','pack','d2h','h2d','unpack_combine','suffix'],
        explanation='Only resident NPU weight format/storage/cycles changed; BF16 GPU workload and all measured buffers/topology are identical.')
    if execution is not None:
        result['format_reuse'].update(schema=2,execution_signature=execution,execution_signature_sha256=fingerprint(execution))
    return result

def validate_reuse(record,visits):
    proof=record['format_reuse'];source=proof['source_record']
    if proof['policy']!='all-measured-operations-identical-v1':raise ValueError('unknown reuse policy')
    if fingerprint(source)!=proof['source_sha256'] or fingerprint(record['binding'])!=proof['target_binding_sha256']:
        raise ValueError('reuse provenance mismatch')
    if operation_signature(visits)!=proof['signature'] or operation_signature(proof['source_visits'])!=proof['signature']:
        raise ValueError('reuse workload mismatch')
    if proof.get('schema')==2 or record.get('execution_contract') is not None or source.get('execution_contract') is not None:
        if proof.get('schema')!=2:raise ValueError('execution contract cannot use legacy reuse proof')
        execution=execution_signature(proof.get('execution_signature'))
        if execution!=execution_signature(record.get('execution_contract')) or execution!=execution_signature(source.get('execution_contract')) or fingerprint(execution)!=proof.get('execution_signature_sha256'):
            raise ValueError('reuse execution contract mismatch')
    a=copy.deepcopy(record);a.pop('format_reuse');a['binding']=source['binding']
    if 'binding_sha256' in a:a['binding_sha256']=source['binding_sha256']
    if a!=source:raise ValueError('reused measurements or hardware were modified')
