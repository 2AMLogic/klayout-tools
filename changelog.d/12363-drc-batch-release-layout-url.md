- **`klt drc --backend batch --engine klayout` accepts a digest-pinned layout
  URL** (#12363). A release layout above the 64 MiB source-tree cap can be
  given as an `http(s)` URL with `--expect-input-hash sha256:<64 hex>`
  (request fields `file` and `expect_input_hash`). The runner downloads it into
  job scratch and starts DRC only when the digest of the exact bytes matches;
  the report records `environment.remote.release_input`. New error codes:
  `batch_input_fetch_failed`, `batch_input_digest_mismatch`. Tracked-file
  requests are unchanged.
