- **`klt erc` measures a `well_boxes` assertion's coverage over the substrate
  side of the `tap_layer` only** (#9344; `schema_version` unchanged — no field
  shape changes, the three areas describe what the assertion could cover):
  `erc_coverage.well_assertion_coverage[]` reported how much of the *whole*
  drawn `tap_layer` lay outside the asserted boxes, so a block declaring a
  drawn n-well tie beside its asserted native substrate carried the well's
  taps and PMOS diffusion as a permanent "uncovered" offset that no substrate
  box could ever cover. `drawn_tap_area_um2` and `uncovered_tap_area_um2` are
  now measured outside every drawn well a sibling `ties[]` entry names
  (`uncovered_tap_fraction` is `null` when nothing is left), while the entry
  stays ahead of the tie's own `tap_requires` narrowing so substrate-side
  source/drain diffusion still counts. On the issue's mixed stream a box
  spanning the whole substrate reads `3.0` / `0.0` µm² / `0.0` where it read
  `6.0` / `3.0` / `0.5`, and a box narrowed to leave 1 µm² of NMOS diffusion
  outside reads `3.0` / `1.0` / `0.333333` where it read `6.0` / `4.0` /
  `0.666667`. `extent_uncovered_fraction` is unchanged, and a spec with no
  drawn-well sibling reports the same numbers as before. Reporting only: no
  verdict, coverage grade or `klt signoff` item moves.
