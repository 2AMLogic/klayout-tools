# Releasing prebuilt native wheels

Issue #2531 (operator ruling 2026-10-02): the Rust native crates behind `klt`
verbs are published to PyPI as prebuilt wheels, one package per crate, so a
plain `pip install 'klayout-tools[<extra>]'` needs no Rust toolchain.

| Crate | PyPI package | Extra | Ships | Status |
|---|---|---|---|---|
| `native/yield/` | `klt-yield-native` | `klayout-tools[yield]` | `pyo3` extension module `klt_yield_native` | enabled |
| `native/wave/` | `klt-wave-native` | `klayout-tools[wave]` | the `klt-wave` executable (maturin `bindings = "bin"`, no module to import) | enabled (issue #11114) |
| `native/mom/`, `native/statime/` | `klt-<crate>-native` | — | — | not yet (add when asked, see below) |

Platforms, for both crates: Linux x86_64 (manylinux_2_28) and macOS arm64
(GitHub-hosted `macos-15` runner). Both packages require Python 3.11 or later.
The `yield` wheel is tagged `cp311-abi3`, so one wheel per platform covers
CPython 3.11 and later. The `wave` wheel is tagged
`py3-none-<platform>`: it holds only the executable, which the installer puts
in the environment's scripts directory (`klt wave` finds it through the
installed distribution, not `PATH`). Other platforms fall back to the
from-source build (`docs/cli/yield.md#building-the-native-extension`,
`docs/cli/wave.md#building-the-native-binary`).

The `wave` wheel and sdist carry the project `LICENSE` (MIT), `NOTICE`
and `LICENSE-APACHE` for the ported code, and `LICENSE-THIRD-PARTY`, the
license texts of every Cargo dependency linked into the executable. After any
change to `native/wave/Cargo.lock` (a Dependabot bump included), run
`python3 scripts/gen_wave_third_party_licenses.py` and commit the result;
`tests/test_wave_wheel.py` fails while the file is stale.

## One-time operator setup (not automatable by an agent)

1. Create the PyPI project for the crate (`klt-yield-native`,
   `klt-wave-native`, ...; public), e.g. by registering a *pending* trusted
   publisher at <https://pypi.org/manage/account/publishing/>.
2. Trusted publisher binding: owner `2AMLogic`, repository `klayout-tools`,
   workflow `publish-native.yml`, environment `pypi` (the same GitHub
   environment `publish.yml` uses).
3. Confirm the org's GitHub plan can run `macos-15` runners.

## Release sequence

Publish each required native wheel **before** the klayout-tools release that
requires it. The `yield` extra pins `klt-yield-native>=0.2.0,<0.3`, and the
`wave` extra pins `klt-wave-native>=0.1.1,<0.2`. The 0.1.0 `yield` wheel can
report a pass while skipping count entries or per-corner sigma limits. The
0.1.0 `wave` wheel has no `klt-wave vcd` mode, which `klt sta` needs to read
an FST activity file (issue #12585).

1. Bump `version` in `native/<crate>/pyproject.toml` and `Cargo.toml` when
   the crate changes. Keep the yield extra and the runtime version check in
   `src/klayout_tools/_native.py` in sync and refresh both lockfiles.
2. Optional dry run: Actions -> "Publish native wheels to PyPI" ->
   *Run workflow* with the crate name. Builds and tests the installed wheel
   on both platforms, does not publish.
3. After merge, the release operator pushes `klt-<crate>-native-v<version>`
   (e.g. `klt-yield-native-v0.2.0` or `klt-wave-native-v0.1.0`) at the merged
   commit.
   `.github/workflows/publish-native.yml` builds wheels + sdist, installs each
   built wheel into a clean venv next to klayout-tools and runs
   `tests/test_<crate>*.py` against it (skips count as failure), then
   publishes with trusted publishing. For a `pyo3` crate the tests import the
   installed extension module. For `wave`, the `installed_wheel` tests check
   the packaged third-party license bundle against the committed file and run
   `klt wave build` and `query` through the wheel's executable.
   The tag must not start with `v`, so it never fires `publish.yml`.
4. Run `python3 scripts/check_native_extras.py` with Python 3.11+ to verify
   the native version floors on PyPI. Then follow `RELEASING.md` for the
   klayout-tools `v*` tag.
5. In a clean environment, run `pip install 'klayout-tools[yield]'` from PyPI
   and then `klt yield examples/yield/count-criteria.json --format json`.
   Expect exit **3**. The report must show `source.native.version` on the
   0.2.x line and grade both criteria under `operating_points`. The example
   deliberately fails `delivery` and passes `transaction_loss`.

**Guard (issue #2900).** `publish.yml` runs `scripts/check_native_extras.py`
before `uv publish`: every `klt-*-native` pin in `pyproject.toml`'s extras must
resolve at `https://pypi.org/pypi/<pkg>/<version>/json`, otherwise the release
fails (exit 1 for an unpublished pin, exit 2 when PyPI cannot be queried).

The guard prevents a repeat of v0.6.0 and v0.7.0, which shipped the
`[yield]` extra before its first native wheel was available.

## From-source development is unchanged

`[tool.uv.sources]` still maps `klt-yield-native` to `native/yield` and
`klt-wave-native` to `native/wave`, and the `yield` dependency group
(`uv sync --group yield`, used by CI's `native` job) still builds the
checkout's Rust source. `uv sync --extra yield` / `--extra wave` in a
checkout likewise builds from the path source, never from PyPI. `wave` has
no dependency group: CI exercises its Rust source through `cargo build`
directly (`tests/test_wave.py`).

## Adding another crate

1. Make `native/<crate>/pyproject.toml` publishable (`readme`, `urls`,
   a description without "not published").
2. Add `<crate>` to `SUPPORTED` in `publish-native.yml`'s `plan` job. If its
   tests need more than `tests/test_<crate>*.py` selects (e.g. external
   binaries), adjust the `test-wheel` step.
3. Add `[project.optional-dependencies] <crate> = ["klt-<crate>-native>=X,<Y"]`
   plus a `[tool.uv.sources]` entry for the checkout path, and refresh
   `uv.lock`.
4. In `publish-native.yml`'s `plan` job, give the crate a `case` branch that
   sets `bindings` (`pyo3`, or `bin` for a standalone-binary crate whose
   `pyproject.toml` sets `[tool.maturin] bindings = "bin"`) and its
   `maturin_args` (empty for `bin` -- there is no `pyo3/abi3` feature to
   pass). A `bin` crate's installed-wheel test must have `installed_wheel`
   in its name and skip only when the wheel is absent, so the leg's
   no-skips check stays honest.
5. Operator creates the PyPI project and trusted publisher (above).
