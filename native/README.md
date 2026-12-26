# `native/`

Rust components. `klayout-tools` is a Python package (`src/klayout_tools/`)
by default — everything under `native/<engine>/` is an optional add-on for
the numerically hot pieces where wrapping an existing tool (per
`docs/ARCHITECTURE.md`'s "Rewrite rule") wasn't the right call. Building any
of them needs a Rust toolchain (`cargo`/`rustc`), and most are built only
from a checkout; no `klt` verb *requires* one — a plain `pip install
klayout-tools` / `uv tool install klayout-tools` never touches this
directory. Two crates (`yield/`, `wave/`) are additionally published to PyPI
as prebuilt wheels behind the `klayout-tools[yield]` and
`klayout-tools[wave]` extras, so on Linux x86_64 and macOS arm64 those two
verbs need no toolchain either ([`docs/releasing-native.md`](../docs/releasing-native.md)).

Each crate is self-contained: its own `Cargo.toml` (`name = "klt-<engine>-native"`,
`publish = false` on crates.io), source under `src/`, and — for the crates
wired into a shipped `klt` verb — its own `pyproject.toml` reached from the
top-level `pyproject.toml` via a [PEP 735 dependency group](../pyproject.toml)
or an extra (`[tool.uv.sources]` points each at its `native/<engine>/` path).

| Crate | `name` | Backs | Status |
| --- | --- | --- | --- |
| [`mom/`](mom/) | `klt-mom-native` | `klt mom` (Method-of-Moments capacitance + PEEC inductance/resistance solver) | Shipped `pyo3` extension — this repo's first Rust component |
| [`yield/`](yield/) | `klt-yield-native` | `klt yield` / `klt yield-campaign` / `klt yield-sensitivity` (distribution fit, yield estimate + confidence intervals, Cp/Cpk, sample-size verdict) | Shipped `pyo3` extension |
| [`statime/`](statime/) | `klt-statime-native` | `klt synthesize`'s `sta` response field (gate-level static timing, NLDM) | Shipped `pyo3` extension (promoted from a go/no-go spike, issue #925); standalone `klt-statime` CLI binary also builds from the same crate |
| [`techmap/`](techmap/) | `klt-techmap-native` | `klt techmap` (Liberty-driven technology mapping, standalone binary invoked as a subprocess) | Standalone binary + library — not (yet) folded into a `pyo3` extension |
| [`wave/`](wave/) | `klt-wave-native` | `klt wave build` / `klt wave query` (VCD/FST waveform store build + query; standalone `klt-wave` binary invoked as a subprocess) | Standalone binary crate — no `pyo3` wiring and no dependency group (issues #1599/#1600); shipped as the `klt-wave-native` wheel (maturin `bindings = "bin"`) behind the `klayout-tools[wave]` extra (issue #11114) |
| [`liberty-parse/`](liberty-parse/) | `klt-liberty-parse` | Liberty grammar, unit conversion, timing arc classification, and NLDM table decoding for `statime/` and `techmap/` | Internal library with no dependencies |
| [`nldm-interp/`](nldm-interp/) | `klt-nldm-interp` | Not a `klt` CLI verb — shared liberty NLDM bilinear-interpolation core, consumed as a path dependency by `statime/` and `techmap/` | Internal library crate (issue #2272, extracted from a near-verbatim fork between `statime/` and `techmap/`); no `pyo3`, no dependency-group wiring |

## Building

Each crate that backs a shipped verb documents its own build/install
instructions on that verb's CLI reference page — see, e.g.,
[`docs/cli/yield.md#building-the-native-extension`](../docs/cli/yield.md#building-the-native-extension)
and [`docs/cli/mom.md`](../docs/cli/mom.md). The short version, using `uv`'s
dependency groups from a full repo checkout:

```bash
uv sync --extra dev --group mom       # klt mom
uv sync --extra dev --group yield     # klt yield / yield-campaign / yield-sensitivity
uv sync --extra dev --group statime   # klt synthesize's sta field
```

`techmap/` and `wave/` have no `pyo3` wiring and no dependency group —
`klt techmap` and `klt wave` shell out to the compiled binary rather than
building it themselves (see
[`docs/cli/techmap.md#building-the-klt-techmap-binary`](../docs/cli/techmap.md#building-the-klt-techmap-binary)
for `techmap/`'s full build pointer):

```bash
cd native/techmap && cargo build --release   # produces the klt-techmap binary
cd native/wave && cargo build --release      # produces the klt-wave binary (see docs/cli/wave.md)
```

`wave/` also ships prebuilt: its `pyproject.toml` sets maturin `bindings =
"bin"`, so `uv sync --extra wave`
in a checkout builds and installs the same `klt-wave` executable, and
`pip install 'klayout-tools[wave]'` installs the published wheel — either
way into the environment's scripts directory, where `klt wave` finds it
after any checkout `cargo build`.

Every crate carries its own `cargo fmt --check` / `cargo clippy --all-targets
-- -D warnings` / `cargo test` gate — see each verb's CLI doc ("Running the
Rust tests") for the exact invocation, and the crate's own `src/lib.rs` (or
`src/main.rs`) doc comment for what it implements and why it's shaped the
way it is.

### Release profile: why every crate sets `debug = 1`

Each crate's `[profile.release]` is `lto = true` **plus `debug = 1`**, and the
`debug` line is a correctness fix, not a debugging convenience. Left at
cargo's default (`debug = false`), the release profile implicitly adds
`-C strip=debuginfo`; on macOS with Apple `ld` `PROJECT:ld-27037.1` that strip
leaves a `LINKEDIT` string pool at an offset `dyld` rejects, so
`maturin develop --release` builds and installs an extension that then cannot
be imported at all:

```
ImportError: dlopen(.../klt_mom_native.cpython-312-darwin.so, 0x0002):
  mis-aligned LINKEDIT string pool, fileOffset=0x0007D524
```

Any nonzero `debug` suppresses the implicit strip; `1` (line tables only) is
the cheapest value that does. `lto` is **not** the trigger — issue #2261
bisected it, and `native/mom/Cargo.toml` carries the full write-up. Keep the
override when editing any of these profiles, and add it to a new crate's
`[profile.release]` too.

The cost is artifact size and nothing else — every crate here is `publish =
false` on crates.io; `yield/` and `wave/` are published to PyPI as wheels
with their line tables kept (no separate strip pass), and the rest are built
only from a checkout. Measured on Linux (x86_64, cargo 1.97.1) for `mom/`:
`target/release/libklt_mom_native.so` grows 0.79 MiB → 7.67 MiB and the
maturin-installed extension module 0.64 MiB → 3.44 MiB, with an incremental
release rebuild going from ~4.3 s to ~4.8 s.

The internal libraries `liberty-parse/` and `nldm-interp/` inherit the
release profile of the engine that builds them.
