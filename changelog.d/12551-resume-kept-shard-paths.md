- **`klt sim --resume` keeps sharded batch artifacts in their job directories** (#12551).
  With `options.keep_artifacts`, a partial run, a resumed run and a completed-run
  replay now report the same paths under `<outdir>/<job_id>/<corner-dir>/`.
  Resume no longer leaves a second copy at `<outdir>/<corner-dir>/`. It skips
  downloads of verified files, including waveforms from completed corners of
  timed-out jobs, and rechecks those files after the transfer. Unsharded jobs
  still install directly under `<outdir>`.
  A reported file that a batch collection neither downloads nor verifies in
  place now has a `null` path and an `artifact_not_retained` warning. Before,
  the report named whatever file was at that path locally.
  A symlink in place of `<outdir>/<job_id>/` is refused, so a collection cannot
  overwrite another directory's files. `<outdir>` itself may still be a symlink.
