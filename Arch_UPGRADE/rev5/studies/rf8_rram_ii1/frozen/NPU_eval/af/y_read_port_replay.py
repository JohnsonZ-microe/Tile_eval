"""Registered Y read-port mux; caller supplies COMMIT/DRAIN request signals."""
from config_replay import uint


class YReadPortReplay:
    def __init__(self):
        self.enable=(False,False);self.address=(0,0);self.drain_bank_q=0

    def tick(self, *, commit_enable=False,commit_bank=0,commit_address=0,
             drain_enable=False,drain_bank=0,drain_address=0,rst_n=True):
        pre=dict(enable=self.enable,address=self.address,drain_bank_q=self.drain_bank_q)
        if not rst_n:
            self.__init__()
        else:
            uint(commit_bank,1);uint(drain_bank,1);uint(commit_address,10);uint(drain_address,10)
            self.enable=tuple(bool((commit_enable and commit_bank==bank) or
                                  (drain_enable and self.drain_bank_q==bank)) for bank in (0,1))
            self.address=tuple(commit_address if commit_enable and commit_bank==bank else drain_address for bank in (0,1))
            self.drain_bank_q=drain_bank
        return dict(pre=pre,post=dict(enable=self.enable,address=self.address,drain_bank_q=self.drain_bank_q))
