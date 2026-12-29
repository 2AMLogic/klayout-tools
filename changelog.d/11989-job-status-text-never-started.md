- **`klt sim --job-status` text output now says when a job was never started**
  (#11989). A `pending` job whose `job.json` is older than 1800 s prints
  `never_started`, `unstarted_seconds` and `diagnostic`, which were JSON-only;
  `klt place-and-route --job-status` prints them too. The `--job-status` message
  no longer says it is still waiting and names `klt sim --cancel <job-id>`; both
  it and the `--attach` message say the verdict rests on elapsed time alone and
  how to check for a waiting launch.
