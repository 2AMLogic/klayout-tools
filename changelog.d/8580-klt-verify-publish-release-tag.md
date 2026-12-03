- The `klt verify` action gains an opt-in `publish-release-tag` input (empty
  = off): with `render` in `verbs` it publishes `overview.png` as the asset
  of one rolling release under that tag in the calling repo, replaced in
  place on every run, with notes naming the commit, the layout path, the
  layout's SHA-256 and the DRC verdict read from `drc.json` -- so a README
  can link a stable image URL. Needs `permissions: contents: write`; skips
  with a notice on a fork's `pull_request` (#8580).
