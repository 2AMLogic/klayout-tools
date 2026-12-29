- **`klt sim` now names the OSDI entries the runner resolves** (#11825). On
  `backend: "remote"`/`"batch"`, a string `options.osdi_preload[]` entry
  written as `$PDK_ROOT/<rel>` (or `${PDK_ROOT}/<rel>`), or under
  `models.pdk_root`, is neither staged nor checked on the submitting host,
  even with `options.stage_model_inputs`, so a `--dry-run` looked complete
  while the runner image could lack the file. A dry run now lists each such
  entry in `warnings[]`, and a real run prints one `klt sim: notice:` line per
  entry before submitting. With staging on, the notice names the
  `{"pdk_relative": ...}` object form that does stage it. Status, exit code,
  `staged_files[]` and the worker request are unchanged.
