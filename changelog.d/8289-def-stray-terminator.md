- **The DEF→GDS merge refuses a DEF with an empty statement (a stray
  `;`)** (issue #8289, 2026-11-30): `klt place-and-route --from-def`
  accepted `by_id/magic.drc/005-bad-def/inverter.def` — byte-identical to
  a well-formed DEF except for one statement ending `... STEP 6900 ; ;` —
  merged it, and let both DRC engines grade the result clean, while the
  reference flow refuses the same DEF (Magic reports it as a fatal input
  error). KLayout's own DEF reader tolerates the malformation, so the
  check is klt's: `_merge_def_to_gds` now scans the DEF line by line
  before the read (streaming — a routed DEF is never loaded whole) and
  raises `PlaceAndRouteError` on a `;` with no token before it since the
  previous `;`, naming the DEF path and the 1-based line
  (`DEF '<path>' has an empty statement (stray ';') at line N`). The scan
  skips exactly what KLayout's lexer skips: `#` comments to end of line,
  `"…"` strings (which may span lines and hold `;`), and
  backslash-escaped characters (`\;` inside a name). Legal layouts — `;`
  at end of line, several statements on one line, `;` alone after a
  multi-line statement, CRLF — merge exactly as before (byte-identical
  GDS on the existing fixtures), and the full flow's OpenROAD-written DEFs
  pass through the same check unchanged. **`schema_version` unchanged**:
  no response field is added or altered — this only adds a new refusal of
  input that was previously accepted, through the existing error envelope
  (exit 1), and writes no `_from_def.gds`. Deliberately narrow: no other
  malformed-DEF class is checked.
