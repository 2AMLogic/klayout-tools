- **`--format text` shows a bidi control, a zero-width character or a line
  separator in a rendered value as a visible escape** (#10444). `escaped()`,
  which the text renderers fit each report-derived or carried value with,
  replaced the C0, DEL and C1 characters only, so the other characters a
  terminal shows as nothing printed raw. On the `description:` line of the
  `klt signoff --attest` text report -- a disclosure read before an
  attestation is committed, from an inventory a contributor's PR can shape --
  a U+202E showed the text after it reversed, a U+200B made two disclosures
  look alike, and a U+2028 split the line for a reader using
  `str.splitlines`, which then read a forged `[PASS]` row. Each now shows as
  the escape `repr` gives it (`\u202e`, `\u200b`, `\u2028`), in every
  renderer that uses the helper: the `--check` renders, the `klt sim
  --check` lines, the `--attest` rows and the pin-remedy lines. The
  escaped set is a list of characters, not a category: the bidi
  embeddings, overrides and pops U+202A-U+202E, the isolates U+2066-U+2069,
  the bidi marks U+200E, U+200F and U+061C, the zero-width space U+200B,
  the word joiner U+2060, U+FEFF, the soft hyphen U+00AD and the
  separators U+2028 and U+2029. The zero-width joiner U+200D and non-joiner
  U+200C stay as they are everywhere, because emoji sequences and Persian
  and Indic text are built on them; so does every other character, so text
  without one of the listed characters -- printable non-ASCII included --
  prints as before. JSON output, written envelopes and exit codes are
  unchanged.
