- **`klt artifact verify` writes a heartbeat on a long run** (#8985, additive
  — no flag, no JSON field, no exit-code change): a broker-backed `verify`
  checks one entry at a time and prints its report only when the last one is
  done, so a 553-entry manifest spent ten minutes with stdout and stderr both
  empty, indistinguishable from a hung run, and a job cap that killed it left
  no trace of how far it had got. A run still going after 30 s now writes
  `klt artifact verify: <done> of <total> entries checked` to **stderr** every
  30 s, in `--format text` and `--format json` alike; the standalone
  `python artifact_verify.py` writes the same lines. stdout and the exit codes
  are unchanged, and a run that finishes inside 30 s writes nothing to stderr.
  A line is written only after an entry completes, so one slow entry is silent
  until it returns, and a run that later fails can leave heartbeat lines ahead
  of the `--format json` error envelope on stderr. `verify --local` is
  unchanged. `verify_manifest(client, path, progress=None)` takes an optional
  progress callable; without one it prints nothing.
