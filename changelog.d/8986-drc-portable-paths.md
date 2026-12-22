- **`klt drc` gains `--portable-paths` / `request.portable_paths`** (issue
  #8986, additive — no `schema_version` change; the default report is
  byte-identical). An `--engine klayout` report records a deck packaged with
  klt (`asap7.drc`) as the absolute path of the install that holds it and the
  KLayout binary that ran as `environment.klayout_binary`, so a committed
  envelope failed `klt env-provenance lint-envelope` (exit 3) as emitted and
  the verb had no `portable_paths` to prevent it — while the lint's own
  recommendation named that remedy, which `klt drc` rejected as an unknown
  field. The opt-in mirrors `klt lvs` (#3798): it rewrites the returned
  report only (the deck still runs on the real paths) and adds
  `portable_paths: true`. `environment.klayout_binary` becomes its basename
  (`klayout_binary_sha256` unchanged beside it); an absolute `deck` becomes
  `klayout_tools/decks/<name>` for a packaged deck, the path relative to the
  layout's repository for a deck inside it, else the basename — still a
  string, so `--check` reads it as before and a packaged deck still resolves
  through the #5709 `provenance.deck.name` fallback on any install.
  `native_deck.deck_file`, `deck_artifacts.dir` and an `--engine both`
  envelope's own `file` take the same string forms, so a portable report
  still validates against `drc-response.schema.json`; every other absolute
  path (`negative_control.file`, `provenance.waivers.file`, paths inside
  `deck_output`) becomes the `{path, scope}` envelope, a `$PDK_ROOT/<relative>`
  token or `<external>`. With the field absent or `false` nothing changes; a
  non-boolean is an application error (exit `1`). `--check` and
  `--check --rerun` both verify a portable report: a `{path, scope}`
  `negative_control.file` or `provenance.waivers.file` now resolves against
  the committed report's own repository, and full mode rewrites its own fresh
  report the same way before diffing, so the rewritten fields are not
  reported as drift. `provenance.deck.options` (the `--deck-var` values) is
  left verbatim, because `--rerun` replays it. The flag is refused with
  `--check`, `--list-rules` and `--list-rule-categories` (no run report to
  rewrite); under `--backend batch` it is applied on the caller to the
  collected report (#9007).
  `klt env-provenance lint-envelope`'s recommendation now names the verbs
  that accept the field (`klt lvs`, `klt drc`, `klt place-and-route`).
