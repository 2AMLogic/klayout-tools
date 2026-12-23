- **`klt netlist` refuses a symbol that loaded with no content, and a missing child
  schematic** (#10547). On xschem 3.4.7 a symbol *generator* that exits non-zero,
  cannot be executed or names an interpreter that is not installed, and a zero-byte
  `.sym`, all give xschem an empty symbol; the export then exits `0` with
  `status: generated` and a wrong deck: a card with no terminals
  (`M1 nfet_03v3 L=0.5u W=2u m=3` for `format="@name @pinlist @model L=@L W=@W
  m=@m"`), or, without a `format`, the device dropped and nothing marking it. A
  subcircuit symbol whose `.sch` is missing was netlisted as the instance plus an
  empty `.subckt child A` / `.ends`, which a simulator loads as an open circuit.
  Neither case leaves an `IS MISSING` marker. The local backend now checks the top
  sheet's instances, the symbol files it can locate and xschem's full stderr, after
  the `IS MISSING` scan and before anything is written: exit `1`, `error.code:
  "empty_symbol"` (with `error.instance` and `error.symbol`) or
  `"missing_schematic"` (with `error.schematic`), no file at a new output path,
  `--check` failing with the same cause instead of `match` and leaving the committed
  file untouched, and `--output-dir` publishing nothing. Pinless symbols that say so
  (`devices/title.sym`, `devices/code.sym`, `devices/code_shown.sym`), black boxes
  (`type=primitive`, `spice_sym_def=`) and instances with `spice_ignore=true` still
  netlist as before. `spice_stop=true`, a `schematic=` redirect to a missing file
  and an ignored instance in front of a missing child are refused too, since xschem
  appends the same empty `.subckt` for them.
