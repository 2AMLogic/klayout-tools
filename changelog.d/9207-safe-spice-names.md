- **`klt extract --safe-spice-names` renames nodes and instances an ngspice
  `.control` block can address** (issue #9207, additive JSON under the flag
  only): the written deck spelled an anonymous net `\$6`, a merged-label net
  `A|B` and a device `M$1`. ngspice parsed all three but its control
  language could not name any of them (`let` on `v(\$6)`, `v(A|B)` or
  `@m.x$1.m0[id]` failed with "no such variable" or a syntax error), so an
  external testbench could measure only nets carrying one plain label. The
  opt-in flag runs one final text pass over the deck — after pin ties and
  pin order, before the hash — that maps every node and instance token onto
  `[A-Za-z0-9_]`: a leading `\$` becomes `n_` (`\$6` → `n_6`), any other
  character outside the set becomes `_` (`A|B` → `A_B`, `M$1` → `M_1`), and a
  rename landing on an existing name takes the `_dup<n>` suffix. Only name
  positions are rewritten: model names, parameters, subcircuit names and
  comments stay as written. Under the flag each `nets[]`/`devices[]` entry
  gains `spice_name` beside its unchanged `name`, and the new
  `safe_spice_names` block lists every rename and every collision;
  `netlist_normalized_sha256` is unchanged. Refused with `--no-netlist`,
  `--subcircuit`/`--subcircuit-output` and the `klayout-runset` engine;
  `--check --rerun` replays it from the block. Off, the report and deck are
  byte-identical to before. See `docs/cli/extract.md`, "Safe SPICE names".
