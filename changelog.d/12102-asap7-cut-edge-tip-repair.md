- **ASAP7: the DEF-to-GDS merge repairs a via landing that cuts a library pin
  edge to a tip** (#12102). A `VIA12` pad protruding past a pin's long M1 edge,
  as on `TIEHIx1`/`TIELOx1`, could leave a tip that violates `M1.S.3` while the
  router reported no violations. The merge now lengthens the cut edge past
  36 nm where the addition is safe, and reports the count in the new
  `via_pad_trim.m1_landing_cut_edges_extended` field.
