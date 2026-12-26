# `klt-wave-native`

The standalone `klt-wave` executable behind `klt wave build` / `klt wave
query` (issues #1599/#1600, Epic #1585): it indexes a VCD/FST
functional-verification waveform trace into a compact FST store and answers
`value`/`find`/`count`/`sample`/`stuck`/`diff`/`wave` questions against it.
The contract is `docs/design/waveform-query-contract-spike.md`; the CLI
surface is [`docs/cli/wave.md`](../../docs/cli/wave.md).

Unlike `native/mom/` and `native/yield/` this crate is **not** a `pyo3`
extension: `pyproject.toml` sets maturin `bindings = "bin"`, so the wheel
installs the `klt-wave` binary into the environment's scripts directory and
there is no `klt_wave_native` Python module to import. `klayout_tools/wave.py`
launches the binary as a subprocess.

The wheel is published to PyPI as `klt-wave-native` by
`.github/workflows/publish-native.yml` and pulled in by the
`klayout-tools[wave]` extra (Linux x86_64 and macOS arm64 only -- see
[`docs/releasing-native.md`](../../docs/releasing-native.md)). Other
platforms build the crate from a checkout:

```bash
cd native/wave && cargo build --release
```

## Licensing

This crate's own code is MIT (`LICENSE`). It incorporates portions ported
from Apache-2.0 `boldaxolotl/booley`; `NOTICE` carries the attribution and
`LICENSE-APACHE` the license text. All three ship inside the wheel and the
sdist.

## Testing

```bash
cd native/wave
cargo fmt --check
cargo clippy --all-targets -- -D warnings
cargo test
```

The Python-side wiring (`klayout_tools/wave.py`) is tested by
`tests/test_wave.py` from the repository root.
