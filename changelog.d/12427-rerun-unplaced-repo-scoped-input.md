- **`klt erc`, `klt extract` and `klt lvs --check --rerun` name an
  unresolvable repo-scoped input instead of calling it a missing field**
  (#12427). A committed report whose `file` (`klt lvs`: `layout` or
  `reference`) is `scope: "repo"` with a path, re-run from a copy outside
  every git checkout (a source export, a tarball, an evidence store), exited
  `1` with "committed report has no 'file' field to rerun" (`klt lvs`: "no
  'layout'/'reference' field to rerun") -- false: the field and its path were
  recorded, and it was the checkout that was missing. Each verb now gives the
  error `klt drc` has given since #11361: it names the recorded path, says it
  is repo-scoped and that no git checkout contains the report's directory,
  and points at the remedy that reaches `match` (the report kept inside the
  checkout). `klt lvs` also names the field, and tests each side after its
  own override: `--layout` alone reports the unresolved `reference`, and
  `--reference` alone the unresolved `layout`. Explicit inputs still win --
  `klt extract`'s positional `<file>`, or both `klt lvs` flags, reach the
  normal comparison. Exit codes, the error envelope and cheap `--check`
  output are unchanged; an absent field, an `external`/`absent` scope and a
  repo scope with no path keep their message, and so does a missing file
  inside a checkout. Documented in [`docs/cli/erc.md`](docs/cli/erc.md),
  [`docs/cli/extract.md`](docs/cli/extract.md) and
  [`docs/cli/lvs.md`](docs/cli/lvs.md).
