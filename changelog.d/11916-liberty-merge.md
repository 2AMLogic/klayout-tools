- **`klt liberty merge` writes a new `.lib` from existing NLDM libraries**
  (#11916), so separately characterized cells can be added to a published
  library without re-simulating anything or touching either input. Units,
  operating conditions, thresholds, other header fields and shared table
  templates must agree and cell names must be unique; a refusal names the
  conflict and leaves the output path as it was. PDK descriptor list merges
  keep their existing rules.
