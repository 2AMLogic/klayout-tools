- **`klt sim --resume` keeps a collected shard's kept files in its job directory** (#12551).
  A partial sharded `--backend batch` run writes no checkpoint, so `--resume`
  collects an already collected shard again to read its results. With
  `options.keep_artifacts` that second collection was installed at
  `<outdir>/<corner-dir>/` instead of the shard's
  `<outdir>/<job_id>/<corner-dir>/`: the job's outputs were downloaded twice,
  two copies stayed on disk, and the resumed report's `corners[].artifacts`
  paths dropped the job directory while keeping the `job_id`. The harvest now
  installs into the shard's own directory, so the partial report, the resumed
  report and a completed-run replay all name the same paths. It first lists
  the job's stored objects and does not download a file whose size and ETag
  hash match the copy already there; a missing, changed or unverifiable file
  is downloaded as before. An unsharded job still installs under `<outdir>`
  with no job directory.
