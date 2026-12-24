- **`klt pex` reports carry each side's staged model inputs** (issue #10713).
  `testbenches[].sides.<side>.environment` now includes the
  `staged_model_inputs` list from that side's `klt sim` report, so a library
  that staging rewrote can be tied back to its original file through
  `source_sha256`. The key is absent when nothing was staged, such as on a
  local run. Additive; `schema_version` stays `2`.
