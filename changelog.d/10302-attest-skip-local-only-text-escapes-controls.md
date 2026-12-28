- **`klt signoff --attest N -o ENVELOPE --skip-local-only` now shows a carried
  control character as a visible escape** (#10302): the generate-mode text
  report printed the strings it carries from the existing `-o` envelope -- a
  committed file, so one a contributor's PR can shape -- raw, so an ESC in a
  carried `error` drove the terminal and a CR in a carried output tail forged
  an output row. Each check row and `[SKIP]` line now shows every C0, DEL and
  C1 character as the escape `repr` gives it (`\x1b[31m`, `\r`, `\x7f`); the
  renderer's own rows are unchanged, one `    | ` row per newline of the tail.
  JSON output, the written envelope and the exit status are byte-identical.
