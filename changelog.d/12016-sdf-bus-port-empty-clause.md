- **`klt functional-verification` no longer refuses an SDF whose `INTERCONNECT`
  delays in a clause all touch bus ports** (#12016). Deferring those entries to
  their own annotation call left an empty `(ABSOLUTE)` in
  `klt_sdf_safe.sdf`, which Icarus rejects as `Invalid/malformed delay type`.
  An emptied clause, and a `DELAY` with none left, is now removed. A clause
  holding anything besides its entries and comments (a misspelled delay type, a
  stray token) is kept, here and in the entry-dropping passes, so Icarus still
  rejects the malformed SDF.
