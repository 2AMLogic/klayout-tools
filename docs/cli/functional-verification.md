# `klt functional-verification`

Run a cocotb testbench, a self-checking Verilog bench, or a caller-supplied
scoring command against declared RTL sources. The report includes a per-test
pass/fail/skip breakdown plus optional coverage. This verb is Phase 3 of
[Epic #391](https://github.com/2AMLogic/klayout-tools/issues/391) ("adopt the
digital engine class — Yosys + OpenROAD — RTL→GDS as a first-class `klt`
flow"), and the hard gate behind
[`klt eval`](eval.md)'s `valid` field (issue #387).

```
klt functional-verification <request> [--base-dir <dir>] [--check <report> | --mutations <proposals>]
                                [--pdk <variant>] [--pdk-root <root>] [--format text|json]
```

This is the build phase carried by two accepted Phase 1 spikes — read them
first; where this document and the code disagree with either, this document
(and the code) win:

- [`docs/design/cocotb-verification-spike.md`](../design/cocotb-verification-spike.md)
  (#398) — the engine survey, the invocation surface (cocotb 2.0's
  first-party Python `Runner` API, never a generated Makefile), the
  `results.xml`/coverage extraction recipes, and this request/response
  contract.
- [`docs/design/digital-flow-contracts-spike.md`](../design/digital-flow-contracts-spike.md)
  section 6 (#399) — the same contract restated alongside the
  synthesis/place-and-route ones, and the exit-code table.

Reviewing a testbench this verb runs — or the RTL it verifies — for false
positives, coverage gaps, or the bug classes a testbench should catch?
See [`docs/guides/digital-review/`](../guides/digital-review/README.md),
the per-concern digital review-bar guides (issue #1587): in particular
[`cocotb-tb-review.md`](../guides/digital-review/cocotb-tb-review.md) and
[`cocotb-tb-style-guide.md`](../guides/digital-review/cocotb-tb-style-guide.md)
for the cocotb testbenches this verb drives, and
[`rtl-bugs.md`](../guides/digital-review/rtl-bugs.md) /
[`rtl-protocol-cdc.md`](../guides/digital-review/rtl-protocol-cdc.md) /
[`rtl-spec.md`](../guides/digital-review/rtl-spec.md) for the RTL side. The
index's evidence table maps each checklist item that depends on tool
evidence to the response field on this page that supplies it.

Like `klt lvs`/`klt sim`/`klt synthesize`, this verb takes a **request
document** — RTL sources plus a testbench module plus engine/coverage
options is richer than a flag line carries cleanly — not positional file
args.

- `<request>` — a path to a request JSON file, `-` to read the request from
  stdin, or an inline JSON object string (the same three forms `klt lvs`
  accepts). Relative paths inside the request (`sources`, and the
  `testbench.module` file — or, if given, `testbench.search_path`) resolve
  against the **request file's own directory**; for the stdin/inline forms,
  against the current working directory. `--base-dir` overrides that anchor.
- `--base-dir <dir>` — optional: resolve every relative path in the request
  (`sources`, `testbench.module`/`testbench.search_path`,
  `options.includes`, `options.sdf.file`, `options.initial_state.netlist`,
  `options.source_defines` keys) — and the default
  `.klt/functional-verification/` artifact directory — against `<dir>`
  instead of the request file's own directory. See
  "[Archived requests: `--base-dir`](#archived-requests---base-dir)" below.
- `--format` — `text` (default, a human-readable summary) or `json`.
- `--check <report>` compares a committed report's input hashes with the
  current request and files. See [Checking a committed report](#checking-a-committed-report).
- `--mutations <proposals>` — optional, issue #1592: run mutation testing
  against the same `<request>` — see "Mutation testing: `--mutations`"
  below.
- `--pdk <variant>` / `--pdk-root <root>` — optional, issue #5782: the PDK
  install a `request.pdk` block's behavioural cell models resolve from —
  see "Gate-level cell models: `request.pdk`" below. Each flag overrides the
  corresponding `request.pdk` member (`variant`/`root`); the request block
  itself supplies the required `cell_library`.

## Checking a committed report

```sh
klt functional-verification request.json --check fv-report.json --format json
```

This command checks the inputs of either a passing or a failing run. It reads
files from the current request using the usual file, stdin, inline JSON,
`--base-dir` and PDK resolution rules. It needs no simulator and writes no
run artifacts.

| Report field | Input checked |
| --- | --- |
| `provenance.request_sha256` | SHA-256 of the complete parsed request serialized as compact JSON with sorted object keys. Formatting and object key order can change. Array order is significant. |
| `environment.sources[i].sha256` | Bytes of each resolved source in build order, including any resolved PDK cell models. |
| `environment.testbench_module.sha256` | Bytes of the cocotb entry module selected by the current request, when the report carries this field. |
| `environment.command.inputs[i].sha256` | Bytes of each declared scoring-command input, in request order. The check runs entirely offline. |
| `provenance.input.content_hash` | The shared source-role hash for an RTL run. For multiple sources, the check also accepts the digest recorded through 0.10.0 when the bytes and relative path sort order are preserved. `actual` holds the current digest. |
| `from_synthesize.netlist_sha256` | Bytes of the current synthesized netlist against the digest captured by the FV run, even if synthesis has since produced a new report. |
| `provenance.sdf_sha256` | Bytes of the original `options.sdf.file` before simulator-specific rewrites. Present on SDF runs. |

The JSON result has `mode: "check"` and a `checks` array. Each entry contains
`field`, `expected` (committed), `actual` (current), and `match`. A complete
match exits **0** (`status: "match"`). Drift exits **3** (`status: "drifted"`).
Malformed requests or reports, unreadable inputs, and legacy reports missing
a required hash exit **1**. Regenerate a legacy report to record the pins.
Text output names each changed field and shows both values.

New passing and failing cocotb reports record `environment.testbench_module`.
The check finds `<module>.py` next to the request by default, or in the first
`testbench.search_path` directory that contains it. It applies `--base-dir`
just as a run does and reads the file without importing it. Moving the project
or editing a shadowed copy leaves the check unchanged. If another copy becomes
the first match, its bytes must match the recorded digest. The check exits
**1** if Python would select a different file in the declared directories
(for example, a package with the same name), if the module is missing or
unreadable, or if the envelope lacks a valid digest.

Older reports without the envelope still check their other inputs even when
the module is absent. Regenerate them to include the module. Verilog-top and
command reports omit this field. Imported Python helpers, transitive HDL
includes, tool binaries, mutation proposals, seed replay, and simulation
outputs remain outside the check.

The request document itself is validated offline with
the same shape rules a run applies — including `testbench.plusargs` and its
`klt_init_seed` reservation (issue #6906) and every `testbench.runs[]` entry
with its refused combinations (issue #11696) — so a malformed field is exit 1
here too, and any edit to the plusargs or the run list (like any request
edit) surfaces as `provenance.request_sha256` drift.

`klt signoff --manifest` checks design sources when it grades a cited report
(issue #10460). It does not check the cocotb module digest. If a file in
`environment.sources[]` no longer matches its `sha256`, the citation is `unmet` with
`stale_evidence`. The report records the request's digest but not its path,
so signoff compares the request only when the manifest entry names it with
`request`; for an entry that does not, this command is the request check. See
[`signoff.md`](signoff.md#input-freshness-of-a-digital-flow-citation-issue-10460).

## Archived requests: `--base-dir`

The request-file default is the right one when the request lives beside the
design it names. It is the wrong one for the **archived copy** of a request
— and archiving the request is exactly what an evidence record is for. A
record directory is a sibling of the thing it documents, not an ancestor of
it, so a request that ran correctly from the project root cannot be re-run
from the directory it is committed in: the same relative paths now point
somewhere else (`RTL source not found: rtl/counter.sv`), and rewriting them
on the way into the record would leave the committed request no longer
byte-identical to the one that produced the committed response.

`--base-dir <dir>` decouples the two: the request document is still read
from wherever it sits, but every relative path inside it — and the default
artifact directory (`<dir>/.klt/functional-verification/`, still overridable
with `-o/--outdir`) — resolves against `<dir>`. The contract is one
equivalence:

> a file request run with `--base-dir D` resolves every relative path
> exactly as the same document piped on **stdin** with `cwd=D`.

`<dir>` must exist and be a directory; anything else is exit 1 through the
standard error envelope, never a silent fallback to the request's own
directory. A relative `<dir>` resolves against the current working
directory, and absolute paths inside the request are unaffected.

This also composes with `--mutations`, which the stdin workaround cannot do
(`--mutations` consumes stdin before the baseline run re-reads the request,
so `klt functional-verification - --mutations ... < request.json` fails with
"stdin request is not valid JSON") — an archived request's mutation
proposals re-run is `klt functional-verification records/r1/request.json
--mutations proposals.json --base-dir <project root>`.

## Engines

`request.engine` selects the simulator: `"icarus"` (default) or
`"verilator"`. Both are invoked *through cocotb*, never directly — the
testbench is simulator-agnostic Python, which is the whole point of cocotb
as the harness layer (the spike ran the identical `test_gcd.py` against both
and got the same pass/fail structure).

| Engine | Why you'd pick it | Cost (spike's worked example) |
| --- | --- | --- |
| `icarus` | The CI-friendly default — an interpreter, so there is no native compile step. | ~0.7 s build + run |
| `verilator` | Required for coverage; a compiler, so it wins once a design runs enough cycles for per-cycle interpretation overhead to dominate. | ~8 s build + run |

The Verilator tax is fixed per invocation, so it **compounds** inside a
design-space-exploration loop (N candidates × that build cost) in a way it
does not for a single per-PR run — budget it accordingly.

### Which engine for which sources

The table above is about *cost*. This is about *capability*, and it is the
harder constraint: **Icarus Verilog 13.0 is not a SystemVerilog-2012
implementation.** It parses Verilog-2005 plus a partial `-g2012` subset, and
constructs that modern SystemVerilog IP uses routinely fall outside it. A
packed-struct named-field assignment pattern is the one that bites first:

```systemverilog
localparam irqs_t IRQ_DEFAULT =
    '{irq_ext: 1'b1, irq_int: 1'b0, lower_cause: 5'd03};
```

Icarus rejects that with a bare `syntax error` and stops on the **first**
file containing it, so the diagnostic names a line number rather than the
language feature — as reported against lowRISC Ibex in issue #2621:

```
$ iverilog -g2012 -s ibex_core -Irtl ... rtl/ibex_pkg.sv ...
rtl/ibex_pkg.sv:322: syntax error
I give up.
```

**Vendored open IP is the case that hits this.** lowRISC/OpenTitan `prim_*`
primitives, lowRISC Ibex, OpenHW CV32E40P and most contemporary free RISC-V
cores are written in modern SystemVerilog, and need `"engine": "verilator"`
— Verilator 5.x handles the same sources. Selecting a plain-Verilog-2005
block instead is an equally valid answer, but that is a *source* decision,
not an engine one.

**There is no pre-flight feasibility check today.** The only way to discover
that a source set is outside Icarus's subset is to run a full request and
read the raw `iverilog` error out of `build_icarus.log` (see "Artifacts").
Neither the request nor the response carries an engine-feasibility field, so
this failure is not distinguishable from any other build failure (exit 1)
from the JSON alone.

**The choice is per-request, not per-project.** `engine` is an ordinary
request field, so one repository can verify its Verilog-2005 blocks on Icarus
and its SystemVerilog blocks on Verilator, and can run the *identical*
request under both — worth doing for an unrelated reason too, see "Run both
engines on a bench that matters" below. The cost of a split is that each
block's evidence record carries whichever engine produced it, in
`environment.engine` / `environment.engine_version`.

Two larger shapes for this gap — a cheap elaborate-only feasibility probe
reported as a structured field, and an optional `sv2v` normalization step so
one engine choice can serve a mixed source set — are recorded as ideas, not
features: see the "Implementation Options" comment on
[issue #2621](https://github.com/2AMLogic/klayout-tools/issues/2621).

### Run both engines on a bench that matters

"The testbench is simulator-agnostic Python" is the premise, and **sampling
timing is where it leaks**. A testbench that reads a DUT output in the same
delta as the edge that woke it — no `await ReadOnly()` in between, see
"never sample in the same delta as the edge that woke you" in
[`cocotb-tb-style-guide.md`](../guides/digital-review/cocotb-tb-style-guide.md)
§3 — has an **engine-dependent verdict**, and it fails as a wrong DUT value
rather than as an obvious testbench race (issue #1972: a bench green under
`verilator`, all tests failing under `icarus`).

Running the *same* request twice, once with `"engine": "icarus"` and once
with `"engine": "verilator"`, is a mechanical detector for that whole
class: the divergence itself is the signal, with no rule for the author to
remember. The extra cost is one more row of the table above — near-free on
Icarus, the fixed compile tax on Verilator — which makes it a sensible
per-PR habit for a bench that gates a result, and a poor fit inside a
design-space-exploration loop. See
[`cocotb-tb-review.md`](../guides/digital-review/cocotb-tb-review.md) #8 for
the reviewer-side check.

### Icarus notes

- **Keep the clock inside the simulator.** cocotb's `Clock` defaults to
  `impl="auto"`, which falls back to the *Python coroutine* implementation
  unless `COCOTB_TRUST_INERTIAL_WRITES` is set — every clock edge then
  costs a Python round-trip. Passing `impl="gpi"` to `Clock(...)` uses
  cocotb's C++ clock instead. Measured 2026-09-17 on a trivial DUT (cocotb
  2.1.0, Icarus 13.0): ~68k cycles/s with `impl="gpi"` vs. ~16k with the
  Python clock, a ~4x speedup; issue #1972 reports ~12.5x (1.32M vs. 106k
  cycles/s) on a larger design, where the clock dominates more.
- **An `Unexpected sys.executable` error from a bundled `vvp` is benign.**
  OSS CAD Suite's `bin/vvp` exports a `PYTHONHOME` pointing at its own
  bundled Python, so cocotb logs an `Unexpected sys.executable` error at
  startup even though the run proceeds and writes `results_<engine>.xml`
  normally. It is alarming and its cause is non-obvious, but it is not the
  verdict — read the verdict from the results file, as always.
- **A bundled `vvp` puts its own `lib/` ahead of the system libraries.**
  OSS CAD Suite's `bin/vvp` is a wrapper that runs the suite's real
  `libexec/vvp` with `--library-path <suite>/lib`, and that search order
  holds for everything the simulator loads afterwards — `libpython` and its
  dependencies included. On a host whose system `libpython3.x.so.1.0` needs a
  newer library than the suite bundles, the loader then refuses it, embedded
  Python never starts, and the run writes no `results_<engine>.xml`. The
  runtime probe cannot report this (it is inconclusive when `vvp` cannot start
  Python), but the exit `1` error quotes the loader lines from the test log as
  a lead, for example `Unable to open lib
  '/usr/lib/x86_64-linux-gnu/libpython3.12.so.1.0': ...: undefined symbol:
  XML_SetHashSalt16Bytes` followed by `Error loading library '...'` (issue
  #11266) — the missing symbol is the clue that the library was found but one
  of its dependencies was not. The workaround is to run the suite's real
  `libexec/vvp` directly, with only `libvvp.so.1` added to `LD_LIBRARY_PATH`,
  so that libpython's dependencies resolve from the system.
- **A Python runtime probe runs before your build** (issue #8015). With
  `engine: "icarus"` and a cocotb testbench, klt first compiles an empty
  module and runs one throwaway cocotb test through the same `vvp` launcher,
  cocotb loading path and working directory as your own run, so a relative
  `PATH` entry selects the same launcher in both. The probe puts its scratch
  directory first and preserves your testbench's import order after it.
  It uses your launcher environment, including `request.env`. Testcase selectors
  (`COCOTB_TEST_FILTER` and `COCOTB_TESTCASE`), user coverage, waveform
  recording and viewing, and debugger settings apply only to your design.
  For example, `COCOTB_ATTACH` pauses the design's `vvp` process. The probe
  takes about 0.5 s on an idle host and has a 60 s timeout. Inside `vvp` it
  calls `Py_GetVersion()`. On Linux it checks the supplying file's device and
  inode against the mapping that contains that symbol. If it cannot verify a
  path, the error reports the path as unresolved. A release difference, including a patch or prerelease
  such as `3.13.0rc1` versus `3.13.18`, stops the run before your build.
  For example, the error can read `klt is running on CPython 3.13.18, but the Icarus vvp process
  loads CPython 3.13.0rc1 for cocotb (...), supplied by
  /usr/lib/x86_64-linux-gnu/libpython3.13.so.1.0`. Two things are
  deliberately **not** evidence: cocotb's `Using Python X interpreter`
  banner, which prints the wheel's compile-time version and routinely
  differs from the runtime on a healthy install, and the libpython that
  `cocotb_tools.config --libpython` names, which is only what cocotb asks
  the loader for. When the probe cannot establish the runtime — `vvp` fails
  to start Python at all, which is what a libpython from another minor
  release usually does, or the probe cannot run on this platform or stage its
  scratch files (a full disk, say) — klt says nothing and the ordinary run proceeds with its usual diagnostics: a
  missing `results.xml` whose transcript carries an embed marker is reported
  as a lead, not as proof that the wheel is wrong.

### Verilator notes

- **The build's `python3` is pinned to klt's own interpreter** (issue
  #11192). cocotb exports its `PYTHONPATH` -- klt's `sys.path`, standard
  library included -- to the `make` that ends a Verilator build, and
  Verilator's `verilated.mk` runs `verilator_includer` under whichever
  `python3` comes first on `$PATH`. With klt run from a virtual environment
  by absolute path, without activating it, on a host whose `python3` belongs
  to another CPython minor, that `python3` started with klt's standard
  library and died before the includer ran (`Fatal Python error:
  init_import_site`, then `SRE module mismatch`, in `build_verilator.log`).
  klt now adds `PYTHON3=<sys.executable>` to `MAKEFLAGS` for the duration of
  the build and restores the variable afterwards, whether the build succeeded
  or failed. Your own `MAKEFLAGS` is kept ahead of that definition, and a
  `PYTHON3` you put there yields to klt's, since matching cocotb's
  `PYTHONPATH` is the point. A space in the interpreter's path is escaped. A
  path holding a character `MAKEFLAGS` and the unquoted make recipe cannot
  carry (`$`, quotes, a backslash) gets no pin, and the build proceeds as it
  did before. Icarus has no such step and sees none of this.
- **An earlier failed build does not poison the output directory.** The
  failed step leaves an *empty* `sim_build_verilator/Vtop__ALL.cpp` behind,
  `make` treats it as up to date, and a retry in the same directory failed
  at link (`undefined reference to Vtop::Vtop(char const*)`) even with a
  correct `PATH`. klt removes an empty `Vtop__ALL.cpp` before building; a
  generated one is never empty and is left alone.
- **A space in cocotb's install path breaks the build** independently of the
  above: cocotb hands `verilator.cpp` to `make` by absolute, unquoted path,
  so the make stops with `No rule to make target '<path up to the space>',
  needed by 'verilator.o'` (measured on cocotb 2.1.0 and Verilator 5.050).
  Install the environment klt runs from in a path without spaces.

### Requirements

- **cocotb** (`pip install cocotb`, or `uv sync --extra
  functional-verification` for this repo's pinned version). It lives in an
  optional extra and is deliberately *not* a base `klt` dependency: it is a
  compiled package with a simulator toolchain behind it, and most `klt`
  installs never verify anything. A missing install is a clear, actionable
  error (exit 1, `error.code` `missing_optional_dependency`) that names the
  failing interpreter (`sys.executable`). For a tool install (`uv tool
  install` / `pipx install` / `uvx --from`), `pip install cocotb` does not
  reach the isolated venv: reinstall with the extra on the spec, e.g.
  `uvx --from "klayout-tools[functional-verification] @ <url-or-version>"
  klt functional-verification ...`. It is never a traceback — the same posture `klt synthesize`
  takes toward a missing `yosys` binary. The extra installs on every Python
  this project supports, 3.11 through 3.14; its old `python_version <
  "3.14"` marker was dropped in issue #2593 once cocotb 2.1.0 added 3.14
  support.
- **`iverilog`** or **`verilator`** (plus `verilator_coverage` for coverage
  runs) on `$PATH`, matching the requested engine.

### Empty stdout on failure

Under `--format json`, a run that cannot start (or fails) writes the error
envelope to **stderr** and leaves **stdout empty** — the shared `klt` contract,
see [`json-contract.md` § Error shape](../json-contract.md#error-shape). So
`klt functional-verification ... --format json > report.json` leaves a 0-byte
`report.json` on failure. Gate on the exit code (`0` pass, `1` error, `3`
failed tests), never on file size or existence, and do not commit the redirect
target after a nonzero exit. `--format text` behaves the same: message on
stderr, nothing on stdout.

### Unusable-environment symptoms

A tool-installed `klt` without the `functional-verification` extra, run with
`PYTHONPATH` pointing at another interpreter's site-packages, can fail in two
ways:

- **Shadowed dependencies** — a foreign `PYTHONPATH` entry hides klt's own
  dependencies, e.g. `ModuleNotFoundError: rpds.rpds`. This breaks before the
  verb's own error handling runs, so it may surface as a raw traceback rather
  than a structured envelope.
- **cocotb running on a different CPython** — loads, then the simulator
  segfaults (`Simulation failed: -11`) or exits without `results.xml`. Two
  pre-flights refuse what they can confirm before the build: the wheel-tag
  check (a wheel built for another `major.minor`) and, on Icarus, the Python
  runtime probe under [Icarus notes](#icarus-notes), which measures the
  release `vvp` actually loads. A mismatch neither can establish shows up as
  this exit `-11`.

In either case, clear `PYTHONPATH` and run with the extra in an isolated
environment instead of reinstalling the tool:

```bash
env -u PYTHONPATH uvx --from "klayout-tools[functional-verification]" \
  klt functional-verification request.json --format json
```

## Never trusting an exit code

The spike observed the *same* deliberately-failing regression exit `2`, `1`,
and `0` through three different invocation paths — a `make`-wrapped run
reports Make's own convention, not the simulator's, and cocotb's own
`Runner.test()` may either `sys.exit()` or return normally on a run with
failing tests. klt handles cocotb results in three steps.

- invokes cocotb's Python `Runner` API (`build()` → `test()`), never a
  generated Makefile;
- **discards** whatever exit code the simulator process produced;
- parses the run's own `results.xml` itself for every count and the final
  verdict — a `<testcase>` with no child is a pass, a `<failure>` child is a
  failure, a `<skipped>` child is a skip.

cocotb's `get_results()` helper is deliberately *not* used as the source of
truth: its `num_tests` counts skipped tests too, so it cannot produce the
passed/failed/skipped split this contract reports.

Related consequences:

- **A run that produced no `results.xml` is exit 1, not a pass.** Verified
  live: a testbench module that fails to import leaves cocotb exiting `0`
  with no results file at all.
- **A regression that registered zero `@cocotb.test()` functions is exit 1,
  not a vacuous pass.** It verified nothing, and `status: "pass"` there
  would hand `klt eval` a `valid: true` for a design nothing ever checked.
- **A regression that skipped every test is also exit 1.** The error
  explicitly reports all tests skipped and zero executed tests. Registering
  tests alone does not verify a design.

A mixed passing/skipped regression still passes when at least one test
executed and none failed. Test filters narrow the run (under cocotb ≥ 2.1,
deselected tests are absent from the report entirely — see
`testbench.testcase`); skipped entries come from tests that ran and skipped
themselves, and this command does not infer which named tests a
design must run. Detecting zero executed tests uses the testcase outcomes,
not optional Verilator code-coverage collection. Signoff also validates
these counts against the individual outcomes when reading saved evidence,
including envelopes from older producers.

## Verilog benches: `testbench.verilog_top`

A block that already has a self-checking Verilog testbench (`$display`
PASS/FAIL, `$finish`) can run through the same verb — including gate-level
with `options.sdf`, and from a seeded power-up state with
`options.initial_state` — without a cocotb port. Give `testbench.verilog_top`
(a module declared in `sources`) **instead of** `testbench.module`; giving
both, or neither, is a request error (exit 1). The cocotb-only fields —
`testbench.search_path`, `testbench.testcase` and the `testbench.runs` list
(issue #11696) — are exit 1 here rather than ignored.

```json
{
  "engine": "icarus",
  "sources": ["and_cell.v", "and2.v", "tb_and2.v"],
  "hdl_toplevel": "and2",
  "testbench": {
    "verilog_top": "tb_and2",
    "pass_marker": "PASS",
    "fail_marker": "FAIL",
    "dut_instance": "tb_and2.dut"
  },
  "options": { "sdf": { "file": "and2.sdf" } }
}
```

| Field | Meaning |
|---|---|
| `testbench.verilog_top` | Bench module name; becomes the `iverilog -s` root. `hdl_toplevel` stays the DUT module (used for the SDF port/instance preprocessing, and the module `options.initial_state` enumerates the state elements of). |
| `testbench.pass_marker` | Optional substring that must appear in the transcript. |
| `testbench.fail_marker` | Optional substring that must **not** appear in the transcript. |
| `testbench.dut_instance` | Hierarchical path of the DUT inside the bench (e.g. `tb_and2.dut`). Required with `options.sdf` (it is the `$sdf_annotate` scope). With `options.initial_state` it is the scope the power-up shim drives; without `options.sdf` it may be omitted, and the DUT is then the bench's single plain instance of `hdl_toplevel` — if the active source does not establish one directly addressable instance, give its elaborated path here (see "Gate-level power-up state"). Rejected with neither option. |
| `testbench.plusargs` | Optional array of non-empty strings, each starting with `+` (default `[]`); appended verbatim after the `.vvp` path (`vvp sim.vvp +bin=/abs/f ...`) so a bench can read them with `$value$plusargs` / `$test$plusargs`. One argv element per entry (no shell, so values may contain `=` or spaces). Entries are **not** path-rewritten: `vvp` runs with `cwd=<build dir>`, so file arguments must be absolute (or relative to the build dir). Echoed verbatim as `environment.plusargs` (`[]` when absent), so **never put credentials in it**. With `options.initial_state.mode: "random"`, the runner supplies `+klt_init_seed=<n>` for each seed. An entry named `klt_init_seed` (text after `+` up to the first `=`) then exits 1 on a run or under `--check`. With no initial state or with `mode: "x"`, the bench can use that name as an ordinary caller plusarg. The same field is also accepted on the cocotb path (see `testbench.plusargs` under "Request"). |

`options.defines` and `options.build_args` apply to the `iverilog` build on
this path exactly as on the cocotb path.

**Verdict — never trust an exit code alone.** The run passes only when `vvp`
exits 0, no `fail_marker` line appears, and (when declared) the `pass_marker`
appears. `$fatal` exits nonzero and so fails; a bench that exits 0 without
printing its `pass_marker` fails too. With no `pass_marker` the verdict is the
exit status and `fail_marker` only — so declare one unless the bench uses
`$fatal` for every failure. Markers are plain substrings; there is no regex
and no per-case result parsing.

**Report.** Same envelope as the cocotb path, with one synthetic `tests`
entry named after `verilog_top` (a failure carries
`error_type: "VerilogBenchFailure"`) — one per seed under
`options.initial_state` (see below). `environment.cocotb_version` is `null` and
`environment.results_xml` is the absent envelope (`{path: null, scope: "absent"}`); `environment.test_log`/`build_log`
name the transcripts and `environment.sdf` is populated as on the cocotb path.
A module that receives a delay needs a known HDL unit here. This path
rejects `options.timescale`, so only the HDL can supply that unit (see
"SDF back-annotation").
`provenance.input.content_hash` covers the resolved `request.sources`,
including the Verilog bench file listed there — so a Verilog-top report cannot
be bundled with a `source`-role synthesize citation in one `klt signoff`
run; see [`signoff.md`](signoff.md) → Provenance consistency.
`environment.parameters` is `{}` — the field is carried for shape parity with
the cocotb path, but a non-empty `request.parameters` is a request error here.
The SDF diagnostic gate is unchanged: a partial annotation is still exit 1.
No pass-through wrapper is generated, since the bench already nests the DUT.

**`options.initial_state`** (issue #9111) runs here as on the cocotb path,
with no cocotb port. In `random` mode the bench is built **once** and run
once per seed, each run judged by the verdict rules above and tagged
`initial_state_seed`: `tests` holds the seeds' entries in request order, the
counts sum across seeds, a failing seed fails the run (exit 3), and
`environment.initial_state` is populated as described under "Gate-level
power-up state" — except that `runs[].results_xml` is the absent envelope,
because this backend writes no JUnit. Each seed's transcript is its evidence
(`test_<engine>_init_seed<n>.log` in the output directory);
`environment.test_log` names the first run's, as on the cocotb path. The SDF
gate reads every seed's transcript, so an annotation error in a later seed
is still exit 1.

**Not supported on this path** (each is a request error): `engine:
"verilator"`, `options.public: "top"`, `options.coverage`, `options.trace`, `options.random_seed`,
`options.timescale` (put a `` `timescale `` in the sources),
`request.parameters`, and `--mutations`.

Worked example: `examples/functional-verification/verilog-tb/`
(`request-rtl.json` and `request-sdf.json`).

## Caller-scored regressions with `testbench.command`

Use a scoring command when a replay bench prints observations and a separate
runner compares them to a golden model. This request runs a Python scorer
from the suite directory.

```json
{
  "hdl_toplevel": "and2",
  "sources": ["and2.v", "tb_and2.v"],
  "testbench": {
    "command": {
      "argv": ["python3", "runner.py"],
      "cwd": "suite",
      "timeout_s": 60,
      "inputs": ["suite/runner.py", "suite/model.py", "suite/stimulus.txt"]
    }
  }
}
```

`argv` is an argument array passed directly to the executable without a
shell. `cwd` defaults to the request directory, and `timeout_s` defaults to
600 seconds. Both `cwd` and the required, non-empty list of `inputs` resolve
against the request directory (or `--base-dir`). Include all files the runner
uses to decide the verdict. The runner inherits the invoking user's permissions
and environment. Use trusted requests and runners. **Keep credentials out of
`argv`** because the report echoes it verbatim.

klt supplies a fresh absolute filename in the `KLT_FV_SUMMARY` environment
variable. Write one UTF-8 JSON object there before exiting, including on a
test failure. This example records one passing test and one skip.

```json
{
  "tests": [
    {"name": "truth_table", "status": "passed"},
    {"name": "extended_replay", "status": "skipped"}
  ],
  "test_count": 2, "passed_count": 1, "failed_count": 0, "skipped_count": 1
}
```

Each test needs a non-empty name and a status of `passed`, `failed`, or
`skipped`. The four integer counts must match the entries, and at least one
test must have executed. With a valid summary, klt exits **0** only when the
runner exits zero and every executed test passed. A nonzero runner exit or
any failed entry produces `status: "fail"` and exit **3**. A launch error,
timeout, absent or malformed summary, or zero executed tests produces the
shared error envelope and exit **1**. The raw summary and combined runner
output are kept together in a fresh `command-*` subdirectory of the outdir.

The report identifies the scorer with `engine: "command"` and
`environment.command`, which records `argv`, `exit_code`, and a SHA-256
digest for each declared input. The usual request and source pins also
participate in `--check`. klt cannot verify that the runner actually simulated
the listed `sources` or used the declared model.

Use `command` as the only field in `testbench`. The runner owns simulator
setup, so omit `engine`, simulation options (including SDF, initial state,
coverage and trace), `parameters`, `env`, `requires_tools`, and PDK settings.
`--mutations` is unsupported. A passing report supplies the functional half
of digital signoff item 5. Its `environment.sdf` is always `null`.

## What was simulated: `environment.sources`

Every report carries `environment.sources`, an array naming the resolved
`request.sources` in order, preceded by the verified netlist when
`options.from_synthesize` is used. For a scoring command the array records
the caller's declared sources.

```json
"sources": [
  {"path": "rtl/adder.v", "scope": "repo", "sha256": "9f2c…64 hex…"}
]
```

`path`/`scope` is the repo-relative `{path, scope}` shape
([`docs/json-contract.md`](../json-contract.md)): a source outside the repo
reads `{"path": null, "scope": "external", "sha256": "…"}` — the absolute host
path is never emitted.

For cocotb, `testbench` remains the module name and
`environment.testbench_module` records the selected Python file in the same
`{path, scope, sha256}` form. The module is separate from `environment.sources`
and the design hash in `provenance.input`.

To classify sources and artifacts, `klt` uses the repo containing the directory
used to resolve relative paths in the request (issue #6762). A request file
uses its parent directory by default. A `-` (stdin) or inline JSON request
uses the invoking directory by default, so its envelopes can differ between
working directories.
`--base-dir` overrides the default for all three forms. The same request file
with its default base, or any request with a fixed absolute `--base-dir`,
selects the same repo across invocations.

A relative `-o/--outdir` resolves against the invoking directory, so an
artifact can move outside that repo and change from `repo` to `external`.
If the base directory is outside every repo, all present paths are `external`.
If the repository ignores the base directory, output path envelopes have
`scope: "external"` and carry a `request_dir_path` locator (see "Artifacts").

`sha256` is the digest of the file's bytes at run time,
so two runs of one testbench against different sources (an RTL run and a
gate-level run) produce reports that differ in-band, and a source edited after
the run can be detected by re-hashing it. The list names the caller's own
inputs only: files the tool generates for the build (the SDF wrapper, the
initial-state shim, scoped-define wrappers) are not listed.

## Artifacts

Everything a run produces is written to `.klt/functional-verification/` next
to the request file — the same "next to the input" default `klt sim`/`klt
synthesize` already use — and kept, never deleted. Under `--base-dir <dir>`
the default directory follows the anchor instead
(`<dir>/.klt/functional-verification/`), matching the stdin form rather
than carving out an exception.

Pass `-o/--outdir DIR` to write them to `DIR` instead (created if missing; a
relative `DIR` resolves against the current directory, not the request's).
This keeps the evidence of two runs of the same request apart. Request-relative
source and testbench paths still resolve against the request's own directory
(or the `--base-dir` override), and `--mutations` honours the flag too
(`DIR/mutants/`). The run-identity digest does not fold in the output directory. The `environment.results_xml`,
`trace.path`, coverage and mutation `log_path` fields report the chosen
location (`environment.*` and mutation `log_path` as the repo-relative `{path, scope}`
envelope — see [`docs/json-contract.md`](../json-contract.md)).

**When the request's directory is git-ignored (issue #11483).** This includes
requests in an ignored `scratch/` sweep directory or in a `.git`-less copy of
a checkout staged under an unrelated repository. The report uses
`{"path": null, "scope": "external"}` for `environment.results_xml`,
`test_log`, `build_log`, `coverage.info_path`, `initial_state.runs[].results_xml`,
`runs[].results_xml`, `runs[].test_log`,
`sdf.timing_checks.log`, the generated files in `sdf.output_assign_rewritten[]`
and `sdf.cond_path_wrappers[]`, and each mutation `log_path`. Each withheld
envelope also carries `request_dir_path`, a POSIX path relative to the base
directory used to resolve the request's paths. This is `--base-dir` if given,
the request file's parent, or the invoking directory for `-` or inline JSON.

```json
"results_xml": {
  "path": null,
  "scope": "external",
  "sha256": "sha256:…",
  "request_dir_path": ".klt/functional-verification/results_icarus.xml"
}
```

Join `request_dir_path` to the base directory and verify the file against
`sha256` when the envelope includes a digest. The locator identifies a file
below the base directory, including in a staged copy. If `-o/--outdir` points
outside that directory, even elsewhere in the same repository, the locator is
`null`. The key appears only on withheld outputs. `--format text` prints the
local path. The `klt: warning:` line on stderr names the ignored directory and
the output layout (`.klt/functional-verification/` or `-o/--outdir`).

| Artifact | What it is |
| --- | --- |
| `results_<engine>.xml` | The raw cocotb results file every count in the response is derived from (echoed as `environment.results_xml`). On a `testbench.runs` request (issue #11696) there is no such file: each run writes its own `results_<engine>_run<i>.xml` instead, and `environment.results_xml` names the first run's. |
| `results_<engine>_run<i>.xml` / `test_<engine>_run<i>.log` | One pair per `testbench.runs` entry, `<i>` its zero-based position: that run's own results file and transcript, echoed as that run's `environment.runs[i].results_xml` / `test_log`. A leftover from a prior invocation is removed before its run, so a run that writes nothing cannot pass on stale evidence. |
| `test_<engine>.log` / `build_<engine>.log` | The simulator and cocotb console transcript (the bench's `dut._log.info(...)` lines) and the build transcript, echoed as `environment.test_log` / `environment.build_log`. Overwritten by the next run; copy out to keep as evidence. |
| `sim_build_<engine>/` | cocotb's build directory (the compiled model / `.vvp`). |
| `build_<engine>.log` / `test_<engine>.log` | The engine's own transcripts. These are captured to files rather than inherited, so simulator chatter can never corrupt `--format json`'s stdout. |
| `coverage.info` | lcov-format coverage, on coverage runs only (see below). |
| `klt_sdf_annotate.v` | The generated `$sdf_annotate` elaboration root, on `options.sdf` runs only — kept, so the exact annotation call a run used is inspectable after the fact. |
| `klt_sdf_dut_wrapper.v` | The generated transparent pass-through wrapper the DUT is nested under, on `options.sdf` runs only — works around Icarus's inability to resolve a bare top-level-port `INTERCONNECT` entry against a module elaborated as its own `-s` root (issue #1056). Kept alongside `klt_sdf_annotate.v` for the same reason. |
| `klt_sdf_safe.sdf` / `klt_sdf_deferred_bus_ports.sdf` | Written only when the input SDF contains an `INTERCONNECT` entry touching a bit-selected top-level *vector* port (e.g. `y[0]`) — works around a second Icarus `INTERCONNECT`-resolution failure where such an entry can poison a same-net sibling entry annotated in the same `$sdf_annotate` call (issue #1619). `klt_sdf_safe.sdf` is the input SDF with every such entry removed, along with any delay-type clause or `DELAY` that empties (Icarus rejects an empty one, issue #12016; a malformed clause is kept so Icarus still rejects it) (annotated first); `klt_sdf_deferred_bus_ports.sdf` holds only the removed entries (annotated second, via a later `$sdf_annotate` call in `klt_sdf_annotate.v`). Absent when the input SDF has no vector-port-touching `INTERCONNECT` entry, which is unchanged from before this issue. |
| `klt_sdf_renamed.sdf` / `klt_sdf_renamed_sources/<n>/<file>` | Written only when the input SDF names an instance whose escaped identifier contains a hierarchy divider (a flattened `generate` array's `\g[0].sub.u1`; issue #2897). The SDF copy and a copy of each request source declaring such an instance, with each one renamed to a plain identifier; `environment.sdf.renamed` lists the renames. The caller's own files are untouched. |
| `klt_sdf_timing_checks.v` / `klt_sdf_timing_checks.log` | Written only with `options.sdf.timing_checks: true`: the generated elaboration root holding one monitor per SDF `TIMINGCHECK` entry (issue #10915), and what the monitors logged during the runs — one `E` line per check at its first comparison, one `V` line per violation, a `RUN` line per `vvp` run — which `environment.sdf.timing_checks` is built from. |
| `klt_sdf_output_concat_sources/<n>/<file>` | Written only when the SDF carries a nonzero `INTERCONNECT` onto a bit of a top-level output port the netlist drives through separate per-bit assigns (issue #7534). A copy of each request source declaring such a port, with those assigns replaced by the equivalent whole-vector `assign y = {bN,…,b0};`; an escaped-identifier right-hand side — the `\sub.block_any` spelling a flattening P&R writer emits for every hierarchical net name — qualifies as the same scalar (issue #7693), its concat element keeping the terminating space (`assign y = {\sub.b1 ,\sub.b0 };`). `environment.sdf.output_assign_rewritten` lists `{port, bits, file}` per rewritten port. The caller's own files are untouched, and shapes the rewrite cannot prove equivalent are never copied (the #6937 refusal fires instead). |
| `klt_sdf_bounded.sdf` / `klt_sdf_bound_models/<n>/<file>` | Annotation copy with per-transition bounds, and build copies of cell models whose `ifnone` pairs were rewritten. Each is written only when needed. The `environment.sdf.file` hash identifies the input SDF. |
| `klt_sdf_cond_wrappers.v` / `klt_sdf_cond_wrapper.sdf` / `klt_sdf_cond_wrapper_sources/<n>/<file>` | Written only when the SDF carries an instance whose `COND`-wrapped `IOPATH` entries have no unconditional twin and a generated conditional-path wrapper can carry them exactly (issue #11246; see "SDF back-annotation"). The wrapper modules (the cell's ports re-declared around one inner instance of the unmodified cell model, with one `if` module path per `COND` entry holding that entry's delays), the annotation copy of the SDF with those entries removed and the instance's `CELLTYPE` naming its wrapper, and a copy of each request source declaring the scope module with the instance retyped to the wrapper. `environment.sdf.cond_path_wrappers` lists `{instance, celltype, wrapper, arcs, netlist, file}` per wrapped instance. The caller's own files are untouched; every shape the wrapper cannot carry exactly is left to the #9513 refusal, which names it. |
| `sim_build_icarus/<hdl_toplevel>.fst` (Icarus) or `dump.vcd` (Verilator) | The waveform trace, on `options.trace: true` runs only (Epic #1585 Phase 3, issue #1845) — location and format are cocotb's own per-engine convention, not a request choice: Icarus writes into `sim_build_icarus/`, Verilator writes directly into `.klt/functional-verification/`. Echoed by path/format/size in the response's `trace` field. Copy its `path` and `format` into a [wave-build request](wave.md) to query it (`klt wave` needs the `wave` extra, or a checkout build of `native/wave/`). |

Each artifact's `sha256` — `environment.results_xml`, `environment.test_log`,
`environment.build_log`, coverage `info_path` — is the digest of the file's
raw bytes at run time. Those bytes are the simulator's and cocotb's own
output, which can embed the run host's absolute paths (the interpreter and
cocotb install locations, Python traceback file paths), so an artifact cannot
be scrubbed of host paths and still verify: **any post-run edit to an artifact
voids its digest** (issue #9449). Only `klt`'s own text is host-path-free: a
`--mutations` run's `mutants/mutant_<i>.log` labels each concatenated
transcript by file name alone (`--- build log (build_icarus.log) ---`), the
same repo-relative-or-`null` rule the `{path, scope}` envelopes above follow.

## Coverage

`options.coverage: true` **requires `engine: "verilator"`** — Icarus has no
coverage path through this flow at all, so the combination is rejected with
exit 1 rather than silently ignored. It is also exit 1 with `testbench.runs`
(issue #11696): every run would overwrite the one `coverage.dat` the report
is derived from, so the report would describe the last run alone.

A coverage run adds Verilator's `--coverage --trace` build args, then
post-processes the emitted `coverage.dat` with two `verilator_coverage`
passes: `--write-info` (the portable lcov `.info` artifact the response
references **by path**, matching the "artifacts are paths, not inlined
blobs" rule `klt sim`'s waveforms and `klt extract`'s netlists already
follow) and `--report summary` (the line/toggle/branch/expr percentages).
Coverage requested but not producible (no `coverage.dat`, a
`verilator_coverage` failure) is exit 1 — never a silent `coverage: null`,
which would be indistinguishable from "not requested".

Functional coverage (`cocotb-coverage`-style bins defined in the testbench)
is out of scope for this contract; `coverage` is structural coverage only.

## Signal visibility on Verilator: `options.public`

cocotb's Verilator runner always passes `--public-flat-rw`, which makes every
signal of every instance readable and writable from the bench. Verilator then
has to keep and register each one, so a netlist with one small module per gate
builds much more slowly. A bench that only touches the top level does not need
that:

```json
{
  "engine": "verilator",
  "sources": ["netlist.v", "cells.v"],
  "hdl_toplevel": "top",
  "testbench": { "module": "test_top" },
  "options": { "public": "top" }
}
```

| `options.public` | What the bench can reach |
| --- | --- |
| `"all"` (default) | Every signal in every instance. The Verilator command line is the one cocotb builds, unchanged. |
| `"top"` | The top module's own ports, wires, variables and parameters, including those in its generate and named blocks, all readable and drivable as before. |

**With `"top"`, anything below the top level is inaccessible to the bench**:
signals of submodule instances and of interface instances, and package
variables. `dut.u_core.state` raises `AttributeError`. Keep `"all"` for a bench
that probes or forces internal hierarchy.

`"top"` appends `--no-public-flat-rw --public-depth 1` after cocotb's flag,
ahead of your own `options.build_args` (`--public-depth` needs Verilator 5.010
or newer; tested with 5.050). It applies to every build of the request,
`--mutations` variants included, and composes with `options.coverage`,
`options.trace` and `testbench.runs`.

On a netlist of 1500 two-input cell instances (Verilator 5.050, one
measurement), `"top"` cut the C++ compile from 55 to 7 CPU-seconds.

- To expose one deeper signal as well, mark it in the source
  (`/* verilator public_flat_rw */`) or in a `.vlt` control file listed in
  `sources`. These add to what `"top"` leaves public.
- A `build_args` entry that would widen visibility again (`--public`,
  `--public-flat-rw`, `--public-depth`, `--public-params`) is exit 1 alongside
  `"top"`, naming the entry.
- On `engine: "icarus"`, which has no such setting, `"top"` is exit 1 and
  `"all"` is accepted.

`environment.public` records what the run had: `"all"`, `"top"`, or `"custom"`
when the request's own `build_args` carried `--no-public-flat-rw` without
`options.public: "top"`. klt does not work out what a `"custom"` run could
reach. A scoring-command report (`testbench.command`) has no such field, since
klt builds nothing there.

## Compile-time defines, build args, and includes

A PDK's own behavioural Verilog cell models commonly gate their content
behind compile-time `` `ifdef ``s the caller is expected to define -- e.g.
`USE_POWER_PINS` (whether cell modules carry supply pins at all) and
`FUNCTIONAL` (zero-delay behavioural models vs. SDF-annotatable timing models
under the same guard). `options.defines`, `options.build_args`, and
`options.includes` map onto the knobs Icarus/Verilator's own compile-time
invocation already exposes.

**`options.defines` values are raw macro text** (issue #11146). Each entry
becomes one `-DNAME=VALUE` argument, unquoted and unescaped, so
`{"UNIT_DELAY": "#0.05"}` is a delay and `{"WIDTH": "8"}` is a number. For a
string macro, put the double quotes in the value:
`{"INIT_FILE": "\"data.hex\""}`. Earlier releases handed these values to cocotb's
`Runner.build(defines=...)`, whose handling depends on the cocotb version:
2.0.x quoted every value as a string literal, while 2.1.x passed it raw. A
request that relied on the 2.0.x quoting must now supply the quotes.

Without these fields, the only way to define such a macro was a tiny
"defines" Verilog file listed *first* in `request.sources`, relying on the
fact that a `` `define `` set while compiling one file in a multi-file
`iverilog`/Verilator invocation stays in effect for every file compiled
afterward (no per-file preprocessor scoping unless something calls
`` `resetall ``). That still works, but it is a preprocessing-order
accident -- the defines file must sort/list before anything that consumes
the macro, and the requirement is invisible from the request schema itself.
`options.defines` makes the same thing an explicit, order-independent request
field. A defines file in `sources` also does **not** precede the models a
`request.pdk` block resolves, because those are prepended ahead of every
caller source: the models see the macro as undefined. Use `options.defines`
for any macro the PDK models read, such as sky130's `UNIT_DELAY`.

`options.build_args` **composes with**, rather than replaces, the fixed
`--coverage --trace` args a `options.coverage: true` run already adds (see
"Coverage" above) and the SDF back-annotation args an `options.sdf` run
already adds (see "SDF back-annotation" below): the effective build args are
always `[<coverage args>] + [<sdf args>] + [<options.public args>] +
options.build_args`, in that order, so a user-supplied flag is appended last and can still override an
earlier default if the two conflict.

The `-D` arguments from `options.defines` bracket that list: entries with a
value go first, so a `-D` of the same name in `options.build_args` overrides
them, and `null` entries go last. Verilator reports a redefinition with a
different value as a `REDEFMACRO` warning, which fails the build unless
`options.build_args` relaxes it (for example `-Wno-fatal`).

The exception is the SDF delay corner (issue #10476). With `options.sdf` set,
a `-T` in `options.build_args` is exit 1 at request validation, before
anything is built. That covers the joined (`"-Tmax"`), split (`"-T", "max"`)
and clustered (`"-vTmax"`) forms, and a `-T` that names the same corner as
`options.sdf.corner`. Icarus honours the last `-T` it is given, so the flag
would replace the corner that `environment.sdf.corner` reports. The message
names the offending entry; set `options.sdf.corner` instead. Without
`options.sdf`, a `-T` is passed through like any other build arg.

`options.includes` resolves each entry relative to the request file's own
directory -- the same convention `sources` and `testbench.module` already
use -- for a cell library split across multiple files with `` `include ``
directives.

**The define policy a `request.pdk` block derives (issue #5782).** When the
request carries a `pdk` block, the compile-time defines that select the
PDK's own model branches are derived for you, and only when you did not set
them yourself:

- `FUNCTIONAL` is defined (with no value) **only when `options.sdf` is
  omitted or `null`**. This selects the zero-delay behavioural branch for
  a pre-CTS `klt synthesize` netlist without SDF. A request with SDF
  elaborates the *timing* branch. See "SDF back-annotation" for the
  rules on combining SDF with caller defines.
- `USE_POWER_PINS` is **never** derived: a `klt synthesize` netlist carries
  no power pins, so defining it is an elaboration error. It stays purely a
  caller choice (a layout-extracted netlist with supply pins is exactly the
  case that wants it).
- Entries in `options.defines` always win over the derived values, and the
  per-source `options.source_defines` hatch (issue #3290) is untouched --
  a hard macro that needs its own scoped `FUNCTIONAL` keeps working.

## Reproducibility: `random_seed`

cocotb's regression manager seeds its own `random` module per run and logs
the value it used in `results.xml`'s `<property name="random_seed">`
element (verified live, `docs/design/cocotb-verification-spike.md` section
4) — but does not accept one back in as a request-level input by default.
`options.random_seed` closes that gap end to end:

- **Request → `Runner.test()`.** `options.random_seed`, when given, is
  forwarded to `Runner.test()`'s own `seed` parameter, which sets
  `COCOTB_RANDOM_SEED` in the simulator subprocess's environment — a pinned
  seed reproduces cocotb's own seeded `random` module state run-to-run, not
  merely the same *logged* value after the fact.
- **`Runner.test()` → response.** Whether pinned or left to cocotb's own
  generator, the *effective* seed is always echoed back in
  `environment.random_seed`, read from `results.xml`'s own `<property>`
  element — the same artifact-derived-truth discipline every other count in
  this contract already follows. An unpinned run still gets a
  randomly-generated seed this way, worth capturing to reproduce that
  *specific* run later by feeding it back in as `options.random_seed`.

This is the same reproducibility bar `klt sim`'s Monte Carlo seeding and
`klt lvs`'s `environment` hashes already set (issue #423) — a stored CI
result's `environment.random_seed` is enough to reproduce it exactly.

## Gate-level power-up state: `options.initial_state`

Silicon flops do not power up at 0, and the sign-off question for a digital
block is "from reset alone, with every flop starting at an arbitrary value,
does the design reach a defined state?". A cell-model UDP's state cannot be
written through VPI, so the testbench cannot simply set the flops.
`options.initial_state` (issue #2998) does it for you on a **gate-level
Icarus** run:

```json
"options": {
  "initial_state": {
    "mode": "random",
    "seeds": [1, 2, 3],
    "netlist": "netlist.v",
    "clock": "clk"
  }
}
```

| Key | Meaning |
| --- | --- |
| `mode` | `"x"` — every flop starts unknown (one run). `"random"` — every flop starts at a seeded-random bit, one regression **per seed**. |
| `seeds` | Required, non-empty, duplicate-free integers for `random`; rejected for `x`. Same seed ⇒ identical initial state. |
| `netlist` | The flat gate-level Verilog netlist of `hdl_toplevel` (as `klt place-and-route`'s `verilog_path` writes it); resolved relative to the request. The state elements are derived from it and `request.sources`' cell models — the same classification [`klt reset-coverage`](reset-coverage.md) uses — never from a hand-built flop list. |
| `clock` | Optional. The net of `hdl_toplevel` whose first full cycle captures the forced values. Defaults to the one net every state element's clock/enable pin connects to; a netlist with several is exit 1 asking for it. |

**How it works.** A generated second elaboration root (`klt_initial_state`,
written next to the artifacts) hierarchically `force`s each flop's `D` pin to
the requested value, lets the testbench's own clock take **one full real
cycle** (`negedge`, `posedge`, `negedge`, so the first undriven-to-level
transition of a clock is never mistaken for a capturing edge), then
`release`s `D`. Only `D` is forced — never the clock or an asynchronous
control — because releasing a forced net discards what the testbench
deposited there and a released clock/reset reads `x`, which the real cell
UDPs turn into an unknown state. The seed reaches the shim as the
`+klt_init_seed=<n>` plusarg (`$random(seed)`), so one build serves all seeds.
A request that also sets `testbench.plusargs` composes: each per-seed run
receives the user entries followed by its own `+klt_init_seed=<n>`, and a
user entry *named* `klt_init_seed` is a request error (see
`testbench.plusargs` under "Request").

**Honest limits.**

- Flops whose `D` connects to the **same net** share one value (Icarus
  collapses connected ports into a single net); `environment.initial_state`
  reports `state_elements` (instances) and `d_nets` (independent draws).
- An asynchronous reset held through the first capture edge resets the flop.
  If the reset is released before that edge, the flop can capture the
  forced value. A synchronous reset that acts through `D` needs to remain
  asserted until a capture edge after the drive releases `D`. Use
  `klt reset-coverage` to list flops without a reset.
- A value the testbench writes straight onto a flop's `D` net during that
  first cycle is lost on release; write stimulus after it. The testbench must
  drive a clock, and — for flops with a reset pin — keep that pin driven
  (an undriven `RESET_B` is `x`, and the real UDPs then capture `x`).
- Hard macros (SRAM, IP), scan cells, flops with a synchronous data-enable
  pin (`DE`, sky130's `edfxtp`), and sequential cells whose model has no
  `D` or clock/enable pin are exit 1 naming the instance — never silently
  skipped. Memory-macro arrays are not initialised. An enable flop is
  refused (reason `enable_cell`, issue #8857) rather than driven: it
  captures `D` only while `DE` is 1 at the clock edge, and a `DE` that is
  itself derived from state being seeded on that same edge (the
  hold-or-update register synthesis maps to an enable flop) is still `x`
  at the capture edge — the flop would come out unknown while the report
  counted it as driven. `DE` is not forced alongside `D` because the enable
  net often carries another flop's `Q`, which a force would overwrite.
- `engine: "verilator"` (no hierarchical `force` of cell-model pins) is exit 1,
  as is the combination with `--mutations` (not designed: the isolated
  per-mutant builds do not carry the shim).

**With `options.sdf`.** The power-up shim drives the DUT inside the SDF
wrapper. It uses the elaborated name of each flop, including escaped
instances renamed for annotation. Random mode runs all seeds against one
annotated build. An actionable SDF diagnostic from any seed fails the run.
`environment.sdf.dropped` counts benign diagnostics from the build and
first run, so adding seeds preserves the count.

**On a Verilog bench** (`testbench.verilog_top`, issue #9111). The same shim
runs with no cocotb. `hdl_toplevel` still names the module the state elements
are enumerated from; the shim drives the DUT where the bench instantiates it,
which is the one thing that differs from the cocotb path:

- With `options.sdf` the scope is `testbench.dut_instance` (required there
  anyway), and each flop is driven by its elaborated name, including the
  instances renamed for annotation. That rename covers every source, so a
  bench's own hierarchical reference to a renamed instance is rewritten with
  the netlist.
- Without `options.sdf`, `testbench.dut_instance` is optional. Omitted, the
  runner infers the path only for a **single plain instance** of `hdl_toplevel`
  declared directly in the active bench source. Defines and includes select
  the same declarations as the build. Give the explicit path for multiple
  DUTs, escaped names, instance arrays, generated instances (including a
  module-level `if`, `case`, or `for`), or a bench containing a
  `generate` region. If the lookup cannot establish the path, the request
  exits 1 before elaboration.

`mode: "x"` is one unseeded run. In `random` mode the bench is built once and
run once per seed, each judged by the bench's own markers and exit status;
`tests` holds one entry per seed, tagged `initial_state_seed`, and a failing
seed fails the run (exit 3). `environment.initial_state` is reported as
below, with `runs[].results_xml` the absent envelope (this backend writes no
JUnit) and each seed's transcript kept in the output directory as evidence.

**Response.** `environment.initial_state` is `null` unless requested; otherwise
`{mode, seeds, netlist, clock, state_elements, d_nets, runs}` where `netlist`
is the hashed `{path, scope, sha256}` envelope (#5784) and `runs`
has one `{seed, status, results_xml}` per seed. For `random`, `tests` holds
every seed's tests, each tagged `initial_state_seed`; `status` is `"fail"` if
any seed failed, and the counts sum across seeds. `environment.results_xml`,
`environment.test_log` and `environment.random_seed` describe the first run.
A worked example is
[`examples/functional-verification/initial-state/`](../../examples/functional-verification/initial-state/).

## Several runs on one build: `testbench.runs`

A request builds the simulator **once** and, until now, ran it once — or once
per `options.initial_state` seed. A matrix such as *N* testcases × *M* runtime
seeds, each in a fresh simulator process, therefore needed *N* × *M* requests
and *N* × *M* builds (`Runner.build(always=True)`), and with Verilator on a
flat gate-level netlist a build takes minutes while a run takes seconds.
`testbench.runs` (issue #11696) names the runs explicitly so one request
builds once and launches one process per entry, on the ordinary cocotb path:

```json
{
  "engine": "verilator",
  "sources": ["counter.v"],
  "hdl_toplevel": "counter",
  "testbench": {
    "module": "test_counter",
    "runs": [
      {"testcase": "test_counts_from_zero_after_reset",
       "plusargs": ["+verilator+rand+reset+2", "+verilator+seed+1"]},
      {"testcase": "test_counts_from_zero_after_reset",
       "plusargs": ["+verilator+rand+reset+2", "+verilator+seed+2"]},
      {"testcase": "test_counts_from_zero_after_reset",
       "plusargs": ["+verilator+rand+reset+2", "+verilator+seed+3"]},
      {"testcase": "test_wraps_at_255",
       "plusargs": ["+verilator+rand+reset+2", "+verilator+seed+1"]},
      {"testcase": "test_wraps_at_255",
       "plusargs": ["+verilator+rand+reset+2", "+verilator+seed+2"]},
      {"testcase": "test_wraps_at_255",
       "plusargs": ["+verilator+rand+reset+2", "+verilator+seed+3"]}
    ]
  },
  "options": {"build_args": ["--x-initial", "unique"]}
}
```

Six entries, one build, six fresh processes. The request supplies the
entries; `klt` does not expand a cross product. Each run receives **only** its
entry's testcase selection and plusargs (caller plusargs forwarded verbatim,
one argv element each), with `request.env` in its environment. This is
Verilator's own `+verilator+rand+reset+2` / `+verilator+seed+<n>` randomisation
at run time; cocotb's own seed (`options.random_seed`) is a separate knob and
is the same for every run. A worked example lives in
[`examples/functional-verification/run-matrix/`](../../examples/functional-verification/run-matrix/).

| Key | Meaning |
| --- | --- |
| `testcase` | Optional. Same shapes as `testbench.testcase`: a name, a non-empty array of names, or `null` for every test. |
| `plusargs` | Optional. Same rules as `testbench.plusargs` — non-empty strings each starting with `+`, one argv element each — including the `klt_init_seed` reservation. |
| `env` | Optional. Same rules as `request.env` (`PYTHONPATH` is exit 1). |

`runs` is an ordered, **non-empty** array of objects; any other shape, an
unknown key, or an invalid selection, plusarg or env is exit 1 naming the
entry — `request.testbench.runs[3].plusargs[0] must start with '+' …` — before
any build. `--check` applies the same validation offline.

**How the request-level selectors interact with a run's own.**
`testbench.testcase` and `testbench.plusargs` are the **defaults** every run
inherits when its entry omits the key. A key that is present in an entry
**replaces** the request-level value for that run alone, wholesale — it is
never merged with it — and `null` means what it means at request level:
`"testcase": null` runs every test, `"plusargs": null` adds nothing. So a
request with `"plusargs": ["+rom=rom.hex"]` and an entry `{"testcase": "test_a"}`
runs `test_a` with `+rom=rom.hex`, and an entry
`{"testcase": "test_b", "plusargs": ["+rom=other.hex"]}` runs `test_b` with
`+rom=other.hex` alone. `env` is the one exception in form: an entry's `env`
is laid over `request.env` key by key, so the request's variables stay
visible. `environment.plusargs` and `environment.env` echo the request-level
values as given; each run's entry in `environment.runs` echoes what that run
effectively used.

**Response.** `environment.runs` is `null` unless `testbench.runs` was given;
otherwise it is one entry per run in request order:

```json
"runs": [
  {
    "index": 0,
    "testcase": "test_counts_from_zero_after_reset",
    "plusargs": ["+verilator+rand+reset+2", "+verilator+seed+1"],
    "env": {},
    "status": "pass",
    "passed_count": 1, "failed_count": 0, "skipped_count": 0,
    "results_xml": {"path": ".klt/functional-verification/results_verilator_run0.xml",
                    "scope": "repo", "sha256": "sha256:…"},
    "test_log":    {"path": ".klt/functional-verification/test_verilator_run0.log",
                    "scope": "repo", "sha256": "sha256:…"}
  }
]
```

`index` is the entry's zero-based position, `testcase` / `plusargs` / `env`
its effective values, and `results_xml` / `test_log` the `{path, scope}`
envelopes of its own artifacts (see "Artifacts"). Every `tests[]` entry of a
run carries `run_index`, so repeated test names stay attributable to their
runs, and `test_count` / `passed_count` / `failed_count` / `skipped_count`
are the sums over the runs. A normal test failure in one entry is not an
error: the other runs still run and produce their evidence, the report's
`status` is `"fail"` and the CLI exits 3. `environment.results_xml`,
`environment.test_log` and `environment.random_seed` describe the **first**
run, as they do for the seed sweep. A run that produced no trustworthy
evidence — no `results.xml`, zero registered tests, every test skipped — is
exit 1 naming the entry (`request.testbench.runs[2]: …`), like the same
condition on an ordinary request. `--format text` tags each test row with its
`run:` and prints one `run[i]:` line per run.

**Not combinable**, and refused with exit 1 before any build rather than
silently ignored: `options.initial_state` (its seed sweep is a run list of
its own), `options.trace` and `options.coverage` (every run would overwrite
the one waveform file / `coverage.dat` the report names, so the report would
describe the last run alone), `testbench.verilog_top`, `testbench.command`
and `--mutations`. `options.sdf` composes: its `vvp` arguments ride ahead of
every run's own plusargs, and the SDF diagnostic gate reads every run's
transcript.

## SDF back-annotation: `options.sdf`

`options.sdf` re-runs a **gate-level** regression with real post-route delays
back-annotated from an SDF file — the delay-annotated leg of
[`docs/design/post-route-sta-survey.md`](../design/post-route-sta-survey.md)
§4.3. The natural producer of that file is [`klt
place-and-route`](place-and-route.md)'s own `post_route_sdf` field
(`spef_sta.sdf_path`), but any IEEE-1497 SDF works:

```json
{
  "sources": ["gcd_route.v"],
  "hdl_toplevel": "gcd",
  "testbench": { "module": "test_gcd" },
  "pdk": { "variant": "sky130A", "cell_library": "sky130_fd_sc_hd" },
  "options": { "sdf": { "file": ".klt/place-and-route/gcd_route.sdf", "corner": "typ" } }
}
```

The `pdk` block (issue #5782) resolves the standard cell library's
behavioural models from the installed PDK itself, so the committed request
carries no host-specific PDK path. With `options.sdf` present the block
derives **no** `FUNCTIONAL` define (the timing branch is what an SDF
annotates); without one it derives `FUNCTIONAL` for the zero-delay
gate-level run -- see "Gate-level cell models: `request.pdk`". The
hand-written form the block replaces -- listing the model files by path
with the defines spelled out -- still works unchanged:

```json
{
  "sources": ["gcd_route.v", "<pdk-root>/sky130A/libs.ref/sky130_fd_sc_hd/verilog/primitives.v",
              "<pdk-root>/sky130A/libs.ref/sky130_fd_sc_hd/verilog/sky130_fd_sc_hd.v"],
  "hdl_toplevel": "gcd",
  "testbench": { "module": "test_gcd" },
  "options": { "sdf": { "file": ".klt/place-and-route/gcd_route.sdf", "corner": "typ" } }
}
```

The **same** testbench the zero-delay gate-level check already used runs
unmodified — that is the point: the coverage signal §4.3 asks for is *"does
the testbench's own pass/fail outcome change once real delay is present?"*.
Everything below was verified live against Icarus Verilog 13.0
([`docs/design/sdf-annotate-feasibility-spike.md`](../design/sdf-annotate-feasibility-spike.md),
issue #962).

**Icarus only.** `options.sdf` with `engine: "verilator"` is rejected with
exit 1 — Verilator has no `$sdf_annotate` path at all, so silently ignoring
the block would report a zero-delay verdict as if it were annotated. This is
the mirror image of `options.coverage`'s Verilator-only rejection.

**Icarus 13.0 or newer.** `-ginterconnect` — mandatory here, since a
post-route SDF's net delays are entirely `INTERCONNECT` entries — does not
exist before Icarus 13.0. On 12.0 (Ubuntu noble's distro package, for
instance) `iverilog` rejects the flag outright with `Unknown/Unsupported
Language generation interconnect` and exit 255. This verb probes the resolved
`iverilog -V` version and rejects the request up front with that reason
(issue #1004), rather than letting a raw compiler error surface from four
layers down. A version string it cannot resolve or parse is *not* treated as
a failure — the probe is a courtesy, and a real incompatibility still fails
the build.

**Not with `FUNCTIONAL` cell models.** `options.sdf` together with a
`FUNCTIONAL` entry in `options.defines` is exit 1. A PDK puts its zero-delay
behavioural models and its SDF-annotatable *timing* models in the two branches
of the same `` `ifdef FUNCTIONAL `` guard, and only the non-`FUNCTIONAL`
branch carries the `specify` blocks an SDF's `IOPATH` entries annotate — so
the combination asks for two incompatible things. At best the annotation
matches nothing; on Icarus 12.0 the run silently mis-simulates outright (every
flop samples `x`, no error raised — issue #1004). Either way the verdict is
quietly wrong, which is what this feature exists to prevent, so it is rejected
at request-validation time rather than run. Drop `FUNCTIONAL` to re-simulate
with real delays, or drop `options.sdf` to keep the zero-delay run.

**Scoping `FUNCTIONAL` to a hard macro.** A vendor hard-macro model (e.g. an
SRAM) often needs `FUNCTIONAL` to simulate at all, while the std-cell sources
must keep their `specify` blocks. `options.source_defines` applies defines to
named `request.sources` entries only (see the options table); a scoped
`FUNCTIONAL` does not trip the rejection above, while a global
`options.defines.FUNCTIONAL` still does. Std-cell sources not named are built
unchanged.

**How the annotation is wired.** `$sdf_annotate` is a Verilog system task and
must be called from an `initial` block inside some elaborated module — and a
cocotb regression has no such module, since `hdl_toplevel` *is* the DUT. So
this verb generates a second, otherwise-empty **elaboration root** carrying
the call (the same idiom cocotb's own Icarus runner uses for its waveform-dump
module). A bare top-level-port `INTERCONNECT` entry (one endpoint a primary
input/output rather than an internal `<inst>.<pin>`) additionally needs the
DUT to be a *nested child instance*, not its own `-s` root — Icarus cannot
resolve a bare port identifier against a module elaborated as its own root at
all (issue #1056). So a second generated module, a transparent pass-through
wrapper, re-declares `hdl_toplevel`'s exact port list, instantiates the real
(unmodified) DUT as a nested child, and becomes the new elaboration root in
`hdl_toplevel`'s place:

```verilog
module klt_sdf_dut_wrapper (
  input a,
  ...
);
  gcd klt_sdf_dut (
    .a(a),
    ...
  );
endmodule

module klt_sdf_annotate();
  initial $sdf_annotate("/abs/path/gcd_route.sdf", klt_sdf_dut_wrapper.klt_sdf_dut);
endmodule
```

The wrapper's ports carry the DUT's exact names and widths, so the DUT's own
hierarchy is untouched and every `dut.<port>` handle in the Python testbench
keeps resolving exactly as before, now via the wrapper. The embedded path is
always **absolute**: `vvp` runs with its own working directory, and a relative
path there is one `SDF WARNING` away from a silent zero-delay run. The build
gains `-gspecify -ginterconnect -s klt_sdf_annotate -T <corner>` plus a second
`-s klt_sdf_dut_wrapper` root (from `hdl_toplevel` itself becoming the
wrapper). `-ginterconnect` keeps the annotation call and net delays active.
`-gspecify` enables module paths for `IOPATH` annotation. A caller can override
it with `-gno-specify` when only net delays are needed.

Before validation and filtering, klt copies the input to
`.klt/functional-verification/klt_sdf_snapshot.sdf`. Both
`provenance.sdf_sha256` and `environment.sdf.file.sha256` identify those bytes.
`$sdf_annotate` reads that copy or the files derived from it. Simulator
diagnostics name the files it reads.

**A change-driven bench reads a vector output mid-transition (issue
#11484).** Under `options.sdf` each bit of a vector output arrives at its
own time: the driving cell's `IOPATH` (rise and fall differ) plus that
bit's output `INTERCONNECT`. A transition that moves more than one bit
therefore settles bit by bit, and a cocotb `ValueChange` on the vector
fires when the *first* bit settles — the `ReadOnly` read right after it is
the vector mid-transition, a value the port never held as a steady state.
When a fast bit falls before a slow bit rises, that read is exactly all
zeros (measured: two flops driving `uio_out[0]` and `uio_out[3]` directly,
output `INTERCONNECT` 50 ps and 250 ps; `00000001 → 00001000` reads
`00000000` at the change and `00001000` 161 ps later). A single-bit change
reads its settled value at its own change. The pass-through wrapper is not
involved: `dut.<port>` (the wrapper's port) and `dut.klt_sdf_dut.<port>`
(the DUT's own port) change in the same instant, after the `INTERCONNECT`.
The net that changes earlier is the driving cell's output pin
(`dut.klt_sdf_dut.<inst>.<pin>`), the source side of the split
`$sdf_annotate` makes; a trigger bound there fires before the port
settles, and the port read in that callback still returns the previous
value.

A bench that steps a model on an output's change therefore must not act on
the first read. Either sample at a fixed offset after the clock edge that
covers the slowest corner's largest `CLK→Q` plus output `INTERCONNECT`
onto that port (the idiom every fixed-point bench already uses), or wait
for the vector to stay unchanged for longer than the port's
fastest-to-slowest spread — restarting the wait on every further change —
before reading:

```python
async def settled(handle, quiet_ps):
    """`handle.value` once it has stopped changing for `quiet_ps`."""
    while True:
        await ValueChange(handle)
        while True:
            quiet = Timer(quiet_ps, unit="ps")
            if await First(quiet, ValueChange(handle)) is quiet:
                return handle.value
```

`quiet_ps` is that port's spread at the slowest corner — its largest
per-bit `IOPATH` + `INTERCONNECT` minus its smallest, read off the SDF
(400 ps covers the fixture above). Watching the one bit a model keys on
instead of the whole vector also reads settled, since a single bit's change
and its value agree.

**Not with `request.parameters`.** cocotb's own Icarus parameter-override
syntax is always `-P<hdl_toplevel>.<name>=<value>`; once `hdl_toplevel`
becomes the generated wrapper above, that would silently target the wrapper
(which declares no parameters) instead of the real DUT. `options.sdf`
together with a non-empty `parameters` is therefore rejected at
request-validation time (exit 1) rather than risking an override that looks
applied but was not.

**Annotation scope: `options.sdf.scope` (issue #4521).** By default the SDF
is annotated at `hdl_toplevel` itself, which is right when `hdl_toplevel` *is*
the netlist. A bench that wraps the netlist (clock delay, loopback, stimulus
conditioning) makes the netlist a child, and a P&R-written SDF is rooted at the
netlist module (empty `(INSTANCE)`). Set `options.sdf.scope` to the child's
hierarchical instance path **relative to `hdl_toplevel`** (e.g. `"dut"` or
`"core.u_net"`; `.`-separated identifiers, escaped identifiers allowed) and
the SDF is annotated there. The SDF itself is passed through unmodified. The
value is echoed as `environment.sdf.scope` (absent when not set). Cocotb path
only: with `testbench.verilog_top` the scope is `testbench.dut_instance`, and
`options.sdf.scope` is rejected.

**Mis-scoped SDF is diagnosed before `vvp` runs.** If the SDF's top `CELLTYPE`
(with empty `INSTANCE`) names a module that the scope's module instantiates
as a child, the run fails with an error naming that instance and suggesting
`options.sdf.scope`. Icarus 13.0 otherwise aborts `vvp` (`NULL handle passed
to vpi_scan.`, SIGABRT) when the SDF has `INTERCONNECT` entries. The
unresolvable-`INTERCONNECT`-instance check resolves against the scoped
module, not `hdl_toplevel`.

**The SDF-path passes read the scope's ports.** The `INTERCONNECT` passes that
key on a bit-selected top-level port — the zero-delay
`zero_delay_bus_port_source_interconnect` (#2984) and
`zero_delay_physical_only_interconnect` (#2363) drops, the #1619 split, and the
#5769 refusal attribution — resolve "top-level port" against the scope's module
(the SDF's root), not `hdl_toplevel`. A bit-selected DUT input the bench ties off
to a constant is therefore dropped at zero delay like an exposed one, instead of
failing the run with `Could not find intermodpath!` (issue #8380); a non-zero
entry from the same source still fails. Without a scope, or with one that cannot
be resolved, the set is `hdl_toplevel`'s own as before, and the generated wrapper
always declares `hdl_toplevel`'s ports.

The output-alias rewrite and drop also read the scope module's assignments.
A same-named alias in the bench leaves a valid DUT timing arc intact. The
internal-bus drop checks the connecting net between pins in that same module.
An internal bus in the bench cannot cause a scalar DUT connection to be dropped.

**The SDF's `TIMESCALE` must match the HDL unit Icarus uses for each
delay (issue #7983).** Icarus ignores an SDF file's `(TIMESCALE ...)` header.
An `IOPATH` uses the annotated cell's time unit. An `INTERCONNECT` uses the
time unit of the generated module that calls `$sdf_annotate`, including for
connections within child cells. An explicit cocotb `options.timescale`
sets both the unit and precision for this module. Without an explicit
timescale, including on the Verilog-bench path, the module inherits the
active HDL timing in compile order. A
Liberty `time_unit` of `1ps` makes OpenSTA's `write_sdf` emit
`(TIMESCALE 1ps)`, and over cell models that declare `` `timescale 1ns/10ps
`` that annotates every delay 1000x too large -- a two-buffer clock tree
whose SDF delays sum to well under 0.1 ns drove the flops about 77 ns late
-- while the transcript stays clean and the report says `annotated: true`.
Measured on raw Icarus 13.0: the same 100 ps path delay, written as `100` in
a `1ps` file on a `1ns/1ps` leaf, lands at 105 ns; as `0.100` in a `1ns`
file, at 5.1 ns. Before build the verb checks the HDL unit of each retained
delay and refuses (exit 1) when it differs from the SDF's unit. The refusal
names the SDF's unit, the target
(``'u1' (CELLTYPE "and_cell", `timescale 1ns)``) and how far off each delay
would be. The multiplier is part of the unit: a `10ps` file is refused on a
`1ns/10ps` model, whose unit is `1ns`. The refusal is the default and stays;
the producer-side fix is to ask `klt sta` (`sdf_time_unit`) or `klt
place-and-route` (`post_route_sdf_time_unit`) for the models' unit, an exact
rewrite of the export (issue #8332, see
[`sta.md`](sta.md#explicit-sdf-time-unit-sdf_time_unit-issue-8332)).
A `CELL` carrying only `TIMINGCHECK` entries, or whose entries a
normalization pass removed, receives no delay and is not compared, and
neither is a module no retained delay lands in.

The preflight also checks each retained `INTERCONNECT` at the selected
corner. If a nonzero propagation delay rounds to zero at the annotation
module's precision, the command exits 1 and names the wire and precision.
For example, at `1fs` precision a `0.4fs` delay is refused and a `0.5fs`
delay rounds to one tick. Cell paths use their own modules' timing.

A module-local SystemVerilog `timeunit` overrides the active
`` `timescale `` for that module. Directives take effect in source order
across files. After `` `resetall `` or before the first directive, a module
inherits the compilation-unit `timeunit`, then the compiler default. Cocotb
supplies `options.timescale` as its compiler default. The Verilog-bench
path requires a known HDL unit. For sources with macros, conditionals, or
includes, the preflight runs the Icarus preprocessor with the build's
include paths, defines, and per-source define wrappers. It refuses before
build if it cannot establish a retained target's unit.

In `options.build_args`, the preflight accepts the default Icarus target
(`-tvvp`). It also accepts
`["-M", "dep.txt"]` to write a dependency list, `["-P", "top.N=1"]` to
override a root-module parameter, and `["-s", "top"]` to select a root module.
A filename in a positional slot is an additional compiler input. Put HDL
sources in `request.sources` so the preflight can read them in compile order.
The preflight refuses positional inputs, separate compilation units (`-u`),
library inputs (`-y`, `-Y`, `-l`), command files (`-c`, `-f`), and other
options it cannot model. The error identifies the offending entry.

Two additive fields record the outcome on both the cocotb and the
Verilog-bench path, so a stored verdict states which timing it is evidence
for: `environment.sdf.timescale` is the SDF file's `TIMESCALE` unit,
normalised to `"<multiplier><unit>"` (`"1ps"`; `"1ns"` when the file has
none, the standard's default), and `environment.sdf.time_unit` is the unit
Icarus uses for the retained delays. On a run that passed the check they are the same length of time;
`time_unit` is `null` when the SDF carries no delay entry at all. Neither
changes `partial` or `dropped`.

**Parameterised toplevel.** `module tb #(parameter N = 20) (...)` is accepted:
the generated wrapper re-declares the parameter list verbatim (so port widths
like `[N-1:0]` stay valid) and forwards each `parameter` to the DUT instance
(a `localparam` is declared but not forwarded). `request.parameters` together
with `options.sdf` is still rejected, as above: the defaults in the
declaration are what the run uses.

**Corner selection is a compile-time flag.** `options.sdf.corner`
(`"min"`/`"typ"`/`"max"`, default `"typ"`) maps to `iverilog -T`, which picks
one member of each SDF `min:typ:max` triplet. It is *not* an `$sdf_annotate`
argument: Icarus ignores every argument past the second ("`$sdf_annotate`
currently only uses the first two argument", its own wording), so a corner
passed there would be silently ignored. Nor can it be given as a `-T` in
`options.build_args`, which is exit 1 alongside `options.sdf` (see
"Compile-time defines, build args, and includes").

**The SDF header is normalized for every corner (issue #1880).** OpenSTA's
own `write_sdf` (and so `klt place-and-route`'s `post_route_sdf`) writes the
`VOLTAGE`, `PROCESS`, and `TEMPERATURE` header fields as `min::max` triples
with an *empty* typ member, e.g. `(VOLTAGE 1.800::1.800)`. `iverilog -T typ`
rejects each one with `SDF ERROR: ... Chosen value not defined.`, which would
fail the default `corner: "typ"` run on header lines that play no part in
delay selection. Before annotation, any empty member of those three header
triples is therefore filled from a populated neighbour (typ from min, else
max; min/max from typ) — `1.800::1.800` becomes `1.800:1.800:1.800` — in a
`klt_sdf_header_normalized.sdf` copy under `.klt/functional-verification/`.
The pass is scoped to the header (the text before the first `CELL`) and to
those three fields only: a delay entry with a missing triple member is left
untouched and still fails the diagnostic gate below. Icarus selects no delay
from these fields, so the normalization cannot change a simulated delay, is
not an `environment.sdf.dropped` class, and leaves `environment.sdf.file`
naming the caller's original SDF (as its `{path, scope, sha256}` envelope,
#5784). An SDF whose header is already complete is
handed to `$sdf_annotate` unchanged.

**Every SDF failure mode is non-fatal, so the transcript is scanned.** Icarus
reports an unopenable file, an unmatched instance, an `IOPATH` the cell's
`specify` block does not declare, or an `INTERCONNECT` without
`-ginterconnect`, and then **carries on**: `vvp` exits `0`, and cocotb duly
reports the zero-delay verdict as a clean pass. This verb therefore scans both
engine transcripts for `SDF WARNING`/`SDF ERROR` and fails the run (exit 1) on
any line found — the difference between "the design was re-verified with real
delays" and "the design was re-run at zero delay and nobody noticed". One
class is exempt: `TIMINGCHECK not supported`, which fires on *correct* input
(a real `write_sdf` emits `TIMINGCHECK` sections and Icarus implements SDF
delays but not SDF timing checks) and does not affect the delays it does
apply.

**Icarus's `VPI error: Could not insert intermodpath!` line fails the run on
its own** (issue #10067). When `$sdf_annotate` resolves both ends of an
`INTERCONNECT` entry but cannot insert the interconnect modpath between
them, Icarus writes that line to stderr, follows it with one tab-indented
line per endpoint naming the two pins, and carries on: that entry's net
delay is never applied. The marker scan above catches its usual companion on
stdout, `SDF ERROR: <file>:<line>: Could not find intermodpath!`, but the two
lines travel on different streams and a transcript can carry the `VPI error:`
line without it — a run with one such line in a ~310k-entry `INTERCONNECT`
annotation reported `annotated: true` with no `dropped` class. The scan
therefore treats the standalone line as a diagnostic in either transcript
and fails the run (exit 1), quoting it with its `port1`/`port2` details:

```
SDF back-annotation of 'route.sdf' did not fully apply: 1 diagnostic(s) in the
icarus transcript -- VPI error: Could not insert intermodpath! (port1 = Y,
port1_has_index = 0, port1_bit_index = 0; port2 = B1, port2_has_index = 0,
port2_bit_index = 0). The simulator exits 0 after skipping an annotation it
cannot apply, so this run's verdict would have been a zero-delay one reported
as if it were annotated.
```

Only the simulator's own line counts: a whole transcript line equal to
`VPI error: Could not insert intermodpath!`, or one that ends with it and is
followed, before any other line ending that way, by a line ending with Icarus's
tab-indented `port1` detail (the record written among other output, including
output from a process still writing while the SDF is annotated). The details are
quoted only when they are directly below the head. A test's own output that
quotes the string is ordinary output and does not fail the run; a missing detail
line under a whole head line still fails it. When Icarus prints both lines,
each is one diagnostic, and the message quotes the `<file>:<line>:` ones
first: they are what finds the entry in a large SDF, where thousands of pins
share a bare port name.

Both build and test transcripts must have been captured and successfully
read when SDF annotation is requested (issue #2130). A missing, unreadable,
or incompletely read transcript is an explicit error (exit 1), with no
success envelope or post-layout credit. A successfully read empty transcript
contains no observed diagnostic; it does not establish full annotation
coverage. Ordinary runs without SDF do not acquire this requirement.

An `SDF`-marked line counts only when it is **well-formed** — shaped
`SDF WARNING:`/`SDF ERROR:` followed by Icarus's own `<file>:<line>:`
locator. A marker-bearing line without that shape is a *corrupted* line, not
a diagnostic, and is ignored. A diagnostic whose `<file>` is one `klt` gave
`$sdf_annotate`, or the annotation module `klt` generated for this run, is the
exception: it counts wherever it sits in a line. The match is on the exact
path, so a quoted file of the same name in another directory does not.

**Icarus transcripts are written unbuffered, so lines stay whole (issue
#11810).** `vvp`'s stdout, its stderr and, on the cocotb path, cocotb's
embedded Python all write one file. Redirected stdout is block-buffered, so a
stderr record such as `VPI error: Could not insert intermodpath!` used to land
in the middle of whichever stdout line straddled a buffer boundary. That split
diagnostics and bench `$display` output. Every Icarus run, on both paths, now
gets `vvp -i` (unbuffered stdout), and a cocotb run also gets
`PYTHONUNBUFFERED=1` in the simulator's environment unless `request.env` or
the caller's own environment already sets that variable. Neither needs an
external tool such as `stdbuf`, or anything from the caller. The cost is a
write call per print, which only a bench printing a very large volume will
notice.

Other writers can still leave a line open in front of a diagnostic: `$write`,
`print(end="")`, or a helper process the testbench starts, whose `print` writes
its text and newline separately. Such a process can also write while the SDF is
annotated. Icarus writes the `SDF ...: <file>:<line>:` head, the `VPI error:`
head and the `port1` line in one call each, so the gate reads `klt`'s own diagnostics from that head
(from the last one, if a line holds several). `klt` adds no output of its own
to the transcript, so a bench's `pass_marker`/`fail_marker` text is not split
by an annotation that reports nothing.

The well-formed rule above stays as a guard against a line corrupted some
other way. It does not by itself make a split line safe to ignore: a failure
Icarus reports per SDF entry arrives in volume, but a single `VPI error:`
rejection has no sibling, which is why the lines are kept whole at the source.

The reported `timingcheck` count does not depend on the transcript (issue
#10257): `count` is the number of `TIMINGCHECK` sections in the files
`$sdf_annotate` reads (see the class table below), and the transcript's own
warning count only raises it.

**Known limitation, inherited from Icarus**: no `$setuphold`-driven `X`
propagation on a violated flop — it models delays only, so this path is
*less* pessimistic than a commercial gate-level sim. Set
`options.sdf.timing_checks: true` (next paragraph) to *report* setup, hold,
recovery, removal and width violations instead of only seeing one as a
*functional* failure the testbench catches. Slack numbers remain OpenSTA's
job ([`klt place-and-route`](place-and-route.md)'s `spef_sta`).

**Timing checks: `options.sdf.timing_checks` (issue #10915).** Icarus drops
every `TIMINGCHECK` section (the `timingcheck` class above) and answers a
cell model's own `$setup`/`$hold` with `Timing checks are not supported.`,
so by default an annotated run says nothing about the SDF's timing checks.
With the opt-in on, the verb reads the same `TIMINGCHECK` entries from the
files `$sdf_annotate` reads, writes one Verilog monitor per check into a
further elaboration root (`klt_sdf_timing_checks.v`, compiled beside the
bench on both the cocotb and the Verilog-bench path), and after the run
reports what they saw. The monitors measure events using the elaborated
design's existing simulation precision.

The monitor root is elaborated ahead of the `$sdf_annotate` shim. Icarus 13.0
reads every annotated `INTERCONNECT` delay in the time unit of the last
elaboration root, and before issue #11859 this root came last with a 100 s
unit, so a `timing_checks: true` run simulated net delays below half an SDF
time unit as zero (and larger ones as multiples of 100 s). Re-run any verdict
recorded with the option on. The same holds for an extra `-s` root passed in
`options.build_args`: it is compiled after the shim, so give it the SDF's
`TIMESCALE` unit.

```json
"options": { "sdf": { "file": "gcd_route.sdf", "timing_checks": true } }
```

```json
"sdf": {
  "file": {"path": "gcd_route.sdf", "scope": "repo", "sha256": "sha256:…"},
  "corner": "typ",
  "entries": "all",
  "annotated": true,
  "partial": true,
  "dropped": { "timingcheck": { "count": 708, "reason": "…" } },
  "timescale": "1ns",
  "time_unit": "1ns",
  "timing_checks": {
    "declared": 708,
    "evaluated": 640,
    "violation_count": 1,
    "violations": [
      { "check": "HOLD", "instance": "u2", "pins": ["posedge D", "posedge CLK"],
        "violation": "hold", "limit_ns": 0.5, "observed_ns": 0.4,
        "time_ns": 15.4, "seed": null, "test": "tb_gcd" }
    ],
    "violations_truncated": false,
    "unevaluated": {
      "events_never_seen": { "count": 68, "checks": [ { "check": "HOLD", "instance": "u3", "pins": ["posedge D", "posedge CLK"] } ], "truncated": true }
    },
    "log": {"path": ".klt/functional-verification/klt_sdf_timing_checks.log", "scope": "repo", "sha256": "sha256:…"}
  }
}
```

- `declared` is the number of `TIMINGCHECK` entries in the annotated files
  (a `SETUPHOLD` is one entry); `evaluated` the number whose events actually
  met during the run, so `violation_count: 0` with `evaluated: 0` never reads
  as a clean run. Every declared check is either evaluated or listed under
  `unevaluated`, grouped by reason: `unsupported_check` (`PERIOD`, `SKEW`,
  `BIDIRECTSKEW`, `NOCHANGE`, an unknown kind), `unsupported_form` (a
  `COND` condition, an `edge [01 0x]` list, a negative limit that defines no
  window (below), a `min max` width pair, an empty limit member — each entry's
  `detail` says which), `unresolved` (an instance path or pin the netlist
  does not declare; Icarus would fail the whole build on the reference), and
  `events_never_seen`. Each group carries `count`, up to 50 `checks`, and
  `truncated`.
- A violation names the entry (`check`, `instance`, `pins` as the SDF spells
  them), the sub-check that failed (`violation`: `setup`, `hold`,
  `recovery`, `removal` or `width`), the `options.sdf.corner` limit and the
  observed separation in ns, the simulation `time_ns`, the `seed` of the
  run (`null` unless `options.initial_state` ran several) and the `test` it
  fell in. On cocotb, the simulator time is matched to the test's recorded
  start and stop times in that run. The bench name is used for Verilog
  benches and for times outside the recorded cocotb test intervals.
  `violations` lists the first 50 (`violations_truncated`);
  `violation_count` is the total.
- **Any violation fails the run (`status: "fail"`, exit 3) even when every
  test passed**: `tests` gains one failed `sdf_timing_checks` entry with the
  count and the first violations, and the counts follow. The bench's own
  entries are unchanged.
- Recovery and removal are measured on the edge the entry's first port
  names, normally the asynchronous pin's **release**: recovery bounds a
  release before the clock edge, removal a release after it. A `RECREM`
  bounds that one edge from both sides, so asserting the pin is not
  constrained. A port with no edge keyword is measured on both edges.
- **Negative limits (issue #11858).** A setup/hold pair forbids a data change
  strictly inside `(edge - setup, edge + hold)`; recovery/removal likewise.
  With one limit negative that window lies wholly before or after the clock
  edge. Setup `0.50` with hold `-0.20` forbids `(edge - 0.50, edge - 0.20)`: a
  change at `edge - 0.30` violates and one at `edge - 0.10` is legal. Setup
  `-0.20` with hold `0.50` forbids `(edge + 0.20, edge + 0.50)`. Both
  endpoints are legal.
  - The two limits come from one `SETUPHOLD` / `RECREM` entry, or from `SETUP`
    and `HOLD` (`RECOVERY` and `REMOVAL`) entries on the same instance, ports
    and edges, compared as the signals they resolve to (`D[0]` and `D[00]` are
    one bit). Separate entries are then monitored together — both count as
    evaluated, and neither is checked alone. Where any of these entries is
    negative, the later of two entries for the same check is in force, and the
    earlier one is listed as unevaluated, saying it was overridden.
  - A violation is reported once, under the **positive** limit: `violation` is
    `setup` / `recovery` for a window before the edge (`observed_ns` is the
    time from the change to the edge) and `hold` / `removal` for a window
    after it (the time from the edge to the change); `limit_ns` is that
    positive limit. With separate entries, `check` names the entry holding it.
  - These stay unevaluated (`unsupported_form`): a negative limit with no
    readable paired limit; a pair with `setup + hold <= 0` (or
    `recovery + removal <= 0`), which forbids nothing — a non-negative entry
    of such a separate pair is still checked alone; and a negative `WIDTH`
    limit. The sign is the one at `options.sdf.corner`; it and the pair's sum
    are taken from the limits as written, before rounding to femtoseconds.
- Limits are taken at the selected corner and converted from the SDF's
  `TIMESCALE`, so a `1ps` file over `ns` models reads correctly. The
  monitors compare in femtoseconds against the annotated pins — they see the
  interconnect-delayed signal a flop really samples — and treat an event at
  the clock edge as a zero separation.
- `dropped.timingcheck` still counts what Icarus itself dropped, and the
  annotation is unchanged. With the option off no monitor is written and
  the report is byte-identical to before.

This is **simulation monitoring of the paths a bench exercised**: a check
whose pins never toggle is unevaluated, not met, and a violation found here
is real where one *not* found is no evidence of timing closure — that
remains static timing analysis ([`klt sta`](sta.md), [`klt
place-and-route`](place-and-route.md)'s `spef_sta`). The monitors add one
`always` block pair per check to the build, so a large post-route SDF
compiles for longer; the log is kept beside the other artifacts for detail
beyond the listed entries.

**An escaped instance name containing a hierarchy divider is renamed before
annotation, and reported** (issue #2897, following #1890). The moment RTL
uses a `generate` block to instantiate an array of sub-modules and the
backend flattens that hierarchy into one module (Yosys `flatten`, and
OpenROAD's post-route `write_verilog`/`write_sdf` both do this), every leaf
cell becomes an escaped Verilog identifier whose *name* contains a literal
`.` — `\g[0].sub.u1` in the netlist, `g\[0\]\.sub\.u1` in the SDF.
Icarus 13.0 cannot use that name, confirmed live against raw
`iverilog -gspecify -ginterconnect` + `vvp`:

- in an `INTERCONNECT` endpoint, `$sdf_annotate`'s path splitter tokenizes
  on the escaped `.` without honoring the backslash, walks a nonexistent
  scope, and calls `vpi_scan` on the resulting `NULL` handle — crashing
  `vvp` outright (`ERROR: NULL handle passed to vpi_scan.`, an
  assertion-failure `SIGABRT`, exit 134);
- in a `CELL`'s `(INSTANCE ...)`, it fails with `SDF ERROR: Cannot find
  g[0] in scope ...`.

Neither depends on the SDF's `(DIVIDER ...)` header: rewriting the header to
`(DIVIDER /)` and only the unescaped separators to `/` still aborts `vvp`
identically, because Icarus splits on an escaped `.` whatever the declared
divider is (an escaped `/` is only a problem under `(DIVIDER /)`; under
`(DIVIDER .)` it annotates normally and is left alone). What works is
removing the shape: `klt` renames each such instance to a plain identifier
(every character outside `[A-Za-z0-9_]` becomes `_`, so `g[0].sub.u1` →
`g_0__sub_u1`, with a `_klt<n>` suffix if that name is already in use)
consistently in a build-dir copy of the SDF (`klt_sdf_renamed.sdf`) and of
every request source that declares it (`klt_sdf_renamed_sources/<n>/`). The
caller's own SDF and netlist are never modified, `environment.sdf.file`
still names the caller's SDF (as its envelope, #5784), and each rename is reported in the additive
`environment.sdf.renamed` list as `{"from": "g[0].sub.u1", "to":
"g_0__sub_u1"}` — use it to map waveform scopes and simulator messages back
to the original names. Only the SDF-named instances are renamed (an escaped
*net* the SDF never names keeps its name). A design without this shape is
byte-identical to before: nothing is copied and `renamed` is absent.

One residual shape is still **rejected up front** (exit 1, before any build
artifact is written) instead of reaching that crash: an `INTERCONNECT`
endpoint whose *pin or bare top-level port* — the endpoint's final
component — is an escaped identifier containing a `.` or the file's own
divider. `klt` never renames a pin or port (the testbench addresses
top-level ports by name), so rename that port to a plain identifier in the
netlist and SDF yourself if you hit it. An escaped identifier with no
embedded divider (e.g. an escaped bracket alone, `g\[0]`) is unaffected
and resolves normally; a `COND`-only cell declared by one is carried by the
conditional-path wrapper in place, under that name (issue #11653, see
"An escaped instance name is carried in place" under the wrapper).

**An `INTERCONNECT` endpoint naming an instance the netlist does not have is
rejected up front** (issue #3740). Icarus 13.0 aborts `vvp` the same way
(`ERROR: NULL handle passed to vpi_scan.`, `Assertion 0 failed`, return code
-6) for any `<instance><DIVIDER><pin>` endpoint whose `<instance>` is not in
the DUT's scope — on either side of the entry, for scalar or bus ports and
for both `DIVIDER` characters. The usual producers are the design name used
as a port prefix (`top/a` instead of a bare `a`) and an SDF generated from a
different netlist than the one being simulated. `klt` checks the top cell's
`INTERCONNECT` endpoints against the top module's instance list before
launching `vvp` and fails with a `FunctionalVerificationError` naming the SDF
line and endpoint. Supported: top-level ports as bare names, and instance
pins as `<instance><DIVIDER><pin>` with `<instance>` declared in the top
module. A bare unknown name (no divider) is not an abort — Icarus reports it
as `Could not find handles for both ports!`, which the diagnostic gate
already surfaces. The check is skipped when the top module's instance list
cannot be derived (ANSI header, RTL top) and does not inspect hierarchy
below a top-level instance.

**A `CELL` scoped to an instance the netlist does not have is rejected up
front** (issue #5002). The same `vvp` abort (`NULL handle passed to
vpi_scan.`, return code -6, at the start of the first test) occurs when a
`CELL` that carries `INTERCONNECT` entries is spelled `(INSTANCE <name>)` and
`<name>` is not an instance of the annotation scope — most often the design's
own root cell written as `(INSTANCE top)` instead of an empty `(INSTANCE)`.
Reproduced on a flat netlist with `(DIVIDER /)`, scalar and bus top-level
ports and entirely resolvable endpoints: `(INSTANCE)` annotates and passes,
`(INSTANCE top)` aborts. `klt` fails before launching `vvp` with a
`FunctionalVerificationError` naming the SDF line and instance. Supported:
the root cell as an empty `(INSTANCE)`, and sub-instance cells whose first
path component is an instance of the scope's module. Same skip conditions as
the endpoint check above.

**A non-zero `INTERCONNECT` across one bit of an internal bus is rejected up
front** (issue #11977). Icarus 13.0 applies no delay between two instance pins
on such a net: it compiles and runs the test, then reports each entry as
`Could not find intermodpath!`, so the run cannot produce a report. `klt`
refuses before the build and names each arc and the shared bit (the first
five). Any non-zero delay member counts, whatever `options.sdf.corner`
selects. The refusal's `error.sdf.dropped` still counts the zero-delay
entries on internal-bus nets
(`zero_delay_internal_bus_net_interconnect`). **Workaround:** in the simulated
netlist, connect every pin on that bit to a scalar wire. The SDF names pins, so
it needs no change. When only scalar pins read the wire,
`assign <bus>[<bit>] = <wire>;` keeps the bus driven for anything else that
needs it. A vector input fed by a concatenation needs the fuller rewrite below.

The shared-bit refusal applies when both endpoints are
`<instance><DIVIDER><pin>` pins of the top cell whose nets, after `assign`
aliases, are the same bit of an internal vector wider than one bit. Scalar nets (including an escaped scalar literally
named `\nb[2] `), one-bit vectors, port bits and endpoints the netlist parse
cannot resolve are not refused here, and neither is a netlist outside the
gate-level grammar (ANSI header, behavioral RTL). The same is true when the
netlist module (or a module on the `options.sdf.scope` path) has no single
unconditional definition: defined more than once, or with an `` `ifdef `` /
`` `ifndef `` around or inside it. Any of those that Icarus cannot annotate
still fails on the post-run diagnostic gate.

**A bus bit inside a concatenated vector input** (issue #12252). Icarus 13.0
also fails to annotate a bus bit that shares a port concatenation with a scalar
wire, so rewriting one bit is not enough. Move all operands from that bus in the
concatenation together (and any other bus bit in it), and connect the receiving
port to the scalar wires directly:

```verilog
// Fails on d0.Y -> k.a[0]: nb[0] sits beside the scalar s.
wire [1:0] nb; wire s;
drv d1(.A(in), .Y(s));
drv d0(.A(in), .Y(nb[0]));
vec k(.a({s, nb[0]}));

// Both arcs are delivered, with the same SDF.
wire [1:0] nb; wire s, s0;
drv d1(.A(in), .Y(s));
drv d0(.A(in), .Y(s0));
vec k(.a({s, s0}));
drv nb0(.A(s0), .Y(nb[0]));  // only if something else still reads nb[0]
```

Here `drv` stands for a buffer cell. Use a separate scalar wire for each
operand and a single concatenated input reading those wires. The mixed
bus/scalar example above still fails on the post-run diagnostic gate.

**Silent timing errors at a concatenated input** (issue #12254). Icarus 13.0
can complete annotation without a diagnostic for the following connections.

| Receiving port wiring | What can happen |
| --- | --- |
| A continuous `assign` also reads a scalar operand of the concatenation, as in `assign nb[0] = s0;` or `assign o = s0;` | The receiving bit switches without its delay. |
| The operands are individual bits of one internal bus, as in `.a({nb[1], nb[0]})` | A delay lands on another bit. The whole-bus `.a(nb)` and part-select `.a(nb[1:0])` deliver the delays in this example. |
| Two concatenated vector inputs read the same scalar wire | Delays for both ports can accumulate on one reader. |

For a root-cell `INTERCONNECT` with any non-zero delay member targeting an
affected bit, `klt` refuses the run before the build and names the arcs.
The check matches the concatenation to the receiving input's declared bit
order. It requires readable gate-level connections, an unambiguous cell
definition with a literal input range, and matching port and connection
widths. Entries with zero delay at every corner follow the usual annotation path.

**A zero-delay `INTERCONNECT` onto an `assign`-aliased top-level port bit is
dropped before annotation, and counted** (issue #2285). A P&R backend drives
a constant output through a tie cell plus a Verilog `assign` alias rather
than a structural port connection — the standard shape for every
constant-driven output pin in a post-route netlist:

```verilog
sky130_fd_sc_hd__conb_1 const_drive_0 (.LO(net0));
assign uio_oe[0] = net0;               // an alias, not `.pin(port)`
```

```
(INTERCONNECT const_drive_0.LO uio_oe[0] (0.000:0.000:0.000))
```

Icarus 13.0 cannot insert an intermodpath across that `assign` join, so each
such entry costs one `SDF ERROR: <file>:<line>: Could not find
intermodpath!` — which, under the transcript gate above, made a real
post-route SDF unable to pass at all even though every failing entry was
`(0.000:0.000:0.000)` and therefore modelled no delay. Rewriting the
endpoint through the netlist's own alias map does **not** fix it (verified
live: the rewritten entry names the very net its own source pin drives and
fails with a different diagnostic, `Could not find handles for both
ports!`), so `klt` instead **removes** the entry from the SDF text it hands
`$sdf_annotate` and reports the count as a `dropped` class beside
`timingcheck`:

```json
"dropped": {
  "zero_delay_alias_port_interconnect": { "count": 12, "reason": "..." }
}
```

The exemption is bounded by the entry's **delay value**, not by the
diagnostic text — which is what keeps it from ever masking a real annotation
failure:

- An entry is dropped only when *every* `min:typ:max` member of *every*
  rvalue it carries is zero, so dropping it cannot change simulated timing at
  any corner, not just the one `options.sdf.corner` selected.
- When the right-hand side of a scalar output assignment is a net name on its
  own, as in `assign cell_alias_o = n_cell;`, klt refuses any nonzero
  `INTERCONNECT` **before the simulator build** (#12642). The net can be
  an input or the output of a cell, including a tie cell. The same applies if
  the output is written as `\cell_alias_o ` or `{cell_alias_o}`. The error
  names the SDF source, destination and assignment.
- For a bit-select or a concatenation driving a scalar output, klt leaves
  nonzero delays in the SDF. Icarus 13.0 can apply them to `assign y = ib[1];`
  for a two-bit input `ib`, and to `assign y = b[1];` for a fully driven
  two-bit internal wire `b`. It cannot apply them to `assign y = {i};` for a
  scalar input `i`. If Icarus reports that it could not apply a delay, klt
  fails the run.
- All-zero arcs onto a scalar output driven by any of these assignments count
  toward `zero_delay_alias_port_interconnect` with either ANSI or non-ANSI
  declarations.
- When an output is connected by separate bit assignments such as
  `assign y[0] = b0;`, an arc with any nonzero rise, fall, min, typ or max
  value is first rewritten to the annotatable whole-vector spelling (see the
  next paragraph, #7534) whenever klt can prove the rewrite equivalent; the
  shapes it cannot prove equivalent are still rejected before the simulator
  build. The error identifies the driver and the destination bit. This
  applies to ANSI and non-ANSI headers. Direct cell-to-port connections and a
  whole-vector assignment such as `assign y = {b1,b0};` retain their output
  delays (#6937).
- Only `INTERCONNECT` entries are eligible; an `IOPATH` or any other delay
  entry is never dropped, however its endpoints are spelled.

The gate-level alias parser inspects the module selected by
`options.sdf.scope`, defaulting to `hdl_toplevel`. An alias in a wrapping
bench leaves a same-named direct connection in the scoped DUT intact. The
parser accepts Yosys-style declarations in the module body and simple ANSI
declarations in the header, such as `output wire [1:0] y`. Klt keeps the
original arcs when it cannot establish the connectivity.

Klt does not rewrite scalar assignments. For a one-bit net, Icarus 13.0
can annotate the single-element concatenation `assign cell_alias_o = {n_cell};`.
With that spelling, `(INTERCONNECT u_cell.Y cell_alias_o (5:5:5))` delays
both edges by 5 ps at a 1 ps SDF timescale. Direct cell-to-port connections
also retain their delays.

The normalized copy is written as a build artifact,
`.klt/functional-verification/klt_sdf_alias_dropped.sdf`, and is what the
generated `$sdf_annotate` shim names; `environment.sdf.file` still reports
the caller's own SDF path, unchanged, as its `{path, scope, sha256}`
envelope (#5784).

**Separately assigned output bits with nonzero arcs are rewritten to the
whole-vector concat in a build-dir copy, and disclosed** (issue #7534). The
per-bit spelling above is exactly what a P&R netlist writer emits
(`wire b0, b1; assign y[0] = b0; assign y[1] = b1;`), and #6937's own
verified corrections show the equivalent whole-vector
`assign y = {b1,b0};` annotates those arcs fully under Icarus 13.0. When
the SDF carries at least one nonzero `INTERCONNECT` onto a bit of such a
port, klt therefore hands the simulator a build-dir copy of the netlist
(`.klt/functional-verification/klt_sdf_output_concat_sources/<n>/<file>`)
with those assigns replaced by the one concat assign (MSB first, bit order
from the declared `[N:0]` range) and reports it as an additive
`environment.sdf.output_assign_rewritten` list of `{port, bits, file}`
entries — the file as its `{path, scope, sha256}` envelope. The caller's
netlist and SDF stay byte-identical, no `dropped` class is recorded and
`partial` stays `false`: no timing is discarded, only respelled. The
rewrite fires only for a port klt can prove equivalent — every bit `0..N`
of a plain `[N:0]` range assigned exactly once, each right-hand side a
bare scalar identifier (an escaped identifier — `\sub.block_any`, the
spelling a flattening netlist writer emits for every hierarchical net
name — is the same scalar and qualifies, keeping its terminating space in
the concat: `assign y = {\sub.b1 ,\sub.b0 };`), and no other statement in
the module driving or reading any bit (an instance port connection
`.x(y[i])` counts as a driver). Everything else — a bit not assigned,
assigned twice, or cell-driven, a non-identifier right-hand side, a range
other than `[N:0]`, a top module not found — keeps the typed pre-build
refusal above.
An all-zero run is untouched: the rewrite applies only to a port with at
least one nonzero arc onto one of its bits, so the
`zero_delay_alias_port_interconnect` drop and `partial: true` behaviour of
#2285 is byte-identical to before.

**A zero-delay `INTERCONNECT` onto a physical-only instance is dropped before
annotation, and counted** (issue #2363). A router inserts an antenna-effect
diode on a pin whose net violates the antenna rules; the diode is a
*physical-only* cell — its Verilog model has no `specify` block and no output
pin. The diode appears in the post-route netlist and SDF with no cell timing
of its own:

```verilog
sky130_fd_sc_hd__diode_2 ANTENNA_diode_0 (.DIODE(ui_in[0]));
```

```
(INTERCONNECT ui_in[0] ANTENNA_diode_0.DIODE (0.000:0.000:0.000))
```

That entry is shape (b) of the bit-selected-port `INTERCONNECT` failure
(issue #1619 — a bit-selected top-level port as the entry's *source*), so
neither the `klt_sdf_safe.sdf`/`klt_sdf_deferred_bus_ports.sdf` split nor the
alias-map normalization above resolves the rejection of a non-survivor
(`SDF ERROR: <file>:<line>: Could not find intermodpath!`). Icarus 13.0 was
measured live with one-variable-per-case controls in issue #5705: the
deciding variable is the port bit's net's **physical fanout**, not the
`INTERCONNECT` entry count — `$sdf_annotate` creates at most **one**
interconnect modpath per bit-selected top-level port net, for the
destination of the **last-declared instance on that net**, and rejects
every other load's entry. A bus-port net whose only load is the diode's
annotates cleanly (fanout 1), but a real router inserts one diode per
violating pin, so a multi-load input bit collects several and the
non-survivors fail. (An earlier revision of this paragraph read the
precondition as needing **more than one** entry; that holds for this
fixture by declaration order — a lone entry on a fanout-above-1 net fails
too when it targets a non-last-declared instance.) `klt`
**removes** those entries from the SDF text it hands `$sdf_annotate` and
reports the count as its own `dropped` class, distinct from the alias-port
one:

```json
"dropped": {
  "zero_delay_physical_only_interconnect": { "count": 4, "reason": "..." }
}
```

The justification is that the destination is a physical-only cell — no
`specify` block, no output pin, so no timing content and no logic that
observes the pin (the entry can still be the #5705 cap's annotated survivor
when its instance is the net's last-declared load; the drop does not rest on
"no modpath exists") — and the exemption carries
the same **delay-value** bound as the alias-port class above:

- An entry is dropped only when *every* `min:typ:max` member of *every*
  rvalue it carries is zero. An entry with a non-zero delay at any corner
  stays in the SDF. If it targets a non-survivor, the run still fails with
  exit 1 (before the build when the netlist shows it; see below).
- The destination must be a *physical-only* instance. An entry onto an
  ordinary `specify`-bearing standard cell — the general shape (b) case,
  which on a fanout-above-1 port-bit net fails whenever it is not the
  last-declared instance's entry (issue #5705) — is **not** covered by
  this exemption and still fails the run loudly; that
  remains an open Icarus limitation, not something this drop papers over
  (see the pre-build refusal below).
- Only `INTERCONNECT` entries are eligible, and only entries whose *source*
  is a bit-selected top-level input port (the one shape this failure was
  observed on).

"Physical-only" is decided **structurally**, from the elaborated Verilog the
run already compiles — the instance's cell type is read out of
`hdl_toplevel`'s own module (the same non-ANSI gate-level parse the alias map
uses) and its model is classified by whether it declares a `specify` block or
any `output`/`inout` pin. It is never a cell-name pattern such as
`*_diode_*`: that would couple to one PDK's naming convention and would
mis-classify a `specify`-bearing cell that merely has "diode" in its name.
Every ambiguity resolves toward *not* dropping — a model that is not among
`request.sources`, a top module the gate-level parser cannot read, or any
timing-capable declaration in the model — so a design where this cannot be
decided behaves exactly as it did before this normalization existed.

The normalized copy is written as a build artifact,
`.klt/functional-verification/klt_sdf_physical_only_dropped.sdf`;
`environment.sdf.file` still reports the caller's own SDF path, unchanged,
as its `{path, scope, sha256}` envelope (#5784).

**A non-zero delay that a fanned-out input bus bit cannot take is refused
before the build** (issue #11990). After the drops above, `klt` reads the
instance connections of the SDF's root module and refuses the run (exit 1)
when a non-zero `INTERCONNECT` runs from a bit of a top-level input bus to
`<instance>.<pin>` and a **later-declared instance** is connected to the same
bit. Icarus 13.0 gives the bit's only interconnect modpath to the later load,
so that entry can never annotate, in any SDF order. The message names each
port bit and sink (`in_bus[0] → sub/inst_a.B`), and `error.sdf.dropped`
carries the accounting of the earlier drops. "Non-zero" means any
`min:typ:max` member, whatever the selected corner. Fanout is counted in the
netlist, not in SDF entries. To fix it, insert a buffer on that bit so every
load is driven by the buffer's output pin, then regenerate the SDF.

The check refuses only what the netlist proves. An entry onto the
last-declared instance, or on a bit with one load, runs. The following are
left to the post-run diagnostic gate, which still fails any entry Icarus
rejects: two pins of the last-declared instance on one bit (the cell model
decides which one annotates), loads reached through an `assign` alias, a
concatenation or a whole-bus connection, a sink deeper than
`<instance>.<pin>`, and a netlist outside the gate-level parser's grammar
(for example one carrying `(* ... *)` attributes, `#(...)` parameters or
`` `ifdef``).

**By default, an `IOPATH` onto an `ifnone` edge-sensitive-only arc is dropped before
annotation, counted, and its arcs named** (issue #2885). The gf180mcu
standard-cell models give every non-unate arc — XOR/XNOR inputs, the MUX
select, the half-adder sum — *only* `ifnone` edge-sensitive module paths:

```verilog
ifnone
 (posedge A1 => (Z:A1)) = (1.0,1.0);
ifnone
 (negedge A1 => (Z:A1)) = (1.0,1.0);
```

Icarus does not support `ifnone` on an edge-sensitive path: it prints
`sorry: ifnone with an edge-sensitive path is not supported.` at elaboration
and **discards the path**, so the elaborated cell has no `A1 -> Z` modpath at
all. OpenSTA's `write_sdf` writes that arc as two unqualified entries per
input pin (one per unateness sense), and each one fails with `SDF ERROR:
<file>:<line>: Unable to match ModPath A1 -> Z in <instance>` — so before
this normalization *every* gf180mcu netlist containing such a cell failed the
diagnostic gate. Verified live against Icarus 13.0: rewriting the entry to an
edge-qualified `(IOPATH (posedge A1) Z ...)` fails identically (there is no
modpath of either edge left to match), so no SDF spelling — including one
emitted by `klt place-and-route` itself — can annotate these arcs. `klt`
**removes** those entries and reports them as their own `dropped` class,
whose `arcs` list names every affected cell arc:

```json
"dropped": {
  "iopath_ifnone_edge_modpath": {
    "count": 62,
    "reason": "...",
    "arcs": [
      { "celltype": "gf180mcu_fd_sc_mcu7t5v0__mux2_2", "from": "S", "to": "Z" },
      { "celltype": "gf180mcu_fd_sc_mcu7t5v0__xor2_1", "from": "A1", "to": "Z" }
    ]
  }
}
```

Removing the entries cannot change simulated timing relative to annotating
them — the target modpath does not exist — but the listed arcs simulate with
**no module-path delay at all** (Icarus discarded the model's placeholder
delay along with the path), so their characterised cell delay is not
represented in the run. That is why the arcs are named rather than only
counted. Simply removing `ifnone` from the model would let the last SDF
entry time both unateness senses. The optional bound below explicitly
chooses one delay for each output transition across those senses.

The exemption is decided from the run's own cell models, never from the
diagnostic text, and every ambiguity resolves toward *not* dropping:

- Only a bare `(IOPATH ...)` entry is eligible; a `COND`-wrapped entry is left
  alone.
- The entry's `CELLTYPE` model must be among `request.sources`.
- The arc must have at least one `ifnone` edge-sensitive path **and no other
  path Icarus keeps** — a plain, `if (...)`-conditional, or non-`ifnone`
  edge-sensitive path for the same arc elaborates and annotates normally (the
  gf180mcu MUX data inputs, `xor3`/`xnor3`, and the scan flops all carry such
  paths and are untouched).
- A cell whose `specify` block has a path statement the scan cannot parse is
  never dropped from.

An `IOPATH` onto any other arc — a misnamed pin, a stale SDF — is left in
place and still fails the run with exit 1. The pass never reads the SDF when
no source mentions `ifnone` (every sky130 design). The normalized copy is
written as a build artifact,
`.klt/functional-verification/klt_sdf_ifnone_edge_modpath_dropped.sdf`;
`environment.sdf.file` still reports the caller's own SDF path, unchanged,
as its `{path, scope, sha256}` envelope (#5784).

**Duplicate cell delays and `options.sdf.bound_iopaths` (issue #12090).**
Icarus silently applies repeated unconditional `ABSOLUTE IOPATH` entries
on a plain model path in file order. For example, if one `CELL` contains
`(IOPATH A Z (5.0) (6.0))` followed by `(IOPATH A Z (2.0) (3.0))`,
the simulated rise and fall delays are 2 and 3 SDF units. The default run
reports this as `environment.sdf.dropped.iopath_overwritten` and sets
`partial: true`. It compares numeric values at the selected corner for
the same transition and pin pair within that `CELL`. Identical repeats,
entries in separate instances and separate edge-sensitive paths receive
no such record.

This request times the arc at a bound.

```json
{
  "options": { "sdf": { "file": "route.sdf", "corner": "typ", "bound_iopaths": true } }
}
```

For each transition, the run selects the requested corner member of each
entry, then takes their **minimum** for `min` or **maximum** for `typ` and
`max`. The example above gives 5 and 6 at `typ`, in either file order.
Readable `COND` expressions over scalar input ports and `CONDELSE` entries
participate in the same bound. The resulting unconditional path applies
in every state and on both input edges.

The pass combines `ABSOLUTE` entries within a uniquely targeted `CELL`.
It reads plain paths and matching scalar `ifnone` edge pairs in a single
parseable `specify` block.
For a pair such as the XOR example above, a build copy of the model
replaces the two paths with `(A1 => Z) = 0;`. The bound supplies the delay
at each annotated instance. An instance without an entry keeps the zero
placeholder. A single delay supplies both rise and fall. For different-length
lists with every value present, the pass compares corresponding transitions
in Icarus module-path order. An empty operand in a mixed layout, a missing
selected corner member, an unreadable path, a wildcard or repeated instance,
or a mismatched pin keeps the existing annotation, drop and refusal rules. A model edit must be safe for
every instance using that arc. Models with includes stay in place to
preserve header lookup.

With the option enabled, `environment.sdf.bound_iopaths` gives `bound`
(`"min"` or `"max"`), `merged_arcs` and `rewritten_arcs`. The sorted
`{celltype, from, to}` lists name multi-entry SDF merges and model edits,
respectively. Empty lists mean no change of that kind. Each bounded
`CELL` arc contributes once to `dropped.iopath_bounded`, including a single
conditional entry made unconditional. This sets `partial: true` because
one bound represents the arc's state and edge dependence. Ordinary signoff
item 7 grants annotation credit to a passing run. A citation with
`require_sdf_delay_complete: true` rejects either new dropped class.

**A per-bit `IOPATH` onto a whole-vector bus output is dropped before
annotation, counted, and its arcs named** (issue #2958). OpenSTA's `write_sdf`
writes a hard macro's bus output one bit at a time
(`IOPATH A_CLK A_DOUT[0] ...`), but vendor macro models usually declare a
single whole-vector module path:

```verilog
output [3:0] A_DOUT;
specify
  (A_CLK *> A_DOUT) = (1.0,1.0);
endspecify
```

Icarus registers no per-bit modpath for that, so the unescaped entry is an
`SDF ERROR ... Invalid/malformed IOPATH` syntax error and the escaped spelling
(`A_DOUT\[0\]`) fails `Unable to match ModPath` (both verified live against
Icarus 13.0); no SDF spelling can annotate it. `klt` **removes** those entries
and reports them as their own `dropped` class, which — like
`iopath_ifnone_edge_modpath` — also lists every affected arc, the bus named
without its bit-select:

```json
"dropped": {
  "iopath_bus_bit_modpath": {
    "count": 32,
    "reason": "...",
    "arcs": [
      { "celltype": "sram_macro", "from": "A_CLK", "to": "A_DOUT" }
    ]
  }
}
```

The listed arcs simulate with the model's own module-path delay rather than
the SDF's per-bit delay, so their characterised delay is not represented in
the run; that is why the arcs are named. Rewriting the entry to the
whole-vector spelling was rejected (it would give the whole bus one bit's
delay). The drop is decided from the run's own cell models and is fail-safe:

- Only a bare `(IOPATH ...)` entry is eligible; a `COND`-wrapped entry is left
  alone.
- The `CELLTYPE` model must be among `request.sources`, declare the
  destination as a bus (`output [3:0] A_DOUT`), and reach it only through
  whole-vector module paths, one of which is the entry's own input → bus arc.
- An output with any bit-indexed module path, a scalar port, or a `specify`
  block with a path the scan cannot parse is never dropped from; those entries
  still fail the run loudly.

The pass never reads the SDF when no source declares a bus output alongside a
`specify` block. It is not applied under `options.sdf.entries: "interconnect"`
(every `IOPATH` is already dropped). The normalized copy is written to
`.klt/functional-verification/klt_sdf_bus_bit_modpath_dropped.sdf`.

**An instance whose `COND` arcs have no unconditional twin is carried by a
`specify` wrapper (issue #11246).** OpenSTA's `write_sdf` gives a cell whose
every path on an arc is state-dependent — the public ASAP7
`XOR2xp5_ASAP7_75t_R`, whose model declares `if (~B)`/`if (B)` on `A => Y` and
`if (~A)`/`if (A)` on `B => Y` — only `COND`-wrapped `IOPATH` entries for that
arc at some corners, so the #9513 refusal (above) stopped the run. By default folding
conditional delays into one unconditional delay is refused (`r33-q15`: it
changes simulated timing). Instead klt *carries* them: in a build-dir copy of
the netlist the instance is retyped to a generated module with the cell's
own ports, one inner instance of the unmodified cell model, and one `if`
module path per `COND` entry holding that entry's own delays —

```verilog
module klt_cond_wrap_XOR2xp5_ASAP7_75t_R_u (output Y, input A, input B);
  timeunit 1ns;
  timeprecision 1ps;
  XOR2xp5_ASAP7_75t_R klt_cond_inner (.Y(Y), .A(A), .B(B));
  specify
    if (~B) (A => Y) = (0.030:0.032:0.034, 0.026:0.027:0.028);
    // ... one line per COND entry, in the SDF's order
  endspecify
endmodule
```

— which Icarus does apply (verified live on Icarus 13.0 against the real
ASAP7 model: per-state rise and fall delays, per `min`/`typ`/`max` corner,
since `iverilog -T` selects the `min:typ:max` member of a Verilog path delay
exactly as it does an SDF one). The instance keeps its name, so
`INTERCONNECT` entries onto and from it still land, and the wrapper's ports
carry the cell's own names. The wrapped instance's `COND` entries are removed
from the annotation copy of the SDF (`.klt/functional-verification/klt_sdf_cond_wrapper.sdf`,
whose `CELLTYPE` for the instance names the wrapper), so nothing is left for
the simulator to discard: `environment.sdf.cond_path_wrappers` lists what was
carried — one `{instance, celltype, wrapper, arcs, netlist, file}` entry per
wrapped instance, `arcs` one `{from, to, paths}` per SDF arc with `paths`
counting the conditional paths carried on it, `netlist` the build-dir copy of
the netlist (`.klt/functional-verification/klt_sdf_cond_wrapper_sources/<n>/<file>`)
and `file` the wrapper module file (`.klt/functional-verification/klt_sdf_cond_wrappers.v`),
both as `{path, scope, sha256}` envelopes. No `dropped` class is recorded for a
carried entry and `partial` stays `false`: the state-dependent delays are in
the run, not discarded. The request's netlist and SDF are untouched; only the
build copies change.

The wrapper declares the SDF's `TIMESCALE` unit as its `timeunit` and a
`timeprecision` a thousand times finer — or finer still, down to `1fs`, when
an operand needs it — so a carried delay is the SDF's value exactly whatever
the cell model's own `timescale` — the
"1000× off" failure of issue #7983 cannot recur for a carried arc, and VVP's
clock may run finer than the models' own precision (an ASAP7 `1ns/10ps` model
would round a directly annotated 22 ps to 20 ps; a carried 22 ps stays 22 ps).
The simulation tick is the finest precision anywhere in the design, so one
`1fs` operand makes `vvp`'s tick 1 fs for the whole run.
No `` `timescale `` directive is written, so the unit of the sources compiled
after the wrapper file (the annotation shim, whose unit `INTERCONNECT` delays
land in) is unchanged. When every SDF delay entry was carried,
`environment.sdf.time_unit` is that unit.

The rewrite is exact or absent. An instance is wrapped only when:

- the effective Icarus language generation, including any overrides in
  `options.build_args`, can be established and supports the SystemVerilog
  `timeunit` and `timeprecision` declarations;
- `options.build_args` does not turn `specify` off with `-gno-specify`: the
  wrapper carries its delays in `specify` paths, so they would be left out of
  the compile;
- its `CELL` holds a delay-bearing `COND` entry on an arc with no
  delay-bearing unconditional twin (a cell the refusal would stop), every
  delay-bearing `IOPATH` in it is `COND`-wrapped, and every delay clause is
  `ABSOLUTE` (an `IOPATH` with no delay operands beside them is fine: the
  `iopath_empty_delay` pass still removes it);
- each entry names its two ports plainly (no edge qualifier, no bit-select)
  with one delay operand, or a rise and a fall one, each a number or a full
  `min:typ:max` triple (no empty member), none negative or finer than `1fs`,
  under a `COND` — never a
  `CONDELSE` — whose condition uses the scalar grammar a model's `if` uses:
  the cell's scalar input ports, `1'b0`/`1'b1`, `~`/`!`, `&`/`&&`, `|`/`||`,
  `^`, `==`/`!=`/`===`/`!==` and parentheses;
- `request.sources` declares the `CELLTYPE` as exactly one module whose ports
  are all scalar `input`/`output` with plain names, whose `specify` block klt
  can read in full, and on each SDF arc every model path is a level-sensitive
  `if` path with a zero delay of its own, matched one to one with an SDF
  entry whose condition is equivalent — `COND ~B` with `if (~B)`,
  `COND B==1'b1` with `if (B)`, `COND ~A&B` with `if ((~A & B))`, never
  `COND B` with `if (~B)`. Equivalence is four-state: the two must agree when
  an input is `x` or `z` too, so `COND B!==1'b1` does not match `if (~B)`,
  nor `COND B===1'b1` `if (B)`, and each equality is written into the wrapper
  as the SDF spells it — a model path with no matching entry would run that state at
  the model's own delay, and a model delay of its own would be added to the
  wrapper's;
- exactly one `CELL` block names the instance (IEEE 1497 allows several, but
  retyping the instance would leave the other blocks' `CELLTYPE` naming a
  module it no longer is);
- the `INSTANCE` is a direct instance name — a plain identifier, or one
  escaped identifier the SDF spells with `\` escapes (`u_blk\/_1_`,
  `q_reg\[0\]`, `u\$1`: the shape a flattened netlist gives a leaf cell, which
  Icarus resolves as it does a plain name, issue #11653) but never a
  hierarchical path (no unescaped divider) — declared once as a plain single
  instance (`CELL u (...)`, not an instance array, a multi-instance
  statement or a parameterized one) at the top level of a flat structural
  scope module, which is itself the DUT (instantiated by nobody in the
  sources, or once by a Verilog bench) or a module instantiated exactly once;
- that scope module is provably elaborated once, since rewriting it reaches
  every elaboration: it and each module above it is instantiated by at most
  one plain instance statement outside any generate construct (no instance
  list or array, no parent that is itself instantiated twice), and nothing
  hides an instantiation from that count — no `` `include `` in
  `request.sources`, no `` `define `` naming one of those modules, and no
  `options.build_args` entry that adds Verilog (`-y`, `-l`, `-c`, `-f`, or a
  source file).

Every other shape — a nested `(INSTANCE sub.u)`, an `INCREMENT` clause, a bus
bit, a mixed `CELL` with an unconditional `IOPATH` beside a twinless arc, a
model with an `ifnone` or edge-sensitive or unconditional path on the arc —
is left exactly as before: the #9513 refusal fires, and its message now ends
with the instances the wrapper did not apply to and why
(`error.sdf.cond_wrapper_uncovered` carries the same `{instance, celltype,
reason}` records). The explicit `bound_iopaths` approximation runs before
this check. By default, previously accepted runs,
including twinned conditional arcs, follow the existing wrapper rules. The wrapper pass reads nothing
but the SDF until it finds such a cell, and writes nothing when it finds
none. A build-dir copy (this one, and those of the #2897 rename and the #7534
rewrite) keeps the `options.source_defines` of the source it replaces.

**An escaped instance name is carried in place** (issue #11653). A flattened
netlist declares a leaf cell by an escaped identifier — `\u_blk/_1_`,
`\q_reg[0]`, or the simple `u$1` — and `write_sdf` spells it with `\`
escapes: `u_blk\/_1_`, `q_reg\[0\]`, `u\$1`. The #2897 rename (above) covers
only an escaped `.`; these shapes are left alone because Icarus resolves them
like a plain name (verified live on Icarus 13.0, with `INTERCONNECT` entries
onto and from the instance landing too), so the wrapper carries them as
declared: only the module-type token is rewritten, the instance keeps its name
(so `options.initial_state` and every hierarchical reference still reach it),
nothing is added to `renamed`, and `cond_path_wrappers[].instance` is the
SDF's own spelling. The wrapper module's name folds the Verilog name to plain
characters — `klt_cond_wrap_cellx_u_blk__1_` for `u_blk\/_1_` — and two
instances whose names fold alike are not both wrapped. An `INSTANCE` with an
unescaped divider (`sub.u`) is a hierarchical path, not an escaped identifier,
and is refused as before.

**Reading a run that fails on *every* test case.** The most common shape of a
real annotated failure is not a subtly different result on one test — it is
every test failing identically, often with the design's outputs reading a
constant zero, while the byte-identical run with `options.sdf` omitted passes.
That looks like a broken annotation and is usually not one: a design clocked
faster than its own annotated critical path never advances out of reset, so
every output register holds its reset value and every case reads the same
thing, whereas a zero-delay run cannot fail for timing at *any* clock period
(so its passing says nothing about whether the design meets that clock).
**A failure that survives a relaxed clock has a different cause — see step 0
(issue #11859).** Before suspecting the engine, check these things, in order:

0. **Does the report carry `environment.sdf.input_race`?** Then the bench
   changed a data input after a clock edge at its port but before the
   annotated clock tree delivered that edge to some flip-flops, whose data
   pins also changed in that window. A flip-flop that samples a new input
   value there does so one cycle early, and no clock period fixes that. Drive
   the inputs later and run again — see "Driving inputs on an annotated
   netlist" below.
1. **`environment.sdf.dropped`** — if it is `{}` (or only `timingcheck`,
   `zero_delay_alias_port_interconnect` and
   `zero_delay_physical_only_interconnect` and
   `zero_delay_bus_port_source_interconnect` and
   `zero_delay_internal_bus_net_interconnect`, none of which can change a
   delay), every delay applied and no annotation failed. An
   `iopath_ifnone_edge_modpath` class means the arcs it lists ran with no
   module-path delay. An `iopath_cond_expression` or `iopath_cond_unsupported`
   class means the run omits the SDF's state-dependent delays for the listed
   arcs; each listed arc still carries the unconditional `IOPATH` delay of the
   same `CELL`, because a conditional arc with none is refused before the
   build instead (issue #9513, see the class table). A `cond_path_wrappers` list means those
   instances' twinless `COND` entries were carried by a generated wrapper
   instead (issue #11246): their state-dependent delays are in the run and
   nothing of theirs is in `dropped`. Under `entries:
   "interconnect"` the `iopath_interconnect_only` class also means the cell
   arcs ran with the models' own `specify` delays, or with none, as
   `model_path_delays_in_force` says (issue #11383, below); with
   `interconnect_delays.non_zero` and `.unclassified` both `0` the run applied
   no net delay. A genuinely failed
   annotation exits 1 with the offending transcript line. `klt signoff`
   does not grade this distinction by default — item 7 takes
   `annotated: true` alone — but an evidence entry that sets
   `"require_sdf_delay_complete": true` grades `unmet`/`check_failed`
   unless `dropped` holds only the five zero-delay classes, so the rule can
   be a gate instead of something to check by hand
   ([`signoff.md`](signoff.md#digital-flow-evidence-klt-sta-and-klt-functional-verification)).
2. **The testbench's own clock period against the design's post-route timing**
   — [`klt place-and-route`](place-and-route.md)'s `spef_sta.worst_slack_ns`
   and `setup_violation_count` for the same design. A testbench clocked at or
   near a period the design misses will fail everywhere once real delay is
   modelled, by design.
3. **Re-run at a slower testbench clock.** If it passes there on the same SDF,
   the annotation was never the problem. If it is *still dead* at a 10×
   relaxed clock on a design whose STA closes, the cause is not a path that is
   too slow: check how the bench drives its inputs (step 0).

This was reproduced end to end on a real sky130 post-route design (issue
#1854) — see
[`docs/design/sdf-annotate-feasibility-spike.md`](../design/sdf-annotate-feasibility-spike.md)
§3.8 for the isolation table, the clock-period sweep, and why the "any
`$sdf_annotate` call breaks Icarus's fallback" reading of it is wrong. Issue
#2364 later bounded that reproduction's scope — it was a *timing-violating*
design (−2.05 ns worst slack). On a *timing-clean* one (+5.48 ns slack) the
same constant-zero shape appeared under any `IOPATH`-bearing SDF at every
clock period; §3.8's 2026-09-23 addendum attributed that to the cell models,
and its 2026-12-29 addendum corrects it: the bench was racing the annotated
clock tree.

On the routed GF180 design in issue #6991, full SDF at both min and typ
passed 3/21 tests with the bench's 10 ns clock. Interconnect-only passed
21/21. The first missed bit-counter capture had negative setup slack at
10 ns and positive hold slack. With the same full SDF at 100 ns, all 21
tests passed. For a specify-enabled control without SDF, list the PDK's
timing-model sources explicitly. A plain `request.pdk` run without SDF
selects the `FUNCTIONAL` branch. [Pin traces, controls and reproduction](../design/sdf-annotate-feasibility-spike.md#gf180-bit-counter-capture-at-10-ns)

**Driving inputs on an annotated netlist: `environment.sdf.input_race`
(issue #11859).** A routed netlist has a clock tree. With its `IOPATH` delays
annotated, a flip-flop is clocked later than the clock port by the tree's
insertion delay. cocotb's usual idiom changes inputs *on* the port's rising
edge:

```python
await RisingEdge(dut.clk)
dut.start.value = 1  # before the annotated clock reaches any flop
```

An input with a shorter path to a flip-flop than the insertion delay is then
sampled at this edge instead of the next one. In real silicon terms the
external driver violates the input hold time. The unannotated run passes (it
has no insertion delay), STA can be clean (it does not check an input that has
no `set_input_delay`), and no clock period helps. On the routed sky130 `gcd`
this was measured on (0.29 ns insertion delay), one early sample of `start`
made `result` read 0 on every case.

**What a flow that needs cell delays can expect:** `entries: "all"` simulates
correctly, with `IOPATH` and `INTERCONNECT` delays applied, when the bench
changes inputs after the clock has reached every flip-flop (and early enough
to settle before the next edge). Driving on the inactive edge is the simple
way:

```python
await FallingEdge(dut.clk)
dut.start.value = 1
```

The same applies to `reset` release and to a Verilog bench. Outputs change
later than the port edge by the insertion delay plus clock-to-output, so
sample them after that, for example on the falling edge too.

`klt` watches for the race on every annotated run and reports it only when it
happens:

```json
"input_race": {
  "monitored": 50,
  "count": 1,
  "pins": [
    { "instance": "_753_", "data_pin": "D", "clock_pin": "CLK", "clock_port": "clk" }
  ],
  "pins_truncated": false,
  "reason": "A data input changed after a clock edge at its port, and ..."
}
```

- `monitored` counts the data/clock pin pairs watched; `count` how many of
  them raced at least once; `pins` lists the first 50 by SDF instance name.
- It is evidence about the stimulus and does not change `status`, the exit
  code or what `klt signoff` credits.
- **Presence does not rule out a timing problem.** Inputs are not traced to
  pins: any data input that changed after the port edge arms every watched
  pin, so a long path that legitimately settles between the port edge and the
  flip-flop's own edge is listed too. Fix the drive edge and run again before
  reading anything else into a failure.
- **Absence is not proof.** Only pins named by a `SETUP`, `HOLD` or
  `SETUPHOLD` entry, whose clock pin traces through `INTERCONNECT` and
  single-input `IOPATH` entries to a top-level port, are watched. An SDF
  without `TIMINGCHECK` or `INTERCONNECT` entries watches nothing, and so do
  a multiplexed clock and a conditional check. A pin whose asynchronous
  set/reset is asserted is not counted.

**Net-delay back-annotation only: `options.sdf.entries: "interconnect"`
(issue #2364).** To back-annotate the post-layout net delays without the cell
delays, select the `interconnect` entry population:

```json
"options": { "sdf": { "file": "gcd_route.sdf", "corner": "min",
                      "entries": "interconnect" } }
```

Omitted (or `"all"`) annotates every delay entry the SDF carries,
byte-identical to before this field existed. `"interconnect"` removes every
non-`INTERCONNECT` delay entry from the SDF text before annotation — on a
real `write_sdf` output, the `IOPATH` population — and reports the count as
its own `dropped` class:

```json
"dropped": {
  "iopath_interconnect_only": { "count": 1043, "reason": "..." }
}
```

Unlike the two zero-delay `INTERCONNECT` exemptions above, this drop is
*requested* rather than derived from an Icarus limitation, so it is not
bounded by a delay value: it sets aside real module-path delay because the
caller asked for net delays only. `environment.sdf.entries` echoes the
selected population (`"all"`/`"interconnect"`), so a stored report is
self-describing about which delay population its verdict was measured
against. The mode still requires non-`FUNCTIONAL` cell models (the
`FUNCTIONAL`-define rejection is unchanged) and still fails loudly on any
diagnostic the drop did not cause; the filtered copy is written as a build
artifact, `.klt/functional-verification/klt_sdf_interconnect_only.sdf`,
while `environment.sdf.file` keeps naming the caller's own SDF (as its
envelope, #5784).

**The models' own path delays stay in force** (issue #11383). Dropping every
`IOPATH` leaves nothing to override the delays a cell library's Verilog models
carry in their own `specify` blocks, and those placeholders are not zero
everywhere: sky130's arcs are `(0:0:0,0:0:0)`, but the gf180mcu timing models
give every arc `(A1 => Z) = (1.0,1.0);` and declare no `` `timescale ``, so an
interconnect-only run on that library simulates one compile-default unit of
delay per cell arc — 2 ns through two buffers. The report states it:

```json
"model_path_delays_in_force": true
```

`true` means the compile kept `specify` path delays, whether or not the ones in
your models are zero; `false` means `options.build_args` turned them off; the
field is `null` under `entries: "all"`. `klt` does not turn them off itself,
because `iverilog` can only do so for the whole compile, which would also
change the timing of logic outside the annotation scope (a testbench's clock
path, say). When nothing outside your cell models relies on `specify` delays,
ask for it:

```json
"options": { "build_args": ["-gno-specify"],
             "sdf": { "file": "gcd_route.sdf", "entries": "interconnect" } }
```

Then no `specify` path adds a delay anywhere in the compile, and the
`INTERCONNECT` entries are the whole of the SDF timing. Under `entries: "all"`
an SDF containing only net delays still applies them. A retained `IOPATH`
that needs a `specify` path fails to match, and a `COND`-only arc that needs
a wrapper is refused. `-ginterconnect` keeps
`$sdf_annotate` and those net delays in force, and Icarus still copies the
delayed timing-check signals that flip-flop models read (the `$setuphold`
`D_delayed`/`CLK_delayed` arguments), so those models keep capturing (measured
on Icarus 13.0 with the sky130 and gf180mcu flip-flops). Delays written outside
`specify` blocks (`assign #1`, gate delays) are ordinary Verilog and still
apply.

**How many net delays carried a delay** (issue #11383). `klt
place-and-route`'s `post_route_spef` pass models every net as one lumped
capacitance every load pin reaches through zero ohms, so its `write_sdf`
output can carry an `INTERCONNECT` population whose every `min:typ:max`
triplet is zero — 700 of 700 on the reporter's block — and `entries:
"interconnect"` on such a file annotates no delay at all while
`annotated: true`. Both verbs now say so. `environment.sdf.interconnect_delays`
is reported on every annotated run, over the files `$sdf_annotate` reads,
counted before the simulation starts:

```json
"interconnect_delays": { "total": 700, "non_zero": 0, "unclassified": 0 }
```

`total` is the number of `INTERCONNECT` entries in those files — after the
zero-delay drops above removed theirs, and summed over the #1619 split —
and `non_zero` how many of them carry a non-zero delay. An entry is
non-zero when **any** member of **any** of its `min:typ:max` triplets is
non-zero, whatever corner this run selected: `0 of N` therefore means the
population is timing-empty at every corner, not merely at the requested
one, and an entry such as `(0.000:0.200:0.400)` counts as non-zero even
under `corner: "min"`. A value list that carries no number at all
annotates nothing and is zero by the same rule. `unclassified` counts the
entries that are not two port names followed by readable value lists; they
are in `total` and not in `non_zero`, and are not known to be zero. The whole
object is `null` if a file could not be read. With `entries:
"interconnect"`, `non_zero: 0` and `unclassified: 0` mean the run simulated no
net delay, whatever `annotated: true` says.
[`klt place-and-route`](place-and-route.md)'s `spef_sta` reports the same
object as `sdf_interconnect_delays` for the SDF it wrote, so an all-zero
population is visible before the simulation is launched.

An annotated run is identifiable from the JSON alone: `environment.sdf` is
`null` on an ordinary run and an object on an annotated one.

**`annotated: true` alone does not mean "every class in the SDF applied"**
(issue #1102). The exempted `TIMINGCHECK` class above is the normal case on
Icarus — every real `write_sdf` output emits `TIMINGCHECK` sections, and
Icarus drops every one of them, so `$setup`/`$hold`/`$width` checks that run
during the regression use the cell library's own Verilog placeholder timing,
not the characterised limits in the SDF, even though `annotated: true`.
`environment.sdf.partial` and `environment.sdf.dropped` make that
machine-readable instead of requiring a transcript hand-count:

```json
"sdf": {
  "file": {"path": "gcd_route.sdf", "scope": "repo", "sha256": "sha256:…"},
  "corner": "typ",
  "entries": "all",
  "annotated": true,
  "partial": true,
  "dropped": {
    "timingcheck": {
      "count": 708,
      "reason": "Icarus Verilog implements SDF delay annotation (IOPATH/INTERCONNECT) but not SDF TIMINGCHECK -- every TIMINGCHECK section in the SDF is dropped, so $setup/$hold/$width checks run against the cell library's own placeholder timing, not the characterised limits in the SDF"
    }
  },
  "timescale": "1ns",
  "time_unit": "1ns"
}
```

`partial` is `false` and `dropped` is `{}` when the SDF carries no
`TIMINGCHECK` section, the transcript scan finds no other counted diagnostic
and normalization removes no delay entries. These values describe the SDF's
own timing checks, observed diagnostics and deliberate pre-annotation
drops, not proof that every delay and timing check applied.
Both keys are additive, alongside the existing `file`/`corner`/`annotated`;
`entries` (issue #2364) is additive the same way, echoing the request's
entry population — `"all"` or `"interconnect"` — so a stored report is
self-describing about which delay population its verdict was measured
against.

`timescale` and `time_unit` (issue #7983, additive) record what the
pre-build time-unit check established: the SDF file's own `TIMESCALE` unit,
and the HDL unit Icarus uses for the retained delays, which the
check found to be the same length of time. `time_unit` is `null` when the
SDF carries no delay entry. See "SDF back-annotation" for the refusal and
for how a module's unit is read.

With `options.sdf.timing_checks: true` the same object also carries a
`timing_checks` block (issue #10915, see "Timing checks" above). A run whose
bench raced the annotated clock tree also carries `input_race` (issue #11859,
additive and absent otherwise; see "Driving inputs on an annotated netlist"
above).

The first five `dropped` classes (`timingcheck` and the
four zero-delay `INTERCONNECT` classes) cannot change a simulated delay.
`iopath_interconnect_only` records the requested net-delay-only mode.
The other classes describe SDF module-path delay detail omitted from the run.

| Class | Source | Meaning |
|---|---|---|
| `timingcheck` | SDF text (issue #10257; a transcript count before, issue #1102) | Icarus implements SDF delays but not SDF `TIMINGCHECK`; every `TIMINGCHECK` section in the SDF was dropped by the simulator. `count` is the number of `TIMINGCHECK` sections in the files `$sdf_annotate` reads: one section counts once however many `SETUP`/`HOLD`/`WIDTH` checks it holds, because Icarus warns once per section. The count comes from those files and not from the captured transcript, so it is the same whatever the absolute project and run paths are and however many seeds ran. The transcripts' own warning count only raises it. |
| `zero_delay_alias_port_interconnect` | SDF-text normalization (issue #2285) | klt removed an `INTERCONNECT` onto a scalar output or separately assigned output bit driven through an `assign` alias. The entry carried zero delay at every corner. |
| `zero_delay_physical_only_interconnect` | SDF-text normalization (issue #2363) | An `INTERCONNECT` entry from a bit-selected top-level input port onto a physical-only instance was removed before annotation. Icarus can annotate only the last-declared load on the port bit's net. Zero delay at every corner makes the removal timing-neutral even when the physical-only instance is that load. |
| `zero_delay_bus_port_source_interconnect` | SDF-text normalization (issue #2984) | klt removed an all-zero `INTERCONNECT` from a bit-selected top-level **input** port (`ui_in[3] u1.A`) because Icarus can fail to insert an intermodpath from such a source (`Could not find intermodpath!`). Earlier alias-port and physical-only drops keep their own counts. This pass leaves nonzero entries in place. |
| `zero_delay_internal_bus_net_interconnect` | SDF-text normalization (issue #6075) | An `INTERCONNECT` entry running across a bit-select of an **internal** wire — both endpoints ordinary instance pins whose parsed netlist connections resolve to the same bit-select of a wire that is not a top-level port — carrying zero delay at every corner, was removed before annotation. Measured live on Icarus 13.0: Icarus inserts **no** intermodpath for *every* entry on such a net (0-of-N at any fanout, unlike a port bit's last-declared-survivor rule), and the entry text is byte-identical to an entry on a scalar net that annotates cleanly, so the decision is made from the same gate-level parse the run already compiles, not from the SDF text. A non-zero entry on the identical net is never dropped: the run is refused before the build (issue #11977, above). |
| `iopath_interconnect_only` | Requested mode (issue #2364) | The request selected `options.sdf.entries: "interconnect"`, so every non-`INTERCONNECT` delay entry — on a real `write_sdf` output, the `IOPATH` module-path delays — was removed before annotation and counted here. Only ever present on a run that selected the mode. The cell models' own `specify` delays then apply unless `options.build_args` carries `-gno-specify`; see `model_path_delays_in_force` (issue #11383). |
| `iopath_overwritten` | SDF and model inspection (issue #12090) | Earlier unconditional delays for the same plain path were overwritten at the selected corner. `count` is the number of affected `CELL` arcs. `arcs` lists the distinct cell types and pin pairs. |
| `iopath_bounded` | Requested approximation (issue #12090) | Each affected `CELL` arc contributes one to `count`. `arcs` names every arc represented by a per-transition bound. See `bound_iopaths` for the selected bound, merged arcs and rewritten paths. |
| `iopath_ifnone_edge_modpath` | SDF-text normalization (issue #2885) | An `IOPATH` entry onto a cell arc whose only module paths in the cell's own Verilog model are `ifnone` + edge-sensitive (gf180mcu XOR/XNOR/MUX-select/half-adder-sum arcs) was removed before annotation, because Icarus discards those paths at elaboration and no `IOPATH` can match them. Carries an additional `arcs` list — `{celltype, from, to}` per distinct dropped arc, sorted — naming every arc that ran with no module-path delay. |
| `iopath_bus_bit_modpath` | SDF-text normalization (issue #2958) | A bit-selected `IOPATH` entry (`IOPATH A_CLK A_DOUT[0]`) onto a bus output that the cell's own Verilog model reaches only through a whole-vector module path (a hard macro's `(A_CLK *> A_DOUT)`) was removed before annotation, because Icarus registers no per-bit modpath. Carries an additional `arcs` list — `{celltype, from, to}` per distinct dropped arc (`to` is the bus, bit-select dropped), sorted. |
| `iopath_cond_expression` | SDF-text normalization (issue #5296) | `count` is the number of `COND`-wrapped `IOPATH` entries removed before annotation. The `reason` explains that Icarus's SDF parser rejects operator expressions such as `~D` with `Invalid/malformed COND`, which aborts annotation. `arcs` lists distinct `{celltype, from, to}` objects sorted by those fields. This pass keeps unconditional `IOPATH` entries and leaves the simple conditions such as `COND D` or `COND D==1'b1`, and `CONDELSE`, in place (counted as `iopath_cond_unsupported`, issue #9917). The run omits the state-dependent SDF delays from the removed entries. **Refusal (issue #9513, extended by #9917):** an arc is covered only when the same `CELL` (one instance) holds a bare, unconditional `IOPATH` with delay operands on the same `from`/`to`, compared with the edge qualifier and bit-select removed. If any delay-bearing conditional entry has no such twin, the arc would simulate at zero delay in a run reported as annotated, so the verb refuses before building (exit 1, the standard error envelope). `error.sdf.dropped` then carries, per conditional class, `count` (the twinless entries only), `reason` and `arcs` (only the twinless `{celltype, from, to}` arcs, sorted), beside the accounting of the earlier pre-annotation steps. A twin in another instance of the same cell type does not count, nor does one an earlier pass removed (`iopath_ifnone_edge_modpath`, `iopath_bus_bit_modpath`). A bare `IOPATH` with no delay operands is not a twin either (issue #9644): the `iopath_empty_delay` pass removes it too, so it supplies no delay, and an arc with no other bare entry is refused; a conditional entry with no delay operands is not refused for, since it carries none. Supplying an unconditional twin covers that arc. The explicit `bound_iopaths` approximation can also time a supported arc at one unconditional bound. One shape does not reach the refusal: an instance whose `CELL` holds only such twinless `COND` entries (and no unconditional `IOPATH` with delay operands) is carried by a generated conditional-path wrapper when that can be done exactly (issue #11246, see above) — its entries leave the annotation copy without a `dropped` class and are listed in `environment.sdf.cond_path_wrappers`; when it cannot, the refusal names the instance and why in its message and in `error.sdf.cond_wrapper_uncovered`. |
| `iopath_cond_unsupported` | Transcript scan under `vvp -sdf-warn` (issue #9917) | A `COND`-wrapped `IOPATH` whose condition Icarus's SDF parser accepts -- a bare signal (`COND D`) or a simple equality (`COND D==1'b1`) -- or a `CONDELSE` one, carrying delay operands. Icarus 13.0 applies none of them: its grammar frees the entry without annotating and prints `COND not supported.` / `CONDELSE not supported.` only when `vvp` is given `-sdf-warn`, which this verb passes after the compiled design whenever the SDF carries such an entry. The entry is left in the SDF; `count` is the number of such warnings in the first transcript, each entry once however many seeds ran (it replaces the count recorded from the SDF text, never adding to it), and `arcs` names the distinct `{celltype, from, to}` arcs sorted. Each listed arc still carries its unconditional twin's delay (an arc without one is refused, see `iopath_cond_expression`); only the state-dependent delay detail is not represented. A run without such an entry passes no `-sdf-warn` and never carries the class. A simple `COND` entry carried by a conditional-path wrapper (issue #11246) leaves the SDF before the run and is not counted here either — see `environment.sdf.cond_path_wrappers`. |
| `iopath_empty_delay` | SDF-text normalization (issue #7481) | OpenSTA's `write_sdf` can emit a sequential arc such as `(IOPATH CLK Q)` with no delay operands. Icarus rejects it. The annotation copy omits each such entry, `count` records the number removed, and `arcs` names the distinct cell types and port pairs. The run reports `partial: true`. These entries carried no delay value. Explicit zero delays and empty parentheses operands are preserved. An entry removed this way is not an unconditional twin for the `iopath_cond_expression` refusal (issue #9644): a `COND`-expression arc whose only bare `IOPATH` is one of these is refused before the build. |

New classes may be added; a consumer should treat `dropped` as an open map
keyed by class name, not as a fixed set of keys. `klt signoff`'s
`require_sdf_delay_complete` opt-in reads it that way: any class outside the
five zero-delay ones is refused, including one added later.

### Runtime of a large annotated run, and splitting it per test

These measurements (issue #10067, December 2026) come from one 32-vCPU
worker running klayout-tools 0.9.2 with Icarus 13.0, one process per run.
The runs used `options.sdf` with `entries: "interconnect"` and
`corner: "typ"`. The flat post-route netlist had ~123k cells (~21k flops and ~15k
clock inverters), and its `write_sdf` output contained ~303k `IOPATH` and
~310k `INTERCONNECT` entries.

| Stage | Wall-clock observed |
|---|---|
| `klt`'s own SDF passes (header normalisation, bus-port split, alias and physical-only drops, `interconnect`-only filter) | ~2 min |
| `iverilog -gspecify -ginterconnect` build | ~1 min |
| `vvp` load and elaboration | ~1.5 min |
| `$sdf_annotate` plus the simulation | a 200-clock cocotb test that applies no stimulus had **not returned after 20 min**; a 5,000-clock test of the same bench **not after 45 min** |
| The same netlist, cell models and bench without `options.sdf` | the 5,000-clock test in ~70 s |

The 20- and 45-minute figures are **lower bounds** on the combined
annotation and simulation time for the two unfinished runs. Icarus emits
no progress during annotation, so the transcript can go quiet after
elaboration. Nearly all of that time is `$sdf_annotate` resolving instance
names. klt estimates it before the build and warns when it is large, as the
rest of this section describes.

**Annotation time grows with the square of a flat netlist (issue #12559).**
On Icarus 13.0 the time `$sdf_annotate` takes is linear in the number of
`INTERCONNECT` entries for a given scope. For each entry it grows with the
number of sibling instances whose names sort before the instances the entry's
two endpoints name. A netlist the router wrote flat has every cell in one
scope, so a netlist twice the size has twice the entries and twice the
siblings: the time is roughly quadratic in the size of a flat netlist.

The cause is a linear search. For each instance name in an endpoint,
`get_port_handle` (`vpi/sys_sdf.c`, Icarus `v13_0`) calls
`vpi_handle_by_name`, and vvp's `find_name` (`vvp/vpi_priv.cc`) compares the
name with the objects of the scope one at a time until one matches. A scope's
child instances are searched in byte order of their names, the order the
compiler writes them in: capitals, then `_`, then lower case, with digits
compared as characters, so `u10` precedes `u9`. An instance that no SDF entry
names is compared all the same when its name sorts first.

*A post-route netlist.* Reported in issue #12559 and not repeated here:
klayout-tools 0.10.15, Icarus 13.0, cocotb 2.0.1, one simulator process on one
CPU, `entries: "interconnect"`, `corner: "typ"`. The netlist is one flat module
of about 131,000 cell instances. After klt's passes `$sdf_annotate` was given
287,443 `INTERCONNECT` entries in two files (284,544 and 2,899). The simulator
keeps the SDF open while it annotates, so its read offset
(`/proc/<pid>/fdinfo/<fd>`) measures progress. Sampled against the
simulator's CPU time:

| `INTERCONNECT` entries read, in order | CPU time per entry |
|---:|---:|
| 1 – 17,764 | 3.0 ms |
| 17,765 – 35,529 | 4.5 ms |
| 35,530 – 53,294 | 7.3 ms |
| 53,295 – 71,059 | 15.0 ms |
| 71,060 – 88,824 | 15.3 ms |
| 88,825 – 106,588 | 20.0 ms |
| 106,589 – 124,353 | 23.5 ms |
| 124,354 – 142,118 | 25.2 ms |
| 142,119 – 159,883 | 33.8 ms |
| 159,884 – 177,648 | 43.2 ms |

The run was stopped at its 3,600 s budget after 3,440 CPU-seconds of
annotation, with 177,648 of the first file's 284,544 entries read (62 %), the
second file not begun and no test clock simulated. Neither transcript held a
`VPI error`, an `SDF ERROR` or an `SDF WARNING`. A quadratic fit to the samples
puts the end of that file near 8,800 CPU-seconds (2.4 hours). That figure
extrapolates a rate that was still rising. It is not a measurement.

*A PDK-free reproducer.* `scripts/measure_sdf_annotate_scaling.py` writes a
flat chain of N buffers with escaped names, one `INTERCONNECT` entry per net,
and a bench that only calls `$sdf_annotate` and `$finish`. It reports the `vvp`
CPU time with the call minus the time without it. Measured on 2027-01-01 on a
shared 16-vCPU worker with Icarus 13.0, one `vvp` process at a time:

```bash
uv run python scripts/measure_sdf_annotate_scaling.py 5000 10000 20000 40000
```

| Instances | `INTERCONNECT` entries | Comparisons | Annotation CPU time | Per entry | Per comparison |
|---:|---:|---:|---:|---:|---:|
| 5,000 | 4,999 | 2.5e7 | 1.46 s | 0.29 ms | 58 ns |
| 10,000 | 9,999 | 1.0e8 | 6.46 s | 0.65 ms | 65 ns |
| 20,000 | 19,999 | 4.0e8 | 22.01 s | 1.10 ms | 55 ns |
| 40,000 | 39,999 | 1.6e9 | 99.65 s | 2.49 ms | 62 ns |

Doubling the netlist multiplies the annotation time by about four.
`Comparisons` is the count klt makes for the warning below: over every
endpoint, the place of its instance among the instances of its scope in byte
order.

The next table keeps the chain of 5,000 and its 4,999 entries, and adds 20,000
objects that no entry names (`--extra <kind> 20000`). It comes from a later
session on the same worker, which was less loaded:

| Added to the 5,000-instance chain | `--extra` | Annotation CPU time |
|---|---|---:|
| Nothing | | 1.15 s |
| Instances whose names sort before the chain's | `instances-before` | 10.90 s |
| Instances whose names sort after the chain's | `instances-after` | 1.22 s |
| Instances inside one child module | `child-instances` | 1.10 s |
| Nets driven by an `assign`, named to sort before the chain's | `nets-before` | 14.16 s |
| Nets driven by an `assign`, named to sort after the chain's | `nets-after` | 13.99 s |
| Wires that nothing drives | `undriven-nets` | 1.07 s |

In that session the chain of 10,000 took 4.42 s, and 2.19 s with every second
entry removed (`--entries 5000`). The rate per comparison moved between 45
and 65 ns with the load on the worker, so compare rows within one table. At
131,000 instances with 2,000 evenly spaced entries
(`131000 --entries 2000`) the annotation took 32.70 s for 2.6e8 comparisons,
125 ns each, on the worker at its busiest. The time per comparison rises with
the size of the scope, so a large netlist is slower than the square law
predicts from the small cases.

Nets are a mixed case. A net that a cell output drives costs nothing. The
first two rows differ by 2.0e8 comparisons and 9.75 s, 49 ns each, and at
that rate the chain's own 2.5e7 comparisons account for the whole of the
first row, which leaves no time for its 4,999 nets. A net that a continuous
assignment in the scope drives is compared on every lookup, wherever its
name sorts. vvp registers a net ahead of the scope's instances when it has
already read the net's driver, and after them otherwise (`vvp/words.cc`). A
wire that nothing drives is discarded by the compiler.

**The slow-annotation warning (issue #12559).** Before the build, klt counts
the comparisons for the files `$sdf_annotate` will read and the sources the
build compiles: for every `INTERCONNECT` endpoint and every instance name in
its path, the place of that instance among the instances of its scope. The
entries are the ones the report's `interconnect_delays` counts, in any keyword
case, spacing or commenting SDF allows. Above 1,000,000,000 comparisons klt
prints one line on stderr. This is the line for a flat chain of 32,000 cells:

```text
klt functional-verification: warning: options.sdf: Icarus Verilog will resolve the 31999 INTERCONNECT entries of this SDF with about 1.0e+09 instance-name comparisons, an estimated 51 s to 4 min of $sdf_annotate in each simulator process. It prints nothing meanwhile, and no test starts until it ends. The time grows with the number of instances in one scope: see 'Runtime of a large annotated run' in docs/cli/functional-verification.md
```

The two times are the count at 50 ns and at 250 ns per comparison. 50 ns is
near the rate of the small cases above, which ran at about 45 to 65 ns.
125 ns was measured at 131,000 instances, and the reported run needed at
least 165 ns in its slowest sample (43.2 ms for an entry whose two lookups
compare at most about 262,000 names). 250 ns is twice the largest rate
measured here: an allowance for longer names and larger cell models, not a
measurement. The bound is therefore about one to four minutes of annotation,
and the times are an order of magnitude. Entries spread evenly over a flat
scope of 131,000 instances cost 131,000 comparisons each, so 284,544 of them
come to 3.7e10, which the line gives as 31 min to 2.6 h.

klt prints the line once per build, when its own SDF passes end, under either
`--format` and for a cocotb or a Verilog bench alike. Other warnings of a
`--format json` run wait for the report. This one does not, because a caller
that stops the run during annotation gets no report. Standard output is
still one JSON document. A run that prints the line and then fails leaves it
on stderr ahead of the error envelope (see
[Error shape](../json-contract.md#error-shape)). The line is not in the
report.

The count leaves three things out:

- Nets driven by an `assign`, above. A routed netlist has few of them.
- Under `entries: "all"`, Icarus also looks up each `CELL`'s `INSTANCE` among
  the same siblings. For the chain of 10,000, an SDF of 10,000 cells with one
  `IOPATH` each (`--iopath-cells`) took 3.29 s to annotate, and 0.83 s for
  5,000, against 4.42 s for the 10,000-instance chain's `INTERCONNECT`
  entries in the same session. Read the estimate as a floor under `all`.
- A scope whose module klt cannot read as a gate-level netlist has no instance
  list. klt then counts nothing and prints nothing. An ANSI port header
  (`module top (input a, ...)`), one parameterized instance
  (`buf1 #(.W(2)) u1 (...)`), one instance array (`buf1 u [1:0] (...)`), one
  attribute (`(* keep *)`) or one compiler directive (`` `ifdef ``) in the
  module is enough for that.

The count follows the size of each scope, not of the design, so two changes
to the netlist shorten the annotation. A netlist written with its hierarchy
has fewer siblings per lookup: the instances inside a child module cost
nothing in the table above. Instances that no SDF entry names, such as fill,
tap and decap cells, are compared whenever their names sort first, and a name
in capitals sorts before every name that starts with `_` or a lower-case
letter. Writing the simulation netlist without them removes those
comparisons.

**All-zero entries are still annotated (issue #12559).** On the reported
netlist 140,585 of the 287,443 entries (49 %) are zero at every corner.
Removing them would halve the annotation work without changing how it scales.
klt removes only the four zero-delay classes above, which Icarus cannot
annotate, because an entry that adds no delay still decides the order of
events within a time step. Icarus inserts a path node on the net for every
annotated entry, whatever its value (`vpi_handle_multi` in
`vvp/vpi_priv.cc`). In a fixture of two flops clocked through unequal buffer
chains, the clock arcs are `(0.000:0.000:0.001)` and the data arc between the
flops is zero at every corner. At `-T typ`, where every one of those delays
is zero:

| SDF given to Icarus | Second flop after the first clock edge |
|---|---|
| All entries | `0`: it sampled the old value, a correct shift |
| The all-zero data arc removed | `1`: the new value raced through |
| No annotation | `0` |

`-gno-specify` does not change the result.
`tests/test_functional_verification_sdf_annotation_warning.py` repeats all of
it on Icarus. `interconnect_delays.total` therefore still counts every
all-zero entry outside those four classes, and an all-zero file still
reports `0 of N` with all N entries annotated.

Use `testbench.testcase` to select one `@cocotb.test()` per invocation. On
the pinned cocotb line (2.1), deselected tests are absent from the report.
Each simulator process loads the SDF and runs `$sdf_annotate` before its
first test. A per-test split therefore adds one annotation per additional
process. An invocation using `options.initial_state.seeds` starts one
process per seed.

### Limitation: `value_change` triggers on combinational outputs

Observed by a reporter on Icarus 13.0 (issue #2984; not independently
reproduced here): with module-path delays active (`options.sdf.entries:
"all"`), cocotb `value_change` triggers on **combinational** DUT outputs —
nets driven by annotated gates — did not fire, while the same triggers fire
in the unannotated run and on flop-driven outputs. If you measure output
latency from a testbench under SDF, prefer observing registered outputs, and
treat a `value_change` timeout on a combinational output as possibly this
limitation rather than a design fault.

## Run identity — **proposed v1 pilot, NOT yet emitted** (issue #2097)

> **This feature does not exist in the production verb yet.** The ratified
> v1 pilot ([issue #2097](https://github.com/2AMLogic/klayout-tools/issues/2097),
> Candidate A, operator-ratified 2026-09-22) delivers the *contract,
> reference fixtures and tests only*. The runner does not accept
> `options.evidence` and never emits `run_identity` today; documenting
> otherwise would misstate this tool. The full contract, hash recipe,
> closure rules and follow-up scoping live in
> [`docs/design/functional-verification-run-identity-v1.md`](../design/functional-verification-run-identity-v1.md);
> this section records the compatibility boundary.

The ratified design: a future **opt-in** `options.evidence` request object
(named `roots`; an explicit `files` inventory with roles such as
`rtl_include`, `testbench_helper`, `fixture`, `configuration`; and an
explicit `environment` name list) causes the runner to inventory the
ordered RTL sources, the resolved entry testbench, supplied SDF and
generated build inputs, hash a **versioned resolved manifest**
(`schema_version: 1`, domain-separated
`klt-functional-verification-input-v1` digest, canonical UTF-8 JSON
profile), and attach an additive `run_identity` block to the report.
Callers explicitly declare additional helper/header/fixture files; Python
imports are never guessed and include directories are never recursively
hashed (include *order* is recorded; include bytes come from the explicit
inventory).

Hard boundaries, ratified and permanent for v1:

- **Closure is always `partial`.** The manifest names what is *not*
  covered (uncollected Python/native imports, ambient environment/external
  reads, unbound tool-binary bytes, unobserved seed, unknown/dirty KLT
  build identity) instead of pretending coverage. A declared-mode
  `complete` claim is a contract violation, not an achievement.
- **No production dependency collector** — no import closure, no
  filesystem tracing.
- **No signoff-qualification change** — `klt signoff` behavior is
  untouched; consumer verification (caller-owned expected manifest, current
  input-root re-hash, output-integrity pins, explicit
  `allow_partial_inputs` acceptance, default *false*) is a separately
  scoped follow-up.
- A declared-only fixture passing is evidence about **that fixture**, not
  about arbitrary testbenches or complete closure.

Compatibility: requests without `options.evidence` keep today's exact
envelope — no new fields, no `schema_version` movement on this verb. See
[`docs/json-contract.md`](../json-contract.md)'s
"Functional-verification run identity" section for the additive-field
analysis.

## Mutation testing: `--mutations`

```
klt functional-verification <request> --mutations <proposals> [--base-dir <dir>] [--format text|json]
```

Coverage measures what a testbench *executed*, not what it would *notice
broken* — "all tests pass, coverage 95%" is exactly the verdict a weak
testbench paired with a correct design produces, and also the verdict a weak
testbench paired with a buggy design produces. `--mutations` closes that gap:
it applies a set of hand- or agent-authored single-point RTL mutations, one
at a time, to an isolated build+test of the same design, and reports how many
the testbench actually caught. Whoever authors the `<proposals>` document
should read
[docs/guides/rtl-mutation-testing.md](../guides/rtl-mutation-testing.md)
first (issue #1593) — the proposer-side companion to
[`docs/guides/digital-review/`](../guides/digital-review/README.md)'s
reviewer-side guides. This is
[docs/design/mutation-testing-spike.md](../design/mutation-testing-spike.md)'s
own contract (issue #1592), ported from
[`boldaxolotl/booley`](https://github.com/boldaxolotl/booley)'s (Apache-2.0)
byte-exact mutation seam
(`src/klayout_tools/_vendor/mutation_variants.py`) — no HDL parsing anywhere
in this path; a proposal is a byte-exact source slice and its replacement,
validated against the pristine source, never inferred from Verilog structure.

**`<request>` is reused unchanged.** The exact same request document already
used for an ordinary pass/fail run — see "Request" below — is the request
used for a mutation run. No new field is added to that schema; `--mutations`
is purely additive at the CLI-flag layer. `testbench.plusargs` (issue #6906)
applies to the baseline **and every variant**: a DUT that needs `+lut=` to
run at all could not pass the baseline-must-pass gate otherwise, so the
entries are forwarded to each isolated per-mutant build+test exactly as to
the baseline.

**`options.coverage` and `options.sdf` cannot currently be combined with
`--mutations`** — both are exit 1. Coverage-per-mutant multiplies an
already-per-invocation-fixed Verilator cost by `N+1` (see "Engines" above)
in a way that has not been measured yet; `options.sdf` swaps in a generated
wrapper module as the elaboration root (see "SDF back-annotation" above)
that this path's isolated per-mutant build does not replicate, so running it
would silently produce a mutant build that diverges from the baseline's own.
Neither is designed yet — see
[docs/design/mutation-testing-spike.md](../design/mutation-testing-spike.md),
"Open questions".

### The baseline-must-pass gate

Before any proposal runs, `--mutations` runs `<request>` exactly as an
ordinary (non-mutation) invocation would. **If that baseline itself reports
`status: "fail"`, the whole run aborts with exit 1 before touching any
proposal.** Comparing mutant behavior against an already-broken baseline
cannot distinguish "the mutation broke it" from "it was already broken", so
a `mutation_score` computed there would be meaningless, not merely
incomplete.

### The `<proposals>` document

A second, separate file — `scope` plus `proposals[]`, booley's own
byte-exact shape:

```json
{
  "schema": "klt.functional_verification.mutation_proposals/1",
  "scope": ["modexp.v"],
  "proposals": [
    {
      "index": 1,
      "category": "boundary",
      "file": "modexp.v",
      "line": 75,
      "original_code": "mm_sum >= mm_m2",
      "mutated_code": "mm_sum > mm_m2",
      "detectability_argument": "Skips the first modular subtraction exactly when the pre-reduction sum equals 2*mod, leaving the partial product unreduced by one modulus."
    }
  ]
}
```

**All validation errors are reported in one run** (issue #5679). Missing or
mistyped fields on every `proposals[]` entry, a bad `scope`, a duplicate or
non-positive `index` and a `scope` entry absent from `request.sources` are
collected and raised together as one exit-1 error (each message's text is the
same as when it was raised alone; several are joined with `; `). The
scope-subset message also lists the `request.sources` strings actually
available. `klt functional-verification --help` prints a complete example
document; the same doc ships in the wheel as
`klayout_tools/data/cli/functional-verification.md`, and `--help` prints the
path that resolves on your install.

| Field | Type | Description |
| --- | --- | --- |
| `schema` | string | Contract identifier + major version, matching this repo's request-side convention. Not validated. |
| `scope` | array\<string\> | Every RTL source file a proposal is allowed to name. **Must be a subset of `<request>.sources`** (the exact same strings `request.sources` uses) — a whole-document error (exit 1) if not, checked *before* the baseline ever runs. May be empty only alongside an empty `proposals[]`. |
| `proposals[].index` | integer | 1-based, unique, positive. A duplicate or non-positive index is a whole-document error (exit 1), before any build runs — the same "fail the whole request, don't run half a plan" posture `options.sdf` validation already takes. |
| `proposals[].category` | string | Free-text label (e.g. `operator_change`, `boundary`, `constant`, `polarity`, `bit_select`, `fsm_next_state`) or any caller-chosen value — echoed back in the response, never validated against a fixed enum. |
| `proposals[].file` | string | Must be a member of `scope`. A proposal naming a file outside `scope` is `status: "rejected"` for **that one proposal only** — not a whole-document failure, the same "one bad entry doesn't poison the batch" posture `klt drc`'s per-violation reporting already takes. |
| `proposals[].line` | integer | 1-based line `original_code` must anchor on. |
| `proposals[].original_code` | string | The **exact** byte-for-byte source slice being replaced — not a pattern, not trimmed/normalized. Must occur **exactly once** on the declared `line`; zero or multiple occurrences is `status: "rejected"` for that proposal (`"not found"` / `"ambiguous"`). |
| `proposals[].mutated_code` | string | The exact replacement text. Must be non-empty and byte-different from `original_code` — `status: "rejected"` otherwise. This catches a byte-identical no-op mutation, but **not** a semantically-equivalent-but-textually-different one (e.g. Verilog's `2'b1` and `1'b1` are both the integer `1`) — proposal authorship staying a semantically-aware task (human or agent), not a `klt`-internal generator, is exactly why automatic mutation generation is out of scope for this verb. |
| `proposals[].detectability_argument` | string | Optional. Free-text rationale, echoed back unmodified — never validated or acted on programmatically. |

### Response: the additive `mutation_testing` block

The baseline run's own response fields (`status`, `test_count`, `tests[]`,
`coverage`, `environment`, ...) are exactly as documented below in
"Response", unmodified — plus one new top-level block:

```json
{
  "mutation_testing": {
    "schema_version": 1,
    "proposal_count": 2,
    "valid_count": 2,
    "rejected_count": 0,
    "killed_count": 1,
    "survived_count": 1,
    "mutation_score": 0.5,
    "results": [
      {
        "index": 1,
        "category": "boundary",
        "file": "modexp.v",
        "line": 75,
        "status": "survived",
        "first_killing_test": null,
        "log_path": {"path": ".klt/functional-verification/mutants/mutant_1.log", "scope": "repo"}
      },
      {
        "index": 2,
        "category": "bit_select",
        "file": "modexp.v",
        "line": 134,
        "status": "killed",
        "first_killing_test": "test_modexp_known_vectors",
        "log_path": {"path": ".klt/functional-verification/mutants/mutant_2.log", "scope": "repo"}
      }
    ]
  }
}
```

| Field | Type | Description |
| --- | --- | --- |
| `mutation_testing.schema_version` | integer | Versioned per *feature*, independent of the outer envelope's own `schema_version` — the same way `klt extract`'s `parasitics` sub-block could evolve independently of `devices[]`. |
| `mutation_testing.proposal_count` | integer | Total entries in `<proposals>.proposals[]`, before validation. |
| `mutation_testing.valid_count` | integer | `proposal_count - rejected_count`. The score's denominator. |
| `mutation_testing.rejected_count` | integer | Proposals that failed anchor validation (bad `file`/duplicate anchor/`original_code` not found or ambiguous on `line`/empty or identical text) or failed to build in isolation (a syntax error the mutation itself introduced), or timed out before the simulator had verified the testbench import (for example, in the build). |
| `mutation_testing.killed_count` / `survived_count` | integer | Of the `valid_count` proposals actually run: how many produced at least one test failure the baseline did not (`killed`) vs. reproduced the baseline's own all-passing structure exactly (`survived`). **A variant that times out after the simulator has verified the testbench counts as `killed`** — ported verbatim from booley's own rule: "a timed-out mutant counts as detected because the mutation can wedge the design." |
| `mutation_testing.mutation_score` | number \| null | `killed_count / valid_count`, or `null` when `valid_count == 0` (every proposal was rejected, or the proposal set was empty) — never silently reported as a perfect or zero score. |
| `mutation_testing.results[]` | array\<object\> | One entry per proposal, in the order `<proposals>.proposals[]` declared them. `status` is `"killed"`/`"survived"`/`"rejected"`. `reason` (string) is present **only** on `"rejected"`, naming the validation/build failure verbatim. `first_killing_test` (string \| null) is the first `@cocotb.test()` name whose failure the baseline did not have, `null` on `"survived"`/`"rejected"`/a timed-out `"killed"`. `log_path` is the `{path, scope}` envelope of the isolated variant's own captured build+test transcript (`{path: null, scope: "absent"}` for a proposal rejected before any build ran — an out-of-scope `file` or an anchor mismatch) — the same "artifacts are paths, kept, never deleted" convention this document's "Artifacts" section already establishes, extended per-mutant under `.klt/functional-verification/mutants/`. When the request's directory is git-ignored the envelope is `external` with a `request_dir_path` locator relative to the request's directory (issue #11483; see "Artifacts"). |

### Isolation and the per-mutant subprocess timeout

Each resolved proposal gets its **own build directory, from scratch** — no
incremental compile, no shared state with the baseline or with any other
mutant's build (each mutates the same source file path to different bytes in
sequence, restoring the pristine bytes immediately after that one mutant's
isolated build+test completes; the next mutant never sees a previous
mutant's bytes). This is a genuine simplification relative to booley's own
design: booley's `mutation_lock.py` caches per-mutant build directories
across warm re-runs to amortize a *live LLM creator agent's* repeated
proposal-generation cost, which does not apply here, since `klt` reads a
fixed, already-authored `<proposals>` document and does not itself generate
or cache anything — it was deliberately not ported (see the attribution
header in `src/klayout_tools/_vendor/mutation_variants.py`).

Every isolated build+test is bounded by a `klt`-level subprocess timeout
(600 seconds), **independent of and in addition to** whatever cycle bound
the testbench's own code has. cocotb 2.0.1's own `Runner.test()` has no
timeout parameter at all — every simulator invocation is a bare, unbounded
`subprocess.run(...)` — so a mutation that wedges the DUT's FSM, paired with
a testbench that `await`s an event with no cycle bound, would otherwise hang
the whole `--mutations` run forever. When this timeout fires, `klt` stops the
variant. It classifies it as `"killed"` if the simulator had already verified
that it imported the baseline's testbench file, which happens before the first
test runs. Otherwise the timeout is `"rejected"` and stays out of the score.

Cost model: total wall time is `(N + 1) × per-run cost`, sequential (each
isolated build is independent, so parallelizing them is a real, low-risk
future optimization — not attempted here). See "Engines" above for
per-engine per-run cost; `--mutations` defaults to `engine: "icarus"` the
same way the base contract does, for exactly this reason.

### Worked example: a real killed mutant and a real surviving mutant

[`examples/functional-verification/proposals-modexp.json`](../../examples/functional-verification/proposals-modexp.json)
reproduces `docs/design/mutation-testing-spike.md`'s own live-measured §2
finding on the same `modexp.v` worked example this document's "Worked
example" section below also uses — one mutation that survives the committed
`test_modexp.py` unnoticed, one that is correctly killed:

```console
$ klt functional-verification examples/functional-verification/request-modexp.json \
    --mutations examples/functional-verification/proposals-modexp.json
engine: icarus 13.0
hdl_toplevel: modexp
testbench: test_modexp
status: pass
tests: 2  passed: 2  failed: 0  skipped: 0

[passed] test_modexp_known_vectors  23750.0 ns
[passed] test_modexp_random  180480.0 ns

results_xml: .../.klt/functional-verification/results_icarus.xml
test_log: .../.klt/functional-verification/test_icarus.log
random_seed: 1

mutations: 2 proposed  2 valid  1 killed  1 survived  0 rejected  score: 0.50
  [survived] #1 boundary modexp.v:75
  [killed] #2 bit_select modexp.v:134  (killed by test_modexp_known_vectors)
$ echo $?
3
```

Mutation #1 (`mm_sum >= mm_m2` → `mm_sum > mm_m2`, the interleaved modular
multiplier's reduction-step boundary) is a real, reachable weakening of the
design that the committed testbench's randomized stimulus does not happen to
exercise — exactly the "all tests pass, coverage looks fine, and a real
correctness bug ships anyway" failure mode this feature exists to catch.
Mutation #2 (`exp_r[WIDTH-1]` → `exp_r[WIDTH-2]`, a wrong exponent bit) is
caught immediately by the directed known-vectors test. Both numbers were
captured live, not assumed — running the command above reproduces them
exactly.

### Exit codes

| Code | Meaning |
| --- | --- |
| `0` | The baseline passed **and** every valid proposal was killed (`survived_count == 0`), including `proposal_count == 0` (an explicitly empty proposal set is not an error). |
| `1` | Any of the base contract's own exit-1 causes, **plus**: the `<proposals>` document is malformed/unparseable, a `<proposals>.scope` entry is outside `request.sources`, `options.coverage`/`options.sdf` combined with `--mutations`, the baseline itself failed (the baseline-must-pass gate), or every proposal ended up `"rejected"` (`valid_count == 0` with `proposal_count > 0`) — mirrors the base contract's own "a regression that registered zero tests is exit 1, not a vacuous pass": a mutation run that tested nothing must never look like a clean `mutation_score: null` success. |
| `2` | Usage error — from argparse. |
| `3` | Ran successfully; the baseline passed but at least one valid proposal `"survived"` (`survived_count > 0`) — the same "ran fine, found violations" convention [`klt drc`](drc.md) already uses. |

### Out of scope

- **Automatic mutation generation.** Proposal authorship stays outside
  `klt`, by hand or by agent — a naive syntactic generator would produce
  false-positive-looking noise (e.g. flipping `1'b1` to `2'b1`, both the
  integer `1`) without taking on real HDL semantics.
- **A named evidence-tier threshold.** `mutation_testing` ships as an
  optional response field only; no change is made to
  [docs/design-evidence-tiers.md](../design-evidence-tiers.md) T1 item 9's
  wording. See
  [docs/design/mutation-testing-spike.md](../design/mutation-testing-spike.md)
  section 4 for the reasoning.
- **Parallelizing the isolated per-mutant builds.** Each is already
  independent — a real, low-risk future speedup, not attempted here.
- **`options.coverage` + `--mutations` together.** See above.
- **`options.from_synthesize` + `--mutations` together.** See above — the
  baseline would elaborate the synthesize netlist while every per-mutant build
  would not, so it is a request error.
- **A `pdk` block (or `--pdk`/`--pdk-root`) + `--mutations` together.** The
  same divergence, one layer down (issue #5782): the baseline resolves and
  elaborates the block's cell models while every per-mutant build would not,
  so it is a request error.
- **`testbench.runs` + `--mutations` together.** The baseline must be one
  verdict and every isolated variant would need the same run list (issue
  #11696); a request error before the baseline runs.

## `options.from_synthesize`: re-simulate what `klt synthesize` just produced

`klt synthesize` claims a fresh `run-<uuid>` directory every run, so its netlist
path cannot be a committed constant in `sources`. Save the report and point the
request at it:

```bash
klt synthesize synth.json --format json > synth-report.json
```

```json
{
  "hdl_toplevel": "gcd",
  "testbench": {"module": "test_gcd"},
  "options": {
    "from_synthesize": {"report": "synth-report.json"}
  },
  "pdk": {"variant": "sky130A", "cell_library": "sky130_fd_sc_hd"},
  "sources": []
}
```

`klt` resolves the netlist, re-hashes it against the report's `netlist_sha256`,
and refuses (exit 1) on any mismatch — so re-running `klt synthesize` into a new
run directory makes the *old* report's request fail instead of silently
re-simulating the old netlist. For a report written outside a git repo
(`netlist_path.scope: "external"`), add `"netlist": "<path>"`.

## Gate-level cell models: `request.pdk`

A gate-level re-simulation must compile the PDK's own behavioural standard-cell
models ahead of the netlist, with the compile-time defines that select them.
Hand-writing those model paths into `sources` works but is not portable: an
absolute path breaks on any host whose PDK lives elsewhere, and a relative one
breaks at any checkout depth but one. The `pdk` block (issue #5782) names the
install and library instead, and the paths never enter the request:

```json
{
  "sources": [],
  "hdl_toplevel": "gcd",
  "testbench": {"module": "test_gcd"},
  "options": {"from_synthesize": {"report": "synth-report.json"}},
  "pdk": {"variant": "sky130A", "cell_library": "sky130_fd_sc_hd"}
}
```

`klt` resolves `<install>/libs.ref/<cell_library>/verilog/` on the same
install `klt synthesize`/`klt place-and-route` resolve (`find_pdk`'s search
order, or the pinned `root`/`--pdk-root`), prepends the models in dependency
order (UDP files, then `<cell_library>.v`, which is required), and derives the
`FUNCTIONAL` define policy described under "Compile-time defines, build args,
and includes". Two UDP files are picked up when the view ships them:
`primitives.v` (the sky130 name) and `<stem>_udp.v`, where `<stem>` is
`cell_library` without a trailing `_stdcell` (the IHP name:
`sg13g2_stdcell` → `sg13g2_udp.v`, `sg13cmos5l_stdcell` →
`sg13cmos5l_udp.v`). A library with neither is fine — gf180mcu's
`gf180mcu_osu_sc_gp9t3v3` ships `<cell_library>.v` alone. Effective compile
order is
**`[verified netlist,] [primitives.v,] [<stem>_udp.v,] <cell_library>.v, ...request.sources`**
— models always precede the testbench's own sources, and a model you already
listed in `sources` compiles once, in its dependency-order position; an
`options.source_defines` key naming that entry applies to the model. "Already
listed", like two probed names being one file (a linked `primitives.v`), means
the same device and inode, so symlinks and hard links both count; the first
name in the order above is the one compiled.
`__blackbox*.v` siblings (sky130 ships two) are never selected: a blackbox
has no behaviour. The resolved files appear in `environment.sources` like
any other source.

**`provenance.pdk` names the install (issue #9591).** `environment.sources`
records *which bytes* ran; the report's `provenance.pdk` records *which PDK*
they came from, in the shared block `klt drc`, `klt lvs`, `klt place-and-route`
and `klt sta` emit: `name` (the variant), `source` (how the install was
found — `--pdk-root flag` for a pinned `root`/`--pdk-root`, otherwise the
search-order label, e.g. `PDK_ROOT environment variable`; path-free, never an
absolute root) and `version` (the install's version stamp — the `SOURCES`
stamp of an open_pdks tree). The shared block's additive fields ride along
exactly as `klt drc` emits them (`commit`, `compatibility`, `install`,
`store_layout`). It is built from the one `find_pdk` lookup the models were
resolved from, so it cannot name a different install than the one whose
models ran. A consumer that checks reports against a pinned PDK revision reads
`provenance.pdk.version` instead of re-resolving the install itself. This
holds on every path that resolves a `pdk` block — cocotb, Verilog-bench and
`options.from_synthesize` runs alike; a run with no `pdk` block and no
`--pdk`/`--pdk-root` resolved nothing and leaves it `null`. Purely additive
population of an existing field: no `schema_version` bump.

**`provenance.pdk.linked_trees` names a cross-variant install (issue #9600).**
`provenance.pdk` names the variant `find_pdk` resolved, but the models that ran
can live in another one — e.g. `sky130A/libs.ref/<cell_library>` symlinked into
`sky130B`. When the first resolved model file realpath-resolves into a
*different* PDK variant tree than `provenance.pdk.name`, the block gains the
shared formatter's additive `linked_trees`: `[{name, version}]` for that tree,
`version` read exactly as `pdk.version` — the same field `klt sim` documents
(see `docs/json-contract.md`) and the other model-library verbs emit. It is
path-free (never an absolute root) and absent in the ordinary case where the
models sit in the named variant's own tree, so such a run's `provenance.pdk` is
unchanged. It is judged from the first resolved model file, not each one;
`environment.sources[]` digests still record every file that ran.
`provenance.deck` stays `null`: the model file feeds only the PDK block, never
a deck. Additive; no `schema_version` bump.

**Descriptor-declared roots (issue #7695).** A root described by a
`klt-pdk.json` (such as an ASAP7 root from `scripts/assemble-asap7-pdk-root.py`)
may name the models itself with `views.<cell_library>.verilog`, an ordered
list of files (see `docs/cli/pdk.md`). When the descriptor maps that key for
the requested `cell_library`, the list is used **instead of** the
`libs.ref/<cell_library>/verilog/` convention above: the files are prepended
verbatim in their declared order, with no UDP-file probing, and
`pdk_no_verilog_view` therefore no longer fires for that library. A library
the descriptor does not give a `verilog` list falls back to the convention
unchanged. A descriptor that cannot be loaded is a refusal, not a fallback.
The assembled ASAP7 root maps the five `AO`, `INVBUF`, `OA`, `SEQ` and
`SIMPLE` TT models per flavour (the same five groups its Liberty merges), so
`pdk: {"variant": "asap7", "root": "<root>", "cell_library":
"asap7sc7p5t_rvt"}` serves `klt synthesize`, `klt place-and-route`,
`klt sta` and gate-level `klt functional-verification` from one root. The
`pdk_cell_library_mismatch` check below applies on this route too.

**ASAP7 gate-level models without a checkout (issue #8772).** When only the
simulation models are needed, `klt pdk asap7-models` fetches the five pinned
RVT/TT models into the klt cache, checks every file against the SHA-256
values klt ships, and prints a root with the same
`views.asap7sc7p5t_rvt.verilog` list the assembler writes — no ASAP7 clone,
no 7-Zip, and no model path in the request:

```sh
ROOT="$(klt pdk asap7-models --format json | jq -r .root)"
```

```json
{
  "engine": "icarus",
  "sources": ["nand2_gate.v", "tb_nand2.v"],
  "hdl_toplevel": "nand2_gate",
  "testbench": {"verilog_top": "tb_nand2", "pass_marker": "PASS", "fail_marker": "FAIL"},
  "pdk": {"variant": "asap7", "root": "/home/u/.cache/klt/pdk-models/asap7sc7p5t_rvt-tt-f970bd3c3292", "cell_library": "asap7sc7p5t_rvt"}
}
```

Run from any project directory, that request compiles the five models from
the shared root ahead of `sources`, without copying them into the project;
they appear in `environment.sources` as five `external` entries carrying the
model digests. A cached root is re-checked on every run, and a missing or
changed model is fetched again — see
[`klt pdk asap7-models`](pdk.md#klt-pdk-asap7-models) for the payload, the
`--from`/`--cache-dir` flags and the acquisition error codes.

The CLI's `--pdk`/`--pdk-root` override `pdk.variant`/`pdk.root`
respectively (the sibling-verb precedence); `cell_library` comes from the
block alone, so the flags without a block are a request error rather than a
silently-ignored flag. A relative `pdk.root` resolves against the request
file's own directory, the same base every other path field uses.

The verb reports four named refusals, each with exit 1 and its own
`error.code`.

- `pdk_no_verilog_view` — the resolved install's library ships no
  `verilog/` view at all (real case: gf180mcuD's `gf180mcu_osu_sc_gp12t3v3`,
  which has `lef`/`lib` and no simulation models), the library is absent
  from the install, or the install ships no `libs_ref` asset.
- `pdk_no_cell_models` — the `verilog/` view exists but ships no
  `<cell_library>.v`.
- `pdk_ambiguous_install` — the install search found the variant under more
  than one root (the `~/.ciel` vs `~/.volare` case) and no explicit
  `root`/`--pdk-root` pinned one. Resolving cell models from a *different*
  install than synthesis timed against would be a plausible-looking pass on
  somebody else's models, so this is never a first-match guess.
- `pdk_cell_library_mismatch` — `options.from_synthesize` is also present,
  and the report's `provenance.deck.name` (`<cell_library>__<corner>`) names
  a different library than `pdk.cell_library`, so the netlist instantiates
  cells the requested models do not define. Reports without a
  `provenance.deck.name` skip the check rather than refuse on a guess.

`pdk` combined with `--mutations` is not yet designed and is refused (the
per-mutant builds do not resolve the block's models) — the same posture as
`options.sdf`/`options.trace` with `--mutations`.

## Request

```json
{
  "schema": "klt.functional_verification.request/1",
  "engine": "icarus",
  "sources": ["gcd.v"],
  "hdl_toplevel": "gcd",
  "testbench": { "module": "test_gcd", "testcase": null },
  "options": {
    "coverage": false,
    "timescale": ["1ns", "1ps"],
    "random_seed": 1785780800,
    "defines": { "USE_POWER_PINS": null, "FUNCTIONAL": "1" },
    "build_args": ["-Wall"],
    "includes": ["cells"],
    "sdf": { "file": "gcd_route.sdf", "corner": "typ" },
    "trace": false
  }
}
```

| Field | Type | Description |
| --- | --- | --- |
| `schema` | string | Request contract identifier + major version. Not validated — user-authored input, never emitted by this tool. |
| `engine` | string | `"icarus"` (default) or `"verilator"`. An unsupported value is an application error (exit 1). Icarus 13.0 does **not** implement the full SystemVerilog-2012 subset (e.g. packed-struct named-field assignment patterns), so modern SV IP — lowRISC/OpenTitan primitives, Ibex, OpenHW cores — commonly requires `"verilator"`; today that is discovered only as a raw `iverilog` syntax error in the build log, never as a structured field. This is a per-request, not a per-project, choice — see "Which engine for which sources". |
| `sources` | array\<string\> | RTL source file paths, resolved relative to the request. `~` and `$VAR` are expanded. An unset `$VAR` is exit 1 naming the variable, so a committed request naming `$PDK_ROOT/...` runs as-is. Required, non-empty. May point at original RTL. Pointing it at `klt synthesize`'s `netlist_path` **by hand** is the *unverified* route — nothing ties the file to the run that produced it, so a stale netlist left in the build tree re-simulates cleanly; use `options.from_synthesize` instead. May be empty or omitted **only** when `options.from_synthesize` is present; otherwise required and non-empty. |
| `hdl_toplevel` | string | The DUT module name. Required. |
| `testbench.command` | object | Caller-run regression with a structured per-test summary. See [Caller-scored regressions](#caller-scored-regressions-with-testbenchcommand). |
| `testbench.module` | string | Required for cocotb. Give the top-level Python module name (for example, `"test_gcd"` for `test_gcd.py`). The first `testbench.search_path` entry containing `<module>.py` supplies the file. The default is the request directory. |
| `testbench.search_path` | string \| array of strings | Optional directory or ordered list of directories in which to find the bench and its helpers. Entries may be absolute or relative to the request. Runs and checks of pinned reports expand `~` and `$VAR`. All directories precede the ambient Python path in list order, preserving the first occurrence of each resolved directory. An empty list, empty entry or non-string entry causes exit 1 naming `request.testbench.search_path`. |
| `testbench.testcase` | string \| array\<string\> \| null | Optional testcase-name filter; `null`/omitted runs every `@cocotb.test()` in the module. Under cocotb ≥ 2.1 (the pinned line, issue #2583) filtered-out tests are **deselected, not skipped** — the runner compiles the names into a `COCOTB_TEST_FILTER` regex, and a deselected test does not appear in the report at all (`test_count` counts only selected tests). Cocotb 2.0.x instead recorded each filtered-out test as a `skipped` entry; `skipped_count` remains live for tests that *ran* and skipped themselves. |
| `testbench.plusargs` | array\<string\> | Optional (issue #6906), default `[]`. Plusargs forwarded to the simulator run (`Runner.test(plusargs=...)`; for Icarus they land after the `.vvp` path on the `vvp` argv), so a DUT reading `$value$plusargs` / `$test$plusargs` runs unedited — the cocotb counterpart of the Verilog-bench field added in #5006. Non-empty strings each starting with `+`, one argv element per entry (no shell: values may contain `=` or spaces); a bad shape is exit 1 with the same messages the Verilog-bench path reports. A plusarg whose *name* (text after `+`, up to the first `=`) is `klt_init_seed` is exit 1 naming the entry on the cocotb path, whether or not `initial_state` is set: that name belongs to `options.initial_state`'s own `+klt_init_seed=<n>`. With `initial_state.mode: "random"`, each per-seed run receives the user entries followed by its own seed plusarg. **File arguments:** entries are not path-rewritten, and the simulator's cwd is the output directory (`<request_dir>/.klt/functional-verification` by default; `-o/--outdir` moves it) — use an absolute path or one relative to that directory (e.g. `+lut=../../rom.hex` for a file next to the request), and remember `-o` moves the relative anchor. Echoed verbatim as `environment.plusargs` (`[]` when absent), so **never put credentials in it**. Works with `options.sdf` (a run-time argument composes with any elaboration root) and applies to `--mutations` baseline and variants alike. The echo is the plusargs' only footprint in the report: `provenance.input.content_hash` stays RTL-sources-only, and a file a plusarg points at is **not** hashed — a different `+lut=` file is a different run only insofar as the request document (and its `request_sha256`) differs. `--check` validates the field offline like every other request field. With `testbench.runs`, this list is the default each run inherits when its entry omits `plusargs` (see "Several runs on one build"). |
| `testbench.runs` | array\<object\> | Optional (issue #11696), default none. An ordered, non-empty list of simulator runs that share the **one** build, each in a fresh process: `{"testcase"?, "plusargs"?, "env"?}`, the three keys taking the same shapes and rules as `testbench.testcase`, `testbench.plusargs` and `request.env`. An N tests × M runtime seeds matrix is N × M entries and one build instead of N × M requests. The request-level `testbench.testcase` / `testbench.plusargs` are the defaults a run inherits when its entry omits the key; a key present replaces them for that run alone (`null` = every test / no plusargs); an entry's `env` is laid over `request.env`. A malformed list or entry is exit 1 naming the entry before any build. Report: `environment.runs` (one entry per run) and `tests[].run_index`. Cocotb path only — exit 1 with `testbench.verilog_top`, `testbench.command`, `options.initial_state`, `options.trace`, `options.coverage` or `--mutations`. See "Several runs on one build". |
| `options.coverage` | boolean | Defaults to `false`. `true` requires `engine: "verilator"` (see "Coverage"). |
| `options.public` | string | Optional (issue #11911), `"all"` (default) or `"top"`. `"top"` makes only the signals of `hdl_toplevel` itself accessible to the bench, which shortens the Verilator build of a netlist with many instances. **Signals below the top level become inaccessible.** Requires `engine: "verilator"`; `"top"` on `icarus` is exit 1. See "Signal visibility on Verilator: `options.public`". |
| `options.timescale` | `[string, string]` | `[unit, precision]`, defaulting to `["1ns", "1ps"]`. Passed to **both** the build and test steps — Icarus elaboration otherwise fails the moment a testbench's `Clock(..., unit="ns")` meets an unset (default 1 s) simulator precision. |
| `options.random_seed` | integer \| null | Optional. Pinned to `Runner.test()`'s own `seed` parameter (`COCOTB_RANDOM_SEED`) when given; omitted/`null` lets cocotb generate its own. Either way the seed actually used is echoed in `environment.random_seed` (see "Reproducibility: `random_seed`"). |
| `options.defines` | object | Optional. String key -> string \| null value. A string value is raw macro text, passed to the simulator as a `-DNAME=VALUE` build arg with no quoting or escaping (issue #11146); a string macro needs its own double quotes in the value. A `null` value defines the macro with no value (e.g. `` `define USE_POWER_PINS ``), passed as `-DNAME`. Defaults to `{}` (see "Compile-time defines, build args, and includes"). |
| `env` | object | Optional (issue #4338). String key -> string value, forwarded to `Runner.test(extra_env=...)` so each entry is visible in `os.environ` inside the cocotb test process (the test step only, not the build). Keys must be non-empty and contain no `=`; `PYTHONPATH` is exit 1 (cocotb overwrites it from `sys.path`, so it could never apply — use `testbench.search_path`); any non-string value is exit 1 naming `request.env`. Echoed verbatim as `environment.env` (`{}` when absent), so **never put credentials in it**. Applied to `--mutations` runs and `options.initial_state` runs too, and to every run of a `testbench.runs` list, where an entry's own `env` is laid over it. Non-empty together with `testbench.verilog_top` is exit 1 (no cocotb process to apply it to). A key that collides with a `COCOTB_*` variable is not special-cased; cocotb's own `Runner` decides which wins. The ambient host environment is not filtered or allow-listed. |
| `requires_tools` | array | Optional (issue #4473), default `[]`. Build-time tools the suite needs beyond cocotb and the simulator, each `{"name": str, "version": str\|null, "sha256": str\|null}`. Before any build, each `name` is resolved with `shutil.which` on `request.env["PATH"]` when set (else the ambient `PATH`). `version` (optional) is a substring match on the first line of the tool's version probe — `--version` for every executable except `iverilog`, which rejects `--version` and is probed with `-V` instead (issue #7094), so a pin such as `{"name": "iverilog", "version": "13.0"}` matches its `Icarus Verilog version 13.0 (stable) …` banner; `sha256` (optional) is compared with the resolved binary's digest. A bad shape (non-array, entry without `name`, non-string fields, unknown fields) is exit 1 naming `request.requires_tools`; any unmet tool is exit 1 with `error.code: "missing_tool"` (see "Exit codes"). Applied to `--mutations` runs too. See "External toolchains". |
| `options.source_defines` | object | Optional (issue #3290). Key = an entry of `request.sources` (matched after the same path resolution; an unknown key is exit 1), value = a defines object with the same `string -> string \| null` rules as `options.defines`. For each named source a wrapper is generated under the output directory (`` `define K [V] `` / `` `include "<abs path>" `` / `` `undef K ``) and substituted for that source in the same list position, so the defines reach that one file and cannot leak into later sources; the source's own directory is added to the include path for nested relative `` `include ``s. If a name is also in `options.defines`, the scoped value wins inside that source. Echoed as `environment.source_defines` (schema_version 3, #5784): a list of
`{"source": <path envelope>, "defines"}`, one per named source, so no
absolute path enters the report; `[]` when absent. Works with `--mutations`. Defaults to `{}`. |
| `options.build_args` | array\<string\> | Optional. Extra Icarus/Verilator build args, appended **after** the fixed `--coverage --trace` args a coverage run already adds and after any SDF back-annotation args (composed, not replaced — see "Coverage" and "SDF back-annotation"). With `options.sdf` set, an entry that gives Icarus a `-T` (`"-Tmax"`, `"-T", "max"`, or clustered as in `"-vTmax"`) is exit 1 naming the entry, even when it names the same corner (issue #10476): set `options.sdf.corner` instead. Defaults to `[]`. |
| `options.includes` | array\<string\> | Optional. `-I` include directories, resolved relative to the request (same convention as `sources`, `~` and `$VAR` are expanded). Forwarded to `Runner.build(includes=...)`. Defaults to `[]`. |
| `options.sdf.file` | string | Optional. Path to an IEEE-1497 SDF file, resolved relative to the request like every other path field (`~` and `$VAR` expanded), and back-annotated onto the design through Icarus's `$sdf_annotate` (see "SDF back-annotation"). Requires `engine: "icarus"` at version 13.0 or newer — `options.sdf` with `engine: "verilator"`, against a pre-13.0 `iverilog` (no `-ginterconnect`), or alongside a `FUNCTIONAL` entry in `options.defines`, is exit 1, never a silent no-op, as is a `TIMESCALE` that differs from the HDL unit Icarus uses for a retained delay (issue #7983). A missing/unreadable file is exit 1 (issue #1002). |
| `options.sdf.corner` | string | Optional, one of `"min"`/`"typ"`/`"max"`, default `"typ"`. Selects one member of each SDF `min:typ:max` triplet, via the compile-time `iverilog -T` flag. It is the only place an annotated request selects the corner: a `-T` in `options.build_args` alongside `options.sdf` is exit 1 (issue #10476), because it would replace this one while `environment.sdf.corner` still echoed it. Only valid inside an `options.sdf` block; an unknown key inside that block is exit 1 rather than silently ignored. |
| `options.sdf.bound_iopaths` | boolean | Optional, default `false` (issue #12090). Bound duplicate or conditional cell delays per output transition and replace matched `ifnone` edge pairs in build copies. The minimum is used at `min`, the maximum at `typ` and `max`. See “Duplicate cell delays” above. |
| `options.sdf.timing_checks` | boolean | Optional, default `false` (issue #10915). Generates Verilog monitors for the SDF's `TIMINGCHECK` entries, which Icarus drops, so setup, hold, recovery, removal and width limits are evaluated against the simulated pins; `environment.sdf.timing_checks` reports the declared, evaluated and violated counts, each violation, and every unevaluated check by reason, and any violation fails the run. A negative setup, hold, recovery or removal limit is evaluated together with its paired limit. `PERIOD`, `SKEW`, `NOCHANGE`, condition or edge-list forms and negative limits that define no window are listed as unevaluated, never silently dropped. Any value other than `true`/`false` is exit 1. See "Timing checks" under "SDF back-annotation". |
| `options.sdf.entries` | string | Optional, one of `"all"`/`"interconnect"`, default `"all"` (issue #2364). `"all"` annotates every delay entry the SDF carries. `"interconnect"` drops every non-`INTERCONNECT` delay entry (on a real `write_sdf` output, the `IOPATH` population) before annotation and reports the count as the `iopath_interconnect_only` `environment.sdf.dropped` class — the supported net-delay back-annotation configuration for a design whose post-route STA closes (see "SDF back-annotation"). Echoed as `environment.sdf.entries`. An unknown value is exit 1 rather than silently ignored. |
| `options.from_synthesize` | object | Optional (issue #5684). `{"report": <path>, "netlist": <path>\|null}` — re-simulate the netlist a `klt synthesize` run produced. `report` (required, relative to the request) is that run's `--format json` report; the netlist is its `netlist_path`, resolved from the report's own location (`scope: "repo"`) and prepended to `sources`. `netlist`, when given, wins over the recorded path (relative to the request) and is **required** when the report records `scope: "external"` (a synthesize run outside any git repo). **The hash gate is a requirement, not a courtesy:** before any build the netlist is re-hashed and must equal the report's `netlist_sha256`, and the report's `hdl_toplevel` must equal the request's. A mismatch, a report with no `netlist_sha256`, an unresolvable netlist, or a bare-string/unknown-key value is exit 1 (never exit 3 — a netlist that failed the gate never ran) and names the expected and actual digests. The response gains a top-level `from_synthesize` block `{report, netlist, netlist_sha256, hash_check}` (paths as `{path, scope}` envelopes; additive, absent when unused). Cell-model prepending via the `pdk` block lands beside this key rather than inside it (issue #5782) — a synthesize report carries no PDK install identity to resolve models from, so the request pins the install itself; see "Gate-level cell models: `request.pdk`". |
| `pdk.cell_library` | string | Required when a `pdk` block is present (issue #5782). The standard-cell library whose behavioural Verilog models (`libs.ref/<cell_library>/verilog/`) are prepended to `sources` in dependency order — see "Gate-level cell models: `request.pdk`". |
| `pdk.io_library` | object, optional | Also resolve behavioural models for the installed I/O library, e.g. `{"name": "sky130_fd_io"}`. The core models precede the I/O models, with primitives before each library's main Verilog file. Shared files compile once. The effective list appears in `environment.sources`. The same object's optional `lib` map selects timing files in P&R and STA. |
| `pdk.variant` | string \| null | Optional. PDK variant to resolve the install for (e.g. `sky130A`); `--pdk` overrides it. |
| `pdk.root` | string \| null | Optional. Explicit install root, resolving against the request's own directory when relative (the same base every other path field uses); `--pdk-root` overrides it (resolved against the cwd, the sibling-verb convention). Pinning it is also the fix the `pdk_ambiguous_install` refusal's own message names. |
| `options.initial_state` | object | Optional. Gate-level power-up state control, Icarus only (`mode`, `seeds`, `netlist`, `clock`) — see "Gate-level power-up state: `options.initial_state`". Works with `options.sdf` and on a Verilog bench (`testbench.verilog_top`, issue #9111). Not combinable with `--mutations` (exit 1) nor with `testbench.runs` (exit 1, issue #11696). |
| `options.trace` | boolean | Defaults to `false`. `true` turns on cocotb's own `Runner(waves=True)` on both the build and test steps for whichever engine ran — Icarus dumps `<hdl_toplevel>.fst`, Verilator dumps `dump.vcd` — and the resulting file is contracted in the response's `trace` field, ready to hand to [`klt wave build`](wave.md). Not engine-restricted, unlike `options.coverage`/`options.sdf`: both engines have a waveform-dump path through cocotb. Not currently combinable with `--mutations` (exit 1) — see "Mutation testing: `--mutations`" → "Out of scope" — nor with `testbench.runs` (exit 1, issue #11696: every run would overwrite the one waveform file). |
| `parameters` | object | Optional. String key -> scalar value (integer, float, string, or boolean), forwarded unchanged to both `Runner.build(parameters=...)` and `Runner.test(parameters=...)`. Overrides Verilog `parameter` (or VHDL `generic`) values at elaboration time -- e.g. `{"WIDTH": 8}` to elaborate a design's `#(parameter WIDTH = 16)` at 8 bits instead of its default. cocotb's own per-engine backend translates each entry into the right flag (Icarus: `-P<toplevel>.<name>=<value>`; Verilator: `-G<name>=<value>`) -- this verb never needs to know that syntax itself. Omitted/empty is a no-op, identical to today's behavior. Non-empty together with `options.sdf` on Icarus is exit 1 (see "How the annotation is wired") -- the SDF top-level-port workaround elaborates a generated wrapper as the new `-s` root, and cocotb's parameter-override syntax would then silently target that wrapper instead of the real DUT. Echoed verbatim as `environment.parameters` (`{}` when absent; issue #5697), so a stored envelope states which parameterization it is evidence for -- a parameterized DUT swept over several sizes produces reports that differ in this field, not only in log hashes. On `--mutations` runs the echo rides the baseline report the mutation envelope reuses. Whether a future `run_identity` digest (issue #2097) folds in `parameters` is explicitly left to that design's follow-up; nothing here changes it. |

Every path field above whose description says "resolved relative to the
request" resolves against the **request file's own directory** by default
(stdin/inline request: the current working directory). The `--base-dir`
flag overrides that anchor wholesale — see
"[Archived requests: `--base-dir`](#archived-requests---base-dir)". The
request document itself has no base-directory key: a relative one would
re-anchor on exactly the directory this flag exists to escape, and an
absolute one would embed a host path in committed evidence.

## Response

```json
{
  "schema_version": 4,
  "engine": "icarus",
  "hdl_toplevel": "gcd",
  "testbench": "test_gcd",
  "status": "fail",
  "test_count": 3,
  "passed_count": 2,
  "failed_count": 1,
  "skipped_count": 0,
  "tests": [
    { "name": "test_gcd_known_pairs", "status": "passed", "sim_time_ns": 520.0, "real_time_s": 0.0051 },
    { "name": "test_gcd_random_pairs", "status": "passed", "sim_time_ns": 4720.0, "real_time_s": 0.0471 },
    {
      "name": "test_gcd_deliberately_wrong_expectation",
      "status": "failed",
      "sim_time_ns": 130.0,
      "real_time_s": 0.003,
      "error_type": "AssertionError",
      "error_message": "gcd(48, 18): got 6, want 999 (deliberate failure)"
    }
  ],
  "coverage": null,
  "trace": null,
  "environment": {
    "engine": "icarus",
    "engine_version": "13.0",
    "tools": [],
    "cocotb_version": "2.1.0",
    "testbench_module": {
      "path": "test_gcd.py",
      "scope": "repo",
      "sha256": "e97ce4b5e8de76776cc0eda4a33ac1819d9fc79d6e4f394465cbc47a3c5bf1eb"
    },
    "results_xml": {"path": ".klt/functional-verification/results_icarus.xml", "scope": "repo"},
    "test_log": {"path": ".klt/functional-verification/test_icarus.log", "scope": "repo"},
    "build_log": {"path": ".klt/functional-verification/build_icarus.log", "scope": "repo"},
    "random_seed": 1785780800,
    "parameters": {},
    "public": "all",
    "sdf": null,
    "initial_state": null
  }
}
```

`trace` (Epic #1585 Phase 3, issue #1845) is only populated when the request
set `options.trace: true`. For a [wave-build request](wave.md), copy `path` and
`format` from the response's `trace` object. The response also reports the
waveform's byte count. Its absolute `trace.path` can trigger a provenance lint
finding in a serialized report. `klt wave` itself runs on a native `klt-wave`
binary that a plain install does not carry: re-run with the `wave` extra
(`uvx --from "klayout-tools[wave]" klt wave build ...`; prebuilt for Linux
x86_64 and macOS arm64) or build `native/wave/` with cargo from a checkout —
see [`klt wave`: Building the native binary](wave.md#building-the-native-binary).

```json
"trace": {
  "path": "/abs/path/.klt/functional-verification/sim_build_icarus/gcd.fst",
  "format": "fst",
  "size_bytes": 2065
}
```

| Field | Type | Description |
| --- | --- | --- |
| `schema_version` | integer | Per-command version, per [`docs/json-contract.md`](../json-contract.md). `4` since #6005 reports a hashed `coverage.info_path`. In version 3 (#5784), the echoed *inputs* — `environment.sdf.file` and `environment.initial_state.netlist` — became the hashed `{path, scope, sha256}` envelope, and `environment.source_defines` became a list of `{"source": <envelope>, "defines"}` (these fields omit absolute paths; `--format text` still prints the real paths). `2` was #4279: `environment.{results_xml,test_log,build_log}`, `environment.initial_state.runs[].results_xml` and `mutation_testing.results[].log_path` changed from absolute strings to the `{path, scope}` envelope. |
| `engine` | string | Simulator selected by the request, or `command` for a caller-scored regression. |
| `hdl_toplevel` / `testbench` | string | DUT and bench identifiers. For a scoring command, `testbench` is the executable in `argv[0]`. |
| `status` | string | `"pass"` (`passed_count > 0` and `failed_count == 0`) or `"fail"` (`failed_count > 0` or a nonzero scoring-command exit). A scoring command must also exit zero to pass. Skips alongside executed tests are allowed. Never `"error"` in-band — a run that failed to *run*, including zero executed tests, emits no envelope at all (see "Exit codes"). |
| `test_count` / `passed_count` / `failed_count` / `skipped_count` | integer | Nonnegative counts validated against the scoring-command summary, or derived from `results.xml`'s own `<testcase>`/`<failure>`/`<skipped>` structure, matching the individual `tests` records. `test_count` includes skipped tests, so `passed + failed + skipped == test_count == len(tests)`. |
| `tests` | array\<object\> | One entry per `@cocotb.test()`, in the order cocotb ran them. `status` is `"passed"`/`"failed"`/`"skipped"`; `sim_time_ns`/`real_time_s` are `null` when the simulator did not report them. `sim_time_ns` is read from whichever shape the installed cocotb writes into `results.xml` — the `<testcase sim_time_ns="...">` attribute cocotb 2.0.x emitted, or the `<properties>` block (`sim_time_duration` scaled by the reported `sim_time_unit`, never assumed to be `ns`) cocotb 2.1.0 replaced it with (issue #2592) — so the field carries the same nanosecond value either way. `error_type` and `error_message` appear only on `"failed"` entries. The message comes from the JUnit `error_msg` attribute, then `message`, then the failure element’s text. If all are empty, the value is `null`. On a `testbench.runs` request (issue #11696) every entry also carries `run_index`, the zero-based position of the run it came from, so repeated test names stay attributable to their runs. |
| `coverage` | object \| null | `null` unless `options.coverage: true`; otherwise `line_pct`/`toggle_pct`/`branch_pct`/`expr_pct` (numbers, or `null` for a category `verilator_coverage` did not report) plus `info_path`, a hashed `{path, scope, sha256}` envelope for the LCOV file. An artifact inside the request repository carries a relative path. An external artifact carries `path: null` and its digest. Text output prints the local absolute filename. |
| `trace` | object \| null | `null` unless `options.trace: true` (Epic #1585 Phase 3, issue #1845); otherwise `path` (absolute), `format` (`"vcd"` or `"fst"` — resolved from which engine ran, never a request choice), and `size_bytes`. Copy `path` and `format` into the [wave-build request](wave.md). `options.trace: true` with no waveform file produced by the run is exit 1, not a silent `null` (indistinguishable from "not requested" otherwise). |
| `provenance` | object | The shared [`provenance`](../json-contract.md) block (issue #5550): `klt_version`/`klt_git_commit`/`klt_reinstall_spec`/`klayout_version`, with `deck` always `null` (this verb resolves no deck) and `pdk` `null` unless a `pdk` input was given (issue #9591) — then it names the install the cell models resolved from, as `klt drc` does; see "Gate-level cell models: `request.pdk`". `input.content_hash` digests the RTL `request.sources` as resolved **before** the SDF/initial-state shims, escaped-divider renames, and scoped-define wrappers are substituted, under the `source` role and the same content-only combined scheme `klt synthesize`/`klt equiv` use — so the digest is byte-identical for the same RTL contents under a different checkout path or `-o` directory, excludes the cocotb testbench, the SDF file, `options.initial_state.netlist`, and every generated wrapper written into `output_dir`, and a `klt signoff` manifest can bind an FV citation to the very sources a cited synthesis run checked. A run whose sources cannot all be hashed records `content_hash: null`, never a crash. An `options.from_synthesize` run records `input: null` instead: its design input is the synthesized netlist, already pinned by the `from_synthesize.netlist_sha256` block. |
| `from_synthesize` | object | Additive (issue #5684); present only when `options.from_synthesize` was used: the report and netlist `{path, scope}` envelopes, the verified `netlist_sha256`, and the `hash_check` entry (`{field, expected, actual, match}`, always `match: true` here — a mismatch is exit 1 before any build). |
| `environment` | object | Reproducibility block: `engine`, `engine_version` (the simulator's own version token, `null` if unresolvable), `tools` (issue #4473; additive) — one `{name, path, version, sha256}` per `request.requires_tools` entry as resolved (`version` is the first non-empty line of the version probe — `--version`, or `-V` for `iverilog`, e.g. `Icarus Verilog version 13.0 (stable) (v13_0)` — `null` if it printed nothing; `[]` when the field is omitted), `cocotb_version`, `results_xml` — the `{path, scope}` envelope of the raw evidence this report was derived from, so a stored verdict can be re-checked against it — `test_log` and `build_log` (issue #3013), the envelopes of the simulator/cocotb console transcript and the build transcript the run wrote (paths only, never inlined; see [`docs/json-contract.md`](../json-contract.md); `--format text` prints `test_log:` and, on a failed run, its tail) — and `random_seed` (the effective seed cocotb used, `null` only if `results.xml` lacked the property; see "Reproducibility: `random_seed`"), plus `parameters` (issue #5697; additive) — the resolved `request.parameters` map the run elaborated with, `{}` when absent, so a stored envelope states which parameterization it is evidence for, plus `public` (issue #11911; additive) — the signal visibility the run had, `"all"`, `"top"` or `"custom"` (see "Signal visibility on Verilator: `options.public`"; always `"all"` on Icarus), plus `plusargs` (issue #6906; additive) — `testbench.plusargs` as given (`[]` when absent; the same echo the Verilog-bench path reports), plus `initial_state` (issue #2998; additive) — `null` unless `options.initial_state` was requested, else the echo described in "Gate-level power-up state" (`mode`, effective `seeds`, `netlist` as its `{path, scope, sha256}` envelope (#5784), `clock`, `state_elements`, `d_nets`, per-seed `runs`) — plus `runs` (issue #11696; additive) — `null` unless `testbench.runs` was requested, else one `{index, testcase, plusargs, env, status, passed_count, failed_count, skipped_count, results_xml, test_log}` per run in request order, its effective selectors and its own `{path, scope}` envelopes (see "Several runs on one build"); the three envelopes above and `random_seed` then describe the first run — plus `sdf` (issue #1002) — `null` on an ordinary run, an object on an SDF-annotated one, so an annotated verdict is never mistakable for a zero-delay one from the JSON alone: `file` as its `{path, scope, sha256}` envelope (#5784), `corner`, `annotated: true`, plus `partial` and `dropped` (issue #1102) — `partial` is `true` whenever `dropped` is nonempty. `dropped` maps each counted class to `{count, reason}` and includes `arcs` for classes that record affected cell arcs, including `iopath_cond_expression` (issue #5296) and `iopath_cond_unsupported` (issue #9917). The `sdf` object also carries `renamed` (issue #2897, additive, present only when non-empty) — `[{from, to}]`, each escaped-divider instance renamed to a plain identifier for annotation — and `output_assign_rewritten` (issue #7534, additive, present only when non-empty) — `[{port, bits, file}]` per top-level output port whose separate per-bit assigns were replaced by the whole-vector concat in a build-dir copy, `bits` counting the folded bits and `file` the copy's `{path, scope, sha256}` envelope; it never sets `partial` and adds no `dropped` class (no timing is discarded) — and `cond_path_wrappers` (issue #11246, additive, present only when non-empty) — `[{instance, celltype, wrapper, arcs, netlist, file}]` per instance whose `COND`-wrapped `IOPATH` delays a generated conditional-path wrapper carries (the SDF entries removed from the annotation copy, the instance retyped in a build-dir copy of the netlist; `instance` is the SDF's own `INSTANCE` spelling, `\` escapes included — such an instance keeps its name and is never in `renamed`, issue #11653), `arcs` one `{from, to, paths}` per SDF arc with `paths` the conditional paths carried on it, `netlist` and `file` the `{path, scope, sha256}` envelopes of that copy and of the wrapper module file; it never sets `partial` and adds no `dropped` class either (the state-dependent delays are simulated). `timescale` and `time_unit` (issue #7983, additive) record the pre-build time-unit check's outcome — the SDF file's own `TIMESCALE` unit, and the HDL unit Icarus uses for the retained delays, which must be the same length of time for the run to have been built (`time_unit` is `null` when the SDF carries no delay entry; when every delay entry was carried by a wrapper, whose own `timeunit` is the SDF's, that unit stands in). `interconnect_delays` (issue #11383, additive) — `{total, non_zero, unclassified}` over the `INTERCONNECT` entries of the files `$sdf_annotate` reads: how many there are, how many carry a non-zero delay at any corner, and how many could not be read, so an all-zero population — which makes `entries: "interconnect"` apply no net delay — is visible as `0 of N`. `model_path_delays_in_force` (issue #11383, additive) — under `entries: "interconnect"`, whether the cell models' own `specify` path delays stayed in the compile (`null` under `entries: "all"`). See [SDF back-annotation](#sdf-back-annotation-optionssdf) for the class list and report shape. |

In cocotb failure messages, an absolute RTL input filename such as
`/work/chip/rtl/gcd.v:17` appears as `rtl/gcd.v:17` when the request is in
the `chip` checkout. Outside a Git checkout, the request directory serves as
the root. A known input outside that root appears as `environment.sources[N]`,
where `N` is its zero-based position in the report’s source list. The original
diagnostic is available in the cocotb XML identified by `environment.results_xml`.

The shared `provenance` block is covered above (issue #5550): it pins the
RTL the run was built from so a committed report is hash-pinnable in a
`klt signoff` manifest. This verb's verdict depends on no rule deck —
`provenance.deck` is always `null` — and on a PDK only when a `pdk` input
supplied gate-level cell models, in which case `provenance.pdk` names that
install (issue #9591) and is otherwise `null` (see `docs/json-contract.md` →
"Shared `provenance` block"). `environment` remains the contract's own
reproducibility surface.

## Exit codes

For scoring commands, a pass also requires a zero runner exit. See [Caller-scored regressions](#caller-scored-regressions-with-testbenchcommand) for summary errors. For `--check` exit codes, see [Checking a committed report](#checking-a-committed-report).

| Code | Meaning |
| --- | --- |
| `0` | At least one test executed and every executed test passed (`status: "pass"`); skipped tests are allowed. |
| `1` | Failed to run — bad request, a `request.requires_tools` entry that is unmet (`error.code` `missing_tool`; `error.unmet_tools` lists every unmet tool with what was wanted and what was found, and no build starts), unresolvable RTL source or testbench module, a `pdk` block that cannot resolve cell models (`error.code` `pdk_no_verilog_view`, `pdk_no_cell_models`, `pdk_ambiguous_install`, or — against an `options.from_synthesize` report's deck — `pdk_cell_library_mismatch`; see "Gate-level cell models: `request.pdk`"), coverage requested on an engine that has none, `options.sdf` on an engine (or an Icarus older than 13.0) that has no usable `$sdf_annotate` path, `options.sdf` alongside a `FUNCTIONAL` define, an unresolvable/unreadable SDF file, a non-zero `INTERCONNECT` delay a fanned-out input bus bit cannot take (refused before the build, with the same `error.sdf.dropped`), an SDF annotation that did not fully apply (`SDF WARNING`/`SDF ERROR` in the transcript; the error envelope then also carries `error.sdf.dropped` — the same per-class `{count, reason[, arcs]}` shape the success path reports as `environment.sdf.dropped` — omitted when no class was dropped, so the fidelity accounting survives the refusal instead of having to be reconstructed from the outdir's intermediate SDFs), `options.trace` requested but the run produced no waveform file, a bad `options.initial_state` (bad shape, `verilator`, a state element it cannot drive, an ambiguous clock, a DUT it cannot locate inside a Verilog bench), missing cocotb/simulator install, build or elaboration error, simulator crash, no `results.xml` produced, or a regression that registered zero tests or skipped every test. |
| `2` | Usage error (missing argument, bad `--format` value) — from argparse. |
| `3` | At least one test failed or the scoring command returned nonzero with a valid summary (`status: "fail"`). |

This is the same `0`/`1`/`2`/`3` trichotomy [`klt lvs`](lvs.md) and
[`klt drc`](drc.md) use — **not** `klt sim`'s four-way split. A cocotb
regression has no analogue of "this corner's simulator errored but the rest
of the batch is still trustworthy": either the build+run pipeline produced a
`results.xml` to report from, or it did not.

`--mutations` extends this table additively — see "Mutation testing:
`--mutations`" → "Exit codes" above.

**Gate on `status`, not the exit code.** These codes are additive — a
future release may add a new one above `3` — and the exit code is only a
shortcut derived from the payload's own `status` field, which is
authoritative. See [`docs/json-contract.md`](../json-contract.md#exit-codes)'s
"Exit codes" section.

## Composing into `klt eval`

`status: "pass"` → exit `0` → `valid: true`; `status: "fail"` → exit `3` →
`valid: false`. That is exactly [`klt eval`](eval.md)'s existing convention
(issue #387), so a gate needs no adaptation:

```json
{
  "gates": [
    { "check": "functional-verification",
      "args": { "request": "verify.json" } }
  ],
  "objective": { "check": "synthesize", "metric": "area_um2",
                 "polarity": "minimize", "args": { "request": "synth.json" } }
}
```

A partial result (2 of 3 tests passing) still collapses to one boolean at
the gate: `klt eval` reports that gate as `status: "fail"`, contributing one
`false` to `valid`, with the per-test detail available in this verb's own
`tests[]` for whoever wants to know *which* test failed. A run that never
produced evidence surfaces as `klt eval`'s own exit 1 — an optimizer must
never read "crashed" as "scored badly".

## Worked example

[`examples/functional-verification/`](../../examples/functional-verification)
holds the GCD worked example from the spike verbatim — an iterative-subtractor
GCD core (`gcd.v`), a cocotb testbench with three tests, one of them
deliberately failing (`test_gcd.py`), and two requests (Icarus; Verilator
with coverage):

```console
$ klt functional-verification examples/functional-verification/request.json
engine: icarus 13.0
hdl_toplevel: gcd
testbench: test_gcd
status: fail
tests: 3  passed: 2  failed: 1  skipped: 0

[passed] test_gcd_known_pairs  520.0 ns
[passed] test_gcd_random_pairs  4720.0 ns
[failed] test_gcd_deliberately_wrong_expectation  130.0 ns
    AssertionError: gcd(48, 18): got 6, want 999 (deliberate failure)

results_xml: .../.klt/functional-verification/results_icarus.xml
test_log: .../.klt/functional-verification/test_icarus.log
random_seed: 1785780800
$ echo $?
3
```

The identical testbench under `engine: "verilator"` reproduces the same
`TESTS=3 PASS=2 FAIL=1 SKIP=0` structure and adds coverage:

```console
$ klt functional-verification examples/functional-verification/request-verilator-coverage.json
...
coverage:
  line_pct: 100.0
  toggle_pct: 60.0
  branch_pct: 100.0
  expr_pct: 100.0
  info_path: .../.klt/functional-verification/coverage.info
```

Toggle coverage at 60% is correct, not a defect: the random test only drives
values up to 500 through a 16-bit datapath, so many high-order bits never
toggle — a real signal a designer (or an agent widening stimulus ranges)
would act on.

### `parameters`: overriding a Verilog `parameter` at elaboration time

[`examples/functional-verification/request-modexp-parameters.json`](../../examples/functional-verification/request-modexp-parameters.json)
elaborates the RSA-style `modexp.v` core (`#(parameter WIDTH = 16)`) at
`WIDTH=8` instead of its RTL default, via `request.parameters`:

```json
{
  "sources": ["modexp.v"],
  "hdl_toplevel": "modexp",
  "testbench": { "module": "test_modexp_parameters" },
  "parameters": { "WIDTH": 8 }
}
```

```console
$ klt functional-verification examples/functional-verification/request-modexp-parameters.json
engine: icarus ...
hdl_toplevel: modexp
testbench: test_modexp_parameters
status: pass
tests: 1  passed: 1  failed: 0  skipped: 0
```

The companion testbench (`test_modexp_parameters.py`) asserts
`len(dut.result) == 8` before running its stimulus — proof the override
reached elaboration itself, not just the request/response envelope — then
re-runs `test_modexp.py`'s own width-adaptive randomized cross-check against
Python's `pow`.

### `env`: per-run environment for the testbench

A bench swept over several parameter sets can read its expected values from
`os.environ`, with the values carried in the request instead of the shell
around `klt`:

```json
{
  "sources": ["adder.v"],
  "hdl_toplevel": "adder",
  "testbench": { "module": "test_adder_env" },
  "env": { "EXPECTED_SUM": "5" }
}
```

The bench reads `os.environ["EXPECTED_SUM"]`; the report's
`environment.env` records `{"EXPECTED_SUM": "5"}`. Values are echoed
verbatim, so keep credentials out of `env`.

On `engine: "icarus"` the test process also sees `PYTHONUNBUFFERED=1`, which
`klt` sets so each Python print reaches the transcript as it is made (issue
#11810). This implicit default gives way to a value in `env`, or to a
`PYTHONUNBUFFERED` already in the environment `klt` runs in. When both of
those are set, cocotb applies the caller's environment over `env`.
`environment.env` echoes only the request's `env`, so the default is not
listed there, and an echoed value is not necessarily the one the bench read.

### External toolchains: `requires_tools`

A suite that builds firmware or generates stimulus first (Sail, Ruby with
`riscv-unified-db`, a newer RISC-V GCC) can declare those tools so a missing
one is a structured verdict, not an opaque build error:

```json
{
  "sources": ["core.v"],
  "hdl_toplevel": "core",
  "testbench": { "module": "test_fw" },
  "env": { "PATH": "toolchain/bin:/usr/bin:/bin" },
  "requires_tools": [
    { "name": "sail", "version": "0.19" },
    { "name": "riscv64-unknown-elf-gcc", "version": "14.", "sha256": "<digest>" }
  ]
}
```

Every unmet tool is reported at once (`error.code: "missing_tool"`, exit 1,
before any simulator build), and the resolved tools are echoed as
`environment.tools`. `klt` never downloads or installs anything.

- **A tool missing on the dispatch worker is a worker-spec issue**, filed
  against 2AMLogic/2am `infra/aws/loom-worker/` — do not install it on the
  host (`uv tool install`, `pip install --user`, `apt`, writes under
  `~/.local`).
- **The supported pattern for a pinned toolchain** is to unpack it into a
  directory inside the worktree (or a venv) and put that directory first in
  `request.env.PATH`; `requires_tools` with `sha256` is the pin that proves the
  binary you resolved is the one you meant. Python toolchains can come from
  `uvx --from "<pkg>==X.Y.Z" ...`. Sail, `riscv-unified-db` (Ruby) and a
  RISC-V GCC at the versions a suite needs are the worked example. Note that
  `request.env` reaches the cocotb test process only, not the build step, so a
  build that needs the toolchain `PATH` must be driven from the testbench.
  Resolution against `request.env.PATH` is what `requires_tools` checks.

#### Firmware self-check suites: one test per image

When pass/fail is "the core halted" (a `tohost` write), not a signature
compare, generate **one `@cocotb.test()` per firmware image** with cocotb's
`TestFactory` / parametrization. Each test builds or loads its image, runs to
the halt, and asserts the halt code. Each image is then one entry in `tests[]`,
and its `error_message` names the failing image and code. This needs no new
request field.

### `testbench.search_path`: one testbench, several views of the same design

The natural way to show that an implementation still satisfies its spec is to
run the **same, byte-for-byte unmodified testbench** against successively
lower-level views of a design — behavioural RTL, then a synthesized netlist,
then a netlist implied by layout extraction. Each view is a separate request
(different `sources`, different scratch directory) that would otherwise need
its own copy (or symlink) of the testbench. `testbench.search_path` lets both
requests point at one shared testbench directory instead:

```
repo/
  testbenches/
    test_gcd.py
  rtl-check/
    request.json          # sources: ["../gcd.v"]
  netlist-check/
    request.json          # sources: ["../synth/gcd.netlist.v"]
```

```json
// rtl-check/request.json
{
  "sources": ["../gcd.v"],
  "hdl_toplevel": "gcd",
  "testbench": { "module": "test_gcd", "search_path": "../testbenches" }
}
```

```json
// netlist-check/request.json
{
  "sources": ["../synth/gcd.netlist.v"],
  "hdl_toplevel": "gcd",
  "testbench": { "module": "test_gcd", "search_path": "../testbenches" }
}
```

Both requests resolve `test_gcd` via `testbenches/test_gcd.py` — the identical
file, never copied or symlinked — while each still uses its own `sources` and
its own `.klt/functional-verification/` scratch directory (per "Request",
`sources` and `testbench.search_path` resolve the same way: absolute, or
relative to the request's own directory).

A bench split across two directories is described by listing both:

```json
"testbench": { "module": "test_counter", "search_path": ["bench", "../lib"] }
```

`test_counter` is found in `bench/`, and `from bench_helpers import …` inside
it resolves from `../lib` — no `PYTHONPATH` export in the invoking shell, and
`env.PYTHONPATH` is rejected rather than silently ignored.

The bench directories take precedence over the shell's `PYTHONPATH`, even
when the only directory is the request directory. Use one top-level module
name without commas or surrounding whitespace. Directory names must exclude
the platform's `PYTHONPATH` separator.

Before building, `klt` checks which file Python would import. If a package
such as `bench/test_counter/__init__.py` hides `bench/test_counter.py`, the
run exits **1** and names both files. The same applies to a conflicting
file in the simulator's working directory, which cocotb searches first.

Startup hooks and pytest's `pythonpath` setting can change that order
inside the simulator. For each process, `klt` checks the imported entry
module's path and SHA-256 against the file selected before the build.
The check happens before the first test runs. `klt` refuses the verdict if
it cannot verify the import or either value differs. For example, a run that
writes a new copy into the working directory can cause the next run to exit
**1**. Tests defined in helper files still use the entry module's pin.

`klt` also exits **1** if a Python startup file such as `sitecustomize.py`
has already imported the bench. That copy may come from stale bytecode, so
the file on disk does not show which code ran.

Offline `--check` reads the request's selected file. It ignores run
directories, pytest configuration and startup hooks.

## Out of scope

- **Testbench generation.** `testbench.module` is an input. This verb never
  synthesizes Verilog or Python; who authors testbenches (hand-written per
  block, or eventually generator-assisted the way `klt gen` assists layout)
  is a separate question.
- **Functional coverage.** Structural (line/toggle/branch/expr) coverage
  only — see "Coverage".
- **Waveform indexing/querying and interactive debug.** This verb only
  *names* the trace artifact (`options.trace`, see
  "Request"/"Response"/"Artifacts") -- it does not index or query one.
  [`klt wave build`/`klt wave query`](wave.md) (Epic #1585) is the
  separate, standalone pair of verbs that does: point `klt wave build`'s
  `trace` field at this verb's own `trace` response block (the shapes
  match unchanged) to get a queryable store, then ask it "when did
  `o_valid` first go high after reset?"-shaped questions instead of
  reasoning from RTL and log text. No GUI, no REPL -- both `klt wave`
  verbs are batch/JSON only.
- **Commercial simulators.** cocotb supports several; open-tooling posture
  keeps them out (the same reasoning that excludes Calibre/HSPICE-class
  tools from the LVS and SPICE contracts).
