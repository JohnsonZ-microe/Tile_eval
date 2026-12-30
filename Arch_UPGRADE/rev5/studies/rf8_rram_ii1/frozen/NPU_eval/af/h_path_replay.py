"""Composed H routing, quantizer timing/cancellation and bank ownership.

External H inputs drive writes; observed RTL writes/readiness never seed state.
Ownership take/release pulses remain inputs until command lifecycle is composed.
"""
from h_quant_routing import HQuantRouting
from hbank_ownership import HBankOwnership


class HPathReplay:
    def __init__(self):
        self.routing = HQuantRouting()
        self.bank = HBankOwnership()

    @property
    def pending(self):
        return (self.routing.pending is not None or
                any(e is not None for e in self.routing.guard.pipeline) or self.bank.error)

    def tick(self, *, h=None, take=None, release=None, rst_n=True):
        owners = tuple(p if owned else None for owned, p in zip(self.bank.owner, self.bank.passes))
        old_error = self.bank.error
        quant_input = self.routing.pending if rst_n else None
        route = self.routing.tick(h, owners, release, rst_n)
        output = route['output']
        write = None
        if output is not None and not output['canceled']:
            tag = output['identity']
            write = (tag >> 10, tag & 127, (tag >> 7) & 7)
        bank = self.bank.tick(take=take, release=release, write=write, rst_n=rst_n)
        return dict(quant_input=quant_input, quant_output=output, write=write,
                    routed=route['routed'], route_error=route['route_error'], bank=bank,
                    observe_state=bool(rst_n and (take is not None or release is not None or
                                                 write is not None or old_error)))
