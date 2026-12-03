- **`klt lvs` inline extraction no longer runs the dead-metal pass, and
  `--abstract-cells` label filtering no longer scales with instance count**
  (issue #8453, 2026-12-01, no `schema_version` change, no field added or
  removed): `klt lvs` discarded the `dead_metal` report, yet on a large
  full-chip layout that pass kept the request from finishing. It is now
  skipped for `klt lvs` only; `klt extract` still runs it with unchanged
  output. Separately, removing an abstracted cell's own labels (`klt extract
  --abstract-cells`, `klt lvs` `layout.abstract_cells`) now matches the cell
  patterns once per cell and lets KLayout's recursive iterator skip the
  matched subtrees, instead of walking every instance in Python. The
  resulting labels are unchanged.
