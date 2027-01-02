- **`klt sim --resume` keeps sharded batch artifacts in their job directories** (#12551).
  With `options.keep_artifacts`, a partial run, a resumed run and a completed-run
  replay now report the same paths under `<outdir>/<job_id>/<corner-dir>/`.
  Resume no longer leaves a second copy at `<outdir>/<corner-dir>/`. It skips
  downloads of verified files, including waveforms from completed corners of
  timed-out jobs, and rechecks those files after the transfer. Unsharded jobs
  still install directly under `<outdir>`.
