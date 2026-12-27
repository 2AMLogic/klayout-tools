- **`klt drc --backend batch` refuses a runner too old for a request field
  before `klayout` starts, and checks an `--engine klayout` deck pin there
  too** (#11421). The runner executes `request.json` with its own klt, and
  the runner-version gate compares major.minor only, so a field klt
  introduced in a later patch release was read another way on an older runner
  in the same minor. The first is sky130A's `--deck-var feol=true` (#9294):
  klt 0.10.1 and newer select `sky130A_mr.drc`, klt 0.10.0 runs
  `sky130A.lydrc`, whose FEOL section never runs, and without
  `--expect-deck-hash` nothing said so. A batch request using it, with
  `--engine klayout` or `both`, is now refused with
  `batch_runner_feature_unsupported`, naming the field, the runner's version
  and the required one: before any S3 write when the image pointer publishes
  the runner's klt version, otherwise on the runner before `klt drc` starts.
  A runner at 0.10.1 or newer runs it as before, and a request that does not
  use the opt-in gets a byte-identical job command. Each such field's floor
  is declared beside the selection it governs (`OPT_IN_SIBLING_DECKS`).

  A pinned `--engine klayout` hash is now compared on the runner before the
  deck runs as well: the job command asks the runner's own klt with the new
  `klt drc --print-deck-hash`, which prints `klt deck hash`'s payload for
  the deck the request resolves without running it, and stops on a mismatch
  naming both hashes. A runner whose klt predates the flag cannot answer, so
  there the post-run assertion is still what fails. The comparison after a
  local run is unchanged.
