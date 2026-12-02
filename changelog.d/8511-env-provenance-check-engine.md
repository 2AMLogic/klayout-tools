- **`klt env-provenance check-engine FILE…` checks a committed report's
  recorded KLayout engine against the current environment** (#8511).
  `klayout-tools` declares `klayout>=0.30` — a floor, not a pin (decision
  reaffirmed, `docs/design/klayout-engine-version-pin.md`) — so a pinned
  `klayout-tools==X` resolves a different `klayout` wheel over time and a
  report's `provenance.klayout_version` is not reproducible from the klt pin
  alone. The new subcommand reads the recorded engine version from each
  `.json`/`.json.gz` report and compares it with the engine this environment
  would use: for a binary-backed report (`provenance.klayout_module_version`
  present, i.e. `klt drc --engine klayout`) the standalone application's
  recorded `-v` against the selected application (`--klayout-binary`, then
  `$KLT_KLAYOUT_BINARY`, then `PATH`), with the pip wheel compared separately
  and reported as `wheel`. Older standalone DRC reports record only the
  wheel, so the application version is reported as unrecorded. Wheel-backed
  reports are compared to the pip wheel. Exit `0` only
  when every file matches; `3` on a mismatch, an unrecorded engine version or
  an undeterminable current engine; `1` on an unreadable file or an unrunnable
  named binary. README's Install section now documents pinning the engine axis
  with `uvx --from "klayout-tools==X" --with "klayout==Y"`.
