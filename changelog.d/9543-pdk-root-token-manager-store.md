- **`klt lvs --check` / `--rerun` place a `$PDK_ROOT/<relative>` token again on a
  version-manager store with no `$PDK_ROOT` set** (#9543). A token is written relative
  to the root `klt pdk find` resolved, which on a ciel-managed store is the store
  itself, so a `gate-level-verilog` report recorded its pin-order library as
  `$PDK_ROOT/ciel/sky130/versions/<rev>/sky130A/libs.ref/...` -- yet `--check` of that
  fresh report came back `unverifiable` (exit 4) on the very host that wrote it, with
  `provenance.pin_order_sources[<i>].sha256` naming the token as "input not found".
  The token was expanded against `$PDK_ROOT` (unset) and then the store install of the
  variant its *first* path segment names: `ciel`, not `sky130A`. The host's install is
  now looked up for the first segment that names an installed variant, trying the
  segments before the variant's own `libs.tech`/`libs.ref` in order, so the same
  report verifies `match` (exit 0) with no `PDK_ROOT` exported. That host-root step is
  the one `klt drc --engine klayout` and `klt lvs --engine klayout-runset` deck tokens
  take as well, and volare's `<root>/<family>/versions/<rev>/<variant>` store is served
  alike. A flat store's token (`$PDK_ROOT/sky130A/libs.tech/...`), `$PDK_ROOT`'s
  precedence, a token naming no installed variant and a flat install's
  `$PDK_ROOT/libs.tech/...` are unchanged, and no JSON field changes. Retires the
  workaround of exporting `PDK_ROOT` to the root `klt pdk find` names before both the
  run and the check.
