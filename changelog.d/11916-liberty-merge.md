- **`klt liberty merge` writes a new `.lib` from existing NLDM libraries**
  (#11916), so separately characterized cells can be added to a published
  library without re-simulating anything or touching either input. Units,
  operating conditions, thresholds, other header fields and shared table
  templates must agree and cell names must be unique; a refusal names the
  conflict and leaves the output path as it was. PDK descriptor list merges
  keep their rules, with fixes to the shared engine: a duplicate cell declared
  with a comment or line continuation before its name is now refused, a
  continuation no longer hides that two templates share a name, template
  definitions that differ only in spacing between tokens no longer conflict,
  and names or values that differ inside quotes are no longer treated as
  equal.
