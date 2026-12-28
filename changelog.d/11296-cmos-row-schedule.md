- Added `klayout_tools.cmos_row_schedule.schedule_row`, which turns a planned
  complementary CMOS row into a deterministic integer-DBU column schedule: the
  narrowest X span over both diffusion strips with every shared S/D boundary on
  one exact DBU, every paired gate on one column reference whatever its length,
  and the sky130 and gf180mcu diffusion and contact-access rules reserved across
  mixed sizes. A gate pairing that opposes the row order returns
  `alignment_conflict` with no geometry (#11296).
