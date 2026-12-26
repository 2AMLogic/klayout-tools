- **`klt sta` reports pin the macro files a run read by digest** (#11038;
  additive -- two new fields, no `schema_version` change). A report named
  `macros[].lef` and `macros[].lib` by path only, so a flow that edited its
  copy of a macro liberty before timing produced reports with identical
  provenance for different timing models. Each `macros[]` entry now carries
  `lef_content_hash`, the `sha256:` digest of the file `lef` names -- the
  request's own LEF, also when a derived LEF was bound to another cell name,
  and `null` for an untimed black box -- and every analyzed corner carries
  `macro_liberties`: one `{cell, lib_key, path, content_hash}` record per
  macro liberty that corner's session read, `lib_key` being the `lib` entry
  it came through (the corner's own name, or `default`). Each digest is taken
  before the first session reads the file and re-checked when the last one
  exits, so a macro LEF or liberty whose bytes change during a run fails it
  (`changed during STA`) instead of being reported under the wrong digest; a
  metadata-only change still passes. `--check --rerun` compares the new
  fields like any other, so a report committed before they existed reads
  `drifted` until regenerated; the cheap `--check` does not re-hash macro
  files. See `docs/cli/sta.md`, "Macro input digests".
