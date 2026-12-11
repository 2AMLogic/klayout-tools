- **`klt signoff` T1 item 11 grades the per-name ERC supply rules for a supply's whole `nets[].same_net_as` tie group** (#9582, 2026-12-09).
  The findings gate graded `erc.unconnected_net` and `erc.unlabelled_conductor` only when the finding
  named a declared supply, while the LVS half (#9563) proves a supply through any paired name of its
  tie group and the undrawn-tie rule already read that group (#9576). A spec declaring the supply's
  other name `"kind": "signal"` therefore graded `met` over the split or severed alias that the
  `"kind": "supply"` spec graded `supply_not_continuous`. Both rules are now graded when the finding
  names a declared supply or any name in its tie group, whatever that name's kind. A finding in a
  group holding no declared supply is still not graded, and the cited run's finding still gates: an
  alias that resolves to its own declared `nets[].islands` reports nothing and is not newly blocked.
  No JSON field changes.
