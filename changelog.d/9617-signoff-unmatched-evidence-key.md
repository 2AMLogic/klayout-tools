- **`klt signoff --manifest` reports an `evidence` key that no row reads**
  (#9617): a key such as `"3.top"` (a `mixed-signal` block's assembled top,
  for which no graded row exists), a typo, an item id the tiers doc does not
  list, or the other kind's partition qualifier was dropped without a trace,
  so a claimant believed a report was cited when it could never move the
  verdict. Each such key is now one top-level `findings[]` entry,
  `{"finding": "unmatched_evidence_key", "key": "<as written>"}`, and
  `--format text` prints it in the report header, above the `tier:` line.
  Report-only: no row, `tier`, count or exit code changes, and "read" is
  decided by the grader's own key
  lookup, so `"3.analog"` on an `"analog"` manifest and every item 11 key are
  never flagged. A manifest whose keys are all read yields a byte-identical
  report (`findings` stays omitted when empty); a `--fleet` roll-up carries
  the entry verbatim. Additive: no `schema_version` bump. A graded
  assembled-top row remains unbuilt.
