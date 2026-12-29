- **`klt lvs` says that `cap_cmomi` `w_um`/`l_um` are marker extents**
  (#11789, additive — `schema_version` unchanged). They are the recognition
  marker's extents, not the PCell's `w`/`l`, so a reference carrying the cell's
  own parameters mismatches. On the `klayout` engine, such a `device.property`
  entry now says so in `description` and gives the relation and tile counts in
  `details.marker_extent` when a measured feed and the marker extents give
  unambiguous PCell-axis counts. The explanation includes the PCell's floor
  epsilon and tile minimums. The docs give the per-`feed` relation and show
  how marker extents affect simulation. For a marker aligned with the PCell
  axes, simulating an extracted `cap_cmomi` card with `feed=double` or `same`
  reads more columns than were drawn.
