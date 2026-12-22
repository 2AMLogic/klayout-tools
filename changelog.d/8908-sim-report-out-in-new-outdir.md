- **`klt sim` saves an explicit `--report-out` that sits directly inside a
  new `-o` directory** (#8908): `klt sim request.json --backend batch -o run
  --report-out run/report.json` exited 1 with only `could not write report
  to 'run/report.json': [Errno 2] No such file or directory` whenever `run/`
  did not exist before submission, because only the implicit
  `<outdir>/report.json` copy created the directory. A batch job that ended
  `interrupted` then lost its whole failure envelope — the remote job id,
  the interrupted state and every unit's `batch_job_interrupted`
  diagnostic — behind that write error, while the same command with a
  pre-created `run/` exited 4 with the report on stdout and on disk. For a
  completed run, an explicit path whose directory is the requested output
  directory now gets it created like the implicit copy does, whatever the
  file is named; it still wins outright, so no other `report.json` is
  written. An explicit destination anywhere else is unchanged: its parent
  must exist, and a missing one is the same exit-1 error envelope as before.
  `--dry-run`/`--submit-only` behave as before.
