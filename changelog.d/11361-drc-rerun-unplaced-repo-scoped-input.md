- **`klt drc --check --rerun` names an unresolvable repo-scoped input instead
  of calling it a missing field** (#11361). A committed report whose `file`
  is `scope: "repo"` with a path, re-run from a tree with no git repository
  above it (a source export, a tarball, a copied directory), exited `1` with
  "committed report has no 'file' field to rerun" -- false: the field and
  its path were recorded, and it was the checkout that was missing. It now
  names the recorded path, says it is repo-scoped and that no git checkout
  contains the report's directory, and points at the remedy that reaches
  `match` (the report kept inside the checkout). The positional `<file>` is
  deliberately not offered: outside a checkout the rerun ends in `drifted`
  on `file.path`/`file.scope` whatever file is passed. Exit code, error
  envelope and `--check` output are unchanged; an absent `file` and an
  `external`/`absent` scope keep their message. Documented in
  [`docs/cli/drc.md`](docs/cli/drc.md).
