- **`klt env-provenance emit --repo-root PATH` selects the checkout `--path`
  entries are scoped to** (#8854; additive — `schema_version` and the output
  shape are unchanged, and the default is unchanged). The repo root that
  decides each `--path` entry's `scope` was only ever discovered
  automatically: from the process cwd when that is inside a checkout, else
  separately from each `--path` entry's own directory. A caller whose cwd
  was inside a different checkout from the one a record belongs to — a
  long-running driver, a library embedded in another tool — got that
  checkout's paths back as `{path: null, scope: "external"}`: never a leak,
  but silently wrong for a path that is in the repo. A caller whose cwd was
  inside no checkout got each path scoped to whichever checkout held it,
  with no single root. `--repo-root` passes one root through to the
  existing `environment_provenance(repo_root=...)`. Relative `--path` values
  still resolve from the caller's working directory (nothing is rebased onto
  the selected root), only resolved paths inside it are `repo`-scoped, and
  no absolute path is emitted either way. Omitting the option preserves the
  current root discovery.
