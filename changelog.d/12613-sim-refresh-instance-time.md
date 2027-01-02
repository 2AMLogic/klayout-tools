- **`klt sim --resume --refresh-instance-time` completes the instance time of a
  finished corner run** (#12613). The fleet writes a launch's completion record
  after the job ends, so a run's report often said `unknown`. Once the run was
  complete no command could update the whole of it: a plain `--resume` replays
  the saved reading, the shard map is retired, and `--attach <job-id>` covers
  one job. The new flag replays the completed run and reads the fleet's records
  again for every job it recorded, a failed job that was replaced included, so
  `environment.remote.instance_time` covers the whole run. It launches nothing,
  changes no corner or verdict, and is refused with
  `batch_refresh_incomplete_run` when the output directory holds no completed
  run. A read that fails keeps what was known. The result is saved in
  `batch-complete.json`, unless that file changed during the read; a plain `--resume` still makes no fleet call and
  replays it. A split `--submit-only` now starts `batch-run-history.json`, so
  the `--resume` that collects its jobs reports `history_coverage:
  "from_start"`, with `declared_hosts` and `rounds`, in place of `partial` and
  `null`. That `--resume` also records the terminal state of a failed job it
  replaces. See `docs/cli/sim.md`, "Retries, `--attach` and `--resume`".
