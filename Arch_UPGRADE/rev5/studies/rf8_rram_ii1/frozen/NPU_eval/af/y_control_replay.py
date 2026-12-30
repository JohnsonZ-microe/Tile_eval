"""Compose Y control FSMs with old-state sampling and clear-after-set bitmap."""
from commit_replay import CommitReplay
from drain_replay import DrainReplay


class YControlReplay:
    def __init__(self):
        self.commit = CommitReplay()
        self.drain = DrainReplay()
        self.valid_slots = set()
        self.cycle = 0

    def tick(self, commit=None, drain=None, ready=False, rst_n=True):
        if not rst_n:
            self.__init__()
            return dict(reset=True)
        # Current RTL fences same-bank DWAIT for every non-idle commit state,
        # including arithmetic wait and CDONE. Sample before ticking commit.
        read_bank = self.commit.bank if self.commit.state != 'idle' else None
        drain_valid = drain is not None and (drain['bank'], drain['slot']) in self.valid_slots
        snapshot = None
        if commit is not None and self.commit.state == 'idle':
            snapshot = tuple(bool(commit['mask'] & (1 << lane)) and
                             (commit['bank'], slot) in self.valid_slots
                             for lane, slot in enumerate(commit['slots']))
        commit_event = self.commit.tick(commit)
        drain_event = self.drain.tick(drain, drain_valid, ready, read_bank)
        set_slot = commit_event['set_applied']
        clear_slot = drain_event['clear_applied']
        if set_slot is not None:
            self.valid_slots.add(set_slot)
        if clear_slot is not None:
            self.valid_slots.discard(clear_slot)
        result = dict(cycle=self.cycle, commit=commit_event, drain=drain_event,
                      commit_snapshot=snapshot, valid_slots=sorted(self.valid_slots),
                      set_clear_collision=set_slot is not None and set_slot == clear_slot)
        self.cycle += 1
        return result
