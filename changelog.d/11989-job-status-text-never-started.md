- **`klt sim --job-status` text output now says when a job was never started**
  (#11989). A `pending` job whose `job.json` is older than 1800 s prints
  `never_started`, `unstarted_seconds` and `diagnostic`, which were JSON-only;
  `klt place-and-route --job-status` prints them too. The three fields now
  require `status.json` to be confirmed missing: a failed or unreadable status
  read no longer produces them. The `--job-status` message no longer says it is
  still waiting or that no instance has booted. It and the `--attach` message
  give the `klt sim --list-jobs` command for the job's own fleet, and
  `--job-status` also gives the `--cancel` command.
