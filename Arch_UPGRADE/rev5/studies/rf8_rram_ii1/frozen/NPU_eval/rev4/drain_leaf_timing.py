"""Written-slot DRAIN source timing for the final-Y-only tree experiment.

No commit overlaps this phase. Tree head admission represents DRAIN acceptance;
tree credit acceptance represents yb_ready. This boundary mapping is an explicit
experiment assumption, not verification of the RTL bus launcher integration.
"""


class DrainLeafTiming:
    FIRST_BEAT = 7
    BEAT_INTERVAL = 7

    def __init__(self, tree):
        self.tree = tree
        self.active = [None] * len(tree.tq)
        self.commands = self.beats = self.stalls = 0
        self.first = [None] * len(tree.tq)
        self.last = [None] * len(tree.tq)

    def step(self, cycle):
        before = []
        for leaf, queue in enumerate(self.tree.tq):
            entry = queue[0] if queue else None
            if entry is not None:
                if entry[1][0] != 'Y':
                    raise ValueError('final DRAIN timing accepts only Y packets')
                if entry is not self.active[leaf]:
                    # A queued descriptor cannot start its SRAM read while the
                    # preceding packet is active, even if its CMD arrived early.
                    entry[0] = max(cycle, entry[0]) + self.FIRST_BEAT
                    self.active[leaf] = entry
                    self.commands += 1
                before.append((leaf, entry, entry[2]))
            else:
                self.active[leaf] = None
        self.tree.step(cycle)
        for leaf, entry, remaining in before:
            if entry[2] < remaining:
                if entry[2] != remaining - 1:
                    raise ValueError('more than one leaf beat per edge')
                self.beats += 1
                if self.first[leaf] is None:
                    self.first[leaf] = cycle
                self.last[leaf] = cycle
                if entry[2]:
                    # DSEND handshake -> DWAIT at next edge, then registered
                    # request/mux/read/build/valid before the next handshake.
                    entry[0] = cycle + self.BEAT_INTERVAL
            elif entry[0] <= cycle:
                # Valid stays asserted while the tree cannot accept it.
                self.stalls += 1

    def report(self):
        return dict(commands=self.commands, beats=self.beats,
                    valid_stall_leaf_cycles=self.stalls,
                    first_leaf_handshakes=self.first, last_leaf_handshakes=self.last,
                    first_beat_cycles=self.FIRST_BEAT, beat_interval_cycles=self.BEAT_INTERVAL,
                    scope='written slots, final Y only; tree acceptance models yb_ready; no commit overlap')
