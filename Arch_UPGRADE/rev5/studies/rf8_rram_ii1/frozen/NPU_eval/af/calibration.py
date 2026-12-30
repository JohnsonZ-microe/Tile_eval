"""Strict read-only trace checks; diagnostic success is NOT full cycle calibration."""
import argparse
import csv
import json
from pathlib import Path
from memory_replay import check_memory_trace
from operand_replay import check_operand_trace
from issue_replay import check_issue_trace

FIELDS=['epoch','cycle','sample','event','transaction','pass','phase','slot','kb','group','bank','payload']
EVENTS={'reset','down','credit','memory_issue','memory_return','memory_consume','pe_accept','pe_commit_visible',
        'staging_request','staging_consume','hbank_request','hbank_consume','act_accept','act_consume',
        'quant_accept','quant_consume','bank_release','y_commit','drain_accept','up_beat','sync1','y_ready_visible'}


def read(path):
    with Path(path).open(newline='') as stream:
        reader=csv.DictReader(stream)
        if reader.fieldnames!=FIELDS: raise ValueError('schema 2 header required')
        rows=[]
        for raw in reader:
            if None in raw or None in raw.values(): raise ValueError('bad CSV row')
            row={key:(raw[key] if key in ('sample','event','payload') else int(raw[key])) for key in FIELDS}
            if row['sample'] not in ('pre','post') or row['event'] not in EVENTS: raise ValueError('invalid event/sample')
            if row['cycle']<0 or row['epoch']<0: raise ValueError('negative cycle/epoch')
            if len(row['payload'])!=128 or any(character not in '0123456789abcdefABCDEF' for character in row['payload']):
                raise ValueError('unknown or malformed payload')
            row['payload']=row['payload'].lower()
            order=(row['epoch'],row['cycle'],row['sample']=='post')
            if rows and order < (rows[-1]['epoch'],rows[-1]['cycle'],rows[-1]['sample']=='post'): raise ValueError('nonmonotonic trace')
            rows.append(row)
    if not rows: raise ValueError('empty trace')
    return rows


def compare(expected,actual):
    if not expected or not actual:
        return dict(status='failed',error='empty trace cannot establish equivalence')
    for index in range(max(len(expected),len(actual))):
        left=expected[index] if index<len(expected) else None
        right=actual[index] if index<len(actual) else None
        if left!=right:
            return dict(status='failed',index=index,expected=left,actual=right,
                        expected_context=expected[max(0,index-2):index+3],actual_context=actual[max(0,index-2):index+3])
    return dict(status='passed',events=len(expected),scope='exact supplied traces only; stimulus/source provenance must be checked separately')


def invariants(rows,commit_latency=35):
    pending={}
    issues,returns,consumes=set(),set(),set()
    accepted=committed=cancelled=0
    memory_cancelled=0
    epoch=None
    previous=None
    for row in rows:
        order=(row['epoch'],row['cycle'],row['sample']=='post')
        if row['epoch']<0 or row['cycle']<0 or (previous is not None and order<previous):
            raise ValueError('negative or nonmonotonic event time')
        previous=order
        expected_sample='post' if row['event'] in ('pe_commit_visible','y_ready_visible') else 'pre'
        if row['sample']!=expected_sample:
            raise ValueError('event sampling phase mismatch')
        if row['epoch']!=epoch:
            if row['event']!='reset' or row['cycle']!=0 or row['epoch']!=(0 if epoch is None else epoch+1):
                raise ValueError('epoch must start with explicit sequential reset at cycle zero')
            cancelled+=len(pending)
            memory_cancelled+=len(issues-consumes)
            pending={};issues=set();returns=set();consumes=set();epoch=row['epoch']
        elif row['event']=='reset':
            raise ValueError('reset requires a new epoch')
        event,transaction=row['event'],row['transaction']
        if event=='pe_accept':
            if transaction in pending: raise ValueError('duplicate in-flight PE tag')
            pending[transaction]=row['cycle'];accepted+=1
        elif event=='pe_commit_visible':
            if transaction not in pending: raise ValueError('unexpected/duplicate PE commit')
            if row['cycle']-pending.pop(transaction)!=commit_latency: raise ValueError('PE commit latency mismatch')
            committed+=1
        elif event=='memory_issue':
            if transaction in issues: raise ValueError('duplicate memory issue')
            if transaction!=len(issues): raise ValueError('memory issue sequence order mismatch')
            issues.add(transaction)
        elif event=='memory_return':
            if transaction not in issues or transaction in returns: raise ValueError('unmatched/duplicate memory return')
            if transaction!=len(returns): raise ValueError('memory return sequence order mismatch')
            returns.add(transaction)
        elif event=='memory_consume':
            if transaction not in returns or transaction in consumes: raise ValueError('unmatched/duplicate memory consume')
            if transaction!=len(consumes): raise ValueError('memory consume sequence order mismatch')
            consumes.add(transaction)
    if pending or issues!=returns or returns!=consumes: raise ValueError('truncated trace or unfinished transactions')
    if not accepted or not committed: raise ValueError('no PE workload')
    return dict(status='passed',accepted=accepted,committed=committed,cancelled_by_reset=cancelled,
                memory_cancelled_by_reset=memory_cancelled,
                cycle_calibration='not calibrated',scope='PE latency and transaction conservation only',
                remaining='scheduler same-stimulus replay, ACT/quant/y/bank/credit timing and overlaps')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('actual',type=Path)
    parser.add_argument('--expected',type=Path)
    parser.add_argument('--issue-config',type=Path)
    args=parser.parse_args()
    try:
        actual=read(args.actual)
        result=compare(read(args.expected),actual) if args.expected else invariants(actual)
        if result['status']=='passed':
            if args.expected:
                result['invariants']=invariants(actual)
                result['cycle_calibration']='not calibrated'
            result['memory_contract']=check_memory_trace(actual)
            result['operand_contract']=check_operand_trace(actual)
            if args.issue_config:
                result['issue_stream']=check_issue_trace(actual,json.loads(args.issue_config.read_text(encoding='utf-8-sig')))
    except (ValueError,KeyError,OSError) as error:
        result=dict(status='failed',error=str(error))
    print(json.dumps(result,indent=2))
    return 0 if result['status']=='passed' else 1


if __name__=='__main__': raise SystemExit(main())
