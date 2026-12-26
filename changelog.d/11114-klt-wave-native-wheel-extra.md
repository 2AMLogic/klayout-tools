- **`klt wave` works from a wheel install** (issue #11114). `klt wave
  build`/`klt wave query` run on the standalone `klt-wave` binary, which a
  `pip`/`uvx` install never carried: outside a repo checkout with a cargo
  build, both verbs exited 1 with "the klt-wave binary is not built", so the
  waveform-query surface `klt functional-verification`'s `trace` field points
  at was a dead end for a release install. `native/wave/` is now packaged as
  the `klt-wave-native` wheel (maturin `bindings = "bin"`: it installs the
  `klt-wave` executable into the environment's scripts directory, with no
  module to import), published by `publish-native.yml` for Linux x86_64 and
  macOS arm64 and pulled in by the new `klayout-tools[wave]` extra
  (`uvx --from "klayout-tools[wave]" klt wave build request.json`). `klt
  wave` run from a checkout's `src/` still prefers its cargo build;
  otherwise it uses the installed wheel's binary (found through the
  distribution's own record, not `PATH`, and used only if it matches that
  record's digest); with neither, the error names both remedies. The base install
  is unchanged. The wheel and sdist carry the MIT license, the `bwave`
  attribution notice, the Apache-2.0 text and the license texts of every
  Cargo dependency linked into the executable. Until the `klt-wave-native`
  project is published on PyPI, the extra does not resolve there and the
  release guard holds a klayout-tools release (`docs/releasing-native.md`).
