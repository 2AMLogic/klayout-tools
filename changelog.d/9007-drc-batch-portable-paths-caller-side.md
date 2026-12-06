- **`klt drc --backend batch --portable-paths` is applied on the caller**
  (issue #9007; no `schema_version` change — the default batch report is
  byte-identical, `environment.remote.batch_root` included). #8986 forwarded
  `portable_paths` to the runner, whose extracted tree has no repository, so
  a `--deck-file` deck collapsed to its basename where a local run writes it
  repo-relative (`decks/rules.drc`); and the runner could not touch
  `environment.remote.batch_root`, the caller's own host path, which is
  added on this host — so no `--backend batch` report could lint clean as
  emitted and `klt env-provenance lint-envelope` reported that one field even
  with the field set. `portable_paths` is now a caller-side request field
  like `output`: it is never written into the runner's `request.json`, and
  the collected report is rewritten on the caller, by the same rewrite as a
  local run, once its runner paths are re-rooted under the checkout. A
  portable batch report therefore carries `environment.remote.batch_root` as
  the `{path, scope}` envelope (`{"path": ".", "scope": "repo"}` for the
  uploaded checkout), `environment.klayout_binary` as its basename, an
  in-checkout deck repo-relative and `portable_paths: true`, and lints clean
  with an empty allow-list. `file` stays `{"path": null, "scope": "external"}`,
  as on every batch report. `batch_root` is not lint-exempt: it is the
  caller's path, unlike the remote `worker_environment` (#5133).
