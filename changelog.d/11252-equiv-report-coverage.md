- **`klt equiv` reports say what an `equivalent` verdict covered, and hash each input file**
  (#11252): an `--format json` envelope with `status: "equivalent"` from `yosys-sequential` recorded
  neither the `$equiv` cells stage 1 proved nor a hash per source file — when stage 1 proved
  everything `transition_check` was `null`, the only record was the scratch stage-1 Yosys log, and
  `provenance.input.content_hash` was one digest over every gold and gate source, so a committed
  report could not say which side changed. Both engines now add a `coverage` block:
  `output_bits` (the compared top-level output bits, `count` plus `{name, width}` per port, read
  off the netlist written before the comparison), and for `yosys-sequential` `equiv_cells`
  (`total`/`proven`/`unproven` as `equiv_status` counted them in the final refinement pass) and
  `registers` (per-side flip-flop counts, how many gold registers have every flip-flop bit under an
  `$equiv` cell — by their own name or through an aliasing wire — and their names). A value a run
  did not establish is `null`, never `0` — `$equiv` counts and registers after a stage-1 timeout or
  Yosys error, or for the combinational engine. Every report also carries `provenance.input.source_hashes`, one `{path, sha256}` per
  `sources` file of each side; `content_hash` keeps its value. So that each digest names the bytes
  proved, Yosys now reads private copies of the declared inputs, and takes every file name literally
  (`lane[0].v` no longer selects `lane0.v`). A resumed run reads its coverage off
  the adopted stage-1 log, so it matches an uninterrupted run's. `--check` still accepts a report
  committed without the new fields (it reads neither), and `--check --rerun` against such a report
  reports `match` — each field the committed report lacks is left out of the diff, the rule `klt
  lvs --check --rerun` already applies to fields it grew — while a changed source names its
  `source_hashes` entry once a report carries them. Additive — **no** `schema_version` bump.
  Documented in [`docs/cli/equiv.md`](docs/cli/equiv.md)'s "Coverage" section and in
  `docs/json-contract.md`. The `--rerun` comparison view moved from `equiv_report.py` into the new
  leaf `equiv_rerun.py` to keep that file under the file-size ceiling; `klt.equiv` re-exports every
  moved name.
