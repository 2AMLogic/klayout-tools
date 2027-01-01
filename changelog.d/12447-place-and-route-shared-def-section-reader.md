- **`klt place-and-route` reads a DEF section through one reader for both
  power audits** (#12447). `power.placed.tapcells_in_blockage` and
  `endcaps_in_blockage` are now measured on the same `COMPONENTS` section,
  and the same records, as `tapcells` and `endcaps`. A DEF laid out as
  OpenROAD writes it reports what it did before. Where a DEF breaks a
  statement across lines so that a line reads like a section header (a
  component property wrapped as `WEIGHT` / `3 ;`), the two counts were
  `null` beside measured instance counts and are now measured too. A quoted
  or escaped semicolon in a property no longer hides a placement that follows
  it. If a component's opening words span lines, a record has no `;` before
  the line that ends its section, or a split section header hides a count
  mismatch, the audit reports unavailable evidence. No response field is
  added or removed.
