- **`klt artifact get MANIFEST --all -o DIR` restores a whole manifest in one
  process** (#9017). `get` restored exactly one object per invocation, so
  bringing back a run's N stored outputs was N interpreter starts (about
  0.6 s each before any broker round trip) and a hand-rolled loop over the
  manifest. `--all` restores every selected entry at its manifest `name`
  under `DIR` — the layout `get MANIFEST#NAME -o NAME` gives one entry at a
  time — through one broker client, so N entries cost N round trips. Each
  entry keeps the single-object guarantee: the bytes are written only once
  they re-hash to the manifest's digest, the broker key's and the entry's
  size, so nothing unverified is written and no temporary file is left
  behind. A file that already re-hashes to its entry is left alone
  (`present`), which makes an interrupted restore resumable; a different file
  at that path is replaced only with `--force` (`output_exists` otherwise).
  `--prefix NAME/` restores only the entries whose name starts with the
  prefix, at their full manifest names; an empty selection is an error
  (`entry_not_found`), never a silent success. Before the first fetch the run
  is refused if a name would escape `DIR` (`name_escapes_root`, the
  `verify --local` check, now shared) or two entries with different digests
  restore to one file (`duplicate_name`). `--format json` reports
  `{schema_version: 1, status, manifest, output, entry_count, failed_count,
  entries: [{sha256, name, size, status, path}]}` with per-entry status
  `restored`, `present`, `missing`, `hash_mismatch`, `key_mismatch`,
  `size_mismatch`, `output_exists` or `no_name`; text prints one line per
  entry and a summary. Exit `0` when every entry is restored or already
  present, `3` when the run completed with some not, `1` when it did not
  complete, `2` for usage (`--all` with a `#SELECTOR`, a bare sha256, an
  `artifact:` URI or `-o -`; `--prefix` without `--all`). A long restore
  writes the same stderr heartbeat as `verify` (#8985). The single-object
  `get` forms are unchanged.
