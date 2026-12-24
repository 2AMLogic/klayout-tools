- **Fixed** (#10343, additive — `klt sim` `schema_version` unchanged): an
  off-host (`remote`/`batch`) job and the local resume key read an unquoted
  `.include`/`.inc` target as the first token after the keyword, which is all
  ngspice reads of it, and write the rest of the line back unchanged.
  `.include dut.spice * note` used to ship a file literally named
  `dut.spice * note` (or refuse a deck that runs locally), a glued `$c` was
  recorded as a `$VAR` target for the runner, and
  `.include sub dir/dut.spice` shipped a file the local run never loads; that
  one is now refused naming `sub`. The token ends where ngspice ends it, at
  a space, a tab or another ASCII whitespace character: a no-break space
  (U+00A0) or an em space (U+2003) is part of the filename, in the middle
  (`.include device<U+00A0>rev.inc` loads that file, not `device`) and at
  either end, where it used to be dropped. A keyword followed only by such a
  character names no file in ngspice, so `.include<U+00A0>dut.spice` is left
  as written instead of shipping `dut.spice`. A directive behind a UTF-8 BOM
  is matched, so a nested file that opens with one no longer leaves the file
  its first-line `.include` or `.lib <file> <section>` names unshipped.
  Deck-list requests (`decks`) read the same first token, in the closure scan
  before launch and in the runner's `$VAR`/`~` expansion.
  `.include dut.spice 1k` (or `* note`, `// note`, any other trailing text)
  stages `dut.spice`; it used to be refused as not resolving, or to stage a
  file literally named `dut.spice 1k` when one existed.
  `.include sub dir/dut.spice` is refused naming `sub`; it used to stage
  `sub dir/dut.spice`. For `.include $PDK_ROOT/dut.spice extra` the unit's
  `host_resolved` entry is `$PDK_ROOT/dut.spice`, not
  `$PDK_ROOT/dut.spice extra`, and with `PDK_ROOT=/opt/pdk` the runner writes
  `.include /opt/pdk/dut.spice extra` where it wrote the broken
  `.include "/opt/pdk/dut.spice extra"`.
  Existing checkpoints and shard maps for a deck with trailing text after an
  unquoted include target, or with a nested file that opens with a BOM and an
  include or a file-bearing `.lib`, re-hash once, so `--resume` re-runs the affected corners. A new
  report of such a deck lists the file ngspice loads in
  `environment.netlist_closure` (it listed the literally named file, or
  carried a `netlist_closure_error`), and the file named behind a BOM, with a
  `netlist_identity` to match. `klt sim --check` on an older report of a
  BOM-led deck reports `drifted` (`normalization_changed`); an older report
  of a trailing-text deck still verifies against the files it recorded.
