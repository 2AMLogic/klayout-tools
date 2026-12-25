- **The ASAP7 adapter no longer drops `m=` from an `M` card** (#11182).
  `adapt_extracted_netlist` (used by `klt sim`'s `adapt: asap7_bsimcmg`)
  rebuilt the `N` card from `L` and `NFIN` alone, so a hand-written `m=4` card
  passed with the current of one device. Every assignment other than `W=` is
  now kept. **Behaviour change for hand-written cards:** a parameter BSIM-CMG
  does not have used to be ignored and now stops the run in ngspice
  (`unknown parameter`). Extracted netlists adapt as before.
