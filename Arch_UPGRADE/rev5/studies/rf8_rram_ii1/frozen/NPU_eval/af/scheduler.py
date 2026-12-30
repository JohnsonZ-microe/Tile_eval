"""AF-COMPOSITION-001: dependency scheduling and finite egress replay.

No measured GPU values are inferred here. All durations are milliseconds.
"""
from collections import defaultdict
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'generic'))
from generic_cycles import up, tile, ceildiv


def positive(value, name, zero=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0 or (not zero and value == 0):
        raise ValueError('invalid ' + name)
    return value


class Graph:
    def __init__(self):
        self.nodes = []
        self.by_id = {}
        self.resources = {}

    def add(self, name, category, duration, deps=(), resource=None, start=None):
        positive(duration, 'duration', zero=True)
        if name in self.by_id:
            raise ValueError('duplicate node ' + name)
        parents = list(dict.fromkeys(deps))
        if resource in self.resources:
            parents.append(self.resources[resource])
        previous = max(parents, key=lambda k: self.by_id[k]['end_ms'], default=None)
        ready = self.by_id[previous]['end_ms'] if previous else 0
        if start is None:
            start = ready
        if start + 1e-9 < ready:
            raise ValueError('node precedes dependency')
        node = dict(id=name, category=category, start_ms=start, end_ms=start+duration,
                    duration_ms=duration, deps=list(dict.fromkeys(parents)), critical_parent=previous,
                    wait_ms=max(0, start-ready), resource=resource)
        self.nodes.append(node)
        self.by_id[name] = node
        if resource:
            self.resources[resource] = name
        return name

    def result(self):
        last = max(self.nodes, key=lambda n: n['end_ms'], default=None)
        breakdown = defaultdict(float)
        path = []
        while last:
            path.append(last['id'])
            breakdown[last['category']] += last['duration_ms']
            breakdown['synchronization_wait'] += last['wait_ms']
            last = self.by_id.get(last['critical_parent'])
        end = max((n['end_ms'] for n in self.nodes), default=0)
        assert math.isclose(sum(breakdown.values()), end, abs_tol=1e-7)
        busy = defaultdict(float)
        for n in self.nodes:
            if n['resource']:
                busy[n['resource']] += n['duration_ms']
        return dict(duration_ms=end, critical_path=list(reversed(path)),
                    critical_breakdown_ms=dict(breakdown), resource_service_ms=dict(busy), nodes=self.nodes)


def visit_transport(visit, batch, mhz=1000, bandwidth=3.15e9):
    """Cycle-step real 64-leaf trees, two reservations/chip, shared full-duplex link.

    Each chip waits for its complete input. No speculative compute/input overlap
    within a chip. DMA is FCFS by capture cycle then chip index. Reservations
    release only after complete segment DMA, rounded up to a logic cycle.
    """
    positive(mhz, 'mhz'); positive(bandwidth, 'bandwidth')
    if not isinstance(batch, int) or batch <= 0:
        raise ValueError('invalid batch')
    scale = mhz * 1000
    graph = Graph()
    plan = visit['mapping']
    hidden = plan['hidden']
    element = 4 if plan['chip_count'] > 1 else 2
    yc = ceildiv(hidden, 64)
    segcols = 10240 // (64 * element)
    segments = []
    for token in range(batch):
        for start in range(0, yc, segcols):
            lengths = [max(0, min(yc, hidden-leaf*yc, start+segcols)-start)*element for leaf in range(64)]
            segments.append((sum(lengths), [max(1, ceildiv(n, 16)) for n in lengths]))
    input_bytes = batch * (hidden + hidden//32 + plan['header_bytes'])
    states = []
    for chip, cycles in enumerate(visit['chip_compute_cycles']):
        inp = graph.add(f'in-{chip}', 'pcie_input', input_bytes/bandwidth*1000, resource='pcie_h2n')
        compute = graph.add(f'compute-{chip}', 'npu_compute', cycles/scale, [inp], f'npu-{chip}')
        states.append(dict(chip=chip, ready=math.ceil(graph.by_id[compute]['end_ms']*scale),
                           compute=compute, free=[compute, compute], received=[0]*len(segments),
                           launch={}, nxt=0, done=0, max_occupied=0))

    def sink_for(state):
        def sink(cycle, packet):
            idx = packet[2]
            state['received'][idx] += 1
            if state['received'][idx] != 64:
                return
            begin, parent = state['launch'][idx]
            capture = graph.add(f'capture-{state["chip"]}-{idx}', 'npu_output_capture',
                                (cycle+1-begin)/scale, [parent], start=begin/scale)
            dma = graph.add(f'out-{state["chip"]}-{idx}', 'pcie_output',
                            segments[idx][0]/bandwidth*1000, [capture], 'pcie_n2h')
            state['free'].append(dma)
            state['done'] += 1
        return sink
    for state in states:
        state['tree'] = up.Tree(sink_for(state))
    cycle = min(s['ready'] for s in states)
    # Bound includes compute, serialized payload and intentionally slow links.
    limit = max(s['ready'] for s in states) + math.ceil(hidden*batch*element*len(states)/bandwidth*mhz*1e6) + 1000000
    while cycle <= limit:
        for state in states:
            if cycle < state['ready'] or state['done'] == len(segments):
                continue
            available = next((p for p in state['free'] if math.ceil(graph.by_id[p]['end_ms']*scale) <= cycle), None)
            idx = state['nxt']
            if available is not None and idx < len(segments):
                state['free'].remove(available)
                state['launch'][idx] = (cycle, available)
                for leaf in range(64):
                    state['tree'].enqueue(leaf, cycle+up.DOWN_LAT+tile.LATENCIES['SRAM_LAT']+2,
                                          ('Y', leaf, idx), segments[idx][1][leaf])
                state['nxt'] += 1
                state['max_occupied'] = max(state['max_occupied'], state['nxt']-sum(
                    1 for j in range(state['done']) if graph.by_id[f'out-{state["chip"]}-{j}']['end_ms']*scale <= cycle))
            tree = state['tree']
            before = [(q[0], q[0][2]) if q else (None, 0) for q in tree.tq]
            tree.step(cycle)
            for entry, count in before:
                if entry is not None and 0 < entry[2] < count:
                    entry[0] = cycle+tile.LATENCIES['DRAIN_ROW']
        if all(s['done'] == len(segments) for s in states):
            break
        # No packets in flight: jumping across compute/DMA-only idle time is
        # safe because the tree releases credit events with <= current cycle.
        if all(s['nxt'] == s['done'] for s in states):
            candidates = [max(s['ready'], math.ceil(graph.by_id[p]['end_ms']*scale))
                          for s in states if s['nxt'] < len(segments) for p in s['free']]
            cycle = max(cycle+1, min(candidates)) if candidates else cycle+1
        else:
            cycle += 1
    else:
        raise RuntimeError('egress replay timed out')
    result = graph.result()
    result.update(input_bytes_per_chip=input_bytes, output_bytes_per_chip=hidden*batch*element,
                  segments_per_chip=len(segments), reservations_per_chip=2,
                  max_occupied=max(s['max_occupied'] for s in states), mhz=mhz, bandwidth_bytes_s=bandwidth)
    assert result['max_occupied'] <= 2
    return result
