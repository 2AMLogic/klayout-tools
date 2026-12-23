- **`--check --format text` shows a control character recorded in a report as
  an escape** (#10263). The text mode of `drc`, `lvs`, `erc`, `extract`, `sta`,
  `synthesize`, `place-and-route`, `equiv`, `sim`, `functional-verification`
  and `signoff` `--check` wrote a committed report's recorded paths and names
  to the terminal as they were, so an ESC sequence in a report fetched from an
  evidence store or a contributor's PR drove the terminal, and a recorded
  newline split one indented block into lines that read as separate output. On
  a legacy or C-locale stdout a C1 character in a recorded value also ended
  the render with `UnicodeEncodeError`. Every report-derived value a text
  render prints now shows each C0, DEL or C1 character as the escape `repr`
  gives it (`\x1b`, `\n`, `\x9b`) and preserves existing backslashes, so
  the line reads
  `actual:   None (input not found: \x1b[31mRED\x1b[0m.gds)` and stays one
  line; the `error`, `diagnosis` and `note` lines of `klt sim --check`
  likewise, as do the note, failed-check, skipped-check and pin-remedy lines
  of `klt signoff --attest --check` (a failed command's output tail keeps one
  `|` row per line, broken at `\n` alone, so a recorded vertical tab or NEL
  shows as an escape). The pin remedy quotes paths containing control
  characters for display and points to `pin_remedy.commands` in
  `--format json` for the corresponding commands. Text for values without
  control characters, printable non-ASCII included, keeps its previous form.
  JSON output and exit codes stay the same.
