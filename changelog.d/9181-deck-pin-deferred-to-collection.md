- **`klt sim` defers a deck list's `engine_version` pin to collection under
  `--submit-only` and `--dry-run`** (issue #9181, 2026-12-06, exit codes
  corrected, no JSON shape change): the deck dispatcher compared every
  document it returned with the pin, but only a collected report carries
  `environment.engine_version`. `--submit-only` therefore launched the batch
  job and *then* exited `engine_version_unmet` ("the batch runner's report
  reported no ngspice version"), printing no receipt on stdout and leaving the
  job id on stderr only, and a pinned deck request could not be dry-run at
  all. `--submit-only` now exits `0` with the usual `status: "submitted"`
  receipt after exactly one submit and launch, and `--dry-run` on an off-host
  backend (`batch` or `remote`) exits `0` with `status: "valid"`, the staged
  files, and one `warnings[]` entry naming the pin and saying it is checked
  when the job is collected (a `warning:` line in text mode). Both keys
  already existed, and an unpinned request's receipt and plan are unchanged.
  The comparison is unchanged where it can be made: a blocking run and
  `--attach` still fail closed with `engine_version_unmet` on a mismatching
  or missing collected version, and the preflight refusals stay -- a
  malformed pin, a staging failure, and a pin every published candidate image
  excludes (nothing is submitted). The `--submit-only` help entry now also
  names the existing `--batch-set` incompatibility. See `docs/cli/sim.md`,
  "Pinning the simulator version" and "Asynchronous submit, status and
  cancel".
