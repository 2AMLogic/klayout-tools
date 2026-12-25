- **`klt signoff --manifest --check` names the file behind a drifted item**
  (#11186). The response gains `drift_files[]` (also printed by `--format
  text`): the stale or unverifiable bound files behind each drifted item, such
  as a changed artifact, layout, `.include`, LVS reference or yield samples
  document. `status`, exit codes and `drift[]` are unchanged, and committed
  reports verify as before. See `docs/cli/signoff.md`.
