- **`klt sim --backend batch --attach <job id>` holds an attached job to the
  requested units by identity instead of passing off a report for other
  corners** (#11633; no `schema_version` bump). A job id attached from a
  directory holding neither its submit receipt nor its shard map was
  collected whatever the report said: a two-row report for units the request
  never asked for was graded as the request's own as soon as it named none of
  the requested `corner_id`s, so a caller reading the result in request order
  assigned the wrong units. Direct job-ID attach now requires one row with
  a distinct ID per requested unit. Reported coordinates, including supply
  rail names, parameters, solver options, node hints, initial conditions,
  per-corner analysis arguments, scaled supply waveforms, variants and Monte
  Carlo samples, must agree even when the ID matches. The one exception is a
  sample's drawn seeds beside an adopted legacy shard map (#11555): those are
  still judged per unit, under `environment.remote.legacy_fingerprint`. The
  row of a unit that never ran now reports its `initial_conditions`, `mismatch_scale` and
  injected draws, as the row of one that ran does. A worker's own spelling can still
  collect, by coordinates only: a receipt or shard map that ties the job to
  those units does not excuse a report for other ones, such as a sibling
  shard's. Named processes are
  checked against the submitted model sections (and the PDK a relative
  library resolves under), and the injected mismatch scale against the
  submitted request, when no local record proves them. Mismatch scaling also
  verifies the parameter names and values from the worker's report or the
  submitted explicit points. With `options.stage_model_inputs`, the files the
  requested units use must match what the worker read, even when a receipt or
  map ties the job to the request; libraries of other or excluded units are
  ignored, including any that made the job stage a dependency under another
  name. Without staging, `models.param_file` must likewise be byte-identical
  to the file the worker report records, or absent on both sides, and one that
  includes a file by a relative path is refused, because the worker records no
  digest of that file. An `options.osdi_preload` entry the runner resolves
  itself must be the one the job was sent. A request for zero units accepts only zero rows,
  and a row collected under a worker's own ID still counts for its unit in
  Monte Carlo statistics. Missing, duplicate or surplus rows raise
  `error.code: "batch_report_invalid"`. When the shard map narrows the request,
  `environment.remote.shard` gives `unit_start`, `unit_count` and
  `request_unit_count`, and stderr names the map. A narrowing read from the
  job's submit receipt is reported the same way.
