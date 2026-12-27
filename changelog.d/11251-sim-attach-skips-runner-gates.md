- **`klt sim --attach` is no longer refused by the pre-launch runner gates**
  (#11251): the gates `resolve_batch_config` runs before a submission -- the
  published runner's `klt` major.minor against the client's
  (`batch_runner_version_mismatch` under the default
  `batch.runner_version_check: "enforce"`), the `engine_version` pin against
  the published `ngspice_version` (`engine_version_unmet`, #5851), the
  request-feature floors and the PDK-variant check -- ran on the
  corner-grid `--attach` (by job id and by shard map) and on both deck-list
  `--attach` paths too, each refusing with "the request was not submitted and
  no instance was launched" a job that had been submitted and might already
  have finished. The pointer was read before any S3 read of the job, so a
  pointer republished to another minor, or a client pinned to a different
  minor than the one that submitted, stranded the results. Every `--attach`
  path now resolves its configuration with `check_runner=False`, as the
  read-only verbs already did and as `--attach` already skipped the budget
  ceiling (#10357): the published pointer is not read, and nothing launches.
  What the job ran on still grades the collected report -- `runner_klt_version`,
  `runner_compatibility` and `runner_compatibility_warning` come from the
  job's own `runner_identity.json`, a request feature its runner predates is
  reported from that identity (`source: "runner"`, never the pre-launch
  `manifest` entry), and the post-run `engine_version` comparison still
  refuses a report whose engine the pin excludes. Under `warn`, `--attach` no
  longer prints "submitting anyway". A submit, a `--dry-run`, and a
  `--resume` with units still to dispatch are refused as before.
