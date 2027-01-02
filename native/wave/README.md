# `klt-wave-native`

The standalone `klt-wave` executable behind `klt wave build` / `klt wave
query` (issues #1599/#1600, Epic #1585): it indexes a VCD/FST
functional-verification waveform trace into a compact FST store and answers
`value`/`find`/`count`/`sample`/`stuck`/`diff`/`wave` questions against it.
The contract is `docs/design/waveform-query-contract-spike.md`; the CLI
surface is [`docs/cli/wave.md`](../../docs/cli/wave.md).

Since 0.1.1 it also has `klt-wave vcd <trace.fst>` (issue #12585), which
writes an FST trace as VCD text on stdout (`-` reads the file open as stdin).
`klt sta` reads an FST
switching-activity file through it
([`docs/cli/sta.md`](../../docs/cli/sta.md#fst-files-issue-12585)); `klt wave`
has no verb for it.

Unlike `native/mom/` and `native/yield/` this crate is **not** a `pyo3`
extension: `pyproject.toml` sets maturin `bindings = "bin"`, so the wheel
installs the `klt-wave` binary into the environment's scripts directory and
there is no `klt_wave_native` Python module to import. `klayout_tools/wave.py`
launches the binary as a subprocess.

The wheel is published to PyPI as `klt-wave-native` by
`.github/workflows/publish-native.yml` and pulled in by the
`klayout-tools[wave]` extra, with prebuilt wheels for Linux x86_64 and macOS
arm64 and an sdist that builds elsewhere given a Rust toolchain (see
[`docs/releasing-native.md`](../../docs/releasing-native.md)). In a checkout,
build the crate directly:

```bash
cd native/wave && cargo build --release
```

## Licensing

This crate's own code is MIT (`LICENSE`). `NOTICE` and `LICENSE-APACHE`
cover the portions ported from `boldaxolotl/booley`. `LICENSE-THIRD-PARTY`
holds the license texts of every Cargo dependency linked into the executable;
regenerate it after a dependency change
(`python3 scripts/gen_wave_third_party_licenses.py` from the repository root).
The wheel and sdist carry all four files.

## Testing

```bash
cd native/wave
cargo fmt --check
cargo clippy --all-targets -- -D warnings
cargo test
```

The Python-side wiring (`klayout_tools/wave.py`) is tested by
`tests/test_wave.py` from the repository root.
