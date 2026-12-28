- **`klt signoff` T1 item 11 grades an undrawn `nets[].same_net_as` tie for a supply's whole tie group** (#9576, 2026-12-09).
  The ERC half graded `erc.expected_short_missing` only when the finding named a declared supply,
  while the LVS half (#9563) proves a supply through any paired name of its tie group. A chain
  `VDD ~ X ~ Y` whose undrawn link `X ~ Y` names no declared supply was therefore never graded,
  and pairing `Y` alone carried item 11 to `met`. The finding is now graded when it names a
  declared supply or any name in its tie group -- the same closure the LVS half reads -- wherever
  the undrawn link sits in the chain, and renders `supply_not_continuous`. A tie in a group
  holding no declared supply is still not graded, and a fully drawn chain still proves its supply
  through a single paired name. No JSON field changes.
