- **`klt sim --dry-run` on `remote`/`batch` lists every netlist include the
  stager would ship** (#11335; additive -- a new `staged_includes[]`, two
  fields on a deck list's `staged_files[]` entries, new `warnings[]` entries
  and text rows, no `schema_version` bump). A deck whose `.include` names an
  absolute path outside `$PDK_ROOT` has that file read on the client and
  uploaded under a job-relative name; the dry run used to report
  `staged_files: []` for it, so a client could not see, before submitting,
  which file would ship or what its `sha256` was. A corner dry run now
  carries `staged_includes[]`, one `{name, source_path, sha256}` per file
  (nested includes too): the staged name, the client path the stager read and
  the digest of those bytes, equal to the `sha256` the collected
  `environment.netlist_closure[]` entry records for the same file. A target
  under the client's `$PDK_ROOT` or `models.pdk_root` is left to the runner
  and is not listed, and `staged_files[]` (the staged model inputs of
  `options.stage_model_inputs`) keeps its shape. A deck-list dry run gives
  every `staged_files[]` entry the same `source_path` and `sha256`. With
  `models.pdk` set, a staged include that sits in another PDK tree (under a
  `libs.tech`/`libs.ref` directory) adds a `warnings[]` entry naming the
  file -- the job ships a file whose revision the `models.pdk` stamp does not
  describe, while `pdk_stamp_comparison` may still read `match`; `status`
  stays `valid`. `--format text` prints a `stage: <name> (include from
  <source_path>, sha256 <hex>)` row per file. The collected report is
  unchanged: its external closure entries keep `path: null`. See
  `docs/cli/sim.md`, "Previewing what a job would ship".
