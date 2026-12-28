- **`klt signoff` T1 item 11 proves a supply alias through its `nets[].same_net_as` tie** (#9563, 2026-12-09).
  On the branch without a `place-and-route` citation, the item required every `"kind": "supply"`
  name of the cited `klt erc` spec to appear in the cited LVS report's `net_correspondence`
  under its own name. `docs/cli/erc.md` documents `same_net_as` as the way to declare that a
  sub-block's supply port name and the assembly's name are one node, and for a top-level pin that
  node's row can be the pin name alone (`{"layout": "vdda", "reference": "VDDA", "pin": true}`),
  so the alias was in no row: a spec adding `{VDD, supply, same_net_as: vdda}` and
  `{GND, supply, same_net_as: vssa}` to `{vdda, vssa}` graded `unmet` with `lvs_supply_unproven`
  where the plainer spec graded `met`. A declared supply is now proven when any name in its
  `same_net_as` tie group is paired -- itself, the entry it is tied to, or a name further along
  the chain, in either direction of declaration. The ERC half is unchanged and is still graded
  first: an undrawn tie is `erc.expected_short_missing` and renders `supply_not_continuous`
  before the pairing is read. A spec declaring no tie, or a tie group with no paired name, grades
  exactly as before. No JSON field changes.
