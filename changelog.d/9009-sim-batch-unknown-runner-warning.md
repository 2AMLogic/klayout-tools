- **`klt sim --backend batch` warns before launch when the fleet runner's klt
  version cannot be read** (issue #9009, additive -- `klt sim`
  `schema_version` unchanged, no JSON field added, stderr only): the
  pre-launch check compares the client with the runner version the batch
  image pointer publishes, but when the pointer is unreadable or publishes
  no usable `klt_version` the status is `unknown` and the client said
  nothing -- it submitted, waited for capacity, launched a Spot job and only
  then did the runner-side gate refuse it with exit `87` ("the fleet runner
  runs klt 0.9.0 but the submitting client is 0.10.1..."). Under the default
  `batch.runner_version_check: "enforce"`, the submit and a configured
  `--dry-run` now each print one `klt sim: warning:` before any S3 write:
  the runner's version could not be read, so it cannot be checked before
  launch; the runner requires its klt major.minor to equal the client's
  (named from the client's own version) and otherwise refuses the job with
  exit `87` after the instance launches; submit from a client of the
  runner's major.minor or update the runner image. The request is still
  submitted or dry-run as before -- no new refusal, no new exit code, and
  `published_runner` is unchanged. No new warning for `match` or
  `mismatch`, under `runner_version_check: "warn"`, or for a separate image
  profile such as `ihp-sg13cmos5l` (unknown by design). Under `--format
  json` the warning follows the usual deferral: flushed to stderr beside a
  report, dropped ahead of an error envelope. See `docs/cli/sim.md`,
  "Pre-launch check from the published batch image".
