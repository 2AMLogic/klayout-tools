- **`klt functional-verification` no longer refuses an SDF whose `INTERCONNECT`
  delays in a clause all touch bus ports** (#12016). Deferring those entries to
  their own annotation call left an empty `(ABSOLUTE)` in
  `klt_sdf_safe.sdf`, which Icarus rejects as `Invalid/malformed delay type`.
  An emptied clause, and a `DELAY` with none left, is now removed.
