- **`klt draw` rejects non-finite coordinates and DBU values** (#10292).
  Non-finite values in `shape[i].rect_um`, `shape[i].polygon_um[j]`,
  `shape[i].array.pitch_um`, `label[i].at_um` and `erase_um[i].rect_um`
  produce a single JSON error envelope with an indexed field name and
  the message "must be finite (got ...)" when using `--format json`.
  Non-finite `params.dbu_um` values produce the existing
  "params.dbu_um must be a positive number" error in the same envelope.
  These inputs exit with status 1 and empty stdout before writing any GDS
  output. `schema_version` stays at 1.
