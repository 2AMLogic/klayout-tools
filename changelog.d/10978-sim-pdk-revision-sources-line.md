- **`klt sim` accepts the `SOURCES` revision line as `options.pdk_revision`**
  (#10978). A caller who asserted `open_pdks <token>`, the line copied from
  the PDK's `SOURCES` file, got a `mismatch` and a `warning` in
  `environment.pdk_revision_comparison` from a worker at exactly that
  revision, because the advisory comparison knew only the bare token and
  `stamp_sha256`. The line now matches like the bare token: case-insensitive,
  with any run of spaces or tabs between `open_pdks` and the token and
  surrounding whitespace ignored. It matches only as the whole value: an
  abbreviated or different token, a multi-line `SOURCES` text, or other text
  beside the line is still a `mismatch`. Bare-token and `stamp_sha256`
  matching, `not_comparable` and the advisory-only behaviour are unchanged.
