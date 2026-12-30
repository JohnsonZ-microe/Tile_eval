"""Hypothetical RF dependency-window experiment; not an RTL implementation."""


def destinations(fmt, base, mask):
    if fmt not in range(6) or mask not in range(1,16):return ()
    columns=8 if fmt in (0,4) else 2 if fmt==5 else 4
    if base<0 or base+columns>80:return ()
    return tuple((column,lane) for column in range(base,base+columns)
                 for lane in range(4) if mask&(1<<lane))


def simulate(requests, add, interval=36, read_offset=28, commit_offset=35):
    if not 1<=interval or not 0<read_offset<commit_offset:
        raise ValueError('invalid experimental timing')
    rf={}
    golden={}
    reserved={}
    pending=[]
    records=[]
    next_request=0
    cycle=0
    while next_request<len(requests) or pending:
        for transaction in pending:
            if transaction['read']==cycle:
                transaction['actual']={address:transaction['value'] if transaction['first']
                    else add(rf.get(address,0),transaction['value']) for address in transaction['addresses']}
        for transaction in list(pending):
            if transaction['commit']==cycle:
                rf.update(transaction['actual'])
                transaction['matches']=transaction['actual']==transaction['expected']
                records.append(transaction)
                pending.remove(transaction)
        if next_request<len(requests):
            request=requests[next_request]
            addresses=destinations(request['fmt'],request['base'],request['mask'])
            if cycle>=request.get('arrival',0) and all(reserved.get(address,0)<=cycle for address in addresses):
                expected={address:request['value'] if request['first']
                          else add(golden.get(address,0),request['value']) for address in addresses}
                golden.update(expected)
                for address in addresses:reserved[address]=cycle+interval
                pending.append(dict(index=next_request,accept=cycle,read=cycle+read_offset,
                                    commit=cycle+commit_offset,addresses=addresses,value=request['value'],
                                    first=request['first'],expected=expected))
                next_request+=1
        cycle+=1
    return dict(records=records,cycles=cycle,matched=all(row['matches'] for row in records),
                proposed_interval=interval,scope='fixed-latency RF arithmetic ordering experiment only')
