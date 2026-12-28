- **`klt lvs` says that `cap_cmomi` `w_um`/`l_um` are marker extents**
  (#11789, additive — `schema_version` unchanged). They are the recognition
  marker's extents, not the PCell's `w`/`l`, so a reference carrying the cell's
  own parameters mismatches. On the `klayout` engine, such a `device.property`
  entry now says so in `description` and gives the relation and tile counts in
  `details.marker_extent`, when the layout's feed variant was measured. Extracted
  values, the written card and verdicts are unchanged. The docs now give the
  per-`feed` relation and correct the claim that an extracted card's `W`/`L` are
  value-accurate: simulating a `cap_cmomi` card with `feed=double` or `same`
  reads more columns than were drawn.
