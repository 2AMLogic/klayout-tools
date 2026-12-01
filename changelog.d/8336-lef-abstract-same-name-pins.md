- **`klt lef-abstract` merges same-named socket pins into one `PIN`**
  (#8336, 2026-11-30): a socket that declares one pin name at several
  positions (a net tied at two edges) now writes a single `PIN <name>` with
  one `PORT` per entry, each with its own `LAYER` and `RECT`s, in socket order,
  instead of duplicate `PIN` blocks that failed the self-check (`duplicate_pin`,
  exit 3). Same-named entries whose `DIRECTION` or `USE` differ are an
  application error (exit 1) and no file is written. `unroutable_pins[]` now
  reports each entry's own declared layer when a name repeats. The JSON report
  keeps one `pins[]` entry per socket entry, so `pin_count` can exceed the
  number of LEF `PIN` blocks; `schema_version` unchanged.
