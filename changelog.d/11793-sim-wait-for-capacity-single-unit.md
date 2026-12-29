- **`klt sim --wait-for-capacity` no longer fails a one-unit run that a
  `batch` host default ran locally** (#11793). When `$KLT_SIM_BACKEND=batch`
  and the single-unit rule keeps one corner or one deck on this host, the flag
  is ignored: the report carries an `info` `capacity_wait_ignored` diagnostic,
  stderr has a note, and the exit code is that of the run without the flag. An
  explicit `--backend local` or `request.backend` still refuses it, as does
  every other step-back to `local`.
