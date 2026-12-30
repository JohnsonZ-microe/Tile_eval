"""Compose external CTX/CMD admission, two slots and the H path.

Retirement is still an explicit input; this component does not predict compute,
H_UP or Y completion. Non-CTX register writes remain unsupported explicitly.
"""
from context_replay import ContextReplay
from slot_replay import SlotReplay
from h_path_replay import HPathReplay


class AdmissionHReplay:
    def __init__(self, tile_id=16):
        self.context = ContextReplay(tile_id)
        self.slots = SlotReplay()
        self.h_path = HPathReplay()
        self.take = None
        self.release = None
        self.command_events = 0

    def tick(self, *, valid=False, payload=0, sideband=0, retire=False, rst_n=True):
        """One edge. Ownership outputs are registered, consumed next edge.

        ready_before/after are in h_path.bank. Retirement uses the old head.
        Reset retains programmed CTX storage per ContextReplay's contract;
        validity of an unprogrammed context is not assumed or fabricated.
        """
        occupancy = sum(s is not None for s in self.slots.slots)
        command_events = self.command_events if rst_n else 0
        if rst_n and retire and self.slots.slots[0] is None:
            raise ValueError('retirement without head')
        ctx = self.context.tick(valid,payload,sideband,active_slots=occupancy,rst_n=rst_n)
        # Scheduler decode pulses are registered. The error accumulator
        # consumes the previous edge's pulse, not this edge's decision.
        self.command_events = ((int('CMD_ILLEGAL' in ctx['errors']) << 2) |
                               (int('UNSUPPORTED' in ctx['errors']) << 19)) if rst_n else 0
        slot = self.slots.tick(ctx['command'],retire,rst_n)
        h = None
        if valid and sideband & 7 == 3:
            h = ((sideband >> 3) & 255,(sideband >> 14) & 1023,(sideband >> 11) & 7)
        take = self.take if rst_n else None
        release = self.release if rst_n else None
        path = self.h_path.tick(h=h,take=take,release=release,rst_n=rst_n)
        self.take = None; self.release = None
        if rst_n:
            if slot['accepted_slot'] is not None:
                cmd = ctx['command']
                if cmd['phase'] == 0:
                    self.take = (cmd['hbank'],cmd['pass'],cmd['tokens'])
            if slot['retired'] is not None and slot['retired']['phase'] == 1:
                self.release = slot['retired']['hbank']
        return dict(context=ctx,slots=slot,h_path=path,take=take,release=release,
                    command_events=command_events,
                    scheduled_command_events=self.command_events,
                    scheduled_take=self.take,scheduled_release=self.release,
                    scope='external CTX/CMD/H, explicit retirement; not full Tile completion prediction')
