- **`klt drc --deck-file '$PDK_ROOT/<relative>'` runs the PDK deck the token names**
  (#11018). A `klayout`-engine report records the deck it ran as
  `$PDK_ROOT/<relative>` (issue #8493), but the input side refused that spelling:
  `--deck-file '$PDK_ROOT/sky130A/libs.tech/klayout/tech/drc/sky130A_mr.drc'` failed
  with `deck file not found: $PDK_ROOT/...` even with `PDK_ROOT` exported, and a
  committed request had to name a second PDK deck by one machine's absolute path. A
  leading `$PDK_ROOT/` or `${PDK_ROOT}/` in `--deck-file` and in a request's
  `deck_file` is now placed before the run: against `--pdk-root` / the request's
  `pdk_root` when given, and only that root -- a deck missing from the pinned install
  is an error naming the pinned path, never a reason to run another install's deck --
  otherwise by the host order `--check` already uses (`$PDK_ROOT` when set, then the
  store install of the variant the token's path names). `--engine both`,
  `--list-rule-categories` and the `--check --deck-file` override take the token too.
  A request token is no longer expanded by the document's ordinary `$VAR` rule, which
  let an exported `PDK_ROOT` outvote the request's own `pdk_root` and joined the token
  onto the document's directory when the variable was unset; other `$VAR`s in
  `deck_file` are expanded as before. A token that names no file is still exit 1,
  `deck file not found: <expanded path>`, naming the token itself when no root is
  available. Reports keep writing `deck` as `$PDK_ROOT/<relative>`, no JSON field
  changes, and `--backend batch` still refuses the token (a PDK install is not a
  tracked file of the submitted tree).
