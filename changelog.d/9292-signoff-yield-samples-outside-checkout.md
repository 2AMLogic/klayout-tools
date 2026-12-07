- **Fixed** `klt signoff` rendering a `yield` row differently per host
  (#9292): when a report's `samples` names an absolute path outside the
  graded checkout, `content_hash_unresolved.searched` kept that path on a
  host with no repository above it and dropped it on a host where an
  unrelated repository happened to be an ancestor, because the git-index
  filter asked whichever repository sat above the path. The graded
  checkout's own index is now the only basis: a samples candidate outside
  it is kept in `searched` everywhere, and hashed everywhere when the file
  exists. The same applies to a symlink inside the checkout whose target
  lies outside it -- the symlink's own trackedness decides. Candidates
  inside the checkout are filtered as before, and a report with no
  checkout keeps the previous behaviour. No `schema_version` bump and no
  new field.
