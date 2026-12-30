- **CMOS row routing honors exact boundary port coordinates** on sky130 and gf180mcu.
  Library callers can constrain an edge, an X in DBU, or both, and write GDS
  labels at the achieved locations of all declared ports, including supplies (#11301).
