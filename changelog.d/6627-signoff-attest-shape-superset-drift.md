- **`klt signoff --attest --check` never reports a `shape_mismatch`
  alongside `status: "match"`** (#6627, 2026-12-06): a committed item-1
  envelope whose `provenance.input` carries every key the fresh binding
  does plus one scalar hit the issue #5866 carve-out, which files a
  committed-only scalar under `provenance` in `not_compared` — away from
  `drift[]`, so away from the verdict. The response then said
  `shape_mismatch` (the key sets differ, #5829) with `status: "match"` and
  exit `0`. When `shape_mismatch` is present, each such key's entry is now
  moved into `drift[]` as `{field, committed, fresh: null}`
  (`provenance.input.<key>`), `status` follows `drift[]` (`"drifted"`,
  exit `3`), and `not_compared` is dropped if it emptied. The keys are read
  from the two `provenance.input` mappings, not from an entry's rendered
  pointer, so a scalar at the literal key `provenance["input.old"]` — which
  renders the same `provenance.input.old` — stays in `not_compared`. A
  committed-only scalar elsewhere under `provenance` is unchanged (#5866),
  the 0.8.0 `path`-vs-`paths` report is unchanged, and no other `--check`
  verb moves. **Additive — `schema_version` unchanged:** no field is added
  or renamed, but a response that was a false `match` is now `drifted`.
  Documented in [`docs/cli/signoff.md`](docs/cli/signoff.md)'s
  "`--attest --check`" section.
