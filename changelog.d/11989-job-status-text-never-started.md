- **`klt sim --job-status` text output now says when a job was never started**
  (#11989). A `pending` job whose `job.json` is older than 1800 s prints
  `never_started`, `unstarted_seconds` and `diagnostic`, which were JSON-only;
  `klt place-and-route --job-status` prints them too. The three fields now
  require `status.json` to be confirmed missing: a failed or unreadable status
  read no longer produces them, and a record found by the confirming read is
  reported as the job's state. The `--job-status` message no longer says it is
  still waiting or that no instance has booted, and names no local path or
  setting in JSON. The text output adds ready-to-run `list_command` and
  `cancel_command` lines for the job's own fleet; no cancel command is offered
  for a job store the provisioner does not read. The `--attach` message gives
  the `--list-jobs` command.
