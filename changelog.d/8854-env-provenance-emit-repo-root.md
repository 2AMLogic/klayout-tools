- **`klt env-provenance emit --repo-root PATH` selects the checkout `--path`
  entries are scoped to** (#8854; additive — `schema_version` and the output
  shape are unchanged, and the default is unchanged). The repo root that
  decides each `--path` entry's `scope` was discovered from the process cwd
  only, so a caller that could not `cd` into the checkout a record belongs
  to — a long-running driver, a library embedded in another tool, a record
  built for a different checkout — got every path back as
  `{path: null, scope: "external"}`: never a leak, but silently wrong for a
  path that is in the repo. `--repo-root` passes that root through to the
  existing `environment_provenance(repo_root=...)`. Relative `--path` values
  still resolve from the caller's working directory (nothing is rebased onto
  the selected root), only resolved paths inside it are `repo`-scoped, and
  no absolute path is emitted either way. Omitting the option preserves the
  current root discovery.
