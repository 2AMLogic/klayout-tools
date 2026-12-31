- **`klt equiv --check` says when it could not verify, instead of reporting drift** (#12009).
  If the elaboration digest cannot be recomputed (a Yosys error or timeout, inputs changing
  while they are read, a missing `yosys`), `status` is `"unverifiable"` with exit `4` and a
  `reason` on the `provenance.input.elaboration_hash` check; it used to be `"drifted"`,
  exit `3`. A completed elaboration with a different digest is still `"drifted"`. On Linux,
  entries created in neighbouring parent folders of an include no longer end the
  opaque-instance check or opaque-cut planning: inotify tells a folder that was moved from
  one that was only written into. Where folders cannot be watched (network or FUSE file
  systems, no watches left), the previous rule applies.
