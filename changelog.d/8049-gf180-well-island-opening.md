- GF180MCU `well_island` now requires a 0.72 µm minimum opening, matching
  `guard_ring`. The generator snaps the ring and well onto the manufacturing
  grid, checks isolation against the drawn well, and omits contacts with
  insufficient Comp enclosure from the layout and reported count (#8049).
