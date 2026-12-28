- **ERC, DRC and LVS cheap-mode `--check` explain unlocatable inputs**
  (#10218). A repo-scoped input whose report sits outside a checkout now
  carries an `input_not_found` diagnostic. Missing relative paths have
  a hint identifying the current working directory and the report's actual
  checkout root or its absence, alongside the recovery advice when the
  input exists beside the report. Text output surfaces the new hints.
