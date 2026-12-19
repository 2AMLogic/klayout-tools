- **Fixed** `klt signoff` rendering a command-backed `yield` row differently
  per host (#9309), the residual of #9292: when a `{"command": ..., "cwd":
  ...}` evidence entry's report names its `samples` by an absolute path
  outside the checkout the command runs in, `content_hash_unresolved.searched`
  kept that path on a host with no repository above it and dropped it on a
  host where an unrelated repository happened to be an ancestor, because the
  git-index filter asked whichever repository sat above the path. The
  checkout the command runs in (`cwd`, or the grading process's own cwd when
  none is recorded) is now the index basis, as it already was for the
  entry's `scope: "repo"` inputs: a samples candidate outside it is kept in
  `searched` everywhere, and hashed everywhere when the file exists. A
  `cwd` with no `.git` ancestor names no checkout and keeps the previous
  behaviour. No `schema_version` bump and no new field.
