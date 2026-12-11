- **`klt synthesize --check` accepts the multi-source
  `provenance.input.content_hash` that releases through 0.10.0 recorded**
  (#9738): #9036 changed the combined digest of a request with several
  sources (per-file digests sorted instead of paths), so a committed report
  that nothing had touched read `drifted` (exit 3) under the new build, and
  a `klt signoff --attest` inventory that pins the report through this
  check failed its freshness gate while the netlist was byte-identical.
  Cheap mode now reports `match` when the recorded hash equals either the
  current digest or the earlier one: the same source bytes hash the same
  under both, so an earlier-digest match still proves the sources are
  unchanged, and an edited, added or removed source is still `drifted`. The
  check's JSON shape is unchanged; `actual` stays the current digest, so on
  such a report `expected` and `actual` differ until it is regenerated with
  `klt synthesize`. Single-source requests are unaffected. `--rerun` and the
  `klt equiv`/`klt formal`/`klt functional-verification` checks, which use
  the same digest, do not have this tolerance yet.
