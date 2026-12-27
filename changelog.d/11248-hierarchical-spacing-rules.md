- **`klt drc --hierarchical` runs the slow sky130 spacing rules
  hierarchically** (#11248). The curated engine checks every rule on the
  layout flattened per top cell, so on a large macro `poly.space.1`,
  `li1.space.1` and `met1.space.1` each ran for minutes (#11242). The new
  opt-in flag (request field `hierarchical`) evaluates those three rules
  through KLayout's hierarchical processor instead: on
  `user_proj_example.gds` the three took 31.1 s flat and 5.6 s
  hierarchically on one thread, with the same clean verdict. Whether a rule
  is clean or violating matches a default run across 1,500 generated
  mixed-hierarchy layouts (rotated, mirrored and arrayed instances), but
  edge-pair counts can differ (#8312: one flat edge pair may come back as
  overlapping pieces), so the mode is opt-in and the report's new
  `hierarchical` block names the rules that ran that way; `--check --rerun`
  replays it. Without the flag nothing changes. Refused with `--engine
  klayout`/`both` and `--check`; `--negative-control` runs in the same mode.
