- **A `klt sim` deck list can drop its staged include copies when each unit
  finishes: `options.prune_staged_includes`** (#11730, a new opt-in request
  option — no report field changes). Every deck-list unit copied its
  `.include`/`.inc` and `.lib <file> <section>` targets and its `pre_osdi`
  file into `<outdir>/<id>/` and left them there, so a campaign of N units
  sharing one model library kept N copies of it, third-party libraries
  included, with no way to not retain them or to remove them through klt.
  With the option set on `local` or `local-parallel`, those copies — exactly
  the names the report's `units[].include_sha256` lists — are removed once
  the unit's engine is gone, on a passing, failing or timed-out unit alike;
  a directory the prune emptied goes too. The deck, `inputs[]`,
  `stdout.bin`/`stderr.bin`, `unit.json` and every declared output stay,
  `include_sha256` is still reported, the source files are never touched, and
  `--resume` still skips a pruned unit, since its key hashes the source tree
  and its record verifies outputs and streams only. klt still copies rather
  than links: a staged include is rewritten in place before the engine runs
  and a deck's `.control` block can write into its unit directory, so a link
  would put the caller's file at risk. The option is refused by name (exit
  1, before any upload or launch, `--dry-run` included) on `remote` and
  `batch`, which bring each unit's staged closure back into `outdir`
  unchanged; a non-boolean value is refused on every backend. Without the
  option nothing changes. A copy that cannot be removed (a directory the
  engine put in its place) is named on a `staged_include_prune_failed`
  warning diagnostic without changing the unit's status.
