# `klt synthesize`

Synthesize RTL sources against a resolved standard-cell liberty via
Yosys + bundled ABC — Phase 2 of
[Epic #391](https://github.com/2AMLogic/klayout-tools/issues/391) ("adopt the
digital engine class — Yosys + OpenROAD — RTL→GDS as a first-class `klt`
flow").

```
klt synthesize <request> [--pdk VARIANT] [--pdk-root ROOT] \
    [--verify-equivalence] [--equiv-timeout-s SECONDS] \
    [--equiv-engine yosys|yosys-sequential] \
    [--yosys-timeout-s SECONDS] \
    [--restructure-timing] [--restructure-max-iterations N] \
    [--order-sensitivity N] [--seed S] \
    [--format text|json]
```

This is the build phase carried by two accepted Phase 1 spikes — read them
first; where this document and the code disagree with either, this document
(and the code) win:

- [`docs/design/yosys-synthesis-spike.md`](../design/yosys-synthesis-spike.md)
  (#396) — the invocation shape (a generated `.ys` script, never the `-S`
  shortcut or an ever-growing `-p` string) and the output-parsing recipe
  (`stat -liberty <lib> -json -top <top>` captured via `tee -q -o <path>`,
  never re-derived by parsing `write_verilog`'s netlist).
- [`docs/design/digital-flow-contracts-spike.md`](../design/digital-flow-contracts-spike.md)
  section 4 (#399) — the request/response JSON contract and exit-code table
  this command implements.

Where no standard-cell library exists yet, `pdk.cell_library: "generic"`
synthesizes to Yosys's own gates instead — see
["Generic target"](#generic-target-synthesis-without-a-standard-cell-library).

Like `klt lvs`/`klt sim`, `klt synthesize` takes a **request document** — RTL
sources plus PDK/liberty selection plus optional constraints is richer than a
flag line carries cleanly — not positional RTL file args.

- `<request>` — a path to a request JSON file, e.g. `klt synthesize request.json`.
  Relative paths inside the request (`sources`) resolve against the
  **request file's own directory**. Pass `-` to read JSON from stdin and resolve
  relative input paths against the current working directory.
- `--pdk` — PDK variant to resolve (e.g. `sky130A`); overrides `$PDK`.
  Optional — omit to use `find_pdk()`'s own default search order.
- `--pdk-root` — explicit PDK install root; overrides `$PDK_ROOT` and the
  search order.
- `--verify-equivalence` — gate the produced netlist through `klt equiv`
  against its own source RTL before returning; a non-equivalent or
  inconclusive verdict is a hard failure (exit 1). Off by default. See
  "Equivalence gate" below.
- `--equiv-timeout-s` — overall wall-clock timeout in seconds for the
  `--verify-equivalence` proof (default: `klt equiv`'s own `60`); no effect
  unless `--verify-equivalence` is given. Also bounds the `klt equiv` check
  `--restructure-timing` runs on any netlist it actually resizes.
- `--equiv-engine` — `klt equiv` proof engine for the `--verify-equivalence`
  gate: `yosys` (the default, combinational only) or `yosys-sequential`
  (register-correspondence proof, for designs with flip-flops; a state
  machine Yosys re-encoded is proved through the run's encoding map,
  `fsm_encoding_path`). No effect unless `--verify-equivalence` is given.
  The `--restructure-timing` check stays combinational. Must be re-passed
  with `--check --rerun`.
- `--yosys-timeout-s` — per-invocation Yosys wall-clock budget in seconds
  for this run (default `300`, cap `3600`); overrides the request
  document's `yosys_timeout_s` field, with `$KLT_YOSYS_TIMEOUT_S` between
  them. See "Yosys budget overrides" below. Must be re-passed with
  `--check --rerun`, like `--equiv-timeout-s`.
- `--restructure-timing` — close (or reduce) a setup violation on the
  native `sta` critical path via a bounded cell-resizing loop, when it
  exceeds `constraints.clock_period_ns`. Requires
  `constraints.clock_period_ns` and a working `sta` stage; either missing
  is a hard failure (exit 1). Off by default. See "Timing-driven
  restructuring" below.
- `--restructure-max-iterations` — cap on the number of resize attempts
  `--restructure-timing` makes (default:
  `klayout_tools.restructure.DEFAULT_MAX_ITERATIONS`, `8`); no effect
  unless `--restructure-timing` is given.
- `--order-sensitivity` — `N` (integer ≥ 1): measure how far a semantically
  neutral edit moves `instance_count`/`area_um2`. Those figures depend on
  the **order of the `reg` declarations in the source** by several percent
  (see "Declaration-order sensitivity" below), so the flag re-runs this
  run's own mapping on `N` seeded permutations of the eligible declarations
  of every module the design uses — each reordered within its own module;
  one the `sources` do not declare literally and exactly once is listed in
  `modules_not_permuted` instead — and reports `min`/`median`/`max` of both
  figures beside the as-written
  run in an additive `sensitivity` block. Only complete single-line `reg`
  declarations with no initializer, outside comments and conditionals,
  move; the top-level figures stay the as-written run's. Each variant is
  one more full mapping run. Off by default, and without it the response
  is unchanged. Not valid with `--check`.
- `--seed` — seed for the `--order-sensitivity` permutations (default `0`).
  The same seed gives the same permutations, on any Python version; no
  effect unless `--order-sensitivity` is given.
- `--format` — `text` (default, a human-readable summary) or `json`.

## Engine

`request.engine` is a data field, not a code path (contract spike section
2) — `"yosys"` is the only value implemented today; an unsupported value is
an application error (exit 1). Yosys + its bundled ABC technology mapper are
invoked as a **subprocess** (`yosys -s <script>`) — there is no Python
binding for Yosys the way `klayout.db` already is for `klt lvs`/`klt
extract`. Requires a `yosys` binary on `$PATH`; a missing binary is a clear,
actionable error (exit 1), never a traceback.

**Pinned child environment: `COLUMNS`.** klt spawns Yosys with an explicit
environment that is a copy of its own with `COLUMNS` pinned to `4096`
(issue #5780). Yosys drives `yosys-abc` as an interactive REPL over pipes
and synchronizes on abc echoing the `source <tmpdir>/…/abc.script` command
line; because that echo goes through readline with stdout a pipe (no
window size to query), it falls back to 80 columns. When the echoed line's
width — `len($TMPDIR) + 43` — reaches column 79 (i.e. `$TMPDIR` is 36+
characters), readline wraps the echo: it arrives as a prompt, a carriage
return, and only the tail of the path, with no `source ` token. Yosys's
handshake then never arms and both processes block until the run's
`yosys_timeout_s` watchdog kills it with "did not complete within Ns" —
the run log's last non-empty line is
``2.22.1. Extracting gate netlist of module `…' to `<abc-temp-dir>/input.blif'.``
and the error carries the ABC-stall diagnostic described below.
The pin removes the length sensitivity entirely (mapping results are
unchanged); an inherited `COLUMNS=80` from an interactive shell is
overridden for the child, everything else (`PATH`, `TMPDIR`, PDK vars) is
inherited unchanged.

**Which `yosys` matters.** If the `yosys` resolved from `$PATH` is a YoWASP
(WASI-sandboxed) build — e.g. `yowasp-yosys`, commonly pulled in by `pip
install --user` and installed to `~/.local/bin/yosys`, shadowing a native
distro-packaged `yosys` later on `$PATH` — the run fails with a confusing
`Can't open script file '<path>' for reading: No such file or directory`
error for the generated `.ys` script even though the file demonstrably
exists on disk. The likely cause is that the WASI runtime mounts its own
private scratch directory over `/tmp`, shadowing the host temp directory —
so the failure appears when the request file (and therefore its
request-relative `.klt/synthesize/` run tree) lives under the host temp dir
(a `tempfile.mkdtemp()` scratch area, a pytest `tmp_path`, a CI harness
staging requests in `/tmp`). `klt synthesize` (and `klt equiv`) detects this
exact shape (an existing script path reported as missing) and appends a hint
naming the WASI sandbox as the likely cause. When the script is under the
host temp dir, the hint leads with moving the request file outside it (e.g.
into your checkout or under `$HOME`), which keeps a deliberately pinned
engine; ensuring a native `yosys` build precedes the WASI-sandboxed one on
`$PATH` (e.g. `PATH=/usr/bin:$PATH klt synthesize ...`) is only the fallback,
since it swaps out the engine build. For a script outside the host temp dir
the hint keeps the generic native-`yosys` advice. The same WASI builds have
a separate, second failure mode: a query that exhausts the wasm32 guest's
~4 GiB linear-memory ceiling dies with an unlabelled
`thrown Wasm exception` trap and no `ERROR:` line — `klt synthesize` and
`klt equiv` append a hint for that shape too, and
[`docs/cli/equiv.md`](equiv.md) ("Which binaries are run") documents it
(issue #5804).

The WASI builds also lose ABC's redirected stdout entirely (issue #7010):
the `abc` pass runs ABC in-process and its `stime -p` summary never reaches
the captured `<top>_abc.log`, which on earlier `klt` versions left `timing`
unconditionally `null` even though the mapping itself completed. `klt
synthesize` now stages the engine's own constrained script with the report
widened to `stime -pd`, so ABC additionally dumps its statistics file into
the run directory and a single-region design recovers an integer-precision
`timing` from it (see "`timing`" below for the precision and per-region
limits). Full precision and per-region attribution still need a native
`yosys` — the `PATH=/usr/bin:$PATH` advice above is the workaround when
only the timing figure matters.

`klt synthesize` tells such an engine by its own `yosys -V` line, which
names the toolchain it was built with (`wasi-sdk` / `YoWASP` for the
wheels); every other `yosys` — including one whose `-V` line names nothing
usable — is treated as native, stages no capture and never reads a dump
(issue #9249). ABC opens `stats.txt` in its working directory, so the Yosys
invocation that captures the dump runs **from the run directory**.

With `synthesis.abc_fast: true` or a generic ABC timeout, klt first elaborates
the RTL from the request's repo root (the caller's working directory outside
a repo). This keeps `$readmemh("data.hex", …)` reading the repo's `data.hex`
even when another file with the same name sits beside the source. Default
WASI capture without a generic ABC timeout still runs the entire script from
the run directory. Repo-relative `$readmemh` or `$fopen` paths can then fail
or resolve to a different file. Native Yosys keeps the original working directory.

One post-processing stage is **not** Yosys: after `write_verilog` produces
the mapped netlist, `klt-statime-native` (a compiled Rust extension, called
in process — see "`sta`" below) analyzes that netlist's timing graph. It is
optional and additive: a missing extension reports `"sta": null` and changes
nothing else about the run. The extension is not shipped with the published
`klayout-tools` package, so an installed package always reports `"sta": null`
(see "`sta` is `null`" below).

### Watchdog timeouts ("did not complete within")

Each `yosys -s` invocation uses the resolved [Yosys budget](#yosys-budget-overrides-issue-5773) (default 300 s).
When the watchdog kills the process group, the error names the budget,
the script, and the sibling `.log` file containing both output streams.

When the last non-empty stdout line is the ABC gate-netlist extraction
banner, the error reports that ABC produced no output after extraction.
Check the ABC build bundled with the `yosys` on `$PATH` and the selected
liberty. Raising `yosys_timeout_s` is unlikely to help in this case.
Other timeouts suggest raising `--yosys-timeout-s`, `KLT_YOSYS_TIMEOUT_S`, or
`request.yosys_timeout_s` to allow more time.

### When ABC fails (issue #12100)

An error raised by an `abc` pass ends with the module ABC was mapping and
ABC's own last diagnostic lines (at most six, separated by ` | `):

```
yosys synthesis failed: ERROR: ABC script did not complete successfully --
ABC failed while mapping module 'sub': ** cmd error: unknown command 'bogus_cmd'
```

The module is named as Yosys names it, without the leading backslash. The
lines are what ABC wrote to stderr, then its `Error:` lines, each preceded by
the failing command's output (`map`, for one, explains itself there); a crash
that prints neither gives the last command's output. A constrained run `tee`s
the `abc` pass into `<top>_abc.log`, so both are read from that file, which
holds only this run's output; an unconstrained run reads the process streams.
The text is part of `error.message`: there is no separate field, and the
wording of ABC's lines is ABC's, not a contract.

## Generated `.ys` script

Per the Yosys survey's own recommendation, `klt synthesize` generates a
`.ys` script into `.klt/synthesize/<run_id>/` (next to the request file — the same
"next to the input" default `klt sim`'s `.klt/sim/` artifacts directory
already uses) and invokes `yosys -s <script>`, rather than string-
interpolating an ever-growing `-p` command line. The script is kept as a
debuggable, saveable artifact (`script_path` in the response), never
deleted — the same discipline `klt sim`'s generated corner decks already
follow.

`.klt/` is scratch, regenerable output: add it to your `.gitignore`.

When `script_path` and `netlist_path` read `{"path": null, "scope": "external"}`
the files still exist; see "Artifacts written to `.klt/synthesize/<run_id>/`"
below for when that happens and how to locate them from `run_id`.

The generated script is the Yosys survey's own verified pass sequence, with
the `abc` line carrying the constraint/exclusion flags described below and
one `proc`/`setattr` pair carrying `(* keep *)` from a register to its flop
(see [Fan-out control](#fan-out-control-replicated-drivers-keep_hierarchy)).
[`synthesis.preserve_state`](#keeping-every-register-and-state-encoding-synthesispreserve_state)
adds lines around `synth`, not shown here:

```
read_liberty -lib <liberty path>          # cell library; absent for the generic target
read_verilog -nowb <source-1>             # `-nowb -sv` for .sv/.svh sources
read_verilog -nowb <source-2>
...
setattr -mod -unset whitebox =A:whitebox
read_verilog -lib <macro blackbox>        # one line per `request.macros` entry, in
read_liberty -lib <macro liberty>         #   request order; the entry picks the reader
chparam -set <name> <value> <module>      # only with `request.parameters`
hierarchy -check -top <hdl_toplevel>
proc
setattr -set keep 1 w:* a:keep %i %ci1:+[Q] c:* %i
synth -top <hdl_toplevel> -encfile <fsm encoding path>
dfflibmap -liberty <liberty path> [-dont_use <glob> ...]
tee -q -o <abc log path> abc -liberty <liberty path> -constr <constr path> [-D <picoseconds>] [-dont_use <glob> ...]
clean
[setundef -zero]
[hilomap -hicell <tie-hi cell> <port> -locell <tie-lo cell> <port>]
[clean]
tee -q -o <stats path> stat -liberty <liberty path> -json -top <hdl_toplevel>
write_verilog -noattr <netlist path>
```

The three bracketed lines are emitted together, or none of them: only when the
resolved `pdk.cell_library` has an entry in `_TIE_CELLS` ("Constant ties").

[`synthesis.flatten`](#flattening-before-mapping-synthesisflatten) adds two
lines between `setattr` and `synth`.

**`(* whitebox *)` modules (issue #10949).** Every `read_verilog` of the RTL
`sources` carries `-nowb`, and the reads end with the one `setattr` line. A
module marked `(* whitebox *)` (or `(* lib_whitebox *)`) in `sources` is this
design's own logic, so `klt synthesize` derives, lowers and maps it like any
other module. Left marked, `proc` and `synth` skipped it and `write_verilog`
left it out as a boxed module: the netlist kept `u0`/`u1` naming a module it
did not define, `instance_count` and `area_um2` read zero,
`--verify-equivalence` stopped at the gate side's `is not part of the design`
elaboration error, `outputs.elaborated_design` failed on the module's
processes, and a module-qualified `parameters` override on the module failed
with `selection is empty: $abstract\<module>`. The same reads serve every
pass that re-elaborates the sources (the arithmetic probe and trial runs, the
memory evidence pass, the elaborated-design side invocation), so an adder
inside the module is found and substituted too. The `setattr` follows the
reads because a `-defer` read (any module-qualified `parameters` key) keeps
the attribute on the module's `$abstract` placeholder, which hides it from
the `select` before its `chparam`. It runs **before** the declared macros'
`read_verilog -lib` stubs ("Hard macros"), which keep whatever attribute
their file carries: a macro whose stub is marked `(* whitebox *)` stays an
opaque instance, exactly like a `(* blackbox *)` stub. A `(* blackbox *)`
module in `sources` is unchanged. Every generated `.ys` gains the flag and
the one line; for a design with no such module both do nothing.

`synth` always carries `-encfile <top>_fsm.enc` (issue #10176). Yosys re-encodes
every state machine `synth` detects (`fsm_recode`, `auto` to one-hot), and that
option makes it record the recoding beside the netlist without changing the
netlist: the same run without it writes byte-identical output. The file is
Yosys's own `.fsm`/`.map` text, empty when no state machine was recoded. It is
what lets [`klt equiv`](equiv.md) prove the RTL against this netlist (or a
post-route netlist derived from it, which keeps the encoding): name it as that
request's `fsm_encoding`. `synthesis.abc_timeout_s`'s staged scripts carry the
option on their `synth -noabc` stage, so the map is written in either flow.

`run_synthesize` then applies one post-`write_verilog` text rewrite to the
emitted netlist, stripping any `signed` port/wire qualifier yosys left in
place — see "`signed` stripping" below for why that is not a Yosys pass.

`<liberty path>` is written as `$PDK_ROOT/<path under the resolved PDK install
root>` in the committed `synth_<top>.ys` and as the real absolute path in the
`synth_<top>.run.ys` sibling Yosys is actually handed — see "Embedded paths"
immediately below.

**Embedded paths (issue #1844).** Every path embedded in the script *except*
the resolved liberty is repo-relative when it resolves inside the invocation's
repo — the RTL `sources`/adder sources, and the `.klt/synthesize/<run_id>/` output
paths (`tee -o`, `write_verilog`) — so a `.ys` produced inside a repo can be
committed as a reproducible evidence artifact without leaking the author's
home directory or worktree layout. Such a script is **run with `cwd` set to
that repo root**, which is what makes those relative paths resolve — and
what a cwd-relative `$readmemh` in the RTL resolves against; when no
repo is found for the request at all, every embedded path stays absolute and
the script is run with no `cwd` override, exactly as before this change (see
"cwd-independence" below). On WASI the invocation that captures ABC
statistics runs from the run directory. Fast mapping and runs with a generic
ABC timeout elaborate the RTL separately first (see "Which `yosys` matters"
above), and their mapping script names its files relative to the run
directory. The checkout path can therefore contain a space, as on native
Yosys. Default capture in a single script uses absolute paths.

**The resolved liberty, and `$PDK_ROOT` rehydration (issue #1870).** A PDK
install essentially never lives inside the repo, so repo-relative rewriting
cannot help the one remaining path — and on the common install layouts
(`~/.ciel`, `~/.volare`) that absolute path is home-directory-shaped, which
is why a freshly generated `.ys` still failed `klt env-provenance scan` after
#1844. The top-level script therefore writes the liberty **relative to the
resolved PDK install root**, as `$PDK_ROOT/<path under that root>` — the same
spelling `klt sim`'s `request.models.lib` already accepts and `klt pdk env`
exports. The generated `synth_<top>.ys` is now scan-clean in *every* embedded
path, so committing it leaks nothing:

```console
$ klt env-provenance scan ".klt/synthesize/<run_id>/synth_counter.ys"
clean: 0 leak(s) in 1 file(s)            # exit 0
```

Yosys does **not** expand environment variables in a script file, so the
committed form cannot also be the executed form. That difference is an
explicit, named artifact rather than an implicit assumption: every run also
writes the **rehydrated sibling `synth_<top>.run.ys`** — byte-identical to
the committed script apart from its one-line header block and the substituted
liberty — and it is that sibling `klt synthesize` hands to Yosys. The
response names both: `script_path` (the artifact to commit) and
`run_script_path` (the artifact that ran). Both are kept, never deleted.

Rehydrating a *committed* script on another machine is the same one
substitution, and needs nothing from `klt`:

```console
$ sed "s|\$PDK_ROOT|$(klt pdk find --format json | jq -r .root)|g" \
    ".klt/synthesize/<run_id>/synth_counter.ys" > /tmp/synth_counter.run.ys
$ yosys -s /tmp/synth_counter.run.ys            # run from the repo root
```

`klayout_tools.synthesize.rehydrate_script_text(text, pdk_root=…)` is the
same transformation as an importable function. Which install root to
substitute is pinned by the response's `provenance.pdk` (name + version) and
`provenance.deck` (liberty name + content hash) — so "which liberty this
script was mapped against" remains checkable by identity, never by location.

Two deliberate residuals:

- `synth_<top>.run.ys` carries the real absolute liberty path, so it is
  machine-specific and **is not commit-safe** — scanning it will (correctly)
  report the same `home-path` findings the single script used to. Its own
  first line says so. Commit `synth_<top>.ys`, not its `.run.ys` sibling.
- A liberty that does not resolve inside the resolved PDK root (a hand-placed
  vendor library, say) keeps the absolute form and no sibling is written:
  emitting a token that would rehydrate to the wrong file is worse than
  losing machine-independence for that case.

**cwd-independence.** The pre-#1844 invariant — every embedded path absolute,
so the script runs correctly from any working directory — is preserved for
every script this command writes *other* than the top-level production one
(the arithmetic-candidate trial scripts, the ABC probe, and the baseline
re-derivation script all still embed only absolute paths and are still run
with no `cwd`), and for the top-level script too whenever the request does
not resolve inside a repo. Where relative paths *are* written, the pairing is
explicit and local: the same `repo_root` is both the rewrite base and the
`cwd` the script is run with. That pairing is the rule on every native
`yosys`. Only a WASI-sandboxed engine (identified by its `yosys -V` line,
issue #9249) stages the statistics-dump capture (issue #7010), and only then
does the script containing the Liberty pass run from its own run directory.
A separate frontend script keeps the original working directory for the
production run or trial.

### Read order and generated-name numbers

The script's read order is fixed; the request cannot change it:

1. the cell library (`read_liberty -lib`);
2. `sources`, in request order, then the `whitebox` `setattr`;
3. each [hard macro](#hard-macros-requestmacros) declaration, in `macros`
   order;
4. `chparam`, then `hierarchy`.

The mapping script, the memory-evidence script and the elaborated-design
scripts all follow it. The arithmetic probe reads no cell library and otherwise
matches. The second elaborated-design script loads each liberty with
`read_rtlil` at the same position.

Yosys numbers the names it generates, such as the `1` in
`inc$func$src/top.v:5$1.a`, from one counter for the whole run:

- A number assigned **while a source is read** comes before any macro model is
  parsed, so the model does not move it.
- A number assigned **when `chparam` or `hierarchy` elaborates a module** comes
  after every read, so the macro models count towards it. This applies to a
  `chparam` override, a parameterised instance, and every module when a
  module-qualified `parameters` key adds `-defer`.

To get the same numbers from a separate Yosys run, read the same files with the
same flags in the same order. Look in the first script of the run,
`synth_<top>.frontend.ys` or `synth_<top>.pre_abc.ys` when present, otherwise
`synth_<top>.ys`. For example, take `src/top.v`:

```verilog
module top(input clk, input [3:0] d, output reg [3:0] q, output [3:0] m);
  function [3:0] inc(input [3:0] a);
    inc = a + 4'd1;
  endfunction
  always @(posedge clk) q <= inc(d);
  mymacro u_m(.clk(clk), .a(q), .y(m));
endmodule
```

and the macro model `src/mymacro.v`:

```verilog
module mymacro (input clk, input [3:0] a, output reg [3:0] y);
  reg [3:0] mem [0:3];
  always @(posedge clk) begin
    mem[a[1:0]] <= a;
    y <= mem[a[3:2]];
  end
endmodule
```

With `"sources": ["src/top.v"]`, `"macros": [{"cell": "mymacro",
"verilog_blackbox": "src/mymacro.v"}]` and `synthesis.preserve_state`,
`netlist_name_map` reports `inc$func$src/top.v:5$1.a`. This script, run with
`yosys -s` from the same directory, lists that name:

```
read_liberty -lib <liberty path>
read_verilog -nowb src/top.v
setattr -mod -unset whitebox =A:whitebox
read_verilog -lib src/mymacro.v
hierarchy -check -top top
proc
select -list w:inc*
```

Moving the `src/mymacro.v` read above `src/top.v` gives `$2.a` instead. How far
a model moves the counter depends on its body: a model with an empty body does
not move it here (measured on Yosys 0.67).

### Artifacts written to `.klt/synthesize/<run_id>/`

Each invocation exclusively creates a new directory beneath the request file's
`.klt/synthesize/` directory. The response's additive `run_id` identifies it;
all existing `{path, scope}` fields retain their meaning and refer to this
invocation's files. There is no mutable "latest" alias. Earlier successful and
failed runs are retained, including arithmetic trials, baseline scripts, and
equivalence artifacts. Callers manage retention; this command does not prune them.

Ordinary requests omit `run_id` and receive a generated `run-<UUID hex>` ID.
A pipeline that must prepare a downstream request in advance may supply its own
`run_id`: 1–64 ASCII letters, digits, underscores, or hyphens, starting with a
letter or digit. An existing directory is an error, even after failure; retry
with a new ID. Exclusive directory creation also rejects concurrent callers
that supply the same ID, while automatically allocated runs remain isolated.

#### When paths are reported as `scope: "external"`

`netlist_path`, `script_path`, and the other `{path, scope}` fields report
`{"path": null, "scope": "external"}` when the path cannot be expressed
relative to a repository. There are three causes:

1. No ancestor of the request file's directory holds a `.git` entry (an
   exported or copied tree, a scratch directory). A `.git` *file*, as in a
   git worktree, counts.
2. The path lies outside that repository (e.g. an absolute `outputs.dir`
   elsewhere).
3. The repository ignores the request file's directory (`.gitignore` names
   it, e.g. `scratch/`), although the request is inside that repository
   (issues #9454, #9460).

The redaction affects only the reported path, never where the files are
written, and `netlist_sha256` is still computed from the real file.

For the files a run writes it is the request file's directory that decides,
not where a file lands. An ignored `.klt/` under a tracked request directory
still reports `scope: "repo"`, and so does an ignored `outputs.dir`; a
tracked `outputs.dir` chosen from an ignored request directory still reports
`external`. An *input* is judged by its own ignore status instead: a
`macros[]` entry whose file git ignores reports `external` even from a
tracked request directory — both rules in
[`docs/json-contract.md`](../json-contract.md#path-fields-envelope-vs-plain-string-issue-2073).
In the third case the `run_id` advice below applies unchanged, and `klt`
prints one `klt: warning:` line on stderr naming the ignored directory
(#10993).

To find the artifacts when paths are redacted, use the response's `run_id`:
they are in `<request dir>/.klt/synthesize/<run_id>/`, where `<request dir>`
is the directory containing the request file you passed. Set `outputs.dir`
(below) to choose a stable location instead.

A request may instead choose the directory with `outputs.dir` (a non-empty
string, relative to the request file's directory unless absolute). It *is* the
run directory: every artifact that would go to `.klt/synthesize/<run_id>/` is
written there and the `{path, scope}` fields report it, so the netlist lands at
a stable, caller-chosen path (an absolute path outside the repo reports
`scope: "external"`). The directory is claimed exclusively: it must not exist
or must be an empty directory; a non-empty one is an error and nothing in it is
overwritten. `outputs.dir` together with `run_id` is an error, unknown keys
inside `outputs` are rejected, and the response `run_id` is the directory's
basename. Requests without `outputs` behave exactly as above. The other
`outputs` key is `elaborated_design` (boolean, default `false`), which opts
into the pre-mapping design described under
[`elaborated_design`](#elaborated_design-the-design-before-mapping).

This stable path is the recommended way to wire a committed
`klt place-and-route` pair: that command's `netlist` request field can name
`outputs.dir`'s `<top>_synth.v` directly, and the committed pair re-runs once
the directory is cleared — see [`place-and-route.md`](place-and-route.md)'s
`netlist` request-field row.

A zero engine exit is insufficient: the current run must contain a readable,
nonempty netlist, parseable synthesis statistics, and its ABC log when the
library enables ABC constraints. Missing artifacts fail explicitly. A current
ABC log without a readable `stime` summary falls back to the run's ABC
statistics dump (see "`timing`" below); when that cannot attribute a delay
either, the run produces `timing: null` and a `timing_unavailable` warning,
and any requested clock target remains unverified.
Unknown-library capability warnings still describe unavailable ABC constraints.

Provenance hashes are computed before engine execution. Before returning,
synthesis checks the declared RTL files, request file, and resolved Liberty for
replacement or changes in size, modification time, or change time. A changed
or removed input causes an error, including edits that restore the old bytes.
The guard spans optional arithmetic, equivalence, restructuring, and baseline
analysis. **This is a mutation check on declared inputs, not a snapshot of
transitive Verilog includes or an immutable copy of the PDK.** Keep those
untracked dependencies stable while the run executes.

This changes the former fixed `<request_dir>/.klt/synthesize/<top>_synth.v`
convention. Consume the response paths, or reconstruct the request-relative
path using this response's `run_id`; do not search for a newest directory.
For a request outside any repository, or in a directory its repository
ignores, the normalized path remains `{"path": null, "scope": "external"}`,
and `run_id` still identifies the retained directory next to that request.

| File | Contents |
| --- | --- |
| `synth_<top>.ys` | The generated Yosys script (`script_path` in the response) — the **commit-safe** form, with the liberty written as `$PDK_ROOT/…` (issue #1870). |
| `synth_<top>.frontend.ys` / `<top>_frontend.il` | Fast WASI capture without an ABC timeout. The first script saves the elaborated design as RTLIL for `synth_<top>.ys`. To replay, run the frontend from the original working directory first, using its `.run.ys` sibling if present. |
| `synth_<top>.run.ys` | The rehydrated, **runnable** sibling (`run_script_path` in the response) — identical apart from its header block and the substituted absolute liberty path. This is the script Yosys is invoked on; it is machine-specific, so commit `synth_<top>.ys` instead. Absent (and `run_script_path` equal to `script_path`) when the liberty resolved outside the PDK install root, no token was written, **and** no statistics-dump capture was staged — on a WASI-sandboxed engine (issue #7010, #9249) the capture makes the sibling exist for its own sake, with paths that resolve from the run directory. Start Yosys there to replay it. |
| `<top>_synth.v` | The mapped gate-level netlist (`netlist_path`). |
| `<top>_fsm.enc` | The FSM encoding map `synth -encfile` wrote (issue #10176; `fsm_encoding_path` in the response): `.fsm <module> <signal>` and one `.map <RTL bits> <netlist bits>` line per state of every state machine Yosys re-encoded. Empty — and reported as `null` — when there was none. It is an input to a later `klt equiv`, not to this run's own proof: the gate reads it from the run directory. |
| `<top>_latch_map.v` | The generated `techmap` rule file for `request.latch_map` (`latch_map.techmap_path`) — present only when the request sets `latch_map`. Commit-safe. |
| `<top>_stats.json` | The captured `stat -liberty … -json` output this command parses for `instance_count`/`area_um2`. |
| `<top>_hierarchy_stats.json` | The `stat -json` taken just before `flatten`, naming every module the design uses — present only with [`synthesis.flatten`](#flattening-before-mapping-synthesisflatten). |
| `<top>_pre_map_stats.json` | The `stat -json` taken just before `dfflibmap`, after `synth` and the `latch_map` `techmap` — where every inferred latch is still a `$_DLATCH_*_` primitive unless `latch_map` already mapped it. The file `structural.latches` is read from (issue #10775). |
| `<top>_abc.constr` | The generated two-line ABC constraint file (`set_driving_cell` / `set_load`) — present only for a `cell_library` with a constraint-table entry (see below), and never on the [`abc_genlib`](#genlib-mapping-for-small-libraries-synthesisabc_genlib) path. |
| `<top>_abc.genlib` | The gate library `abc -genlib` mapped through (`synthesis.abc_genlib.path` in the response) — present only with `synthesis.abc_genlib`: one `GATE` per usable Liberty cell, generated from its `area` and pin `function` attributes, plus three placeholder gates. A run artifact like the script: the generated `.ys` reads it from the run directory, so it replays with the script. |
| `synth_<top>.run.log` | Captured stdout and stderr for the executed script, retained on success, nonzero exit, and timeout. Named `synth_<top>.log` when no rehydrated script is needed; trial/probe/baseline scripts have their own sibling logs. Abrupt process interruption preserves files already written. |
| `<top>_abc.log` | The captured `abc` pass output, including ABC's own `stime -p` summary line this command parses into `timing` — same file, same `tee -q -o` discipline as the stats capture. |
| `abc_stime_capture.script` | The staged ABC script (issue #7010) used instead of the `abc` pass's built-in one on the constrained mapping path: the engine's own documented constrained script — parsed from `help abc`, so the selected mapping commands are preserved, `-D` substitution included — with the `stime` tail widened to also dump statistics. Written only on a WASI-sandboxed engine — one whose `yosys -V` line names the WASI toolchain (issue #9249) — and only when that engine's help documents the script in the parsed shape; never on a native `yosys`. |
| `stats.txt` | ABC's own `stime -d` statistics dump (issue #7010), written into the run directory because a WASI-sandboxed engine executes Yosys from there; never written on a native `yosys` (issue #9249). Read only when the captured ABC log carries no readable `stime` summary, and only in its unambiguous single-record form (see "`timing`"). ABC appends to this file — a manual replay of the run script adds records to it. |
| `<top>_memory_evidence.ys` / `.log` | The side memory-evidence script (`memory_mapping.script_path`) and its captured log (issue #2745). Never the production script; see "`memory_mapping`" below. **Commit-safe** when its sources and `outputs.dir` sit inside the repo: those paths are written repo-relative (anything outside the repo stays absolute). |
| `<top>_blackboxes.txt` | The evidence script's `select -list =A:blackbox =A:whitebox` output, read for `blackbox_modules`. |
| `<top>_memory_elaborated.json` / `<top>_memory_pre_lowering.json` | The evidence script's two `stat -json` captures — the `elaborated` and `pre_lowering` stages `memory_mapping` is derived from. |
| `<top>_elaborated.json` | The design as elaborated, before any mapping — Yosys `write_json` after `hierarchy -check -top -purge_lib` and `proc` (`elaborated_design_path`): the design and only the blackboxes it instantiates. Present only when the request sets `outputs.elaborated_design`; see "[`elaborated_design`](#elaborated_design-the-design-before-mapping)". |
| `<top>_elaborated.ys` / `.run.ys` / `.log` | The script that writes the elaborated design (`elaborated_design_script_path`), its rehydrated runnable sibling (only when the script holds a `$PDK_ROOT` path) and captured log (`<top>_elaborated.log`; `<top>_elaborated.run.log` for the sibling). The `.ys` is **commit-safe** like `synth_<top>.ys`. Present only with `outputs.elaborated_design`. |
| `<top>_elaborated_cells.ys` / `.run.ys` / `.log` | The discovery script, its rehydrated sibling and the execution log. Present only with `outputs.elaborated_design`. |
| `<top>_elaborated_cells_<N>.il` / `<top>_elaborated_cells.il` | RTLIL declarations for the instantiated Liberty cells. Each numbered file corresponds to one Liberty read in production order (the standard-cell library is 0). The combined file gives those interfaces stable port numbers after instances have been connected by name. |

### ABC mapping effort

Use the optional top-level `synthesis` object to select ABC mapping effort and a wall-clock budget.
The same object carries [`memory_nordff`](#keeping-registers-out-of-memory-read-ports-synthesismemory_nordff),
[`flatten`](#flattening-before-mapping-synthesisflatten),
[`preserve_state`](#keeping-every-register-and-state-encoding-synthesispreserve_state)
and [`tie_undriven`](#tying-undriven-nets-synthesistie_undriven), which are
independent of the settings below.

| Request | Generic mapping | Standard-cell mapping |
| --- | --- | --- |
| Omit `synthesis` | Yosys `synth -top` internal ABC pass | Yosys default Liberty script |
| `{"synthesis":{"abc_fast":true}}` | `synth -noabc -top`, then generic `abc -fast` and `opt -fast` | `abc -liberty … -script +…` with `-constr`, otherwise `abc -fast -liberty` |
| `{"synthesis":{"abc_script":"scripts/map.abc"}}` | Yosys `synth -top` internal ABC pass | `abc -liberty … -script` with the specified file |
| `{"synthesis":{"abc_fast":true,"abc_script":"scripts/map.abc"}}` | `synth -noabc -top`, then generic `abc -fast` and `opt -fast` | `abc -liberty … -script` with the specified file |
| `{"synthesis":{"abc_genlib":true}}` | Yosys `synth -top` internal ABC pass | `abc -genlib <top>_abc.genlib` — a gate library generated from the liberty ([below](#genlib-mapping-for-small-libraries-synthesisabc_genlib)) |

Without a custom script, `abc_fast: true` reduces effort on both passes.
For generic and unconstrained Liberty mapping, builds without `-fast` use
the equivalent Yosys 0.67 commands inline. With `-constr`, klt inlines the
built-in fast Liberty script even on builds that support `-fast`.
It runs `strash; dretime; map; cleanup; buffer; upsize; dnsize; stime -p`.
The `cleanup` step removes dangling gates left by `map` that would make
`buffer` fail with `node N has no fanout` (#12647). A delay target adds
`retime -o -D <ps>` after `dretime` and passes `-D <ps>` to `map`, `upsize`
and `dnsize`. On WASI builds klt uses `stime -pd` to recover timing from the
statistics dump (issue #7010). For fast mapping with this capture, klt runs
the frontend separately and reloads its RTLIL checkpoint before `synth`.
Each invocation gets the configured Yosys timeout. If `abc_timeout_s` is
set, the three stages below already separate elaboration from mapping.

A custom script applies only to standard-cell mapping so it can refer to the
target library. Use it to choose a delay-oriented mapper (see "Delay-oriented
mapping script" below). To report ABC timing on native Yosys, include
`stime -p` and enable the appropriate ABC constraints. On WASI, klt skips
statistics capture for custom scripts. Use `--verify-equivalence` to check
the resulting gate-level netlist against the source RTL.

If the generic pass takes too long to reach your Liberty script, set
`abc_fast` to `true` alongside `abc_script`. Only the generic pass uses
fast mapping (`abc -script +strash;dretime;map` on builds without `-fast`).
The Liberty pass runs the supplied file unchanged. Omitting `abc_fast` or
setting it to `false` keeps the default generic effort. Either choice works
with [`abc_timeout_s`](#generic-abc-timeout-and-pre-abc-checkpoint).

`abc_script` names a file relative to the request directory (the working
directory for stdin). A leading `+` is a literal filename character. klt
snapshots the file beside the generated script and records its
request-relative path and SHA-256 in both
`synthesis.abc_script` and `provenance.abc_script`.

The report echoes `abc_fast`, `abc_script` (null without a script), and
`reduced_passes` when the request includes `synthesis`. For Liberty mapping,
`abc_fast: true` records `["synth_internal", "liberty"]` with or without a
custom script. At default generic effort, a custom script records
`["liberty"]` and the default Liberty pass records `[]`. Both `--check` and
`--check --rerun` detect changes to the generic effort or script bytes.

A signoff item 1 citation carries the same disclosure and uses the usual
structural grading. A run that mapped through a generated gate library adds
an `abc_genlib` key to the same object. See
[Genlib mapping](#genlib-mapping-for-small-libraries-synthesisabc_genlib).

If a custom script leaves generic combinational cells such as `$lut` in the
netlist, synthesis fails and names the unmapped cell types. Signoff also checks
these counts when grading a saved custom-mapping report. Declared hard macros
and expected latches retain their usual grading.

#### Delay-oriented mapping script (issue #10909)

The default Liberty script can share one gate between two registers with
complementary D inputs and hang an inverter on the other output. If the shared
gate sits on a register's own Q, that register's feedback path is two cells
deep, and `constraints.clock_period_ns` does not steer the choice: for the
design below the default gave the same two cones at 0.2, 1.0 and 10.0 ns and
with no period. `synthesis.abc_script` is the supported way to choose a
different mapper.

`toggle.v` has one register whose D is built from its own Q, and a second
whose D is the complement of the first:

```
module toggle(input clk, input rst_n, output reg q, output reg qn);
  always @(posedge clk) begin
    q <= rst_n & ~q;
    qn <= ~(rst_n & ~q);
  end
endmodule
```

`delay_map.abc` runs ABC's `map` instead of the `&nf` mapper the default
script uses, and gives it no delay target:

```
strash
dch -f
map -p
buffer
upsize
dnsize
stime -p
```

`request.json`:

```json
{
  "schema": "klt.synthesize.request/1",
  "engine": "yosys",
  "sources": ["toggle.v"],
  "hdl_toplevel": "toggle",
  "pdk": {"cell_library": "gf180mcu_fd_sc_mcu7t5v0", "corner": "tt_025C_3v30"},
  "constraints": {"clock_period_ns": 1.0},
  "synthesis": {"abc_script": "delay_map.abc"}
}
```

```console
$ klt synthesize request.json --verify-equivalence --equiv-engine yosys-sequential
```

Measured on Yosys 0.67+post with gf180mcuD `tt_025C_3v30`, with the drive
suffix left off the cell names:

| Mapping | `q`'s D | `qn`'s D |
| --- | --- | --- |
| Default script | `and2(clkinv(q), rst_n)`: two cells from Q | `nand2(clkinv(q), rst_n)` |
| `delay_map.abc` | `nor2(inv(rst_n), q)`: one cell from Q | `nand2(inv(q), rst_n)` |

The default put the inverter on `q` at each of the install's other 14 corners
as well, and `delay_map.abc` kept `q`'s D one cell from Q at all 15. The
script costs a fourth combinational cell. `--equiv-engine yosys-sequential`
proved its netlist equivalent to the RTL (see "Equivalence gate" for why a
design with registers needs that engine).
`tests/test_synthesize_abc_delay_recipe.py` runs this request.

`map` is the step that differs from the default script: on this design it
gave the same cells without `-p` and without `dch -f` (`-p` is ABC's power
option, `yosys-abc -c 'map -h'`). What the recipe relies on is that `map`
runs with no delay target.

The recipe has four limits.

- **It replaces the whole Liberty script.** Keep the last four lines of
  `delay_map.abc`. `buffer; upsize; dnsize` is the buffering and sizing the
  default script runs under `-constr`; without them the cells keep the drive
  strengths `map` picked (`nor2_1` and `clkinv_1` here, instead of `nor2_2`
  and `inv_2`). Without `stime -p` the ABC log carries no timing summary, so
  `timing` is `null` and the report adds a `timing_unavailable` warning. The
  script also leaves out the default's `&fraig -x; scorr; dc2; dretime`
  optimisation and retiming steps, so compare area on your own design before
  adopting it.
- **`constraints.clock_period_ns` does not reach a custom script, and `map`
  should not be given a target by hand.** Yosys substitutes `{D}` only into
  its own built-in scripts. A custom script is `source`d as written, and
  ABC rejects a literal `{D}`, so `map -D {D}` fails the run. The run above
  still passed `-D 1000` to `abc` and echoed `timing.delay_target_ps: 1000`,
  but no line of `delay_map.abc` saw a target. That is what keeps `q`'s D one
  cell from Q. With a literal target the design meets, `map` shared one gate
  between the two outputs and hung the inverter on one of them, as the
  default script did here: on `qn` with `-D 1000` at `tt_025C_3v30`, and back
  on `q` with `-D 400` at `ff_125C_5v50`.
- **It cannot name a path.** `map` and `&nf` each take one global `-D`, and
  nothing in the request or the script says which path must stay shortest.
  The recipe kept `q`'s D one cell from Q on this design only; another design
  may still get the inverter, and the script cannot be told which register to
  protect.
- **It did not give `qn` a single-cell D here.** `qn`'s D is
  `nand2(inv(q), rst_n)`: the inverter on `q` moved from `q`'s own path to
  `qn`'s.

### Generic ABC timeout and pre-ABC checkpoint

Set `synthesis.abc_timeout_s` to a finite number of seconds greater than zero
and at most 3600. It works with any ABC effort setting. The report records the
budget in `provenance.abc_timeout_s`. Without it, mapping uses one invocation
except for fast WASI capture, which uses two.

With a budget, Yosys runs three scripts in order.

1. `synth_<top>.pre_abc.ys` elaborates the sources and runs `synth -noabc`.
   It saves the generic-gate design in `<top>_pre_abc.il` and
   `<top>_pre_abc.v`, and writes `stat -json` to `<top>_pre_abc.json`.
2. `synth_<top>.generic_abc.ys` reloads the RTLIL, runs generic ABC at the
   selected effort, and writes `<top>_post_abc.il`. The ABC budget applies
   to this invocation, including its checkpoint I/O.
3. `synth_<top>.ys` reloads the result, runs `opt -fast`, maps against the
   Liberty library, and writes the usual outputs. This stage and the first use
   the regular Yosys timeout. Use the rehydrated `.run.ys` sibling for each
   script that contains a PDK token.

If the second invocation times out, the CLI emits an inconclusive report on
stdout and exits 4. For example, a run with `--verify-equivalence` can
report these fields.

```json
{
  "status": "inconclusive",
  "reason": "abc_timeout",
  "partial": {
    "stage": "pre_abc",
    "netlist_path": {"path": ".klt/synthesize/demo/adder_pre_abc.v", "scope": "repo"},
    "stats_path": {"path": ".klt/synthesize/demo/adder_pre_abc.json", "scope": "repo"},
    "cell_counts": {"$_AND_": 2, "$_XOR_": 1},
    "abc_timeout_s": 1
  },
  "equivalence": {"status": "not_run", "reason": "abc_timeout"}
}
```

`partial.cell_counts` counts leaf instances by type in the generic design
before Liberty mapping. The report omits `netlist_sha256`, `structural`,
`area_um2`, and `timing`. It cannot satisfy signoff item 1. Equivalence
and timing restructuring each report `not_run` when requested.
In an automatic adder sweep, each trial has its own ABC budget. A timed-out
trial is disqualified and the remaining candidates can still complete.

Cheap `--check` returns `drifted` (exit 3). Its `netlist_sha256` check
has `match: false` because the report has no mapped netlist hash — a missing
baseline, not the `unverifiable` (exit 4) a recorded hash gets when its
netlist cannot be read. A full `--rerun` compares the outcome, reason, stage
and cell counts across run directories.
The budget and output paths are bookkeeping. Host load can let an identical
request finish mapping on a later run, which produces genuine outcome drift.

### Keeping registers out of memory read ports (`synthesis.memory_nordff`)

Yosys `synth` can turn a large `case` table into a ROM, then merge the
register that addresses it into the ROM's read port. The netlist then holds a
different set of flip-flops from the RTL: a 4-bit address register in front of
an 8-bit table can come out as 10 flip-flops. `klt equiv`'s
[`yosys-sequential`](equiv.md#register-transition-check-issue-8185) engine
pairs registers one to one by name, so its register-transition check reports
`unsupported: incomplete register map` for such a netlist.

```json
{"synthesis": {"memory_nordff": true}}
```

`memory_nordff` is a boolean, `false` when omitted. `true` adds Yosys's
`synth -nordff` flag, which stops flip-flops being merged into memory read
ports. ROM inference itself still happens.

- It applies to **every** memory read port, RAM as well as ROM, so it can
  change `area_um2`, `instance_count` and timing. Leave it off unless a flow
  needs register correspondence with the RTL.
- Every pass that runs `synth` carries it: the mapping script, the
  `synth -noabc` stage of an
  [`abc_timeout_s`](#generic-abc-timeout-and-pre-abc-checkpoint) run,
  arithmetic and declaration-order trials, and the memory-evidence script.
  It combines with `abc_fast` or `abc_script`.
- The report's `synthesis` block records `"memory_nordff": true`. The key is
  absent when the option is off, and so is the flag in the generated script.
- It does not stop FSM re-encoding, which also changes the register set, or
  any of the other removals
  [`preserve_state`](#keeping-every-register-and-state-encoding-synthesispreserve_state)
  prevents.

### Keeping every register and state encoding (`synthesis.preserve_state`)

Yosys `synth` removes, merges and re-encodes registers. It re-encodes a state
machine it detects, folds two flip-flops with the same `D` into one, and drops
a flip-flop whose output nothing reads or whose value never changes. A
register-by-register proof between RTL and netlist needs all of them.

```json
{"synthesis": {"preserve_state": true}}
```

`preserve_state` is a boolean, `false` when omitted. `true` keeps every
flip-flop Yosys infers from the RTL, and every latch something reads, one cell
per bit, in every module, with no change to the RTL:

- A `case`-coded state register keeps its RTL width and encoding. `synth`
  runs with `-nofsm`, no encoding map is requested, and
  [`fsm_encoding_path`](#response) is `null`.
- Registers with the same `D` stay separate, and a register nothing reads
  stays.
- A register with a constant `D`, and the constant bits of a partly constant
  vector, stay as flip-flops fed by a constant (a tie cell on a library that
  has one). So do a register fed only by itself, one with a constant clock or
  an always-active reset, and a latch something reads.
- A register that addresses a ROM or a memory read port is not merged into it,
  with or without `memory_nordff`.
- Cells the RTL instantiates from the library or a macro stay.
- A clock enable or synchronous reset stays as logic in front of a plain
  flip-flop: none is folded into an enable or synchronous-reset flip-flop.

When `proc` infers flip-flops for a function or task called in a clocked
block, `preserve_state: true` keeps each bit of its arguments, locals and
result. This includes a variable declared in a named block inside a function.
A loop variable declared as `integer i` or in the loop header as
`for (int i = 0; ...)` keeps all 32 bits.

**Not covered:**

- **A latch nothing reads.** `proc` infers one for a temporary or loop variable
  assigned in only some branches of an `always @*` block, and nothing uses its
  stored value. `warnings` still reports it as `latch_inferred`. A latch that is
  read is kept.
- **Memory arrays.** A register array Yosys infers as a memory becomes
  flip-flops inside `synth`'s memory passes, which may remove or reduce it: an
  array that is never read, for example, disappears. Read
  [`memory_mapping`](#memory_mapping-inferred-memory-evidence). Unless its
  `status` is `none_detected`, `warnings` carries a `preserve_state_memory`
  entry. A ROM built from a `case` table counts as a memory there and holds no
  state.
- **Private frontend temporaries.** For example, the flip-flops `proc` creates
  for a memory write's address, data and enable can be optimized away.
  Variables declared in unnamed RTL blocks and loop headers are kept even
  when Yosys gives them private names.
- A `reg` for which Yosys's `proc` pass infers no flip-flop or latch, such as
  one assigned only in an unreachable branch, is not state to Yosys.

`synth` has no option that does this. `opt_dff` removes constant flip-flops
even when they carry `keep`, so the script retypes each flip-flop to a
`__klt_state_*` blackbox right after `proc` and restores its type before
`dfflibmap`. Every pass that runs `synth` does the same: the mapping script,
the `synth -noabc` stage of an
[`abc_timeout_s`](#generic-abc-timeout-and-pre-abc-checkpoint) run, arithmetic
and declaration-order trials, and the memory-evidence script. The option
combines with `abc_fast`, `abc_script`, `abc_genlib`, `memory_nordff` and the
[generic target](#generic-target-synthesis-without-a-standard-cell-library).
It can change `area_um2`, `instance_count` and timing. The report's
`synthesis` block records `"preserve_state": true`; with the option off the key
is absent and the generated script is unchanged.

On a completed run with `preserve_state: true`, the response's
`netlist_name_map` maps each identifier changed by source-path normalization
back to the original Yosys identifier, with its source directory made portable
(see below). Look up the base name without
the Verilog escape or its terminating space, then apply the bit index. Use
the name itself for a missing key. For example, the map can contain

```json
{"bump$func$ex.v:14$2.x": "bump$func$src/ex.v:14$2.x"}
```

The values carry no host directory, so the report stays safe to commit:

| Source file | Directory in the value |
| --- | --- |
| Inside the repository | Relative to the repository root, as Yosys wrote it |
| Outside the repository, under the request file's directory | Relative to the request file's directory |
| Anywhere else | `external-N/`, where `N` numbers the distinct directories: those of the files handed to Yosys first, in order, then those of included headers |

Two sources with the same basename have separate entries for their renamed
identifiers. If removing directories would give two identifiers the same name,
the netlist adds a free `$klt$N` suffix and the map records that spelling.
`--rerun` regenerates the map for its own run directory and compares the digest
of the final netlist.

For pairing with a separate `proc` run, use the same Yosys frontend, source
order and elaboration settings. That run writes the paths you give
`read_verilog`, so match the directory part of a value against your own
spelling of the same file. The number after the line in a name such as
`bump$func$src/ex.v:14$2.x` comes from a global Yosys counter. Reading an
extra file first, a macro model included, can change it: this command reads
macro declarations **after** `sources` (see
[Read order and generated-name numbers](#read-order-and-generated-name-numbers)).
Yosys also assigns private wires, including
some loop-header variables, numbered names such as `_05_` at `write_verilog`.
Those numbers can differ between a standalone `proc` export and a mapped
netlist.

### Flattening before mapping (`synthesis.flatten`)

By default the module hierarchy survives synthesis and ABC maps each module on
its own, so it cannot optimize a combinational path that crosses a module
boundary.

```json
{"synthesis": {"flatten": true}}
```

`flatten` is a boolean, `false` when omitted. `true` adds these lines to the
generated script, after `proc` (and after any
[adder substitution](#arithmetic-architecture-adders)) and before `synth`, so
the flattening happens before any mapping:

```
tee -q -o <top>_hierarchy_stats.json stat -json -top <hdl_toplevel>
flatten -noscopeinfo
```

- **A `(* keep_hierarchy *)` module stays a separate module**, with its own
  `modules` row. So does an instance that carries the attribute. Unmarked
  modules below a kept one are flattened into it.
- Blackboxes — [hard macros](#hard-macros-requestmacros), `(* blackbox *)`
  modules and library cells the RTL instantiates — stay instances.
- Child modules are gone from the netlist and from
  [`modules`](#modules-per-module-area-and-cell-counts) and
  [`memory_mapping`](#memory_mapping-inferred-memory-evidence): a child's
  memory is reported under the module it was flattened into, once per
  instance. Their nets and registers are renamed with the instance path
  (`\u_bank.r0`).
- `-noscopeinfo` prevents each dissolved instance from adding a bookkeeping
  cell to `instance_count`. On older Yosys builds such as 0.33, plain
  `flatten` already has this behavior and the script omits the flag.
- Every script that maps the design carries the passes: the mapping script,
  the pre-ABC stage of an
  [`abc_timeout_s`](#generic-abc-timeout-and-pre-abc-checkpoint) run,
  arithmetic and declaration-order trials, and the memory-evidence script
  (without the first line). It combines with every other `synthesis` setting.
- The report's `synthesis` block records `"flatten": true`. The key is absent
  when the option is off, and so are the lines in the generated script.
- [`outputs.elaborated_design`](#elaborated_design-the-design-before-mapping)
  is not affected; it stays hierarchical.

Flattening changes `area_um2`, `instance_count` and timing, in either
direction.

### ABC constraints, delay target, and cell exclusions

`abc -liberty <lib>` **without** `-constr` skips ABC's own
`buffer; upsize; dnsize; stime -p` tail entirely (`yosys -p 'help abc'` —
those four steps are `-constr`-gated). That is the whole reason this command
emits a constraint file: one flag turns on load-driven buffering and
drive-strength sizing *and* produces the only delay number available
anywhere in this flow.

- **`-constr <top>_abc.constr`** is passed whenever the resolved
  `pdk.cell_library` has an entry in `synthesize.py`'s own
  `_ABC_CONSTR_INPUTS` table (`sky130_fd_sc_hd`,
  `gf180mcu_fd_sc_mcu9t5v0`, `gf180mcu_fd_sc_mcu7t5v0`, `sg13g2_stdcell`,
  `sg13cmos5l_stdcell` today). Its `set_driving_cell`/
  `set_load` values are ORFS's own `ABC_DRIVER_CELL`/`ABC_LOAD_IN_FF` for
  that platform (IHP's own LibreLane platform config's `SYNTH_DRIVING_CELL`/
  `OUTPUT_CAP_LOAD` for `sg13g2_stdcell` and `sg13cmos5l_stdcell`, whose
  entries have no ORFS platform config behind them), cross-checked against the
  PDK's liberty — the
  same "verified, never guessed" per-library reference-data posture
  `place_and_route_cell_libraries.py`'s `_CTS_BUFFER_CELLS` and
  `place_and_route_layers.py`'s `_ROUTING_LAYER_RANGE` tables already use.
  Each entry cites its source in that table's own docstring.
- **`-constr` from the request** (issue #4662): `constraints.abc_constr`
  (`{"driving_cell": "<liberty cell>", "load_ff": <fF>}`) supplies the same
  two values for *any* `pdk.cell_library` — the way to turn on buffering,
  sizing and `timing` for a library with no built-in entry (e.g.
  `asap7sc7p5t_rvt`) — and overrides the built-in entry when both exist.
  The response's `abc_constr.source` (`"request"` / `"builtin"` / `null`)
  records which applied, and the `unsupported_cell_library` warning no longer
  lists `-constr` as skipped when the request supplied it.
- **`-D <picoseconds>`** is passed **only** when the request supplies
  `constraints.clock_period_ns` (see the request table below for the
  `null` behaviour).
- **`-dont_use <glob>`**, once per entry, when the library has an entry in
  the `_ABC_DONT_USE_GLOBS` table. For `sky130_fd_sc_hd` that is
  `sky130_fd_sc_hd__lpflow_*` and `sky130_fd_sc_hd__probe*` — the
  power-domain isolation and test-probe cells ORFS's own sky130hd
  `DONT_USE_CELLS` excludes (the two globs match that 36-cell list exactly
  against the installed liberty). Without them, a plain `gcd` synthesis maps
  19 `lpflow_*` isolation cells into a design with no power domains. For
  `sg13g2_stdcell` (issue #1784) it is five literal cell names —
  `sg13g2_lgcp_1`, `sg13g2_sighold`, `sg13g2_slgcp_1`, `sg13g2_sdfbbp_1`,
  `sg13g2_dfrbp_2` — IHP's own LibreLane platform config's
  `SYNTH_EXCLUDED_CELL_FILE` list of clock-gate/scan/sign-hold sequential
  cells its own flow keeps out of mapping. For `sg13cmos5l_stdcell` (issue
  #11776) it is the matching five from that library's `synth_exclude.cells`:
  `sg13cmos5l_lgcp_1`, `sg13cmos5l_sighold`, `sg13cmos5l_slgcp_1`,
  `sg13cmos5l_sdfbbp_1`, `sg13cmos5l_dfrbp_2`. `klt place-and-route` reads
  the same table, so it applies these exclusions too (see
  [Library cell exclusions](place-and-route.md#library-cell-exclusions)).
- **Delay cells reserved for PnR hold repair** (issues #12036 and #12063).
  Synthesis excludes the following cells from mapping by default.

  - `sky130_fd_sc_hd` excludes `sky130_fd_sc_hd__dlygate*`,
    `sky130_fd_sc_hd__dlymetal*` and `sky130_fd_sc_hd__clkdlybuf*`. LibreLane's
    `synth_excluded.cells` lists them as signal and clock delay buffers for PnR timing.
  - `gf180mcu_fd_sc_mcu7t5v0` and `gf180mcu_fd_sc_mcu9t5v0` exclude
    `<cell_library>__dly*` (the `dlya`/`dlyb`/`dlyc`/`dlyd` cells at
    `_1`, `_2` and `_4` drive strengths).

  ABC can map these cells as ordinary buffers. The patterns appear in
  `cell_exclusions.library_defaults` and, when applied, in `effective`.
  `constraints.dont_use_mode: "none"` turns off all exclusions. In
  `"replace"` mode only the caller's list applies. A request naming an
  excluded `abc_constr.driving_cell` is rejected. Synthesis preplacement
  repair receives the effective list. In `klt place-and-route`, hold repair
  can use these cells unless the caller excludes them with `library.dont_use`.

  If a delay cell reaches the netlist under the default `"additive"` mode,
  the `delay_cell_mapped` warning names each cell type and its instance count.
  This can happen when Yosys lacks `abc -dont_use` or the source or
  `latch_map` instantiates the cell directly. The `"replace"` and `"none"`
  modes turn off this warning.

  For example, a registered 64-bit add/sub/logic/shift datapath on `mcu9t5v0`
  `ss_125C_4v50` (`clock_period_ns: 5`, driver `buf_2`, load 13.43 fF,
  Yosys 0.67+post, gf180mcuD) maps five `dlya_1`/`dlya_2` cells with
  `dont_use_mode: "none"` and zero by default. Both runs used 1545 instances.
  ABC reported `critical_path_ps` of 31763 and 31759 respectively.
  On `sky130_fd_sc_hd` at `ss_100C_1v60`, the 128-bit datapath with
  driver `buf_1` and load 33.442 fF mapped two `clkdlybuf4s50_2` cells
  with the former defaults and zero with all five exclusions. Both runs
  used 3155 cells (Yosys 0.67+post, sky130A f6eeac7d).
  `tests/test_synthesize_delay_cells.py` exercises both datapaths.
- **`-dont_use <glob>` from the request**, once per
  `constraints.dont_use` entry (issue #2382) — see the sub-section
  immediately below.

A `cell_library` in **neither** table is never given a guessed driving cell
or exclusion list: its generated script keeps exactly the pre-#807 shape
(`abc -liberty <lib>`, no `tee`), and `timing` stays `null`. A missing
constraint mapping emits an `unsupported_cell_library` warning naming the
library and the skipped constraints, sizing/buffering, and ABC timing,
including when the request supplied a clock period. All of this section
describes the `abc -liberty` path; [`synthesis.abc_genlib`](#genlib-mapping-for-small-libraries-synthesisabc_genlib)
passes `abc` the library alone, for a Liberty ABC's reader will not take.

**gf180 7t load policy (issue #2088).** Both gf180 track variants use
13.43 fF. The [ORFS gf180 platform config](https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts/blob/95ebc50a258390f4c7896e5f04db743f62279c2d/flow/platforms/gf180/config.mk#L39-L44)
selects `gf180mcu_fd_sc_mcu7t5v0__buf_4` with `TRACK_OPTION=7t` and keeps
its load value independent of track height. We retain the existing 9t
policy: interpret the platform's `0.01343` as pF and convert to the fF
required by Yosys `set_load`. The [same revision's 7t Liberty](https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts/blob/95ebc50a258390f4c7896e5f04db743f62279c2d/flow/platforms/gf180/lib/gf180mcu_fd_sc_mcu7t5v0__tt_025C_5v00.lib.gz)
declares `capacitive_load_unit(1, pf)` and gives `buf_4` input `I` a
capacitance of 0.009315 pF (9.315 fF). That pin capacitance cross-checks
the scale; it does not replace the platform output-load policy. This is
a sourced default, with no claim that either candidate optimizes QoR.

**Yosys version note.** `abc -dont_use` does not exist in older Yosys
builds (verified: present in 0.68, absent in Ubuntu 24.04's 0.33, where
passing it is a hard error). This command probes `yosys -p 'help abc'` once
per run and omits the exclusion list on builds that do not support it (and
probes `help dfflibmap` separately for the sequential patterns below),
rather than failing — the same graceful degradation `sequential_area_um2`
already applies to those builds. `-constr`/`-D`/`stime -p` are supported on
both.

#### Request-level cell exclusion (`constraints.dont_use`)

The per-library table above is a **library-scoped** policy: keep non-logic
cells — power-domain isolation, test probe, scan/clock-gate — out of a mapped
netlist. It is correct for every run against that library, and it is
hardcoded precisely because it does not vary per request.

A second, distinct exclusion class **cannot** be expressed that way, because
it is *corner*-scoped (issue #2382). In a library with a wide
voltage/temperature corner set, a whole cell family can be unusable at the
slow corner while being entirely reasonable at the nominal one: measured on
one open standard-cell library, the compound non-inverting families' falling
delay floors sit one to two orders of magnitude above the inverting
families' for comparable fan-in at the slow corner (a single 4-input
non-inverting OR arc costing ~45% of a 10 ns budget before any load or
wire), while at the nominal corner both values are negligible. Setting
`constraints.clock_period_ns` at that corner does not avoid them — ABC
optimizes area against its own delay model subject to the target and
measurably still selects such a family.

`constraints.dont_use` is that request-level primitive: an array of ABC cell
names/globs, the same syntax the built-in table's entries already use
(`abc -dont_use` "supports simple glob patterns in the cell name", `help
abc`, degrading to an exact match for a pattern with no wildcard).

```json
"constraints": {
  "clock_period_ns": 10.0,
  "dont_use": ["sky130_fd_sc_hd__o41a_*", "sky130_fd_sc_hd__o21a_2"],
  "dont_use_mode": "additive"
}
```

**Merge semantics — additive by default.** The two lists exist for different
reasons, so supplying one of your own never implicitly turns the built-in one
off. `constraints.dont_use_mode` is the explicit override:

| `dont_use_mode` | Effect |
| --- | --- |
| `"additive"` (default) | The built-in table's globs, then the request's, deduplicated and order-preserved. |
| `"replace"` | **Only** the request's globs; the built-in table is suppressed for this run. Requires a non-empty `dont_use` (otherwise it is indistinguishable from `"none"`, and must be spelled that way instead). |
| `"none"` | No `-dont_use` flag at all, not even the built-in table's — the pre-#807 mapping, for one run. Rejects a non-empty `dont_use`, so "exclude nothing" can never be spelled the same way as "exclude only these". |

If a request supplies `constraints.abc_constr.driving_cell`, its name must
fall outside the exclusion patterns selected by `dont_use_mode`. A match
is a request error that names the cell and the matching pattern before
Yosys runs, even on builds without `abc -dont_use`. Choose a different
driving cell or adjust the exclusion list or mode.

`dont_use` supports exclusions only. Yosys chooses among the remaining cells.
The request has no substitution mapping from an excluded master to a named
replacement.

##### Sequential cells and flip-flop drive strength

`abc` maps combinational logic only; `dfflibmap` chooses the flip-flops. So
each pattern in the merged list (built-in and request alike, as selected by
`dont_use_mode`) that matches at least one **sequential** liberty cell — one
with an `ff`, `latch`, `ff_bank`, `latch_bank` or `statetable` group — is also
passed to `dfflibmap` as `-dont_use`, on the `abc -liberty` and
[`abc_genlib`](#genlib-mapping-for-small-libraries-synthesisabc_genlib) paths
alike (issue #11930). A list that matches no sequential cell leaves the
`dfflibmap` line as it was.

**To select flip-flop drive strength, exclude the drives you do not want.**
Among equivalent flops `dfflibmap` takes the smallest, so on
`sky130_fd_sc_hd` a plain register maps to `dfxtp_1`, and:

```json
"constraints": {"dont_use": ["sky130_fd_sc_hd__dfxtp_1"]}
```

maps it to `dfxtp_2`; `"sky130_fd_sc_hd__dfxtp_[12]"` maps it to `dfxtp_4`.
The choice is per run, not per register, and each family is named separately:
a resettable register uses `dfrtp_*`, so exclude `dfrtp_1` too if the design
has one. A broad glob such as `*_1` also removes every minimum-drive
combinational cell from ABC. Check the result in
`instance_counts_by_type`: excluding every drive of one family does not fail
while another flop can implement the register (`dfxtp_*` gives `dfxbp_1`, not
a stronger flop). This is selection only — no step here sizes a register
against a clock.

If nothing is left to implement a register, the run exits `1` with Yosys's
`cannot be legalized` error followed by the patterns `dfflibmap` was given.
No netlist with an unmapped flop is reported.

**`effective` is checked against the written netlist.** A pattern that a
sequential cell in the netlist still matches was not applied: it is left out
of `cell_exclusions.effective` and listed in the additive
`cell_exclusions.not_applied` as `{"pattern": ..., "cells": [...]}`. That
happens in two cases: the RTL or `latch_map` instantiates the cell by name (an
exclusion binds mapping, not instantiation), or the Yosys build's `dfflibmap`
has no `-dont_use`, which also sets
`cell_exclusions.engine_supports_dfflibmap_dont_use` to `false`. A
request-supplied pattern additionally raises a `dont_use_not_applied` warning.
Both keys are absent otherwise.

**A pattern that matches zero cells is an error**, naming the offending
pattern — checked against the resolved liberty's own `cell (...)` group names
before Yosys is invoked. A typo in an exclusion list is otherwise invisible:
the run succeeds, the netlist differs from the one you meant to produce, and
nothing says so. Only *request-supplied* patterns are checked; the built-in
table's entries were each cross-checked against their library's real
installed liberty when added. When the liberty's cell list cannot be
established at all (this command reads cell *names* with a deliberately
partial parser, not a full Liberty parse), the check is skipped rather than
failing a good request — the response's `cell_exclusions.validated` says
which happened.

**On a Yosys build without `abc -dont_use`**, a request-level list degrades
away exactly like the built-in table does (it is never passed anyway, which
would be a hard Yosys error). Unlike the table's long-standing silent
degradation, this is disclosed — `cell_exclusions.engine_supports_dont_use`
is `false` with a non-empty `requested` and an empty `effective`, plus a
`dont_use_unsupported` warning — because the netlist then still contains
exactly the cells the request meant to keep out of it.

**Why this is a request field rather than a hand-edited script.** The
generated `.ys` script is right there, and appending `-dont_use` flags to it
by hand works. But the resulting netlist is then not reproducible from a
committed `klt` request, so no downstream timing/area claim built on it can
be re-derived by re-running the committed flow. The fully-resolved list is
echoed into the response as `cell_exclusions` for the same reason: a
committed report records exactly what was excluded, rather than leaving it
implicit in the tool version that produced it.

Two derived conveniences are deliberately **not** implemented here: an
"exclude every cell whose delay floor at the resolved corner exceeds N% of
`clock_period_ns`" rule (computable from the liberty this command already
reads, and — per the asymmetry above — it would have to be computed
per-transition-polarity, not as one number per cell), and a warning when an
exclusion removes the last implementation of some logic function. The
explicit list is the primitive; those are natural second steps on top of it.

### Genlib mapping for small libraries (`synthesis.abc_genlib`)

ABC's own Liberty reader refuses a library with fewer than three cell
classes — `Library with only 2 cell classes cannot be used.` — and its `&nf`
mapper **crashes** rather than refuses on a three-class library with no buffer
(`ERROR: ABC failed with status 8B`), so a small or in-progress standard-cell
library cannot be mapped with `abc -liberty` at all. Without the option, the
failure surfaces ABC's reason and names the option:

```
yosys synthesis failed: ERROR: ABC script did not complete successfully --
ABC refused the liberty: Library with only 2 cell classes cannot be used. --
hint: set request.synthesis.abc_genlib to true to map through a gate library
generated from this liberty's area/function attributes instead
```

(the crash case reads `ERROR: ABC failed with status 8B -- ABC crashed while
mapping against this liberty, which is what its mapper does on a library with
no buffer or constant gate rather than refusing it. -- hint: …`; any other
ABC failure quotes ABC's own `Error:` line, which used to be left in the log).
Each then ends with the [failing module and ABC's lines](#when-abc-fails-issue-12100).

```json
{"synthesis": {"abc_genlib": true}}
```

`abc_genlib` is a boolean, `false` when omitted. `true` generates a SIS-style
gate library from the resolved liberty — one
`GATE <cell> <area> <output>=<function>` per cell, from the Liberty's own
`area` and pin `function` attributes, the gate's output named after the
cell's own output pin (`X` for most sky130 gates: Yosys writes the mapped
instances against the Liberty's cell, so a gate named `Y` for an `X` cell
left an empty netlist with `status: "ok"`, issue #11964) — into
`<top>_abc.genlib` beside the script, and maps with `abc -genlib <file>`
instead of `abc -liberty`. The mapping targets are therefore exactly the
Liberty's cells: an INV + NAND2 library maps `y = (a & b) | c` to one `INV`
and two `NAND2` and nothing else. `dfflibmap`, `stat -liberty` and the
`read_liberty -lib` cell declarations keep reading the Liberty unchanged, so
`instance_count`/`area_um2`/`sta` mean what they always did. It combines with
`abc_fast` (which only changes the mapping command) and `memory_nordff`; it is
mutually exclusive with `abc_script`, which owns ABC's commands outright.

Which cells become gates — and what the rest of the Liberty does:

- A cell is a gate only when it is combinational (no `ff`/`latch` group), has
  exactly one output pin carrying a `function` over **every** one of its input
  pins, that pin's name is a plain identifier (the one shape a genlib can
  spell), and a finite positive `area`. Sequential cells, physical-only
  cells, a multi-output cell (a `conb`-style dual tie, a full adder) and a
  cell with no usable `function` or `area` are left out; the response names
  each with its reason (`synthesis.abc_genlib.skipped_cells`), so a tiny
  library that did not map the way you expected is readable from the report.
- Liberty `function` syntax is translated operator for operator (`'` becomes
  prefix `!`, `&`/`*` become `*`, `+`/`|` become `+`, `^` stays). A function
  this reader cannot express — a bus bit-select, a constant nested inside a
  larger expression, juxtaposition-as-AND — skips the cell.
- A Liberty with **no** usable cell is an error naming the option: ABC crashes
  on an empty library.
- **Placeholders.** ABC's mapper needs a buffer and constant gates in the
  library and crashes without them, so the generated file always appends
  `klt_abc_buf`, `klt_abc_const0` and `klt_abc_const1` at a prohibitive area
  (1e6). They are not Liberty cells. If one reaches the mapped netlist, the
  Liberty has no cell for that function and the netlist is not implementable,
  so the command **fails** and names the gate:

  ```
  request.synthesis.abc_genlib left placeholder gate(s) in the netlist:
  klt_abc_buf. The liberty has no cell ABC could use for that function, so
  the netlist is not implementable.
  ```
- **Undriven outputs.** The path generated the mapping targets itself, so it
  also verifies that the mapped netlist still drives every design output,
  which `structural` cannot see (nothing in the netlist *reads* an output
  port). An output the RTL drives that nothing drives in the netlist fails
  the run naming it — the shape `clean` leaves behind when a generated gate
  named a pin the cell lacks (issue #11964):

  ```
  request.synthesis.abc_genlib left design output(s) undriven in the
  mapped netlist: fan.y (64 bits), fan.z. Nothing drives them there, so
  the netlist is not implementable.
  ```

  An output the RTL never drove is not this failure: Yosys drives it with
  `1'hx`, and the run reports it through the `undriven_wire` and
  `netlist_x_constants` warning categories as the `-liberty` path does.

**What the path cannot do.** A genlib carries no timing arcs, so whatever the
request asks for, this path passes `abc` no `-constr`, no `-D` and no
`-dont_use` (`help abc`: `-dont_use` is "only supported with Liberty cell
libraries", and Yosys silently ignores it otherwise — verified live on 0.67):

- `timing` is `null` and `clock_targets.delay_target_ps` is `null`
  (`delay_target_basis` still names what the request asked for); `abc_constr`
  is `{source: null, driving_cell: null, load_ff: null}` because nothing was
  passed. `sta` is unaffected — it reads the Liberty, not ABC. One
  `abc_genlib` warning per run says so, and `synthesis.abc_genlib.constraints_applied`
  is `false`.
- The exclusion list — the built-in `_ABC_DONT_USE_GLOBS` entry and the
  request's `constraints.dont_use`, merged exactly as above — is applied by
  leaving the matching cells **out of the generated genlib**. ABC never sees
  them, so they cannot be mapped; the zero-match check still runs. Flip-flops
  are never in the genlib: `dfflibmap` still receives the patterns that match
  a sequential cell, as on the `-liberty` path (see
  [Sequential cells](#sequential-cells-and-flip-flop-drive-strength)).
  `cell_exclusions.effective` is the excluded list as always,
  `engine_supports_dont_use` is `null` (no probe is needed), and the additive
  `cell_exclusions.applied_via` is `"genlib_omission"`.

**Response.** The `synthesis` object gains one additive key, present only on
this path — a report that mapped through `-liberty` is unchanged:

```json
"synthesis": {
  "abc_fast": false, "abc_script": null, "reduced_passes": [],
  "abc_genlib": {
    "path": {"path": ".klt/synthesize/run-…/top_abc.genlib", "scope": "repo"},
    "sha256": "…",
    "cells": ["INV", "NAND2"],
    "skipped_cells": {},
    "placeholders": ["klt_abc_buf", "klt_abc_const0", "klt_abc_const1"],
    "constraints_applied": false
  }
}
```

`cells` are the Liberty cells that became gates, in Liberty order;
`skipped_cells` maps every other cell to its reason. `path` is the usual
`{path, scope}` shape. `klt synthesize --check` treats the path as part of
the mapping's identity: a committed genlib report drifts against a request
without the option and vice versa (the genlib text itself is re-derived from
the Liberty the deck hash already covers).

### Constant ties (`hilomap`)

Yosys leaves constant drivers in a mapped netlist as bare Verilog literals
— `assign q[5] = 1'h0;`, `.D(1'h1)`. That is fine for simulation and
formal, and fatal for place-and-route: OpenSTA's Verilog reader materialises
one net per constant *value* it reads (conventionally `zero_` and `one_`),
OpenROAD types those nets `GROUND`/`POWER`, and TritonRoute refuses to route
a power/ground-typed net —

```
[ERROR DRT-0305] Net zero_ of signal type GROUND is not routable by TritonRoute. Move to special nets.
```

— which aborts the whole `route` stage before it does any work. Constant
ties are ubiquitous in real RTL, so this made every design that needs one
un-routable end to end (issue #854).

The generated script therefore runs a `hilomap` pass, followed by one
`clean`, that replaces each constant driver with a real tie cell whenever the
resolved `pdk.cell_library` has an entry in the `TIE_CELLS` table
(`synthesize_tie_undriven.py`):

| `cell_library` | tie-high | tie-low |
| --- | --- | --- |
| `sky130_fd_sc_hd` | `sky130_fd_sc_hd__conb_1` `HI` | `sky130_fd_sc_hd__conb_1` `LO` |
| `gf180mcu_fd_sc_mcu9t5v0` | `gf180mcu_fd_sc_mcu9t5v0__tieh` `Z` | `gf180mcu_fd_sc_mcu9t5v0__tiel` `ZN` |
| `gf180mcu_fd_sc_mcu7t5v0` | `gf180mcu_fd_sc_mcu7t5v0__tieh` `Z` | `gf180mcu_fd_sc_mcu7t5v0__tiel` `ZN` |
| `sg13g2_stdcell` | `sg13g2_tiehi` `L_HI` | `sg13g2_tielo` `L_LO` |
| `sg13cmos5l_stdcell` | `sg13cmos5l_tiehi` `L_HI` | `sg13cmos5l_tielo` `L_LO` |
| `asap7sc7p5t_rvt`, `asap7sc7p5t_28_R` | `TIEHIx1_ASAP7_75t_R` `H` | `TIELOx1_ASAP7_75t_R` `L` |

The first three rows are ORFS's own `TIEHI_CELL_AND_PORT`/`TIELO_CELL_AND_PORT`
for that platform, cross-checked against the installed liberty (the sky130
cell drives both constants from one instance; gf180mcu has two distinct
cells, and its `__filltie` is a well-tie filler, not a logic constant driver
— the sky130 shape is deliberately **not** carried over by analogy). The
`sg13g2_stdcell` (issue #1784) and `sg13cmos5l_stdcell` (issue #11776) rows
are IHP's own LibreLane platform configs' `SYNTH_TIEHI_PORT`/`SYNTH_TIELO_PORT`
verbatim, the same two-distinct-cells shape as gf180mcu. This mirrors where
ORFS runs the same pass, at the end of its own `synth.tcl`.

Three consequences worth knowing:

- **`hilomap` runs before `stat`**, so the tie cells it inserts are counted
  in `instance_count`, `instance_counts_by_type`, and `area_um2` — they are
  real instances that occupy real area, not bookkeeping.
- **A `clean` follows `hilomap`** (issue #9242). `hilomap` gives every
  constant driver its own tie cell without looking for a load. The front end
  leaves public-named wires behind — an inlined `function`'s argument, local
  and result wires, bus bits removed by width propagation — and
  `setundef -zero` resolves their `x` to a constant, so without the `clean`
  each such bit became a tie cell driving a net nothing reads, counted in
  `instance_count` and `area_um2` like logic and reported with no warning
  (measured: 201 of 518 instances in a 64-flop design; on a 27.6k-instance
  design, 5,469 tie cells and 9.2% of the area). The `clean` removes exactly
  those before `stat` runs; a tie cell that drives a pin is kept, one per
  constant bit, and no `x` literal reappears. It also drops the private alias
  wires those cells drove, so a tie cell that drives an output-port bit is
  now written on the port bit itself (`.LO(uio_out[0])`) instead of through
  an intermediate `_NN_` wire and one concatenated `assign` — the same
  cells and connectivity in a different text shape.
- **No `-singleton`.** ORFS collapses every constant onto one tie-hi and one
  tie-lo instance and splits that fanout back out at floorplan time with
  OpenROAD's `repair_tie_fanout` (which only duplicates tie cells that
  *already exist*). `klt place-and-route` runs no such step, so this command
  uses Yosys's default instead — one tie instance per constant bit — and
  leaves any residual high-fanout tie net to the `place` stage's existing
  `repair_design`.

A `cell_library` with no `_TIE_CELLS` entry emits no `hilomap` line at all,
rather than a guessed cell name. Its `unsupported_cell_library` warning
states that `setundef -zero` and `hilomap` were skipped, that bare
0/1/x constants may remain unroutable in place-and-route, and (issue #5074)
which `cell_library` keys *do* carry a verified tie-cell mapping — led by
the closest one to the key passed, so a near miss such as
`asap7sc7p5t_28_RVT` for `asap7sc7p5t_28_R` is self-correcting.
A design that needs no constant tie (the
repo's own `gcd.v`) is unaffected: its netlist and `stat` output are
byte-identical with and without the pass.

#### `x`-valued constants (`setundef`, issue #1973)

`hilomap` maps concrete `1'b0`/`1'b1` literals only — it does not recognise
an `x` bit as a constant to map at all. A Verilog `function` whose argument
wire is left dangling is assigned `x` by yosys (`assign
\data_len$func$…o = 5'hxx;`), and that bare literal survived the pass to
produce the **identical** `DRT-0305` failure above — after floorplan,
placement and CTS had all already succeeded.

The generated script therefore emits `setundef -zero` immediately **before**
`hilomap`, resolving every `x` bit to a concrete `0` that `hilomap` then
maps onto a tie cell exactly like an ordinary literal. Most of those `x` bits
sit on wires nothing reads, so the tie cell drives no load; the `clean` that
follows `hilomap` removes it (issue #9242 — see "Constant ties"). The ordering
is load-bearing in both directions: after `clean` (it can only rewrite what
ABC and `clean` left behind) and before `hilomap` (a bit resolved *after*
`hilomap` would still reach the netlist as a bare `1'b0`). `setundef` is
scoped to the same `_TIE_CELLS` condition as `hilomap` — with no tie cell to
map the resolved bit onto, turning a bare `x` into a bare `0` would swap one
bare-constant limitation for another rather than fixing anything.
`setundef -zero` rewrites `x` constants. Yosys also offers
`setundef -undriven -zero`, which uses the pin directions in its elaborated
design. Those can differ from the physical library used by P&R. This sky130
netlist demonstrates the difference at the mapping boundary.

```verilog
(* blackbox *) module sky130_fd_sc_hd__xor2_1(inout A, input B, output X);
endmodule
module top(input a, output y, output lost);
  wire [-1:0] t;
  assign t[0] = a;
  sky130_fd_sc_hd__xor2_1 u(.A(t[-1]), .B(a), .X(y));
endmodule
```

On Yosys 0.67+post, loading the Liberty with `read_liberty -lib`, then this
Verilog, and running `hierarchy -check -top top`, `setundef -undriven -zero`,
the sky130 `hilomap`, and `clean` leaves `t[-1]` floating. Yosys sees an
`inout` that could drive it. The Liberty declares `A` an input, so the
physical scan still finds a load with no driver. The same run adds a
`conb_1` driving `lost`, an output with no internal reader. These two cases
are why [the opt-in tie pass](#tying-undriven-nets-synthesistie_undriven)
uses the physical scan on the written netlist. It ties `t[-1]` and preserves
the finding for `lost`. Genlib mappings check for a lost output before any
tie is added.

RTL-side, the construct that produces these is covered by
[`docs/guides/digital-review/rtl-style-guide.md`](../guides/digital-review/rtl-style-guide.md)'s
"Flow compatibility" rules — prefer `always @*` case blocks over
synthesizable `function`s.

### `signed` stripping (issue #1973)

Yosys's `write_verilog` preserves every port/wire's `signed` qualifier
verbatim (`output signed [15:0] sample;`) and offers no flag to suppress it
— but OpenSTA's Verilog reader, the first thing `klt place-and-route` runs
at the floorplan stage, rejects the keyword outright:

```
[ERROR STA-0171] .../.klt/synthesize/<run_id>/<top>_synth.v line 963, syntax error
```

Nothing in yosys's pass set clears a wire's `is_signed` attribute either, so
`run_synthesize` applies a post-`write_verilog` text rewrite instead,
dropping the qualifier from every `input`/`output`/`inout`/`wire`/`reg`/
`logic` declaration. The rewrite is anchored to a preceding declaration
keyword, so an expression-level `$signed(...)` cast — accepted by every
downstream reader — is never touched. The netlist file is only rewritten
when something actually changed, so the common case (no `signed` at all)
leaves it untouched, mtime included.

### Source-path normalization (issue #4872, #5594)

The written netlist depends only on the inputs, not on the directory the
request ran in. Yosys names some internal nets after the path it read the
source from (`\f$func$<dir>/f.v:3$2.x`, typical of sv2v output with
functions and casts), and it records whichever spelling the generated
script used: the absolute path for sources outside the run's repo root,
the repo-relative path (issue #1844) for sources inside it. After
`write_verilog`, `run_synthesize` drops each source's directory prefix in
both spellings, leaving `\f$func$f.v:3$2.x`. This runs before
`netlist_sha256` is computed, so two runs of the same request from
different directories — in or out of any git repository, at any depth
inside one, and with a defaulted (random) `run_id` — produce
byte-identical `*_synth.v` and equal `netlist_sha256`; `netlist_sha256`
is a function of the inputs and is reproducible across build roots. No
host path, absolute or repo-relative, leaks into a committed netlist. A
netlist containing no such path needs no path rewrite. With
`synthesis.preserve_state: true`, the response records the renamed identifiers
in `netlist_name_map`.

One-time note for callers upgrading: `netlist_sha256` values recorded by
in-repo runs before the #5594 fix embedded the repo-relative path and
change once with this release; digests recorded by out-of-repo runs are
unchanged. A freshness check (`signoff --check`, issue #4313) should
re-record its digest from a run of this version.

## PDK / liberty resolution

`request.pdk.cell_library`/`corner` are resolved to a liberty file via the
same `find_pdk()`/`libs_ref` discovery `klt pdk`/`klt cells` already use
(`src/klayout_tools/pdk.py`) — **no new PDK-fetch mechanism**. `sky130_fd_sc_hd`
liberty comes from a volare/open_pdks install, **not** this repo's fetched
`scripts/fetch-pdks.sh`/lambdapdk payload (which ships `sky130io`/
`sky130sram`, not the digital standard-cell library).

`request.pdk` carries only `cell_library`/`corner` — no `variant`/`root`
selector of its own. The resolved PDK install is whatever `find_pdk()`'s own
default search order finds (`$PDK_ROOT`/`$PDK` environment variables, then
the ciel/volare stores, then the conventional install prefixes) — exactly as
`klt pdk find` with no flags would resolve — unless the CLI's own `--pdk`/
`--pdk-root` flags (mirroring `klt extract`'s identical pair) pin a specific
installed variant/root instead. When neither `--pdk` nor `$PDK` is set and
the default pick does not ship `pdk.cell_library`, the first installed
variant that does (search order) is used instead, and the result's PDK
provenance names it.

- `pdk.cell_library` — a standard-cell library name. Not restricted to a
  single PDK family: any standard-cell library the resolved install ships a
  `libs_ref` entry for resolves the same way (`sky130_fd_sc_hd` and
  `gf180mcu_fd_sc_mcu9t5v0` both verified end to end). Liberty filenames are
  tried both as open_pdks' double-underscore
  `<cell_library>__<corner>.lib` and, when that does not exist, IHP-Open-PDK's
  single-underscore `<cell_library>_<corner>.lib` (e.g. `sg13g2_stdcell`,
  issue #1790).
- `pdk.corner` — a liberty corner selector (e.g. `tt_025C_1v80`); when
  omitted, the nominal (typical-process, room-temperature) corner
  `klt pdk cells`'s own `nominal_corner` selection already picks is used.

When the resolved install has no matching liberty at all — no PDK install
resolves, the install ships no `libs_ref` asset, `cell_library` is not
present under it, or the requested (or nominal-default) corner has no
matching `.lib` file — this is a clear **"liberty not found for deck"**
application error (exit 1), matching `klt drc`'s existing "deck requires an
asset the resolved install doesn't ship" posture.

### `sg13g2_stdcell` (IHP SG13G2, issue #1784)

The `_ABC_CONSTR_INPUTS`/`_ABC_DONT_USE_GLOBS`/`_TIE_CELLS` tables above
each carry a verified `sg13g2_stdcell` entry, sourced from a real fetched
IHP-Open-PDK v0.3.0 install's own LibreLane platform config
(`libs.tech/librelane/{,sg13g2_stdcell/}config.tcl` — IHP ships no ORFS
platform config to cross-check against, unlike sky130/gf180mcu) and
cross-checked against that same install's liberty/LEF files directly. The
per-value citations are under
[IHP library data provenance](#ihp-library-data-provenance).

**Naming convention (resolved, issue #1790).** A real IHP-Open-PDK v0.3.0
fetch does not follow the open_pdks-wide `_fd_sc_`-marker/double-underscore
convention `sky130_fd_sc_hd`/`gf180mcu_fd_sc_mcu9t5v0` both do: it names its
standard-cell liberty views `sg13g2_stdcell_typ_1p20V_25C.lib` (a single
underscore before the corner tag) and ships no `techlef/` subdirectory for
its tech LEF. That gap — in the generic PDK-resolution layer
(`pdk_cells.py`'s `list_cell_libraries()`, `pdk.py`'s `lef_files()`) and in
this module's own `_resolve_liberty`, never in the per-library tables above —
was **fixed in #1796**: `_resolve_liberty` now tries the single-underscore
`<cell_library>_<corner>.lib` form when the double-underscore one is absent
(see "PDK / liberty resolution" above), so `klt synthesize` reaches these
tables against a real IHP install.

**Verified end to end.** `klt synthesize` against a real fetched
IHP-Open-PDK v0.3.0 install (`--pdk ihp-sg13g2`, `cell_library:
"sg13g2_stdcell"`, nominal corner `typ_1p20V_25C`) synthesizes the repo's
own `gcd.v` to a `status: "ok"` response — 369 instances, 5831.48 µm² area,
71.63 nW leakage, `provenance.deck.name`
`sg13g2_stdcell__typ_1p20V_25C` — mapping only `sg13g2_*` cells, with the
`_ABC_DONT_USE_GLOBS` exclusions honored (no `sg13g2_dfrbp_2`/`sg13g2_lgcp_1`
in the mapped netlist) and leakage totalled through the existing
`_LEAKAGE_UNIT_TO_NW["pw"]` entry this library's `"1pW"` liberty unit already
matched.

### IHP library data provenance

Where the built-in `sg13g2_stdcell` and `sg13cmos5l_stdcell` values come from.
Neither library has an ORFS platform config, so the source is IHP-Open-PDK's
own LibreLane platform config, the analog of ORFS's `config.mk`. Paths are
under each variant's `libs.tech/librelane/<cell_library>/`, and `<prefix>`
below is `sg13g2` or `sg13cmos5l`.

| | `sg13g2_stdcell` (#1784) | `sg13cmos5l_stdcell` (#11776) |
| --- | --- | --- |
| IHP-Open-PDK revision read | v0.3.0 | commit `f7bca32694fe` (`ihp-sg13cmos5l/`) |
| Typ liberty cross-checked | `sg13g2_stdcell_typ_1p20V_25C.lib` | `sg13cmos5l_stdcell_typ_1p20V_25C.lib` |

**Driving cell and load** (`config.tcl`): `SYNTH_DRIVING_CELL` is the library's
`buf_4` and `OUTPUT_CAP_LOAD` is `6.0`. For `sg13cmos5l`, v.0.4.0 has the same
values, with the driving cell spelled `sg13cmos5l_buf_4/X`. Both liberties
declare `capacitive_load_unit (1,pf)` and give `buf_4` input pin `A`
`capacitance : 0.00370215` (3.70 fF), so `6.0` is femtofarads, about 1.6
single-input loads. Read as picofarads it would be an implausible 6000 fF
(for `sg13g2`, 5x the buffer's own output `max_capacitance` of 1.2 pF).

**Tie cells** (`config.tcl`, `SYNTH_TIEHI_PORT`/`SYNTH_TIELO_PORT`, verbatim):
`<prefix>_tiehi L_HI` and `<prefix>_tielo L_LO`. v.0.4.0 names the
`sg13cmos5l` pairs `SYNTH_TIEHI_CELL`/`SYNTH_TIELO_CELL`. In each liberty
`L_HI` has `function : "1"` and `L_LO` has `function : "0"`. In the `sg13g2`
liberty these are each cell's only non-power pin, with `driver_type` of
`open_drain` and `open_source` respectively.

**Excluded cells** (`synth_exclude.cells`, the config's
`SYNTH_EXCLUDED_CELL_FILE`): `<prefix>_lgcp_1`, `<prefix>_sighold`,
`<prefix>_slgcp_1`, `<prefix>_sdfbbp_1` and `<prefix>_dfrbp_2`, the
clock-gate, scan and sign-hold cells the PDK's own flow keeps out of mapping.
The `sg13cmos5l` file is identical at v.0.4.0, and each of its five names is
defined in the typ liberty above.

## Generic target: synthesis without a standard-cell library

`"pdk": {"cell_library": "generic"}` (issue #12001) stops Yosys at its own
gates. No PDK needs to be installed: nothing is resolved and no liberty is
read.

```json
{
  "engine": "yosys",
  "sources": ["seq.v"],
  "hdl_toplevel": "seq",
  "pdk": { "cell_library": "generic" }
}
```

The script runs `synth`, then `abc -g simple`, `stat -json` and
`write_verilog -noattr`. It has no `read_liberty`, `dfflibmap`, `-liberty` or
`hilomap`. Hierarchy is kept unless the request sets
[`synthesis.flatten`](#flattening-before-mapping-synthesisflatten), as for a
library target.

### Gate set and netlist form

- Combinational logic is mapped onto `$_AND_`, `$_MUX_`, `$_NOT_`, `$_OR_`
  and `$_XOR_`. Flip-flops and latches are whatever `synth` inferred
  (`$_DFF_*`, `$_DFFE_*`, `$_SDFF*`, `$_DLATCH_*`, …). `instance_count`,
  `instance_counts_by_type` and `modules[].instance_count` count these cells
  from Yosys `stat`.
- The netlist is **self-contained Verilog**, not cell instances: a gate is an
  `assign` and a register is an `always` block. It reads in any Verilog tool
  with no cell models. The per-cell counts are in the response, not in the
  netlist text.
- Primitives `abc` does not map, such as `$_TBUF_` from a tri-state drive,
  are listed in `target.cells_outside_gate_set`.

The response adds `target`, present only for this target:

```json
"target": {
  "cell_library": "generic",
  "gate_set": ["$_AND_", "$_MUX_", "$_NOT_", "$_OR_", "$_XOR_"],
  "cells_outside_gate_set": []
}
```

In the exit-4 ABC-timeout response `cells_outside_gate_set` is `null`, because
nothing was mapped.

### Fields with no value without a library

These are `null`, never `0`: `area_um2`, `sequential_area_um2`,
`modules[].area_um2`, `modules[].sequential_area_um2`, `leakage_power_nw`,
`leakage_by_type_nw`, `cells_without_area`, `timing`, `sta`,
`provenance.pdk`, `provenance.deck`, and the `abc_constr` members.
`sta_unavailable_reason` says why `sta` is `null`. `clock_targets` reports no
clocks, `cell_exclusions` excludes nothing, and no `unsupported_cell_library`
warning or place-and-route netlist warning is emitted. Under
`--order-sensitivity` the `area_um2` band is `null`, and a
`baseline.response_path` comparison has no `area_um2`.

`structural` is computed as usual. Its `undriven_nets` scan does not read a
module that contains an `always` block, so a `0` there says nothing about such
a module. Yosys still reports an undriven RTL wire under `warnings`
(`undriven_wire`).

A generic netlist is not mapped to any process. It is not an input for
`klt place-and-route`, and `klt signoff` does not grade a generic report as
netlist evidence.

### Equivalence, `--check` and `--rerun`

`--verify-equivalence` proves the netlist against the RTL with no liberty on
either side. A design with registers needs `--equiv-engine yosys-sequential`,
as for a library target.

`--check` compares a `target` row (the target and its gate set) instead of the
liberty deck row, and resolves no liberty. A report and a request that
disagree on the target report `drifted`. `--rerun` is unchanged.

### Options that are rejected

Each of these needs a library. Giving one is an error (exit 1) that names it:

- `pdk.corner`, `--pdk`, `--pdk-root`
- any `constraints.*` value other than `null` or `[]`
- `latch_map`, `arithmetic`, `preplacement_repair.enabled: true`
- `synthesis.abc_genlib: true`, `synthesis.abc_script`,
  `synthesis.tie_undriven` (there is no tie cell)
- `macros[].lib` (declare the macro with `verilog_blackbox` or `lef`)
- `baseline.netlist_path`
- `--restructure-timing`

Everything else applies, including `parameters`, `defines`, `sv_frontend`,
`structural.expected_latches`, `synthesis.flatten`, `synthesis.abc_fast` (whose
`reduced_passes` then reads `generic_gates` where a library run reads
`liberty`), `synthesis.abc_timeout_s`, `synthesis.memory_nordff`,
`synthesis.preserve_state` and `outputs.elaborated_design`.

## Multicycle timing on the mapped netlist

When `constraints.multicycle_paths` contains entries, synthesis runs standalone
`klt sta` in Verilog mode on `netlist_path` (`<top>_synth.v`), using the same
cell library, corner and declared hard macros. Both `sta` and `constrained_timing`
measure this mapped netlist even when timing restructuring writes a separate
`<top>_synth_restructured.v`. Selectors name **mapped** instances or pins,
or, since issue #10036, top-level ports (`from_port` / `to_port`), each with an
optional edge qualifier (`from_edge` / `to_edge`, `"rise"` | `"fall"`).
Check the emitted Verilog for their names after Yosys mapping. Entry syntax and
selector rules are shared with [standalone STA](sta.md#multicycle-paths-constraintsmulticycle_paths-issue-6921);
`constraints.false_path_edges` is not carried into this analysis.

That analysis runs OpenROAD scripts from inside the run directory, so its path
must hold no whitespace or Tcl metacharacter (`;`, `$`, `[`, `\`; issue
#11679). Otherwise the request fails before OpenROAD is launched, with `could
not launch openroad: the script path ...`. The default
`.klt/synthesize/<run_id>/` sits beside the request file; when that directory
holds such a character, set [`outputs.dir`](#artifacts-written-to-kltsynthesizerun_id)
to a clean absolute path. The request, sources and macro files may stay where
they are.

```json
{
  "constraints": {
    "clocks": [{"port": "clk", "period_ns": 2.0}],
    "multicycle_paths": [{"from": "ff_fb", "to": "ff_fb", "setup": 4, "hold": 3}]
  }
}
```

Supply each clock port and period in `constraints.clocks`. The first clock is the
primary clock and later entries define additional clocks. An explicit scalar
`constraints.clock_period_ns` still takes precedence for ABC’s global mapping
target. Constrained STA uses the periods of the named clocks.

The optional `constrained_timing` result contains the standalone analysis basis,
`geometry_source: "netlist_estimate"`, worst setup and hold slack in nanoseconds,
timing status, and a `multicycle_paths` record per entry. Each record includes
the selectors, matched endpoint count, and setup and hold slacks with and without
that entry. For example, a four-cycle feedback exception can improve setup slack
on that feedback path while an adjacent register retains its single-cycle check.
When that analysis had to read a copy without
[`#(...)` parameter overrides](sta.md#parameter-overrides--issue-11854), the
result also lists them in `removed_parameter_overrides`.
The existing `sta` field measures native, SDC-free delay. The `timing` and
`clock_targets` fields describe ABC mapping.

An omitted or empty list skips this analysis and leaves `constrained_timing`
absent. With entries, an unavailable timing engine or a selector that matches
nothing fails synthesis with exit 1. The run directory retains the mapped netlist
and `constrained_sta_request.json`. Replay the analysis with `klt sta` on the
saved request using the same PDK selection. Resolved macro paths containing a
literal `$` are saved as local `file:///` URIs so the replay opens the same files.

## `timing`: ABC's own pre-layout estimate, **not** signoff STA

`critical_path_ps` is the largest delay ABC reported for any single
combinational region. When a target is supplied, ABC applies the same
`-D` value independently to each region. At a region output, ABC uses
`abc_constr.load_ff` in place of the actual load of sinks in other
regions. A driver can meet the target with this configured load and
miss it when driving all its sinks. Checking design-wide timing closure requires timing analysis
across those boundaries.

```json
"timing": {
  "source": "abc_stime",
  "scope": "region_local",
  "scope_note": "ABC uses the configured output load in place of actual sink load across region boundaries. Design-wide timing closure requires a separate check even when every region meets the target.",
  "wire_load_reported": true,
  "wire_load": null,
  "critical_path_ps": 2482.53,
  "delay_target_ps": null,
  "regions": [{"module": "top", "critical_path_ps": 2482.53}]
}
```

`regions` lists every `stime` report in log order — one per ABC invocation,
i.e. per combinational region — so you can see which module contains
the slowest measured region. `module` is taken from the `Extracting gate netlist of
module` banner Yosys prints before each ABC run, and is `null` when the log
carries none. The maximum over `regions` equals `critical_path_ps`.

**`clock_period_ns` is a target, not a guarantee.** It becomes `abc -D
<ns×1000>` (echoed as `delay_target_ps`), which steers ABC's mapper and
sizer. It does not restructure your RTL, and area recovery may still chain
logic (e.g. a balanced AND/prefix tree re-chained into a serial chain). A
miss is reported, not an error: compare `critical_path_ps` against
`delay_target_ps`. To close it, restructure the RTL (e.g. register prefix
flags so there is nothing to chain) or use `--restructure-timing`.

**Read the caveats before using this number:**

- **Wire load** describes the wire-load model ABC reported for the slowest
  region. For `abc_stime`, `wire_load_reported` is true and `wire_load`
  gives the model name or `null` for ABC's explicit `WireLoad = "none"`.
  The configured output load still applies when wire load is `"none"`.
- **It is combinational, over the cone ABC itself mapped.** `dfflibmap`
  maps every flip-flop to a liberty cell *before* `abc` runs, so registers
  are outside the reported path; this is not a register-to-register signoff
  path. When Yosys invokes ABC once per combinational region, the largest
  region's reported delay is the one published here.
- **`source` names its provenance.** A later OpenSTA-backed number will
  carry a different `source`, so a caller can tell them apart without
  guessing. Never treat `critical_path_ps` as slack.

The Yosys survey section 3.5/3.6 finding it supersedes is narrower than it
looked, and still stands as written: *Yosys's own* `sta`/`ltp` passes still
cannot produce a usable report against a liberty-mapped netlist (every
mapped standard-cell type is "not recognised! Ignoring."). What changed is
that ABC prints its own number inside the subprocess this command already
runs — it was simply discarded, because `-constr` was never passed
(`docs/design/synthesize-qor-improvements-survey.md` sections 1.2/1.4).
Signoff timing is still Phase 4's OpenROAD/OpenSTA step.

**WASI engines and the statistics-file fallback (issue #7010).** The
YoWASP/WASI Yosys builds lose ABC's redirected stdout, so on those engines
the captured `<top>_abc.log` never carries the `stime` line at all. `klt
synthesize` recognises such an engine by its own `yosys -V` line, which
names the WASI toolchain it was built with; every other `yosys` is treated
as native — it stages no capture and never reads a dump (issue #9249), so
its Yosys run keeps the request's repo root as its working directory. On a
WASI engine, `klt synthesize` reads the run's own `stats.txt` — ABC's
`stime -d` statistics dump, staged into the run directory as described
above — and reports:

```json
"timing": {
  "source": "abc_stime_stats_file",
  "scope": "region_local",
  "scope_note": "ABC uses the configured output load in place of actual sink load across region boundaries. Design-wide timing closure requires a separate check even when every region meets the target.",
  "wire_load_reported": false,
  "wire_load": null,
  "critical_path_ps": 771,
  "precision_ps": 1,
  "delay_target_ps": null,
  "regions": [{"module": "top", "critical_path_ps": 771}]
}
```

ABC truncates the dump's delay to whole picoseconds, as recorded in
`precision_ps`. The dump omits the wire-load model, so the report sets
`wire_load_reported` to false and `wire_load` to `null`. Text output displays
`wire_load: unknown`.
Only the unambiguous case is reported: exactly one measured region. A
design whose ABC runs once per region leaves percentage records in the
dump (ratios to the first region, not delays), so multi-region designs on
a WASI engine stay `timing: null` with the `timing_unavailable` warning —
run a native `yosys` for those. And because the integer is truncated, a
`critical_path_ps` *equal to* `delay_target_ps` does not establish that
the target was met (the true delay may sit anywhere in the truncated
value's one-picosecond window). A value strictly below the target meets
that target within the measured region.

`timing` is `null` when neither the request nor the library supplies ABC
constraints, or when neither the log nor the statistics dump yields a
region delay.

## `sta`: the native gate-level critical-path report

[Epic #704](https://github.com/2AMLogic/klayout-tools/issues/704) Phase 3
(issue #925) wires
[`klt-statime-native`](../../native/statime/README.md) — the native-Rust
NLDM/static-timing engine issue #809 shipped as a spike — into this command
as an **additive** stage. After `write_verilog -noattr` produces
`netlist_path`, that same file is handed to the engine along with the same
resolved liberty, and the result lands in the response's `sta` field:

```json
"sta": {
  "source": "klt_statime_native",
  "input_transition_ns": 0.05,
  "output_load_pf": 0.03,
  "top": "gcd",
  "num_cells": 353,
  "num_nets": 388,
  "worst_path": {
    "startpoint": "_640_/Q",
    "startpoint_kind": "flip-flop (rising edge)",
    "endpoint": "_035_",
    "endpoint_kind": "internal net",
    "delay_ns": 4.4642972825718,
    "hops": [
      {
        "point": "_640_/Q",
        "cell": "sky130_fd_sc_hd__dfrtp_1",
        "edge": "fall",
        "arrival_ns": 0.41273907228437867,
        "slew_ns": 0.0925558496296774
      },
      {
        "point": "_377_/Y",
        "cell": "sky130_fd_sc_hd__xnor2_1",
        "edge": "fall",
        "arrival_ns": 0.6083993722243425,
        "slew_ns": 0.11961144661859305
      }
    ]
  },
  "worst_reg_to_reg_path": {
    "startpoint": "_640_/Q",
    "startpoint_kind": "flip-flop (rising edge)",
    "endpoint": "_035_",
    "endpoint_kind": "flip-flop (D, setup)",
    "delay_ns": 4.4642972825718,
    "hops": ["...same shape, 12 hops..."]
  }
}
```

(Real output, elided only in `hops` — measured against
`tests/corpus/statime/gcd_netlist.v` + `sky130_fd_sc_hd__tt_025C_1v80`; the
full `worst_path.hops` array is 12 entries, one per cell on the path.)

**`sta` and `timing` are different numbers, and neither replaces the
other.** `timing` is ABC's own `stime -p` line (see above): pre-layout,
confined to the slowest *combinational* region ABC mapped, with
no path or cell breakdown available at all. `sta` is a real timing-graph
walk over the **whole** mapped netlist, rise/fall-aware, with a full per-hop
cell breakdown — `worst_path` is the globally worst path whatever its
endpoints (register-to-register, register-to-port, or port-to-port), and
`worst_reg_to_reg_path` reports the worst *pure* register-to-register path
separately (`null` for a purely combinational design). Every pre-#925
consumer of `timing` is unaffected; `sta` is a new sibling field, which
`docs/json-contract.md` treats as additive (no `schema_version` bump).

**Accuracy.** On the 3-design corpus slice
(`tests/corpus/statime/`) the engine lands within **1.34%** of an OpenSTA
oracle (`gcd` 1.34%, `mult8` 0.36%, `modexp` 0.45%), always an
*under*-estimate — verified through this integrated path, not just the
standalone binary, by `tests/test_sta_corpus.py`. See
[`native/statime/README.md`](../../native/statime/README.md) "Results —
accuracy" for how the oracle was captured.

**Read the caveats — `sta` is still not signoff STA either:**

- **No SDC, no `create_clock`.** The engine models no clock at all. Every
  primary input — *including the clock net* — gets the same uniform input
  transition, and every primary output the same uniform extra load:
  `input_transition_ns: 0.05` and `output_load_pf: 0.03`, echoed in the
  response so the boundary condition is never implicit. These are the exact
  values the accuracy comparison above ran with, matching OpenSTA's own
  `-unconstrained` report mode. They are **not** derived from the request's
  `constraints.clock_period_ns`, and **not** from the ABC `-constr` table
  that feeds `set_driving_cell`/`set_load` (a driving-*cell name* plus a
  load in femtofarads — a different knob in different units, not
  interchangeable with these two).
- **`delay_ns` is a path delay, never slack.** With no clock modeled there
  is no required time to subtract, so nothing here can tell you whether a
  design meets timing — only how long its longest path is.
- **Still wire-free.** A net's arrival equals its driver pin's arrival
  exactly; there is no placement, so no parasitics. Same estimate class as
  `timing` in this respect — a real post-layout path will be longer.
- **Register data pins are identified by the literal pin name `D`**, and
  async set/reset (`recovery`/`removal`/setup/hold) arcs are parsed but
  excluded from propagation.
- **3 corpus designs is the whole verified sample.** A design shape not yet
  seen could show a larger gap than 1.34%.

These are issue #809's own "Known simplifications" 1–5, inherited
**unresolved** — issue #925 wired the engine in unchanged rather than
hardening its numerics. Signoff timing is still Phase 4's OpenROAD/OpenSTA
step.

## Registers, clk-to-Q, and setup/hold

`timing` and `sta` answer "does this number include the registers?"
**differently**, and neither includes a full synchronous path. Stated once,
here, so it does not have to be inferred from the caveat lists above:

| | clk-to-Q launch | combinational logic | setup/hold at the capturing register |
| --- | --- | --- | --- |
| `timing.critical_path_ps` | **no** | yes | **no** |
| `sta.worst_reg_to_reg_path.delay_ns` | **yes** | yes | **no** |

- **`timing.critical_path_ps` has no register content at all.**
  `dfflibmap` maps every flip-flop to a liberty cell *before* `abc` runs, so
  the registers bound the combinational cone ABC times rather than appearing
  inside it. There is no clk-to-Q arc in the number and no setup/hold check
  against it — it is a pure combinational-cone delay.
- **`sta.worst_reg_to_reg_path.delay_ns` does model clk-to-Q.** That path's
  startpoint *is* the launching register's clock-to-output arc, and its
  endpoint is the capturing register's `D` pin
  (`native/statime/src/sta.rs`'s own `worst_reg_to_reg_path` definition), so
  the launch delay is inside the reported `delay_ns`. **Setup/hold are
  not**: `setup`/`hold` (with `recovery`/`removal`/`clear`/`preset`) are
  recognised by the liberty parser and then excluded from delay propagation
  — see "Known simplifications" #4 in
  [`native/statime/README.md`](../../native/statime/README.md).
- **Neither is slack, in either field.** Adding a setup time to
  `worst_reg_to_reg_path.delay_ns` and comparing it against a clock period
  would still be missing clock skew, uncertainty and wire delay; that
  comparison is Phase 4's OpenROAD/OpenSTA step, or `klt sta` (whose
  `verilog` mode times this same netlist against a real `create_clock` with
  no DEF — see [`docs/cli/sta.md`](sta.md)).

**`sta` is `null` — never a fabricated number — when:**

- the optional `klt_statime_native` extension is not installed (it needs a
  Rust toolchain, like every other native `klt` engine; from a checkout,
  `uv sync --group statime`, or `maturin develop --release` inside
  `native/statime/`). **A published `klayout-tools` install never
  populates `sta`**: there is no `klayout-tools[statime]` extra and no
  published `klt-statime-native` wheel, so `sta` is `null` with the
  reason below. From an installed package, use `klt sta` with a `verilog`
  request instead (OpenSTA-backed, needs the OpenROAD/OpenSTA toolchain;
  see [`docs/cli/sta.md`](sta.md)), or
- the engine could not analyze this particular netlist/liberty pair — e.g. a
  mapped cell type with no liberty entry.

A missing extension never fails the run: synthesis itself does not depend on
this stage, so `klt synthesize` behaves exactly as it did before #925 and
simply reports `"sta": null`. This mirrors `timing`'s own "no number to
report" discipline.

**Which of the two it was is reported, not left to guesswork** (issue
#2628). `sta: null` on its own cannot distinguish "STA is *unavailable* on
this machine — install the extension and re-run" from "STA is *not
applicable* to this netlist/liberty pair — re-running changes nothing", and
those call for opposite responses. The always-present
`sta_unavailable_reason` field carries the distinction:

```json
"sta": null,
"sta_unavailable_reason": "the optional klt_statime_native extension is not installed (it is not shipped with the published klayout-tools package), so no gate-level static timing analysis was attempted -- from a repo checkout, run `uv sync --group statime` (or `maturin develop --release` inside native/statime/) and re-run to populate `sta`; from an installed package, `klt sta` with a `verilog` request gives a netlist-level timing estimate (needs OpenSTA)"
```

```json
"sta": null,
"sta_unavailable_reason": "the klt_statime_native engine could not analyze this netlist/liberty pair: cell type 'sky130_fd_sc_hd__nonesuch' has no liberty entry"
```

It is `null` **exactly when** `sta` is non-`null`, so the pair is never
self-contradictory. The string is free text for a human reader (the second
form embeds the engine's own `StaError` message verbatim rather than
flattening it into a code), following the same `unavailable_reason`
convention `klt place-and-route`'s `power.placed` block already uses —
**branch on `sta === null`, not on the reason's wording.**

## Pre-placement electrical repair

Add `"preplacement_repair": {"enabled": true}` to the request to check the
mapped netlist with OpenROAD. This requires the mapping corner's Liberty
and the technology and cell LEFs from the same PDK. OpenROAD creates a
clock for each port in `constraints.clocks`. A bare
`constraints.clock_period_ns` supplies only the global mapping target.

OpenROAD checks max capacitance and max slew, protects every net with no
violating pin, and runs `repair_design -pre_placement` on the eligible nets.
An optional positive integer `max_fanout` in the same object sets a design
fanout limit for repair. A fanout count alone cannot trigger repair. Loads
at this stage are pin capacitances only. The `place` stage still runs its
placement-based repair.

Repair never inserts or resizes to a cell the run excludes. Before repair,
OpenROAD receives each pattern in the response's `cell_exclusions.effective`
as `set_dont_use`, so `constraints.dont_use` and the built-in per-library
table bind the buffers and the driver sizes it chooses, as they bind mapping.
When the Yosys build cannot express `-dont_use`, `effective` is empty and
repair gets no exclusions either; the `dont_use_unsupported` warning already
reports that case.

The response's `preplacement_repair.status` is `"skipped"` when both checks
are clean. In that case `repaired_netlist_path` is null. After repair, a fresh
OpenROAD process reads the exported netlist with the same library views and
named clocks and checks every driver and load again. Any remaining violation
fails synthesis. On success, the stage reports `"repaired"`, `reload_violations: 0`,
and a `{path, scope}` in `repaired_netlist_path` for
`<top>_preplacement.v` beside the mapped netlist. The export is flat and
uses escaped hierarchical names. The top-level `netlist_path` and its
digests continue to describe the original mapped netlist.

### Parameter overrides (`#(...)`)

A mapped netlist keeps the overrides on instances of a parameterised black box
(`ram #(.P(32'sd4)) u0 (...)`), and OpenROAD's Verilog reader rejects the form.
Every session of this stage therefore reads a copy without them
(`<netlist stem>.engine.v`, beside the netlist it copies). A netlist without
overrides is read as it is.

OpenROAD's export has no overrides either, so the stage puts each instance's
`#( ... )` block from the mapped netlist back on it, under the instance's flat
name (`u_bank/u0`). A submodule instantiated twice contributes to both of its
copies. This happens before the reload and verification steps below, so they see
the published bytes, and `klt equiv` reads both sides with their values. If an
override cannot be placed on exactly one instance of its cell, synthesis fails
and no `<top>_preplacement.v` is written. `klt sta` and `klt place-and-route`
accept the published netlist as it is (see
[`klt sta`](sta.md#parameter-overrides--issue-11854)).

### Verification of the repaired netlist

The reload check proves the limits hold; it does not prove the repair left the
rest of the netlist alone. A repaired export is therefore published only after
every check below passes. A failing check fails synthesis with an error that
names it, and no `<top>_preplacement.v` is written (the unverified export stays
beside it as `<top>_preplacement.pending.v`). When `status` is `"skipped"` there
is nothing to verify and `verification` is absent, like `reload_violations`.

```json
"verification": {
  "connectivity": {"status": "passed", "repaired_nets": 1, "inserted_buffers": 18,
                   "sinks": 256, "unchanged_endpoints": 1337},
  "scope": {"status": "passed", "violating_nets": 1, "inserted_buffers": 18,
            "resized_drivers": 1},
  "equivalence": {"status": "equivalent", "engine": "yosys-sequential",
                  "engine_version": "0.67+post", "timeout_s": 60.0,
                  "elapsed_s": 0.9, "artifacts": {"...": "..."}},
  "deltas": {
    "instances": {"before": 266, "after": 284,
                  "by_type": {"sky130_fd_sc_hd__buf_12": {"before": 0, "after": 18}}},
    "area_um2": {"before": 7940.12, "after": 8302.96, "delta": 362.84},
    "driver_resizes": [{"instance": "u_en", "from": "sky130_fd_sc_hd__and2_1",
                        "to": "sky130_fd_sc_hd__and2_4"}],
    "timing": {"worst_arrival_ns": {"before": 5.78575, "after": 0.591706, "delta": -5.194},
               "setup_slack_ns": {"before": null, "after": null, "delta": null},
               "hold_slack_ns": {"before": null, "after": null, "delta": null}}
  },
  "determinism": {"status": "identical", "threads": [1, 2], "sha256": "4c35f2a8..."}
}
```

| Field | What it checks or reports |
| --- | --- |
| `connectivity` | The check compares the pins and ports each net joins and preserves the value of every constant tie-off. Every original instance must survive. Each added instance must be a Liberty buffer with one input and one output whose function is the input. Merging the nets joined by added buffers must reproduce the original connectivity, with every sink below its original driver (an instance output, or an input or `inout` port; an output port is a load). Port directions must not change. `repaired_nets` counts violating nets that were buffered, had their driver resized, or both. `sinks` counts their input pins, including Liberty bus bits. `unchanged_endpoints` counts pins and ports outside those nets. |
| `scope` | The diff is confined to the violating nets' trees and their drivers. Each buffered net must contain a pin the first check reported as violating, and each instance whose cell changed must drive such a net and be a drive-strength variant of its old cell (same pins, directions and output functions). |
| `equivalence` | `klt equiv` with the `yosys-sequential` engine proves the mapped netlist and the export equivalent, each read with the mapping Liberty and the request's macro declarations. Anything but `equivalent`, a timeout included, fails synthesis unless the request opts into the [structural fallback](#structural-fallback-for-an-inconclusive-proof); `--equiv-timeout-s` bounds the proof. Its evidence is under `preplacement_equiv/.klt/equiv/` beside the mapped netlist, apart from synthesis's own RTL proof. |
| `deltas` | `instances.by_type` counts cells in the two flat netlists and lists only the types whose count changed; `driver_resizes` names each resized driver. `area_um2` and `timing` are measured by OpenROAD sessions that give both netlists the same Liberty, LEF and clocks; `area_um2` is OpenROAD's design area. `worst_arrival_ns` is the latest arrival at the sink pins of the repaired nets; `setup_slack_ns` and `hold_slack_ns` are the design's worst slacks under `constraints.clocks`. A figure OpenSTA reports as infinity is unconstrained and is `null`, with no `delta`; a design without input and output delays on its paths usually has none. These compare the two netlists with pin capacitances only. They do not predict post-placement timing. |
| `determinism` | The repair is repeated at `-threads 1` and `-threads 2`, and each export must be byte-identical to the one published. `sha256` is that export's digest. |

For a hierarchical design, Yosys flattens the mapped netlist to
`<top>_preplacement.flat.v` before OpenROAD reads it. This preserves
feedthrough assignments from top-level ports to internal nets. The
structural checks compare the candidate with a bitwise Yosys reference,
`<top>_preplacement.original.v`, produced from the repair input. They follow
assignments in the direction of the signal and reject a load that loses any
of its drivers, including an internal driver of an `inout` port or of the
loads it feeds. Pin directions come from the Liberty files, then from the
macros' Verilog declarations (a caller's `verilog_blackbox` or the stub
generated from LEF), which Yosys reads with `preplacement_macros.ys`. Loads
already undriven in the mapped design can remain undriven.

### Hierarchical designs

The mapped netlist keeps the design's hierarchy; the export is flat and calls
net `r0` inside instance `u_bank` `u_bank/r0`. The proof flattens both sides
with `/` as the separator (`flatten_separator` in
`preplacement_equiv/request.json`, see [`klt equiv`](equiv.md#request)) so the
two spellings pair. A flat mapped netlist gets the same request as before.

That pairing requires unique names after flattening. An escaped identifier
may itself contain `/`. For example, a top-level net named `\u_bank/r0`
and a net named `r0` inside instance `u_bank` both map to `u_bank/r0`.
Verification reports both objects and asks you to rename one. Names containing
`.` (as in generate blocks) or `/` are supported when they are unambiguous.

### Structural fallback for an inconclusive proof

Some designs cannot be proven. A declared hard macro has no logic model, so
the proof stops at its instance and ends `inconclusive`. To publish a repaired
netlist for such a design, opt in:

```json
"preplacement_repair": {"enabled": true, "structural_fallback": true}
```

The default is `false`. With `true`, a proof that ends `inconclusive` without
finding a difference (a timeout included) no longer fails synthesis: the export is published on the
strength of `connectivity` and `scope`. The report never says `equivalent`:

```json
"equivalence": {"status": "inconclusive", "accepted_on": ["connectivity", "scope"],
                "reason": "cell 'gold.u_mem' instantiates 'sram_8x8', a declared blackbox with no logic model (a hard macro): ...",
                "engine": "yosys-sequential", "engine_version": "0.67+post",
                "timeout_s": 60.0, "elapsed_s": 3.8, "artifacts": {"...": "..."}}
```

`accepted_on` is present only on such a record, `reason` is the proof's own
diagnostic, and the stage's `disclosure` says that equivalence was not proven.
A `counterexample`, a proof that could not be run and a failed `connectivity`,
`scope` or `determinism` check still fail synthesis. So does an `inconclusive`
report that carries a counterexample: `klt equiv` uses that verdict for a
difference its simulation replay did not reproduce, which is evidence against
the export rather than a proof out of reach.

The structural checks compare a resized cell's pins, directions and output
functions. For flip-flop or latch drivers, they rely on the resizer to
choose a cell with equivalent sequential state tables.

Where an output has no Liberty `function` (a hard macro, or a cell described
only by `state_function`) there is nothing to compare, so the fallback fails an
export that changes that instance's master.

## Timing-driven restructuring

[Epic #704](https://github.com/2AMLogic/klayout-tools/issues/704) Phase 3
(issue #926): `--restructure-timing` closes — or reduces — a setup
violation on the `sta` stage's `worst_path`, using a **bounded cell-resizing
loop** (`klayout_tools.restructure.restructure_for_timing`). Off by default,
additive/opt-in like `--verify-equivalence`.

**Technique.** Each iteration finds the highest-contribution cell on the
current worst path (the hop whose `arrival_ns` jumped the most relative to
the previous hop), looks up same-family, higher-drive-strength variants in
the resolved liberty (the `<family>_<drive-strength-integer>` naming
convention `synthesize.py`'s own `_ABC_CONSTR_INPUTS`/`_TIE_CELLS` tables
already document — e.g. `sky130_fd_sc_hd__buf_1` → `__buf_2`), verifies the
candidate is genuinely **pin-compatible** (same pin names/directions,
checked against the liberty — never assumed from the naming convention
alone), swaps the *one* matching instantiation line in a copy of the
netlist, and re-measures the whole-netlist critical path via the same
`compute_critical_path` call the `sta` stage itself uses. A candidate is
kept only if it strictly reduces the worst-path delay. Buffer insertion and
re-mapping (the acceptance criteria's two named extensions) are **not**
implemented in this increment — cell resizing is the minimum-bar technique
this issue requires.

**Bounded, never unbounded.** The loop stops — reporting `converged` plus a
`gave_up_reason` — the moment it meets the target, runs out of resizable
candidates, produces a non-improving candidate, or reaches
`--restructure-max-iterations` (default `8`). It never loops indefinitely.

**Requires an explicit target and a working `sta` stage.** Unlike `sta`
itself (which degrades to `null` on a missing extension so an *optional*
stage never breaks a run), `--restructure-timing` was explicitly requested,
so either of these missing is a **hard failure** (exit 1), never a silent
no-op:

- `constraints.clock_period_ns` must be set — this is the target period the
  loop restructures against (converted from the same value that already
  feeds ABC's own `-D` delay target, in nanoseconds here rather than
  picoseconds).
- The `sta` stage must have produced a result (the optional
  `klt_statime_native` extension must be installed and able to analyze the
  mapped netlist).

**Validated by `klt equiv` before it is ever handed back** (acceptance
criterion 3): whenever the loop actually applies at least one resize, the
resulting netlist is checked against the same source RTL via `klt equiv`
— reusing the same combinational-only scope, request contract, and hard
"non-equivalent verdict fails the run" discipline `--verify-equivalence`
already has (see "Equivalence gate" below), written to a **separate**
`equiv_request_<top>_restructured.json` request file so both gates can be
requested in the same run without clobbering each other's artifact. A
resize this gate cannot prove equivalent is never returned — cell resizing
changes only electrical properties (drive strength), never logic, but this
gate is what makes that guarantee load-bearing rather than assumed. When the
loop applies no resize at all (already meets the target, or gives up before
ever writing a candidate), no `klt equiv` check runs — there is nothing new
to verify.

**Response shape** — the `restructuring` field, `null` unless
`--restructure-timing` was given:

```json
"restructuring": {
  "target_period_ns": 3.0,
  "max_iterations": 8,
  "initial_worst_path_delay_ns": 4.4642972825718,
  "final_worst_path_delay_ns": 2.9,
  "converged": true,
  "iterations_used": 1,
  "gave_up_reason": null,
  "resizes_applied": [
    {"instance": "_377_", "from_cell": "sky130_fd_sc_hd__xnor2_1", "to_cell": "sky130_fd_sc_hd__xnor2_2"}
  ],
  "restructured_netlist_path": { "path": ".klt/synthesize/<run_id>/gcd_synth_restructured.v", "scope": "repo" },
  "equivalence": {"status": "equivalent", "engine": "yosys", "engine_version": "0.67+post", "timeout_s": 60.0, "elapsed_s": 0.05, "artifacts": {"...": "..."}}
}
```

| Field | Type | Description |
| --- | --- | --- |
| `target_period_ns` | number | The target period restructured against — `constraints.clock_period_ns`, echoed in nanoseconds. |
| `max_iterations` | integer | The resize-attempt cap this run used. |
| `initial_worst_path_delay_ns` / `final_worst_path_delay_ns` | number | The `sta` stage's `worst_path.delay_ns` before and after restructuring — equal when no resize was ever kept. |
| `converged` | boolean | `true` iff `final_worst_path_delay_ns <= target_period_ns`. |
| `iterations_used` | integer | Resize attempts actually made (including a final non-improving one that ended the loop), never more than `max_iterations`. |
| `gave_up_reason` | string \| null | `null` when `converged` is `true`; otherwise why the loop stopped short — no candidate available, a non-improving candidate, an unanalyzable candidate, or the iteration cap. |
| `resizes_applied` | array | `{instance, from_cell, to_cell}` per resize actually kept, in order; empty if none. |
| `restructured_netlist_path` | object \| null | The resized netlist's path, the same `{path, scope}` shape as the top-level `netlist_path`/`script_path` (issue #1844), when `resizes_applied` is non-empty, else the bare `null` (never `{"path": null, "scope": "absent"}` — "not applicable" stays distinguishable from "an unresolved path"). **This is the netlist-handoff contract for #700 (`klt par`)**: once that epic reaches its own timing phase, it should prefer this path over the plain `netlist_path` whenever it is non-`null`, falling back to `netlist_path` otherwise — the same additive-sibling posture `sta` already has relative to `timing`. |
| `equivalence` | object \| null | Same shape as the top-level `equivalence` field (see "Equivalence gate" below), `null` unless a resize was actually applied. A non-`"equivalent"` verdict never reaches this field — it is a `SynthesizeError` instead. |

**Known limitations**, inherited from the `sta` stage this loop measures
against: no wire delay/parasitics, no SDC/`create_clock` (the "target" is a
plain period, not a real clock constraint), and **hold-time closure is not
modeled at all** — the engine reports only the worst (longest) path, never
a minimum-delay check, so despite this issue's "setup/hold" framing, this
increment addresses setup only.

## Arithmetic architecture (`adders`)

[Issue #1722](https://github.com/2AMLogic/klayout-tools/issues/1722): the
optional `arithmetic` request field gives this command a say in **how an
`$add` becomes gates**, instead of always taking whatever adder structure
Yosys's own `alumacc`/`techmap` expansion produces. This matters because the
fleet's adder-bound canaries (`examples/functional-verification/modexp.v` —
one interleaved-Montgomery add per cycle, widened to `WIDTH+2`) put the adder
*on* the critical path, so the adder architecture is the critical path.

Off by default: a request with no `arithmetic` field synthesizes exactly as
it did before this field existed, and `response.arithmetic` is `null`.

```json
"arithmetic": {
  "adders": "auto",
  "min_width": 8,
  "candidates": ["ripple", "brent-kung", "han-carlson", "sklansky", "kogge-stone"],
  "verify_adders": true
}
```

| Field | Type | Description |
| --- | --- | --- |
| `adders` | string | `"auto"` (sweep and measure), `"default"` (an explicit no-op — leave Yosys's own expansion in place), or one architecture name: `ripple`, `brent-kung`, `han-carlson`, `sklansky`, `kogge-stone` (underscore spelling and any case also accepted). Required when `arithmetic` is given. An unknown name is an error, never a silent fallback. |
| `min_width` | integer \| omitted | `$add` cells narrower than this keep Yosys's own expansion. Default `8`; must be `>= 2`. Below ~8 bits the structures collapse onto each other and the measurement is dominated by mapping noise — #1722's own "sub-16-bit micro-optimisation" non-goal, with a little headroom. |
| `candidates` | array\<string\> \| omitted | The architectures `"auto"` sweeps; defaults to all five. Only valid with `"auto"` — an explicit architecture is already the only candidate. Duplicates are collapsed. |
| `verify_adders` | boolean \| omitted | Default `true`. Run the equivalence gate below on every generated adder before it is substituted. |

### How the substitution works

1. **Probe.** One extra, cheap Yosys pass (`read_liberty -lib` →
   `read_verilog` → `hierarchy` → `proc` → `opt_expr`/`opt_clean` →
   `write_json`) dumps the elaborated design and reads the `Y_WIDTH` of every
   `$add` cell. This is deliberately
   *not* regexed out of the RTL: a `+` in the source can be constant-folded
   away, widened by context, or shared, and only the elaborated netlist knows
   the width Yosys will actually build. The sources are read as the production
   script reads them (`-nowb`, issue #10949), so an adder inside a
   `(* whitebox *)` module is found and substituted too. Nothing at or above
   `min_width` is reported as `status: "no-wide-adders"` and the run continues
   untouched. The probe -- and each `auto` trial script below -- reads every
   `request.macros` hard macro's blackbox declaration exactly as the
   production script does (after the RTL, before `hierarchy`), so
   `arithmetic` and `macros` combine and a macro instance survives into
   every trial netlist (issue #11766).

   A `pdk.cell_library` cell the RTL instantiates by name resolves the same
   way: the probe first loads the resolved liberty with `read_liberty -lib`,
   as the production and trial scripts do, so no stub is needed and the
   instance stays in the netlist (issue #12332). The generic target has no
   library to load.
2. **Generate.** Each candidate architecture is generated at every probed
   width by [`klt arith-gen`](arith-gen.md)'s own generator, into
   `.klt/synthesize/<run_id>/arith/<architecture>/rtl/`.
3. **Prove** (unless `verify_adders: false`). Each generated adder is proven
   equivalent to a behavioural `a + b + cin` of the same width by
   [`klt equiv`](equiv.md). See "Equivalence gate for substituted adders"
   below.
4. **Substitute.** The synthesis script gains, **between `hierarchy` and
   `synth`**:

   ```
   proc
   opt_expr
   opt_clean
   read_verilog <generated adder>.v
   techmap -map <architecture>_add_techmap.v
   ```

   The position is load-bearing in both directions: after
   `hierarchy -check -top` (which would otherwise prune the freshly-read
   adder modules as unused) and before `synth` (whose own `alumacc` step
   rewrites every surviving `$add` into `$alu`/`$lcu`, after which no `$add`
   is left for a `techmap` rule to match). The rule file is guarded by
   `_TECHMAP_FAIL_`, so any `$add` whose width was not generated keeps
   Yosys's own expansion — this is always a **subset** substitution, never
   all-or-nothing.

### Selection, in `"auto"` mode

Every surviving candidate — **plus Yosys's own default expansion**, as a real
row in the table — gets a full trial synthesis using exactly the engine
configuration the real run will use (same liberty, same
`-constr`/`-D`/`-dont_use`/`hilomap` knobs), into its own
`.klt/synthesize/<run_id>/arith/<label>/` directory. Every trial's script, netlist,
stats and ABC log survive as debuggable artifacts: "measured, not guessed" is
only a real claim if the measurement is reproducible afterwards.

The winner is then, in order:

1. Among candidates whose measured delay meets `constraints.clock_period_ns`,
   select the one with the smallest `area_um2` (ties broken on delay).
2. With **no** target given: the fastest candidate (ties broken on area). A
   caller who stated no period asked for the best structure available, not
   for "whatever the default did".
3. With a target given but **nothing meeting it**: the fastest candidate, and
   `arithmetic.reason` names the target and the best delay achieved — the
   acceptance criterion's "or the JSON says why none did". The run still
   returns a netlist.
4. If **no** candidate produced a delay number at all (no `sta` extension and
   no ABC `stime` line): the smallest area, with `reason` saying the
   selection was made without timing data.

The winner's `techmap` rule file is then used by the real synthesis run, so
the response's own `instance_count`/`area_um2`/`timing`/`sta` describe the
selected architecture. `arithmetic.selected_measured` restates that final
measurement in the same comparable shape the candidate rows use.

`delay_ns` uses the native `sta` worst path when available. When it falls
back to ABC, both the log and stats-file estimates have
`delay_source: "abc_stime"`. The trial's `measured` and the final run's
`selected_measured` each copy `scope: "region_local"` and `scope_note`
from their own ABC timing report. ABC applies the configured output load
at each region boundary in place of the actual sink load. The selector uses
this region-local delay to compare candidates against the clock period.
A `true` value for `meets_constraint` on an ABC row therefore means the
slowest measured region met the period under that load. Design-wide timing
closure requires a separate check. Measurements from native STA or without
a delay omit both scope fields. When comparing delays across runs, check
that the measurements use the same `delay_source`.

With an explicit architecture there is nothing to select: **no trials are
run at all**, the one requested architecture is substituted directly, and the
only measurement is the real run's own (`candidates[0].measured` is `null`;
`selected_measured` carries the numbers).

### Equivalence gate for substituted adders

Issue #1722 step 3: every substituted adder is proven equivalent to the
behavioural `+` it replaces before it is kept. The proof is deliberately
scoped to the **generated adder module**, not to the whole substituted
design:

- it is what makes "this structure computes addition" a *checked* claim
  rather than an assumed one;
- it is cheap — an N-bit adder miter, far cheaper than a whole-design proof
  (the survey's §4.2 already notes an 8×8 multiplier proof is affordable);
- unlike a whole-design check it works even when the design itself is
  **sequential**, which the fleet's adder-bound canaries are, and which
  [`klt equiv`](equiv.md)'s combinational `yosys` engine cannot gate.

A candidate whose adder is not proven `"equivalent"` is **disqualified**: in
`"auto"` mode it stays in the table with a `disqualified_reason` and is
skipped by the selection rule; with an explicit architecture it is a hard
failure (exit 1), because the caller asked for exactly that structure. The
per-width verdicts are reported in each candidate's `adder_equivalence`.

This is orthogonal to `--verify-equivalence`, which still gates the *whole*
netlist against the source RTL and can be requested in the same run.

### Response shape

The `arithmetic` field, `null` unless `request.arithmetic` was given:

```json
"arithmetic": {
  "mode": "auto",
  "requested": "auto",
  "min_width": 8,
  "status": "ok",
  "reason": null,
  "adder_widths": [18],
  "target_period_ns": 22.0,
  "selected_architecture": "sklansky",
  "candidates": [
    {
      "architecture": "default",
      "prefix_cells": null,
      "logic_levels": null,
      "max_fanout": null,
      "adder_equivalence": [],
      "disqualified_reason": null,
      "measured": {
        "instance_count": 706,
        "area_um2": 28525.9968,
        "delay_ns": 23.79036,
        "delay_source": "abc_stime",
        "scope": "region_local",
        "scope_note": "ABC uses the configured output load in place of actual sink load across region boundaries. Design-wide timing closure requires a separate check even when every region meets the target.",
        "meets_constraint": false,
        "label": "default",
        "netlist_path": { "path": ".klt/synthesize/<run_id>/arith/default/modexp_synth.v", "scope": "repo" },
        "script_path": { "path": ".klt/synthesize/<run_id>/arith/default/synth_modexp.ys", "scope": "repo" }
      }
    },
    {
      "architecture": "sklansky",
      "prefix_cells": 35,
      "logic_levels": 5,
      "max_fanout": 8,
      "adder_equivalence": [{"width": 18, "status": "equivalent", "detail": null}],
      "disqualified_reason": null,
      "measured": {"instance_count": 728, "area_um2": 27083.7504, "delay_ns": 21.99447, "delay_source": "abc_stime", "scope": "region_local", "meets_constraint": true, "...": "..."}
    }
  ],
  "selected_measured": {
    "instance_count": 728,
    "area_um2": 27083.7504,
    "delay_ns": 21.99447,
    "delay_source": "abc_stime",
    "scope": "region_local",
    "scope_note": "ABC uses the configured output load in place of actual sink load across region boundaries. Design-wide timing closure requires a separate check even when every region meets the target.",
    "meets_constraint": true
  }
}
```

| Field | Type | Description |
| --- | --- | --- |
| `mode` | string | `"auto"` or `"explicit"`. |
| `requested` | string | The `arithmetic.adders` value as normalised (hyphen spelling, lowercase). |
| `min_width` | integer | The effective `min_width` for this run. |
| `status` | string | `"ok"` (a substitution was considered and a selection made), `"no-wide-adders"` (nothing at or above `min_width` survived elaboration — nothing substituted), `"not-requested"` (`adders: "default"`), or `"no-candidate"` (every candidate was disqualified — the default expansion is used and `reason` says so). |
| `reason` | string \| null | Why the selection is what it is, whenever that is not self-evident: no wide adders, no candidate met the target, no delay data, every candidate disqualified. `null` when a candidate simply met the target. |
| `adder_widths` | array\<integer\> | The distinct elaborated `$add` result widths at or above `min_width`, sorted — exactly the widths that were generated and substituted. |
| `target_period_ns` | number \| null | `constraints.clock_period_ns`, echoed as the target the selection rule used. |
| `selected_architecture` | string | The architecture the real run used — an architecture name, or `"default"` when Yosys's own expansion won (or nothing was substituted). |
| `candidates` | array | One row per measured candidate (in `"auto"` mode, including a `"default"` row; in explicit mode, exactly one row with `measured: null`). |
| `candidates[].prefix_cells` / `.logic_levels` / `.max_fanout` | integer \| null | The generated network's structural metrics, summed/maximised over every substituted width. `null` on the `"default"` row — Yosys's own expansion has no cell map. |
| `candidates[].adder_equivalence` | array | `{width, status, detail}` per proven adder. Empty when `verify_adders` is `false` or on the `"default"` row. `status` is `klt equiv`'s own verdict, plus `"error"` when the proof could not be attempted at all. |
| `candidates[].disqualified_reason` | string \| null | Why this candidate was excluded from selection (an unproven adder). `null` for an eligible candidate. |
| `candidates[].measured` | object \| null | `{instance_count, area_um2, delay_ns, delay_source, meets_constraint, label, netlist_path, script_path}` from that candidate's own trial synthesis, plus `scope` and `scope_note` for ABC delay estimates. The `netlist_path`/`script_path` are the same `{path, scope}` shape as the top-level fields (issue #1844). `null` when the candidate was disqualified, when its trial synthesis failed outright (one architecture Yosys cannot map is not a reason to abandon the others), or in explicit mode. |
| `selected_measured` | object \| null | The **real** run's own measurement in the same comparable shape (without the trial-specific `label`/paths) — always present when `arithmetic` is non-`null` and a netlist was produced. |

### Worked example: `modexp` at `WIDTH=16`

Measured on the issue's own canary
(`examples/functional-verification/modexp.v`, default `WIDTH = 16`, whose
interleaved-Montgomery step elaborates to a single 18-bit `$add`), against
`gf180mcu_fd_sc_mcu9t5v0` at its nominal corner with
`constraints.clock_period_ns: 22` and `arithmetic: {"adders": "auto"}`
(Yosys 0.69+post, macOS ARM64 — the absolute numbers are build-platform
sensitive, per the note under `constraints.clock_period_ns` above; the
*ordering* is the point):

```
arithmetic: mode=auto requested=auto status=ok selected=sklansky
  substituted $add widths: 18

architecture  cells  levels  instances    area_um2  delay_ns  meets  scope         disqualified
------------  -----  ------  ---------  ----------  --------  -----  ------------  ------------
default           -       -        706  28525.9968   23.7904  False  region_local  -
ripple           17      17        726  27351.8784   21.9945   True  region_local  -
brent-kung       29       6        721  27095.0400   21.9945   True  region_local  -
han-carlson      38       5        725  27349.0560   21.9945   True  region_local  -
sklansky         35       5        728  27083.7504   21.9945   True  region_local  -
kogge-stone      59       5        744  27509.9328   21.8305   True  region_local  -
```

The slowest ABC region in Yosys's default expansion exceeded the 22 ns
target (23.79 ns). Every prefix architecture met the region-local target,
and `sklansky` had the smallest area among them. Tightening the constraint
to 6 ns (a target none of the candidates reaches) produces
`status: "ok"`, `selected_architecture: "kogge-stone"`, and

```
reason: no candidate met constraints.clock_period_ns=6.0 ns; the fastest was
'kogge-stone' at 20.816 ns -- selected it anyway as the closest available
structure
```

— the "or the JSON says why none did" half of the same criterion.

**Multipliers (compressor trees) are out of scope**, per #1722's own
non-goals; so is RL/MCTS search over cell maps (see
[`klt arith-gen`](arith-gen.md)).

## Equivalence gate

[Epic #704](https://github.com/2AMLogic/klayout-tools/issues/704) Phase 1:
`--verify-equivalence` wires [`klt equiv`](equiv.md) (#726) in as this
command's own **acceptance gate** — a synthesized netlist is not considered
done until `klt equiv` reports it `"equivalent"` to the source RTL that was
fed into Yosys. Off by default (additive/opt-in; every pre-`--verify-
equivalence` invocation is unaffected).

When given, after `synth`/`abc`/`write_verilog` produce `netlist_path`, this
command builds a `klt equiv` request reusing that command's own contract
(see [`docs/cli/equiv.md`](equiv.md)) — `gold` is the same `sources`/
`hdl_toplevel` this run just synthesized; `gate` is the just-produced
`netlist_path`, with `gate.liberty` set to the same resolved liberty this
synthesis run used (so the netlist's standard-cell instances resolve as
real combinational logic, not an undefined blackbox — see `klt equiv`'s
"Request" section) — and runs it. The generated equiv request and its own
artifacts (the `.ys` script, the flattened combined netlist, the raw Yosys
log) land under `.klt/synthesize/<run_id>/.klt/equiv/`, alongside this run's own
`script_path`/`netlist_path` — never deleted, kept as debuggable artifacts
like every other file this command writes. With
[`synthesis.tie_undriven`](#tying-undriven-nets-synthesistie_undriven) a tied
bit is compared against an RTL bit that is still undriven, and the two engines
differ on it (see that section). The outcome:

- **`"equivalent"`** — attached to the response's `equivalence` field (see
  "Response" below); `klt synthesize` itself still exits `0`.
- **`"counterexample"` or `"inconclusive"`** (a proven divergence or a
  solver/process timeout) — a **hard failure**: `SynthesizeError`, exit `1`,
  never a silent warning folded into a `status: "ok"` response. An
  `"inconclusive"` verdict (timeout) is never treated as a pass, mirroring
  `klt equiv`'s own "timeout is never equivalent" discipline one level up.

**Library cells and macros (issue #9652).** The gate loads what synthesis
loads before `hierarchy`, so a design `klt synthesize` accepts gets a verdict
instead of failing to elaborate (`Module ... is not part of the design`):

- **A `pdk.cell_library` cell the RTL instantiates by name** (the #4205 case)
  resolves from the resolved liberty as real logic — on the gold side through
  `gold.liberty_fallback`, on the gate side through `gate.liberty` as always —
  so both sides expand it identically and the proof is a real one. The
  fallback only supplies modules the RTL leaves undefined: a stub for the
  same cell in the RTL still wins. Whether the RTL names a cell is a text scan
  of `sources` (comments ignored); a cell instantiated only from an `` `include ``d
  file is not seen and that design keeps the previous failure.
- **A hard macro** declared by `macros[]` — a `verilog_blackbox` with no `lef`
  (#5612), a LEF-derived stub, or a macro liberty — is declared to **both**
  sides as an opaque module (`blackbox_verilog` / `blackbox_liberty`, see
  [`klt equiv`](equiv.md)'s request table). Neither engine can prove anything
  through the macro instance, so such a run ends `"inconclusive"` and — like
  every inconclusive verdict — a `SynthesizeError` (exit `1`), but one whose
  message names the opaque cell and its type (`cell 'gold.u_sram' instantiates
  'sram_256x32', a declared blackbox ...`) rather than an elaboration error.
  A macro the RTL never instantiates is declared too and changes nothing. An
  instance whose outputs nothing reads is found as well, before any proof is
  built (issue #10887): it used to be dropped from the proof, so a macro that
  differed, or was missing on one side, could pass as `"equivalent"`.
  To prove the logic *around* an instantiated macro, run `klt equiv` on the
  request this gate wrote (`equiv_request_<hdl_toplevel>.json` in the run
  directory, kept with the other artifacts) with `"engine":
  "yosys-sequential"` and `"opaque_cut": "<instance name>"` (a list of
  names for several macros, issue #11639) added -- see
  [`klt equiv`](equiv.md)'s "Proving around one macro or several". The gate
  itself does not pass `opaque_cut` through.

A request with neither a library cell named in its RTL nor a `macros[]` entry
produces the same equivalence request and scripts as before.

**`(* whitebox *)` source modules (issue #10949).** The netlist carries such a
module's mapped logic (see "Generated `.ys` script"), so the gate compares it
like any other logic: a combinational design using the attribute proves
`"equivalent"` on `yosys`, a sequential one on `yosys-sequential`. Before, the
netlist kept the module's instances without its definition and the gate
stopped at the gate side's `Module ... is not part of the design`.

**Combinational by default; `--equiv-engine yosys-sequential` for sequential
designs.** The default `yosys` engine is combinational-only; a design
containing flip-flops, latches, or memories (e.g. the GCD worked example
below) makes the gate fail with a clear scope error, even though synthesis
succeeded. Pass `--equiv-engine yosys-sequential` to gate such a design
through `klt equiv`'s register-correspondence engine instead; the engine that
ran is echoed as `equivalence.engine`. See `docs/cli/equiv.md`'s "Scope"
section.

**A re-encoded state machine passes its encoding map to the gate (issue
#10176).** `synth` recodes every state machine it detects, so such a netlist
has another state register than the RTL and the sequential engine, which
pairs registers by name, cannot prove it on its own. Under
`--equiv-engine yosys-sequential` the gate therefore names the run's
`<top>_fsm.enc` as the request's `fsm_encoding` whenever Yosys wrote one, and
`klt equiv` decodes the re-encoded register through it — with undef modelling
on the proof passes, since without it a netlist that reaches a code the map
does not list is proven wrong, and with a check that the re-encoding is
faithful and the two start in corresponding states. **That start needs an
asynchronous reset (or initial values both sides declare): a state machine
that only resets synchronously ends `"inconclusive"`.** A design with no state machine (or one Yosys
did not recode) produces the same request as before. The map reaches the
`yosys` engine never: that engine rejects any design with a register anyway.
See `docs/cli/equiv.md`, "FSM encoding map".

**`equivalence.artifacts` is not normalized (known gap, issue #1844).**
Unlike `netlist_path`/`script_path` above, `equivalence.artifacts.
{script_path, netlist_path, log_path, attempt_dir}` is `klt equiv`'s *own* response
shape, echoed through unmodified — it is still a raw (potentially
absolute) path string, `klt equiv`'s own `schema_version` unaffected.
Normalizing it would be a `klt equiv` contract change, needing its own
`schema_version` bump on that command; out of scope for this issue, tracked
separately if it turns out to matter for evidence-record committing.

## Request

```json
{
  "schema": "klt.synthesize.request/1",
  "engine": "yosys",
  "sources": ["gcd.v"],
  "hdl_toplevel": "gcd",
  "pdk": {
    "cell_library": "sky130_fd_sc_hd",
    "corner": "tt_025C_1v80"
  },
  "constraints": { "clock_period_ns": null },
  "macros": [
    { "lef": "sram_8x8.lef", "lib": { "tt_025C_1v80": "sram_8x8_tt.lib" } }
  ]
}
```

| Field | Type | Description |
| --- | --- | --- |
| `schema` | string | Request contract identifier + major version. Not validated — user-authored input, never emitted by this tool. |
| `engine` | string | `"yosys"` (default; only value implemented). |
| `sources` | array\<string\> | RTL source file paths (`read_verilog` inputs), resolved relative to the request file's own directory. `~` and `$VAR` are expanded. An unset `$VAR` is exit 1 naming the variable. Required, non-empty. Sources with a `.sv` or `.svh` extension (case-insensitive) are read with `read_verilog -sv` so ordinary SystemVerilog (`logic`, `always_ff`) parses; every other extension keeps plain `read_verilog` (Verilog-2005). Supported subset: whatever Yosys's native `-sv` front end parses (known good: `logic`, `always_ff`, per #3797). Known unsupported: unpacked-array module ports (`input logic [31:0] a_i[2]`) -- the failure keeps the raw Yosys `ERROR:` line and appends a hint naming the construct class (message text only, no new JSON fields, issue #4181); workaround: set `sv_frontend` to `"sv2v"` (below), or rewrite as a packed/flattened port. Other constructs beyond the front end surface as a raw Yosys error. The same rule applies in the arithmetic probe, the memory evidence pass, the elaborated-design side invocation and the `--verify-equivalence` gold side (issue #3797). A module marked `(* whitebox *)` in a source is synthesized as logic like any other module (issue #10949, see "Generated `.ys` script"). |
| `sv_frontend` | string \| omitted | SystemVerilog front end (issue #4198): `"yosys"` (default; unchanged behavior, including the #4181 hint on a native-front-end failure) or `"sv2v"`. With `"sv2v"` all `sources` (`.v`/`.sv`, `.svh` as include directories) are converted **once** by a single `sv2v` invocation (resolved from `PATH`) into `<top>_sv2v.v` in the run directory, and that Verilog-2005 file is what the main synthesis script, the arithmetic probe, the memory evidence pass, the elaborated-design side invocation and the `--verify-equivalence` gold side all read, so every number describes one elaboration; `parameters` overrides apply after conversion, and `defines` are passed to `sv2v` itself as `--define=NAME[=VALUE]` (sorted by name) because `sv2v` preprocesses the sources during conversion. `provenance.input.content_hash` still hashes the original `sources`. The route is recorded as `provenance.sv_frontend` = `{"route": "sv2v", "sv2v_version": "<sv2v --version first line>"}` (additive; the field is absent for the default route). A missing `sv2v`, a failed conversion or any other value is a structured error -- never a silent fallback to the native front end. `sv2v` is not provisioned by `klt`; the [project installer](../../scripts/install-sv2v.sh) pins the Linux release to 0.0.13 and checks its SHA-256. |
| `hdl_toplevel` | string | The design's top module name. Required; must not contain path separators. |
| `parameters` | object \| omitted | Top-level Verilog `parameter` overrides, `name -> value` (issue #3466), applied with Yosys `chparam -set` after the `read_verilog` lines and before `hierarchy`, so one committed RTL file can be synthesised at several parameterisations without per-point source rewrites. Keys must be Verilog identifiers; values must be integers or plain strings (booleans, floats, and strings containing quotes, backslashes, `;`, `#` or control characters are rejected — values land in a generated `.ys` script). A name the top module does not declare fails the run (`yosys synthesis failed: … Can't find object for defparam`). Unqualified keys target `hdl_toplevel`. A module-qualified key `module.PARAM` (issue #4698) overrides a parameter of another module (e.g. `"sub.INIT_FILE": "init.hex"` for a sub-module `$readmemh(INIT_FILE)`): when any key is qualified every RTL source is read with `read_verilog -defer`, so the override lands before the sub-module is elaborated, and each target module is checked to exist (`select -assert-any`) so an unknown module fails the run with `Assertion failed: selection is empty: $abstract\<module>`. Only one qualification level is accepted (`module.PARAM`); top-only requests keep their script unchanged. The same override is applied to every pass that re-elaborates the sources (arithmetic probe and trial runs, the memory-mapping evidence pass, the elaborated-design side invocation, and the `--verify-equivalence` gold side), so all reported numbers describe one elaboration. Echoed as the response's `parameters` and `provenance.parameters`. |
| `defines` | object \| omitted | Verilog preprocessor defines, `name -> string \| null` (issue #4196): each is passed as `read_verilog -D NAME[=VALUE]` (`null` = bare `-D NAME`) on every `read_verilog` of the RTL sources, in sorted-name order, so a source that selects a variant with `` `ifdef `` can be synthesised in that variant. Keys must be Verilog identifiers; values may use only letters, digits and `_ . , : / + - = @ %` (quotes, backslashes, whitespace, `;`, `#` and control characters are rejected — values land in a generated `.ys` script). Applied to every pass that re-elaborates the sources (arithmetic probe and trial runs, the memory-mapping evidence pass, the elaborated-design side invocation, and the `--verify-equivalence` gold side via `gold.defines`). Echoed as the response's `defines` and `provenance.defines`. Recorded separately from `provenance.input.content_hash`, so existing committed reports keep their hash. |
| `synthesis.abc_fast` | boolean \| omitted | Use fast generic mapping and, unless `abc_script` supplies the Liberty commands, fast standard-cell mapping. Default `false`. See [ABC mapping effort](#abc-mapping-effort). |
| `synthesis.abc_script` | string \| omitted | Path to a custom Liberty mapping script, relative to the request. Can be combined with `abc_fast`. See [ABC mapping effort](#abc-mapping-effort). |
| `synthesis.abc_timeout_s` | number \| omitted | Wall-clock budget for the generic ABC stage. See [Generic ABC timeout and pre-ABC checkpoint](#generic-abc-timeout-and-pre-abc-checkpoint). |
| `synthesis.memory_nordff` | boolean \| omitted | Keep flip-flops out of memory and ROM read ports (`synth -nordff`). Default `false`. See [Keeping registers out of memory read ports](#keeping-registers-out-of-memory-read-ports-synthesismemory_nordff). |
| `synthesis.flatten` | boolean \| omitted | Flatten the module hierarchy before mapping, so ABC optimizes across module boundaries. `(* keep_hierarchy *)` modules stay separate. Default `false`. See [Flattening before mapping](#flattening-before-mapping-synthesisflatten). |
| `synthesis.preserve_state` | boolean \| omitted | Keep every flip-flop, latch and state encoding in the netlist. Default `false`. See [Keeping every register and state encoding](#keeping-every-register-and-state-encoding-synthesispreserve_state). |
| `synthesis.abc_genlib` | boolean \| omitted | Map through a gate library generated from the resolved liberty (`abc -genlib`) instead of `abc -liberty` — the way to synthesize a library ABC's own reader refuses (fewer than three cell classes, or no buffer). Default `false`. On this path `abc` gets no `-constr`/`-D`/`-dont_use` and `timing` is `null`; the exclusion list is applied by leaving cells out of the genlib (and, for sequential cells, by `dfflibmap -dont_use`). Mutually exclusive with `abc_script`. See [Genlib mapping](#genlib-mapping-for-small-libraries-synthesisabc_genlib). |
| `synthesis.tie_undriven` | `"zero"` \| omitted | Tie each bit the open-input scan would report under `undriven_nets` to the library's tie-low cell in the written netlist. Omitted: nothing is tied. Needs a `cell_library` with a tie-cell entry. See [Tying undriven nets](#tying-undriven-nets-synthesistie_undriven). |
| `preplacement_repair` | object \| omitted | Requires boolean `enabled` and accepts an optional positive integer `max_fanout` and an optional boolean `structural_fallback` (default `false`, see [the structural fallback](#structural-fallback-for-an-inconclusive-proof)). Omission and `{"enabled": false}` both leave the stage out of the response. See [Pre-placement electrical repair](#pre-placement-electrical-repair). |
| `yosys_timeout_s` | number \| omitted | Wall-clock budget, in seconds, for each `yosys -s` invocation, including synthesis, trials and evidence passes. The generic ABC stage uses `synthesis.abc_timeout_s` when set. Finite, `> 0` and `<= 3600`; a bool, string, `NaN`, `inf`, non-positive or over-cap value is a structured error naming the field and the cap. Default `300` when omitted. A run that exceeds it fails with `yosys did not complete within <N>s` (an error, exit 1, not a verdict). With `arithmetic: auto` the budget is paid **per trial** (10+ runs), so a raised value multiplies the worst-case wall time. The `help abc` capability probe keeps the default. The request field is the **lowest-precedence** source: `--yosys-timeout-s` and the `KLT_YOSYS_TIMEOUT_S` environment variable override it — see "Yosys budget overrides" below. |
| `run_id` | string \| omitted | Optional safe identifier for an exclusively created invocation directory; see "Artifacts". Omit to allocate a new ID automatically. Reusing an existing ID fails. |
| `outputs.dir` | string \| omitted | Names the run directory; see "Artifacts" above. |
| `outputs.elaborated_design` | boolean \| omitted | Asks the run to also write the design as elaborated, before any mapping (issue #11250): `true` writes `<top>_elaborated.json` next to the netlist and adds `elaborated_design_path`, `elaborated_design_sha256` and `elaborated_design_script_path` to the response. Omitted or `false` adds no file, no field and no extra Yosys invocation. Any other value (`"yes"`, `1`, `null`) is an error naming the field, raised before any engine runs. See "[`elaborated_design`](#elaborated_design-the-design-before-mapping)". |
| `pdk.cell_library` | string | Standard-cell library name, or `"generic"` for [no library at all](#generic-target-synthesis-without-a-standard-cell-library). Required. |
| `pdk.corner` | string \| omitted | Liberty corner selector; defaults to the nominal corner when omitted. |
| `macros` | array\<object\> \| omitted | Hard-macro declarations (issue #2635) — pre-characterized blocks this design instantiates but carries no RTL for. See "Hard macros" below for the shared shape and per-verb behaviour. `[]`/omitted (the default) leaves every pre-#2635 request byte-identical. |
| `constraints.clock_period_ns` | number \| null | The target clock period in nanoseconds, consumed as ABC's own delay target: passed as `abc -D <clock_period_ns × 1000>` picoseconds, and echoed in the response as `timing.delay_target_ps`. Must be a finite positive number when given: a non-numeric or non-positive value, a bare `NaN` / `Infinity` / `-Infinity` literal (which the JSON reader accepts), an integer too large for a float, or a period too large to express in picoseconds is an error naming the field, raised before any engine runs (issue #10249), never silently ignored. The rounded target must then land in **1 to 2147483647 ps**, the inclusive range ABC parses `-D` into as a C `int` (issue #10291): a period whose rounded target is 0 ps (`0.0005` is) or past the maximum (`2147483.648` is) is the same field-naming error, raised before any engine runs -- a large period is never silently wrapped to a different target while the response echoes the requested one. The bound is applied after rounding: `0.001` is the minimum target and `2147483.6474` still rounds down to the maximum. Yosys still has no SDC-reading step — this is the request field translated into the one delay knob the engine does expose. Also the target `--restructure-timing` restructures the `sta` stage's `worst_path` against — required (not `null`) whenever that flag is given. |
| `constraints.clocks` | array\<{port, period_ns}\> \| null | Per-clock periods for a multi-clock design (issue #2883). Each entry needs a unique non-empty `port` and a positive, finite `period_ns` whose rounded picosecond target is inside ABC's range. The `clock_period_ns` refusals apply to every entry, naming its index (issue #10249) -- including an entry that a tighter clock or an explicit `clock_period_ns` would have kept from becoming the target (issue #10291); unknown keys, an empty list, or a malformed entry are errors. `abc -D` takes a single global number, so per-clock periods are **not** individually enforced: when `clock_period_ns` is omitted the **smallest** listed `period_ns` becomes the ABC delay target (and the `--restructure-timing` target); an explicit `clock_period_ns` always takes precedence. The response's `clock_targets` states exactly what was applied. |
| `constraints.multicycle_paths` | array of objects | Optional mapped-netlist setup/hold exceptions. Requires named clocks. See [Multicycle timing on the mapped netlist](#multicycle-timing-on-the-mapped-netlist). |
| `constraints.dont_use` | array\<string\> \| omitted | Standard cells this run must not map to, as `-dont_use` cell names/globs (issue #2382), binding flip-flops as well as logic — the way to [select flip-flop drive strength](#sequential-cells-and-flip-flop-drive-strength) — **merged with** the built-in per-library exclusion table by default, see "ABC constraints, delay target, and cell exclusions" above for the merge semantics and `constraints.dont_use_mode`. Each entry must be a non-empty string of cell-name/glob characters (`[A-Za-z0-9_.*?!\[\]-]`) and must match **at least one** cell in the resolved liberty — a pattern matching nothing is an error, never a silent no-op. The fully-resolved list is echoed back as the response's `cell_exclusions.effective`. |
| `constraints.dont_use_mode` | string \| omitted | How `constraints.dont_use` combines with the built-in per-library table: `"additive"` (default — both), `"replace"` (only the request's, requires a non-empty `dont_use`), `"none"` (no exclusion at all, rejects a non-empty `dont_use`). An unknown value is an error. |
| `constraints.abc_constr` | object \| omitted | The `abc -constr` inputs `{driving_cell, load_ff}` (issue #4662): `driving_cell` must exist in the resolved liberty and match none of the exclusion patterns selected by `dont_use_mode`. A conflict is an error naming the cell and pattern. `load_ff` is the output load in femtofarads (finite, > 0). Supplies `-constr` — and with it ABC's load-driven sizing/buffering and `stime` timing — for any `pdk.cell_library`, including ones with no built-in entry (e.g. `asap7sc7p5t_rvt`), and **overrides** the built-in entry when there is one. Omitted, behaviour is unchanged. Missing/unknown keys, an unknown `driving_cell`, or a non-positive/non-finite `load_ff` are errors naming the field. |
| `structural.expected_latches` | integer \| omitted | The number of latches this design intentionally infers (default `0`). Subtracted from the response's `structural.latches` to produce `structural.unexpected_latches` — see "`structural`" below. Must be a non-negative integer when given. |
| `latch_map.positive` \| `latch_map.negative` \| `latch_map.positive_reset` \| `latch_map.negative_reset` \| `latch_map.positive_set` \| `latch_map.negative_set` | object \| omitted | Map inferred latches onto a library latch cell (issue #4458) — see "`latch_map`" below. Each is `{cell, enable, data, q, invert_enable?}`: the library cell and the names of its enable, data and output pins. `positive` rewrites `$_DLATCH_P_` (transparent while enable is high), `negative` rewrites `$_DLATCH_N_`; an omitted polarity stays unmapped. The four single-control keys (issue #11072) take the same entry plus `reset` or `set`, the cell's control pin, and rewrite the latches with a reset or a set that no plain key matched — see "Latches with a reset or a set" below. `cell` must exist in the resolved liberty, and — when that liberty declares the cell's latch `enable` — be a latch of the entry's polarity (issue #9215; a mismatch is an error), or of the **opposite** polarity when the optional boolean `invert_enable` is `true` (issue #9411): the generated rule then inserts a Yosys `$_NOT_` on the enable, which `abc -liberty` maps onto a library inverter, so a library with only one latch polarity can serve the other. A non-boolean `invert_enable`, or `true` on a cell of the entry's own polarity, is an error. When the liberty declares the cell's pins, each of `enable`, `data` and `q` must name one of them, `enable` and `data` must be the pins the cell's latch `enable`/`data_in` name where those are a single pin (issue #9245), and `q` must have direction `output` where its direction is declared; each mismatch is an error naming the field, the pin and the cell. Unknown keys, missing or non-identifier names, and an empty object are errors. A plain entry whose cell declares a `clear` or `preset` control holds that pin at its inactive level (issue #11883) — see "A plain entry on a latch that has a reset or a set ties that control" below. Omitted entirely, the script and outputs are unchanged; so is the rule file of a request whose plain entries name cells with no such control. |
| `baseline.response_path` \| `baseline.netlist_path` | string | Optional; names a prior run to compare this one against — see "`baseline`" below. Set **exactly one**, resolved relative to the request file's own directory (like `sources`; `~` and `$VAR` are expanded). |
| `baseline.ref` | string \| omitted | A label identifying the baseline (e.g. a git ref or `"main"`), echoed verbatim into the response's `baseline.ref`. Defaults, when omitted, to the resolved `response_path`/`netlist_path`'s repo-relative form — or `<outside repo>` when it resolves outside the invocation's repo (issue #1844); never the literal, potentially-absolute request string. |
| `arithmetic.adders` | string \| omitted | `"auto"`, `"default"`, or a prefix-adder architecture name — substitute a generated parallel-prefix adder for Yosys's own `$add` expansion, and (with `"auto"`) pick the architecture by measured synthesis. Omitted entirely leaves every pre-#1722 request unaffected. See "Arithmetic architecture" above. |
| `arithmetic.min_width` \| `.candidates` \| `.verify_adders` | integer \| array\<string\> \| boolean | Optional modifiers on the above — see the field table in "Arithmetic architecture". |

**`clock_period_ns: null` (or omitted) is a defined state, not a fallback.**
The run still passes `-constr`, so ABC's `buffer`/`upsize`/`dnsize` sizing
steps and its `stime -p` report both run and `timing` is still populated;
only `-D` is omitted, leaving ABC's mapper and sizers to optimize
untargeted exactly as they did before this field was consumed.
`timing.delay_target_ps` is `null` in that case, so a caller can always tell
a targeted run from an untargeted one. With the sky130 synthesis defaults,
the untargeted GCD worked example maps to 3119.24 µm² at 2482.53 ps.
Setting `clock_period_ns: 10` gives 3001.63 µm² at 3072.40 ps on the
same Yosys 0.67+post build and typical-corner Liberty.

### Yosys budget overrides (issue #5773)

Three sources set the per-invocation Yosys wall-clock budget, resolved in
precedence order. The budget is a property of **where the run happens** as
much as of the design, so a caller driving `klt synthesize` from a shell
script, a CI step, or a `--check` gate that fixes the argv can still raise
it without authoring or editing a request document:

| `--yosys-timeout-s` | `KLT_YOSYS_TIMEOUT_S` | request `yosys_timeout_s` | Effective budget |
| ------------------- | --------------------- | ------------------------- | ---------------- |
| no                  | unset (or empty)      | no                        | `300` (default) |
| no                  | unset (or empty)      | yes                       | request field |
| no                  | set                   | no                        | env var |
| no                  | set                   | yes                       | **env var** — the variable is a property of the *host*, not of the design, so an operator on a loaded shared box with a committed (fixed) request can still raise the watchdog |
| yes                 | any                    | any                       | **flag** — the most deliberate act wins |

The override is a straight replacement, not a clamp: whichever source wins,
its value **is** the budget, and any *provided* source that is invalid (a
bool, a non-numeric string, `NaN`, `inf`, `0`, a negative value, or
anything over the shared `3600` cap) is a structured application error
naming that source and the cap — never a silently-ignored value, and
invalid values in a *losing* source are refused too. This is deliberately
the opposite direction from `klt sim`'s `KLT_SIM_MAX_WORKERS`, which clamps
a request down instead of refusing: there the request is a preference and
the cap a fact about the box; here an override that quietly degrades to the
default would re-create exactly the flaky shared-host kill this knob
exists to fix.

```bash
export KLT_YOSYS_TIMEOUT_S=1800   # every yosys -s on this host gets 30 min
```

Unset **or empty** (`KLT_YOSYS_TIMEOUT_S=`, what an empty entry in a shell
env file produces) means "no override": behaviour is identical to a host
without the variable, and the report carries no `yosys_timeout_s` field.

Whichever source set the budget, the run echoes it as the response's
`yosys_timeout_s` / `provenance.yosys_timeout_s` — an evidence-producing
run records the budget it actually used. With no override anywhere the
fields stay absent, so existing committed reports are unchanged.

The budget reaches every entry point that runs Yosys: the CLI, a direct
`klayout_tools.synthesize.run_synthesize(...)` library call (env var
included — it is read from the environment per run, never cached at import
time), and `--check --rerun`. The `help abc` capability probe keeps the
`300` default regardless: it never raises, and a timeout there just means
"assume the ABC capability is unsupported".

### Unknown request keys are errors (issue #3466)

An unrecognised **top-level** request key is rejected with an error naming it
(`unknown field 'paramters'`), instead of being dropped in silence — a misspelt
or unsupported field can no longer produce a plausible default-configuration
result. Recognised keys: `schema`, `engine`, `sources`, `hdl_toplevel`, `pdk`,
`constraints`, `structural`, `baseline`, `arithmetic`, `latch_map`, `run_id`, `parameters`, `defines`, `synthesis`, `yosys_timeout_s`;
the `_comment` annotation is also accepted (its contents are never read). The
same check applies to `--check` and `--rerun`. The `synthesis` object also
rejects unknown keys. Some other nested objects (`pdk`,
`constraints`, …) are not yet checked for unknown keys.

## Response

The example and table describe a completed mapping. For the exit-4 response,
see [Generic ABC timeout and pre-ABC checkpoint](#generic-abc-timeout-and-pre-abc-checkpoint).

```json
{
  "schema_version": 2,
  "engine": "yosys",
  "engine_version": "0.67+post",
  "hdl_toplevel": "gcd",
  "run_id": "run-example",
  "status": "ok",
  "instance_count": 347,
  "area_um2": 3119.2416,
  "sequential_area_um2": 1251.2,
  "instance_counts_by_type": {
    "sky130_fd_sc_hd__a211o_1": 1,
    "sky130_fd_sc_hd__dfrtp_1": 50
  },
  "modules": [
    {
      "module": "gcd",
      "instances": 1,
      "area_um2": 3119.2416,
      "sequential_area_um2": 1251.2,
      "instance_count": 347
    }
  ],
  "macros": [
    {
      "cell": "sram_8x8",
      "lef": { "path": "sram_8x8.lef", "scope": "repo" },
      "lib": { "tt_025C_1v80": { "path": "sram_8x8_tt.lib", "scope": "repo" } },
      "gds": null,
      "verilog_blackbox": null,
      "blackbox_source": "liberty",
      "blackbox_path": { "path": "sram_8x8_tt.lib", "scope": "repo" }
    }
  ],
  "macro_instance_counts_by_type": { "sram_8x8": 1 },
  "macro_instance_count": 1,
  "cells_without_area": [],
  "leakage_power_nw": 5.7321,
  "leakage_by_type_nw": {
    "sky130_fd_sc_hd__a211o_1": 0.00199315,
    "sky130_fd_sc_hd__dfrtp_1": 0.00914859
  },
  "timing": {
    "source": "abc_stime",
    "scope": "region_local",
    "scope_note": "ABC uses the configured output load in place of actual sink load across region boundaries. Design-wide timing closure requires a separate check even when every region meets the target.",
    "wire_load_reported": true,
    "wire_load": null,
    "critical_path_ps": 2482.53,
    "delay_target_ps": null
  },
  "sta": {
    "source": "klt_statime_native",
    "input_transition_ns": 0.05,
    "output_load_pf": 0.03,
    "top": "gcd",
    "num_cells": 353,
    "num_nets": 388,
    "worst_path": { "startpoint": "_640_/Q", "endpoint": "_035_", "delay_ns": 4.4642972825718, "hops": ["..."] },
    "worst_reg_to_reg_path": { "...": "same shape" }
  },
  "sta_unavailable_reason": null,
  "structural": {
    "latches": 0,
    "expected_latches": 0,
    "unexpected_latches": 0,
    "comb_loops": 0,
    "multi_driven": 0,
    "open_input_pins": 0,
    "undriven_nets": 0,
    "unchecked_cells": [],
    "open_inputs": [],
    "has_critical": false
  },
  "cell_exclusions": {
    "mode": "additive",
    "requested": [],
    "library_defaults": [
      "sky130_fd_sc_hd__lpflow_*", "sky130_fd_sc_hd__probe*",
      "sky130_fd_sc_hd__dlygate*", "sky130_fd_sc_hd__dlymetal*", "sky130_fd_sc_hd__clkdlybuf*"
    ],
    "effective": [
      "sky130_fd_sc_hd__lpflow_*", "sky130_fd_sc_hd__probe*",
      "sky130_fd_sc_hd__dlygate*", "sky130_fd_sc_hd__dlymetal*", "sky130_fd_sc_hd__clkdlybuf*"
    ],
    "validated": null,
    "engine_supports_dont_use": true
  },
  "warnings": {
    "total": 0,
    "by_category": {},
    "representatives": []
  },
  "memory_mapping": {
    "status": "none_detected",
    "reason": null,
    "modules": [],
    "script_path": { "path": ".klt/synthesize/run-example/gcd_memory_evidence.ys", "scope": "repo" }
  },
  "blackbox_modules": [],
  "netlist_path": { "path": ".klt/synthesize/run-example/gcd_synth.v", "scope": "repo" },
  "netlist_sha256": "<64 lowercase hex chars>",
  "netlist_sha256_banner_normalised": "<64 lowercase hex chars>",
  "script_path": { "path": ".klt/synthesize/run-example/synth_gcd.ys", "scope": "repo" },
  "run_script_path": { "path": ".klt/synthesize/run-example/synth_gcd.run.ys", "scope": "repo" },
  "provenance": {
    "klt_version": "0.1.0",
    "klayout_version": "0.30.10",
    "pdk": { "name": "sky130A", "source": "PDK_ROOT environment variable", "version": "<stamp>" },
    "deck": { "name": "sky130_fd_sc_hd__tt_025C_1v80", "content_hash": "sha256:<hex>" },
    "input": { "content_hash": "sha256:<hex>", "role": "source" }
  },
  "equivalence": null,
  "restructuring": null,
  "arithmetic": null,
  "baseline": null
}
```

| Field | Type | Description |
| --- | --- | --- |
| `schema_version` | integer | Per-command version, per `docs/json-contract.md`. |
| `engine` / `engine_version` | string | Echo of the request's engine, plus the resolved Yosys build string (`yosys -V`'s own version token). `engine_version` is `null` if unresolvable. |
| `hdl_toplevel` | string | Echo of the request. |
| `parameters` | object | The top-level parameter overrides this run elaborated with (`{}` when none; issue #3466). Additive; no `schema_version` bump. Also recorded as `provenance.parameters`. |
| `defines` | object | The preprocessor defines this run elaborated with (`{}` when none; issue #4196). Additive; no `schema_version` bump. Also recorded as `provenance.defines`. |
| `yosys_timeout_s` | number | Present **only when an override set the budget** — the `--yosys-timeout-s` flag, the `KLT_YOSYS_TIMEOUT_S` environment variable, or the request's `yosys_timeout_s` field (flag > env > request, see "Yosys budget overrides"): the per-invocation Yosys budget this run used, in seconds. Also recorded as `provenance.yosys_timeout_s`. Absent by default, so existing committed reports are unchanged. Additive; no `schema_version` bump. |
| `run_id` | string | Identifier of this invocation's retained directory, relative to `<request_dir>/.klt/synthesize/`. Additive; includes failed-run collision protection when supplied in a request. |
| `status` | string | `"ok"` on completed mapping, including structural findings (exit 3). A generic ABC timeout with a checkpoint produces `"inconclusive"` (exit 4). |
| `instance_count` | integer | Total standard-cell instances after liberty mapping, rolled up over the **whole design hierarchy** — `stat -json`'s per-module `num_cells` aggregated recursively across every sub-module Yosys left un-flattened, each level scaled by its instance count (issue #821; the top module's own `num_cells` alone is `0` for a design whose top is a pure wrapper). Matches `stat -json`'s own `design.num_cells` rollup. **Deliberately not named `cell_count`**: `klt layout-metrics`'s existing `cell_count` field counts *distinct cell definitions* in a GDS hierarchy, a different concept. **A property of the design *and* of the order of its `reg` declarations** (issue #10226): reordering only those lines moves this figure by several percent in either direction, so a difference of that size between two single runs is not, by itself, a result — `--order-sensitivity` reports the band, see "Declaration-order sensitivity" below. |
| `area_um2` | number | `stat -json`'s `area` for the whole design hierarchy, in µm² (the liberty's own unit). Yosys 0.67+ writes that figure in the top module's own block; Yosys 0.33 writes each module's own cells there, and the per-module figures are summed down the hierarchy instead (issue #10755, see "`modules`" below). `0.0` for a design whose only cells are internal, non-liberty primitives (e.g. an inferred latch — Yosys's own `stat -liberty ... -json` omits the `area` key entirely in that case; verified live, issue #1588). Depends on declaration order as `instance_count` does, and not monotonically with it: the smallest count is not the smallest area (issue #10226). |
| `sequential_area_um2` | number \| null | `stat -json`'s `sequential_area` — a floorplan hint for a future P&R step. `null` when the resolved Yosys build's `stat -json` output omits the field (distro-packaged Yosys < ~0.67, e.g. Ubuntu 24.04's 0.33 — see #560); present as a number on Yosys 0.67+. |
| `instance_counts_by_type` | object\<string, int\> | `stat -json`'s `num_cells_by_type`, rolled up over the whole hierarchy the same way `instance_count` is, keys sorted for determinism — the synthesis analogue of `klt drc`'s `rule_counts` / `klt extract`'s `device_counts`. Keys are always real leaf standard-cell types; a sub-module *name* (which `stat -json` reports as a pseudo cell type in the parent module's own block) is never reported as one, it is expanded into the cells it instantiates (issue #821). Includes every declared macro's own cell type — see `macro_instance_counts_by_type`/`macro_instance_count` below for the split-out view. |
| `modules` | array\<object\> | **Present on every completed mapping** (issue #10755) — one row per module definition under `hdl_toplevel`, sorted by `module`: `{module, instances, area_um2, sequential_area_um2, instance_count}`. Every figure is for **one instance of the module, its submodules included**, so the top module's row carries this run's own `instance_count`, `area_um2` and `sequential_area_um2`, and summing rows does not give the design's total. `module` is spelled as `memory_mapping.modules[].module` spells it, so the two lists join by name. A blackbox (declared macro, `(* blackbox *)` module, liberty cell) and a definition nothing under the top instantiates have no row. `sequential_area_um2` is `null` on every row when the Yosys build writes that field nowhere, as the top-level field is; either figure is `null` for a module with submodules when the stats document does not establish which cells the per-module figure covers. See "`modules`: per-module area and cell counts" below. Additive field, no `schema_version` bump. |
| `macros` | array\<object\> | **Always present** (issue #2635) — echo of `request.macros`, each entry's `lef`/`lib`/`gds`/`verilog_blackbox` paths in the `{path, scope}` shape (same convention as `netlist_path`), plus `blackbox_source` (`"liberty"` \| `"verilog_blackbox"` \| `"lef"` — which of the three ways this run made the macro visible to Yosys, see "Hard macros" below) and `blackbox_path` (the file actually `read_liberty -lib`/`read_verilog -lib`'d, including a `"lef"`-sourced run's generated stub). `[]` when the request declared none. |
| `macro_instance_counts_by_type` / `macro_instance_count` | object\<string, int\> / integer | **Always present** (issue #2635). The subset of `instance_counts_by_type` whose cell type is one of `request.macros[].cell` — macro instances reported *separately* from standard cells, so a caller can compare a standard-cell count/budget without first subtracting out the macros by hand. `{}`/`0` when the request declared no macros. |
| `cells_without_area` | array\<string\> \| null | **Always present** (issue #2635). Every instantiated cell type (standard cell or macro) for which the resolved standard-cell liberty reports no `area` — i.e. every type whose instances contribute a silent `0` to `area_um2`. A blackboxed hard macro is always in this list (its real area lives in its own macro liberty/LEF, never in the standard-cell liberty); see `macros_response`'s `cells_without_area` note in `warnings` below. `[]` when every instantiated type does have an area (or the design instantiates nothing); `null` when this cannot be established from the resolved liberty at all. |
| `leakage_power_nw` | number \| null | Static leakage power, in nanowatts — issue #1626. `sum(cell_leakage_power[cell_type] * instance_count[cell_type])` over `instance_counts_by_type`, read from the same resolved liberty already loaded for `dfflibmap`/`abc -liberty` (no second liberty fetch). **Not** switching/dynamic power — that needs an activity factor this command has no vectors to supply, and is out of scope. `null` when the resolved liberty reports no `cell_leakage_power` for *any* instantiated cell type — see "`leakage_power_nw`/`leakage_by_type_nw`" below. |
| `leakage_by_type_nw` | object\<string, number\> \| null | Per-cell-type leakage, in nanowatts — the liberty `cell_leakage_power` entry `leakage_power_nw` was summed from, one entry per instantiated cell type that had one. Keys sorted for determinism. A caller can diff this object's keys against `instance_counts_by_type`'s to spot an instantiated cell type with no leakage data (e.g. a `-dont_use`d or otherwise-unmapped type) for free. `null` exactly when `leakage_power_nw` is `null`. |
| `clock_targets` | object | Always present (issue #2883). `{clocks, delay_target_ps, delay_target_basis, per_clock_enforced}`: `clocks` echoes the validated `constraints.clocks` (`[]` when none); `delay_target_ps` equals `timing.delay_target_ps`; `delay_target_basis` is `"none"`, `"clock_period_ns"` (single global shorthand), or `"min_clocks_period_ns"` (tightest listed clock); `per_clock_enforced` is always `false` — only one global ABC target is used, so `timing.critical_path_ps` vs `delay_target_ps` is not a per-domain result for a multi-clock design. On the `abc_genlib` path `delay_target_ps` is `null` (no `-D` is passed) while `delay_target_basis` still names what the request asked for. |
| `timing` | object \| null | Region-local ABC delay and target comparison. `scope` is `"region_local"` and `scope_note` explains the boundary load. `regions` lists each measured module and delay in log order. `critical_path_ps` is the maximum, and `delay_target_ps` echoes the applied global target or `null`. Registers bound the combinational region, so its delay excludes clk-to-Q and setup/hold. See the timing section above for the `abc_stime` and `abc_stime_stats_file` sources, wire-load reporting, and fallback precision. The entire field is `null` when a delay is unavailable. |
| `sta` | object \| null | `klt-statime-native`'s gate-level critical-path report over the whole mapped netlist: `{source, input_transition_ns, output_load_pf, top, num_cells, num_nets, worst_path, worst_reg_to_reg_path}`. `source` is `"klt_statime_native"`; `input_transition_ns`/`output_load_pf` echo the uniform boundary condition this run used. `worst_path` is the globally worst path — `{startpoint, startpoint_kind, endpoint, endpoint_kind, delay_ns, hops}`, where `hops` is the per-cell breakdown (`{point, cell, edge, arrival_ns, slew_ns}`) — and `worst_reg_to_reg_path` is the same shape for the worst *pure* register-to-register path (`null` for a purely combinational design). For a multi-module design the analysis runs over a flattened temp copy of the netlist (hops carry flattened instance names). `null` when the optional `klt_statime_native` extension is not installed or the engine could not analyze this netlist/liberty pair — `sta_unavailable_reason` below says which. **A path delay, never slack, and never signoff STA** — no SDC/`create_clock`, still wire-free; see "`sta`" above. **`worst_reg_to_reg_path.delay_ns` models the launching register's clk-to-Q but excludes setup/hold**, which are parsed and then dropped from delay propagation; see "Registers, clk-to-Q, and setup/hold" above. Additive as of issue #925 — `timing` is unaffected. |
| `sta_unavailable_reason` | string \| null | **Always present** (issue #2628) — why `sta` is `null`, so "STA unavailable here" and "STA not applicable to this netlist" are not the same value. `null` **exactly when** `sta` is non-`null`; a non-`null` string exactly when `sta` is `null`. Two cases are distinguished: the optional `klt_statime_native` extension is not installed (the reason names the install path — `uv sync --group statime`; a caller can act on this one and retry), or the engine ran and raised `StaError` while analyzing this netlist/liberty pair (the reason carries `StaError`'s own message, e.g. a mapped cell type with no liberty entry). A multi-module (hierarchical) netlist is flattened into a throwaway copy for the `sta` stage only — the committed `netlist_path` stays hierarchical — and if that flatten fails the reason says the netlist is hierarchical and points to `klt sta` with a `verilog` request. **Free text for humans, not a fixed vocabulary** — match on `sta`'s own `null`-ness for control flow, matching the `unavailable_reason` precedent in `klt place-and-route`'s `power.placed` block. Additive field, no `schema_version` bump. |
| `constrained_timing` | object, optional | Standalone Verilog-mode timing on the mapped netlist when multicycle paths are requested. Includes per-entry endpoint counts and setup/hold measurements. |
| `structural` | object | **Always present** (issue #1588) — a pass/fail verdict over the unambiguously-wrong conditions the run can see: the three Yosys's own `synth`/`stat` already know about, plus the open inputs of the written netlist (issue #11674): `{latches, expected_latches, unexpected_latches, comb_loops, multi_driven, open_input_pins, undriven_nets, unchecked_cells, open_inputs, has_critical}`. `latches` is the total instance count of every Yosys-internal latch primitive (`$_DLATCH_P_` and siblings) in the `stat -json` taken just before `dfflibmap` — after `request.latch_map`, so a latch it mapped is exempt, and before Yosys 0.69+ can map the rest onto cells with no `dlatch` in their names (issue #10775). `expected_latches` echoes the request's `structural.expected_latches` (default `0`); `unexpected_latches` is `max(0, latches - expected_latches)`. `comb_loops`/`multi_driven` count the **distinct** `Warning: found logic loop` / `Warning: multiple conflicting drivers` lines `synth -top <top>`'s own internal `check` sub-stages print. `open_input_pins` counts instance input ports nothing connects, `undriven_nets` the nets with a live load and an undriven bit (each named, with its line, in `open_inputs`; `unchecked_cells` names the cells the scan could not check) — see "Open inputs" below. `has_critical` is `true` iff `comb_loops > 0 \|\| multi_driven > 0 \|\| unexpected_latches > 0 \|\| open_input_pins > 0 \|\| undriven_nets > 0` — see "`structural`" below and "Exit codes". |
| `tied_undriven` | object \| absent | Present only with `synthesis.tie_undriven`: `{cell, port, bits}` — the tie-low cell and output port used, and one `{module, net, bit}` per tied bit (`bit` is `null` for a scalar), sorted by module, net and bit index. `bits: []` means the option was on and nothing was tied. Additive field, no `schema_version` bump. See [Tying undriven nets](#tying-undriven-nets-synthesistie_undriven). |
| `cell_exclusions` | object | **Always present** (issue #2382) — the standard-cell exclusion this run actually applied, and how it was arrived at: `{mode, requested, library_defaults, effective, validated, engine_supports_dont_use}`. `mode` is the resolved `constraints.dont_use_mode` (`"additive"` by default); `requested` is the request's own `constraints.dont_use`, normalized and deduplicated; `library_defaults` is the built-in exclusion list for the resolved `pdk.cell_library` (the shared per-library table's entry, then any synthesis-only one, such as gf180mcu's delay cells) (always reported, even when `mode` suppressed it, so a report says what was *not* excluded too); **`effective` is the `-dont_use` glob list the run applied** — handed to ABC, and to `dfflibmap` for those matching a sequential cell — deduplicated and order-preserved, minus any pattern that a sequential cell in the written netlist still matches. Those are in the additive `not_applied` (`[{pattern, cells}]`), with `engine_supports_dfflibmap_dont_use: false` when `dfflibmap` lacks the option; both keys are absent otherwise ([Sequential cells](#sequential-cells-and-flip-flop-drive-strength)). `validated` is `true` when every `requested` pattern was matched against the resolved liberty's cell names, or `null` when there was nothing to check or that cell list could not be established. `engine_supports_dont_use` is the `yosys -p 'help abc'` probe result, or `null` when there was nothing to exclude and no probe was made — `false` with a non-empty `requested` and an empty `effective` is the "older Yosys build dropped it" case, also surfaced as a `dont_use_unsupported` warning. On the [`abc_genlib`](#genlib-mapping-for-small-libraries-synthesisabc_genlib) path the list is applied by leaving the cells out of the generated library instead (`effective` is still the excluded list, `engine_supports_dont_use` is `null`) and the additive `applied_via` is `"genlib_omission"`. Additive field, no `schema_version` bump. See "Request-level cell exclusion" above. |
| `abc_constr` | object | **Always present** (issue #4662) — where the `abc -constr` inputs came from: `{source, driving_cell, load_ff}`. `source` is `"request"` (`constraints.abc_constr`), `"builtin"` (the per-library table), or `null` (no `-constr` passed; `driving_cell`/`load_ff` are then `null` and the `unsupported_cell_library` warning names the skipped capability). All `null` on the `abc_genlib` path, which passes no `-constr` whatever the request asked for (the `abc_genlib` warning says so). Additive field, no `schema_version` bump. |
| `warnings` | object | **Always present** (issue #1588) — a bounded, deterministic summary of every `Warning: ` line in the captured Yosys run log plus missing-library-capability warnings, never the raw log itself: `{total, by_category, representatives}`. `total` counts engine warning lines plus capability warnings (Yosys can reprint an unresolved problem's identical warning text at more than one of `synth`'s internal `check` calls, so this is "how noisy was this run", not a distinct-problem count — see `structural`'s own dedup discipline above for that). `by_category` is `{category: count}`, keys sorted for determinism, grouped into a small taxonomy (`latch_inferred`, `logic_loop`, `multiple_drivers`, `undriven_wire`, `other`, `unsupported_cell_library`, `dont_use_unsupported`, `dont_use_not_applied`, `delay_cell_mapped`, `netlist_x_constants`, `netlist_behavioural_latch`, `tri_state_drive`, `abc_genlib`, `preserve_state_memory`). `representatives` is `[{category, count, text}]`, one entry per category (the first message text seen), sorted by category and capped at 10 entries. An `unsupported_cell_library` entry whose missing capability is the tie-cell mapping also names the `cell_library` keys that do have one, closest first (issue #5074), and a `netlist_x_constants` entry's advice names that missing mapping as the cause instead of blaming the RTL — message text only, category names unchanged. An `abc_genlib` entry appears once per [`synthesis.abc_genlib`](#genlib-mapping-for-small-libraries-synthesisabc_genlib) run, saying ABC constraints, the delay target and ABC timing were not applied. |
| `sources_unused` | array\<object\> | **Always present** (issue #10945) — the `sources` entries none of whose modules survived the requested top's elaboration, in request order. `[]` when the top uses every named source and whenever the run's log establishes nothing. Each entry is a `{path, scope}` envelope: a source the request spelled relatively is `{"path": "<as declared>", "scope": "request"}`, resolved from the request file's directory; one spelled absolutely is the usual `repo`/`external` envelope, so no host path is recorded. Read from the run's own Yosys log — no second engine invocation. See "Named sources the top does not use" below for what it can and cannot establish. Additive field, no `schema_version` bump. |
| `memory_mapping` | object | **Always present** (issue #2745) — bounded evidence of what happened to inferred memories: `{status, reason, modules, script_path}`. `status` is one of `"none_detected"`, `"lowered_to_logic"`, `"optimized_away"`, `"surviving"`, `"mixed"`, `"indeterminate"`; `reason` is a free-text explanation, non-`null` only when something is `"indeterminate"`. `modules` is one row per module definition with at least one memory at any stage, sorted by name: `{module, status, elaborated_memories, elaborated_memory_bits, pre_lowering_memories, final_memories}`. `script_path` is the side evidence script, the same `{path, scope}` shape as `script_path`. See "`memory_mapping`" below for the stages, the classification rules, overhead, and limitations. Additive field, no `schema_version` bump. |
| `blackbox_modules` | array\<string\> \| null | **Always present** (issue #2745) — sorted names of modules that still carry a `blackbox` or `whitebox` attribute when the design is elaborated and have at least one instance in the final mapped design: a `(* blackbox *)` RTL module, or a declared macro's `-lib` stub. A `(* whitebox *)` module of `sources` is synthesized as logic and is never listed (issue #10949). **Their area is not included in `area_um2`** (Yosys's `stat -liberty` has no area for them) and they are never counted as memories. `[]` when there are none; `null` when the evidence invocation failed and the list could not be established. Additive field, no `schema_version` bump. |
| `netlist_path` | object | The mapped gate-level netlist (`write_verilog -noattr`'s output), normalized to the `{path, scope}` shape `env_provenance.repo_relative_path()` defines (issue #1844, matching the precedent `klt pex`/`klt sim` set in issue #1261): `path` is repo-relative and `scope` is `"repo"` when the netlist resolves inside the invocation's repo, else `{"path": null, "scope": "external"}` — the absolute path is never echoed, so a committed evidence record never leaks it. `external` has three causes — no repository above the request, a path outside it, or a request file's directory the repository ignores (an ignored `.klt/` under a tracked request directory is still `repo`); see ["When paths are reported as `scope: "external"`"](#when-paths-are-reported-as-scope-external). Never re-derive `instance_count`/`area_um2` by parsing this file. |
| `netlist_sha256` | string | Lowercase 64-character SHA-256 of the exact bytes of the file `netlist_path` refers to, computed after signed-qualifier stripping (issue #2452). It is computed from the real file even when `netlist_path` is redacted as `external`, so two runs' outputs can be compared from their envelopes alone. It identifies output *bytes* only: it does not prove engine identity or semantic equivalence, and any byte difference (comments, ordering, a different Yosys/abc build) changes it. Additive field; `schema_version` stays 2. |
| `netlist_sha256_banner_normalised` | string | Lowercase 64-character SHA-256 of the same final bytes as `netlist_sha256` with one leading line omitted: the file's first line, and only it, when it consists entirely of a single `/* Generated by Yosys … */` comment starting at byte zero (the banner `write_verilog` writes, which names the compiler that built the Yosys binary). The omitted line's LF or CRLF terminator goes with it; every remaining byte — blank lines, other comments, all line endings — is hashed verbatim. Yosys's banner varies with the build of Yosys itself even at a fixed version and git sha, so two hosts with differently-built binaries record different `netlist_sha256` for byte-identical netlist content while this digest agrees: compare it to tell "the design changed" from "the Yosys build changed". Without a matching first line the digest equals `netlist_sha256` (a banner appearing later in the file is ordinary content), and it is computed from the real file even when `netlist_path` is redacted as `external`. The emitted netlist keeps its banner, and `netlist_sha256` remains the exact-file integrity check — a banner-only edit still drifts it, including for reports that predate this field. Additive field (issue #7277); `schema_version` stays 2. |
| `script_path` | object | The **commit-safe** mapping script, in the same `{path, scope}` shape as `netlist_path`. It uses repo-relative and `$PDK_ROOT`-relative paths (issue #1870). For fast WASI capture it names the second stage, after `synth_<top>.frontend.ys`. With [a generic ABC timeout](#generic-abc-timeout-and-pre-abc-checkpoint) it names the third stage. |
| `netlist_name_map` | object, optional | On a completed `synthesis.preserve_state: true` run, maps normalized netlist names to the original Yosys identifiers. An empty object means no identifier needed renaming. See [Keeping every register and state encoding](#keeping-every-register-and-state-encoding-synthesispreserve_state). |
| `fsm_encoding_path` | object \| null | The FSM encoding map `synth -encfile` wrote (issue #10176), `<top>_fsm.enc` beside the netlist, in the same `{path, scope}` shape as `netlist_path` — the recoding of every state machine Yosys detected, in Yosys's own `.fsm`/`.map` text. `null` when none was recoded (Yosys then leaves an empty file, which the response does not name), and always `null` with [`synthesis.preserve_state`](#keeping-every-register-and-state-encoding-synthesispreserve_state). Synthesis output is unchanged by it. Name the file as a [`klt equiv`](equiv.md) request's `fsm_encoding` to prove the RTL against this netlist or a post-route netlist derived from it. Additive field, no `schema_version` bump. Run-scoped bookkeeping for `--rerun`: it lives under the run directory, so it is dropped from that diff like `netlist_path`. |
| `run_script_path` | object | The runnable form of the same stage as `script_path`, in the same `{path, scope}` shape. Yosys receives a machine-specific `synth_<top>.run.ys` sibling when it needs the real Liberty path substituted for `$PDK_ROOT` or paths that resolve from the run directory for WASI capture. Otherwise this equals `script_path` (issue #1870). |
| `elaborated_design_path` | object | **Present only when `outputs.elaborated_design` is `true`** (issue #11250) — the design as elaborated, before any mapping, in the same `{path, scope}` shape as `netlist_path`: `<top>_elaborated.json` in the run directory, next to the netlist. Yosys `write_json` output, verbatim. See "[`elaborated_design`](#elaborated_design-the-design-before-mapping)". Additive field; no `schema_version` bump. |
| `elaborated_design_sha256` | string | Lowercase 64-character SHA-256 of the exact bytes of the file `elaborated_design_path` refers to (issue #11250). A function of the sources, `defines`, `parameters`, the liberty cells the design instantiates and the Verilog or LEF macro declarations, of their locations relative to the repository, and of the **Yosys build** — never of the checkout, the host or the `run_id`, for sources inside the repository. See "Reproducibility" below. Additive field; no `schema_version` bump. |
| `elaborated_design_script_path` | object | The script that writes the design, `<top>_elaborated.ys` (issue #11250), the same `{path, scope}` shape as `script_path`, and like it the **commit-safe** form. It reads the retained Liberty interfaces from the numbered and combined `<top>_elaborated_cells*.il` files beside it. Additive field; no `schema_version` bump. |
| `provenance` | object | The shared envelope block (`docs/json-contract.md`). `deck` names the resolved liberty file (`<cell_library>__<corner>`); `pdk` is `find_pdk()`'s resolved triple; `input` is the pre-execution content hash of declared `sources` (a combined, order-independent hash when more than one source file is given — the digest `klt functional-verification`, `klt formal` and `klt equiv` record for HDL too, which `klt signoff` compares per role), with `input.role: "source"` (issue #2027 — RTL source, not a layout stream or a netlist). For several sources `input` also carries `ordered_content_hash` (issue #10945): the same per-file digests in **request order**, hashed under their own label — equal across equivalent checkouts, different for the same files in another order. Mutation of declared inputs before return is an error. Transitive includes are not snapshotted. |
| `equivalence` | object \| null | `null` unless `--verify-equivalence` was given. When given and the gate passed: `{status: "equivalent", engine, engine_version, timeout_s, elapsed_s, artifacts}` — `artifacts` is `klt equiv`'s own `{script_path, netlist_path, log_path, attempt_dir}` (see [`docs/cli/equiv.md`](equiv.md)). A non-equivalent or inconclusive verdict never reaches this field — it is a `SynthesizeError` instead (see "Equivalence gate" above). |
| `restructuring` | object \| null | `null` unless `--restructure-timing` was given: `{target_period_ns, max_iterations, initial_worst_path_delay_ns, final_worst_path_delay_ns, converged, iterations_used, gave_up_reason, resizes_applied, restructured_netlist_path, equivalence}` — see "Timing-driven restructuring" above for the full field-by-field description, including the `restructured_netlist_path` netlist-handoff contract for #700 (`klt par`). |
| `arithmetic` | object \| null | `null` unless `request.arithmetic` was given (issue #1722) — the arithmetic-architecture substitution and, in `"auto"` mode, the per-candidate delay/area table it selected from: `{mode, requested, min_width, status, reason, adder_widths, target_period_ns, selected_architecture, candidates, selected_measured}`. See "Arithmetic architecture" above for the full field-by-field description; each `candidates[].measured.netlist_path`/`script_path` is the same `{path, scope}` shape as the top-level fields (issue #1844). |
| `baseline` | object \| null | `null` unless `request.baseline` was given (issue #1588) — a comparison against a prior run: `{ref, instance_count, area_um2, critical_path_ns, delta_pct}`. `ref` identifies what was compared against — `request.baseline.ref` when given, else (issue #1844) the resolved `response_path`/`netlist_path`'s repo-relative form (or `<outside repo>` when it resolves outside the invocation's repo) — never the literal, potentially-absolute request string. `ref` itself stays a plain string either way. `area_um2`/`critical_path_ns` (and their `delta_pct` siblings) are present only when both this run and the baseline produced a number; `instance_count` is always present. `delta_pct` is `(current - baseline) / baseline * 100` per metric — see "`baseline`" below. |
| `sensitivity` | object, optional | **Present only when `--order-sensitivity N` was given** (issue #10226) — without the flag the response is unchanged. The band `instance_count`/`area_um2` move over when only the order of the eligible `reg` declarations changes, in every module the design uses that the `sources` declare literally and exactly once, within each module alone (issue #10756; the rest are named in `modules_not_permuted`, absent only under `"top_module_not_found"` and `"not_run"`): `{n, seed, status, reason, movable_declarations, modules_not_permuted, as_written, variants, measured, failed, instance_count, area_um2}`. `as_written` is the control (this run's own two figures); `instance_count`/`area_um2` are `{min, median, max}` over the measured permutations, or `null` when none was measured. `status` is `"ok"`, `"no_movable_declarations"`, `"top_module_not_found"` or `"all_variants_failed"` (each with a free-text `reason`, `null` for `"ok"`); on an exit-4 `inconclusive` response the block is `{status: "not_run", reason: "abc_timeout"}`. `variants[]` has one row per permutation — `{index, status, instance_count, area_um2, reason, source_path, source_paths, script_path, netlist_path}` — and a variant whose run failed is listed with `status: "failed"` and the engine's message, excluded from the band and counted in `failed`, never dropped. The paths use the `{path, scope}` shape of `netlist_path`; `netlist_path` is `null` for a failed variant. `source_paths` (issue #10756) lists the staged copy of every source the variant rewrote, in the request's `sources` order, and `source_path` is its first entry. See "Declaration-order sensitivity" below. Additive; no `schema_version` bump. |

## `structural`: latches, combinational loops, multiply-driven nets, open inputs

[Issue #1588](https://github.com/2AMLogic/klayout-tools/issues/1588) adds an
**always-present** verdict over three synchronous-design conditions Yosys's
own `synth`/`stat` already surface, from the same run this command already
performs — no extra Yosys invocation; one added `stat -json` line in the same
script. [Issue #11674](https://github.com/2AMLogic/klayout-tools/issues/11674)
adds the open inputs of the written netlist to the same verdict, under "Open
inputs" below:

- **Inferred latches** — a missing `else`/default branch in a combinational
  `always` block. A second `stat -json` (`<top>_pre_map_stats.json`) is taken
  immediately before `dfflibmap`, after `synth` and the `latch_map` `techmap`,
  and its `num_cells_by_type` is scanned for Yosys's internal latch
  primitives (`$_DLATCH_P_` and siblings: a `$`-prefixed cell type containing
  `"dlatch"`, case-insensitive). At that point every latch the design infers
  is still such a primitive unless `request.latch_map` already mapped it (see
  "`latch_map`" below), so a mapped latch is no longer counted here. The
  count is the same on every supported Yosys: the final `stat` cannot supply
  it, because from Yosys 0.69 `dfflibmap` maps or rewrites an unmapped latch
  itself (see "Automatic latch mapping" below) and no `dlatch`-named cell
  survives (issue #10775). `structural.expected_latches`
  (`request.structural.expected_latches`, default `0`) is subtracted, floored
  at `0`, to produce `structural.unexpected_latches` — a design that
  deliberately infers `N` latches sets `expected_latches: N` so they do not
  trip `has_critical`.
- **Combinational loops** and **multiply-driven nets** — parsed from the
  captured Yosys run log. `synth -top <top>`'s own internal `check`
  sub-stages (`yosys -p 'help synth'`'s documented `coarse`/`check` stages)
  run unconditionally and print one `Warning: found logic loop` /
  `Warning: multiple conflicting drivers` line per distinct problem —
  verified live that this must be read from `synth`'s *own* internal check,
  which runs **before** ABC's own loop-breaking heuristic can silently sever
  a real combinational loop: an *additional* `check` step run by this
  command *after* `synth` completes finds zero problems on a design
  `synth`'s own internal check already flagged. Each is counted as the
  number of **distinct** matching lines — a persisting problem's identical
  warning text can be reprinted at more than one of `synth`'s internal
  `check` calls (verified live: a real multi-driver conflict prints twice
  for one problem), so a naive line count would double-count.

`structural.has_critical` is `true` iff `comb_loops > 0 || multi_driven > 0
|| unexpected_latches > 0 || open_input_pins > 0 || undriven_nets > 0` — see
"Exit codes" below. A design with a comb loop or multi-driven net still
synthesizes to completion (netlist written, `status: "ok"`) rather than
failing the run: ABC's own loop-breaking heuristic and Yosys's own
optimization already resolve these structurally (the loop no longer exists
in the mapped netlist by the time `write_verilog` runs) — `structural` only
*reports* that the design carried the condition, it does not gate netlist
production.

### Open inputs

Two of the counts are read from the **written netlist** rather than Yosys's
log, because Yosys says nothing about either. An instance input port the RTL
never connected elaborates as a constant `x` driver: Yosys's own
`check -assert` passes, `synth`'s log stays silent, and `write_verilog` keeps
the instance without the port. OpenSTA links the pin unconnected, OpenROAD
routes every other net and reports `unrouted_net_count: 0`, and `klt lvs`
matches — the defect is visible only in a four-state gate simulation, where
every reader of that net is `x`.

- **`open_input_pins`** — instance input ports with no connection: the
  instantiation omits the port (`leaf u_leaf(.a(a), .y(y));` for a module
  whose `b` is an input) or leaves it empty (`.b()`). Found at any depth of
  hierarchy — the instance is named with its containing module — and for a
  library cell instantiated in the RTL as well. A pin tied to a constant
  (`.b(1'b0)`) is connected.
- **`undriven_nets`** counts nets with a live read of an undriven bit.
  Drivers include cell outputs, continuous assignments, module input/inout
  ports and `supply0`/`supply1` declarations. An `assign` or net initializer
  counts as a reader only when its target reaches a cell input, a module
  output/inout port or a connection of unknown direction (below), directly or
  through other assignments. For example,
  `assign unused_x = x[1];` produces no finding when nothing reads
  `unused_x`. If the alias feeds an output, the finding names `x`, lists
  bit `1` in `bits`, and points to the first live read of `x`. An escaped
  hierarchical name such as `\inst/port ` is reported as `inst/port`.
  A live variable select also reads the nets in its index expression.
  For expressions with operators or unresolved widths, including array
  words, a live target conservatively counts the expression's source reads.
  A connection of unknown direction is an instance `inout` pin, a pin of an
  unchecked cell, a library cell pin that is neither an input nor an output,
  or a bidirectional switch or pull terminal. It may drive or read its nets,
  so it does not report them, but the assignments that feed them stay live.
  Assignments that feed an `alias` or a primitive instance with no name stay
  live too.

Either count above zero sets `has_critical` — exit `3`, like a latch or a
loop — because an open input is a design error in every flow. Every finding
is listed in `open_inputs`, sorted (pins by module, instance and port, then
nets by module and net), each with the 1-based netlist `line`:

```json
"structural": {
  "latches": 0, "expected_latches": 0, "unexpected_latches": 0,
  "comb_loops": 0, "multi_driven": 0,
  "open_input_pins": 1,
  "undriven_nets": 0,
  "unchecked_cells": [],
  "open_inputs": [
    { "kind": "open_input_pin", "module": "mid", "instance": "u_leaf",
      "cell": "leaf", "port": "b", "line": 24 }
  ],
  "has_critical": true
}
```

In text mode the two counts join the `structural:` line and each finding is
printed beneath it, up to ten, then `(+N more)`. `klt place-and-route` runs
the same scan on the netlist it reads and refuses it before any stage (see
["Netlist pre-flight"](place-and-route.md#netlist-pre-flight-issue-1973)), so
a netlist that reached it without this finding — an older `klt`, a
hand-edited netlist — is caught before the route.

**Clearing it.** Connect the port in the RTL, or tie it on purpose in the
RTL so that the intent is in the source: `leaf u_leaf(.a(a), .b(1'b0),
.y(y));` becomes a tie cell in the mapped netlist and no finding. There is no
`expected_*` request field for an open input — a port that may stay open is
tied, not left floating. An undriven net (not an open pin) can also be tied
from the request: [Tying undriven nets](#tying-undriven-nets-synthesistie_undriven).

**Positional connections are only partly checked.** In a positional list
(`leaf u(a, b, y);`), an empty slot (`leaf u(a, , y);`) is reported for a
module defined in the netlist, but ports left off the end of a short list are
not, and a library cell's positional list is not checked at all. A clean
report is no proof for those instances; connect by name to have every input
checked.

Never reported: an unconnected *output*, an `inout` pin, or a supply pin
(Liberty `pg_pin` groups and LEF pins with `USE POWER`/`GROUND`; gate-level
netlists leave all of these to the power grid). A cell whose pin directions
could not be read — absent from the resolved Liberty, not a module of the
netlist, and for a declared macro in neither its LEF nor its liberty — is
named in `unchecked_cells` instead: its pins are not checked and the nets it
touches are not judged, so a non-empty list means the two counts may be
incomplete. The scan reads the structural constructs `write_verilog` emits
and the common hand-written ones (ANSI headers, positional and `.*`
connections, gate and switch primitives); a module carrying a process (`always`,
`initial`, a function) has drivers the scan cannot see, so its nets are not
judged while its instances' pins still are. `--check --rerun` compares the
four fields when the committed report records them and drops them from the
diff when it predates them.

### Tying undriven nets (`synthesis.tie_undriven`)

For RTL that must not be edited (fetched or third-party sources), the request
can tie the undriven bits instead:

```json
{"synthesis": {"tie_undriven": "zero"}}
```

`"zero"` is the only value. The pass runs after Yosys, on the written
netlist. Each bit the scan identifies under `undriven_nets` and the pass can
safely drive (limits below) gets one instance of the library's tie-low cell
([Constant ties](#constant-ties-hilomap)), named `_klt_tie_undriven_<n>_` and inserted before its module's `endmodule`.
No other netlist text changes, driven bits of a partly driven bus are left
alone, and the generated `.ys` script is the one a run without the option
writes.

- The netlist is scanned again, so `structural.undriven_nets` and
  `open_inputs` report what is left, and `klt place-and-route`'s pre-flight
  accepts a netlist with nothing left.
- `instance_count`, `instance_counts_by_type`, `area_um2`, `modules`, leakage
  and `netlist_sha256` include the tie cells, once per instance of the module
  that holds them. `<top>_stats.json` is Yosys's own dump from before the
  pass, and `arithmetic.candidates[].measured` are trial mappings without it.
  `--order-sensitivity` variants get the same pass as the run itself.
- `tied_undriven` lists every tied bit (`bits: []` when nothing was tied), and `synthesis.tie_undriven` records the opt-in, so `--check` reports
  drift when a report and its request differ in it.

What it does not tie:

- **Open input pins.** They stay in `open_input_pins`, and `has_critical`
  stays `true`.
- **Bits the netlist's declarations do not identify.** A vector whose bounds
  are not plain (possibly negative) numbers, a select into a multi-dimensional
  net or array, an index outside the declared range, and an undeclared net are
  left as they are: a guessed tie could short a driven bit. They stay in
  `undriven_nets`, and `has_critical` stays `true`.
- **Connections with a possible driver.** A read can appear in the findings
  when the same net also appears in an alias, an unnamed primitive with
  unknown pin directions, or an implicit `.*` connection. The writer leaves
  those findings for the rescan. It also skips a module whose closing
  `endmodule` is missing.
- **Bits the scan does not report**, for example an output bit a submodule
  never drives but its parent reads (an instance output port counts as driving
  every connected bit), a net touching a cell in `unchecked_cells`, or a net
  in a module with a process.
- **Bits Yosys already resolved.** Yosys turns most undriven RTL bits into
  `x` constants, which it folds into the logic or `setundef -zero` ties, so
  `bits` is often empty for a design with a partly driven bus.

A `cell_library` with no tie-cell entry, `"generic"` included, is an error
(exit 1) before any engine runs. When there is a bit to tie, the run's resolved
Liberty must also give the tie-low cell an output pin of the listed name with
`function : "0"`; otherwise the run fails (exit 1) and the netlist stays as
Yosys wrote it.

With [`synthesis.abc_genlib`](#genlib-mapping-for-small-libraries-synthesisabc_genlib),
a design output the mapping left undriven still fails the run (exit 1): that
check reads the netlist before anything is tied.

**Equivalence.** `--verify-equivalence` compares the tied netlist with the
RTL, where those bits are still undriven. The default `yosys` engine treats
such a bit as a free value, so a tied bit that reaches a compared output is a
`counterexample` and the run fails (exit 1); `--restructure-timing`'s check of
a resize uses the same engine. `--equiv-engine yosys-sequential` reads the bit
as `0`, so it proves the netlist against the RTL *with those bits at 0*.
Neither says anything about the `x` a four-state simulation of the RTL shows.

## Fan-out control: replicated drivers (`keep_hierarchy`)

To cap fan-out by duplicating a driver (a flop or gate) in RTL, the copies
must survive synthesis. The generated script runs `synth -top` (without
`flatten` unless the request sets
[`synthesis.flatten`](#flattening-before-mapping-synthesisflatten)), then
`dfflibmap` and `abc`, and Yosys's `opt_merge` folds identical drivers back
into one.

- **Registers: mark every copy `(* keep *)`.** Two registers with the same
  `d` map to two flops, each driving its own loads
  ([#10908](https://github.com/2AMLogic/klayout-tools/issues/10908)):

  ```verilog
  (* keep *) reg q0;
  (* keep *) reg q1;
  always @(posedge clk) begin q0 <= d; q1 <= d; end
  assign y = {a[7:4] & {4{q1}}, a[3:0] & {4{q0}}};
  ```

  `(* keep *)` on a Verilog `reg` lands on its wire, and `proc` gives the
  flop it creates a `src` attribute only, so the wire's attribute never
  reached `opt_merge` and both flops folded into one. The generated script
  therefore runs `proc` itself and copies the attribute onto the flop:

  ```
  proc
  setattr -set keep 1 w:* a:keep %i %ci1:+[Q] c:* %i
  ```

  - **Every copy must be marked.** `keep` protects only the flop that
    carries it. An unmarked duplicate still folds into a marked one, and
    the pair maps to **one** flop.
  - **Mark the register, not a wire that carries its value.** The
    `setattr` selects the `Q`-ported cell wired to a `keep` wire and stops
    one step out, so `(* keep *) wire w; assign w = q;` keeps the net `w`
    and leaves `q`'s flop alone. A `keep` on a module or on an instance
    marks no flop.
  - Every register style `proc` emits is covered, clock enable and
    synchronous or asynchronous reset included, and so is an inferred
    latch.
- **Any driver, combinational ones included: `(* keep_hierarchy *)`.**
  `(* keep *)` on a wire does not stop `opt_merge` folding the gate that
  drives it. Put the driver and its loads in a small slice module marked
  `(* keep_hierarchy *)` and instantiate it once per copy. Each instance
  keeps its own driver, and the mapped netlist stays hierarchical:

  ```verilog
  (* keep_hierarchy *)
  module slice (input clk, input d, input [3:0] a, output [3:0] y);
    reg q;
    always @(posedge clk) q <= d;
    assign y = a & {4{q}};
  endmodule
  ```

Both routes are pinned by `tests/test_synthesize_fanout_keep.py`, which runs
them through `klt synthesize` against sky130 and skips without `yosys` and a
liberty. The same file reruns a `keep`-free design's script without the
`proc`/`setattr` pair and gets a byte-identical netlist. There is no request
field for this; the RTL attribute is the control.

Scope: this covers the `klt synthesize` netlist only. The test checks that
the mapped netlist keeps one `slice` instance per copy, and one flop per
marked register. It does not trace the netlist through later P&R steps, so
a flatten there could still merge the copies; that is out of scope here.

## `latch_map`: map inferred latches onto a library cell

[Issue #4458](https://github.com/2AMLogic/klayout-tools/issues/4458).
Left alone, an inferred latch either survives as an internal
`$_DLATCH_P_`/`$_DLATCH_N_` primitive that place-and-route cannot place
(Yosys before 0.69), or is mapped by `dfflibmap` to whichever library latch it
ranks first (Yosys 0.69 and later — see "Automatic latch mapping" below), and
`structural.expected_latches` merely silences the verdict. `latch_map` names
the library latch to use instead. It works on unmodified RTL, so a vendored
core's behavioural latch-plus-AND clock gate needs no ICG substitution: the
latch maps to a library latch and the AND maps through `abc`.

The run writes `<top>_latch_map.v`, a `techmap` rule file, and adds one line
of its own to the script between `synth` and `dfflibmap`, ahead of the `stat`
the latch count is read from:

```
synth -top clk_gate
techmap -map clk_gate_latch_map.v
tee -q -o clk_gate_pre_map_stats.json stat -json -top clk_gate
dfflibmap -liberty ...
```

Worked example (sky130; a transparent-low latch plus AND, the usual clock gate):

```json
{
  "sources": ["clk_gate.v"],
  "hdl_toplevel": "clk_gate",
  "pdk": {"cell_library": "sky130_fd_sc_hd"},
  "latch_map": {
    "negative": {"cell": "sky130_fd_sc_hd__dlxtn_1", "enable": "GATE_N", "data": "D", "q": "Q"}
  }
}
```

The result has `sky130_fd_sc_hd__dlxtn_1` ×1 in `instance_counts_by_type`, no
`dlatch`-named cell type, `structural.latches == 0`, and exit `0` without
`expected_latches`. A design using both polarities sets both keys; a latch of a
polarity you did not map still counts in `structural.latches`.

**Automatic latch mapping on Yosys 0.69 and later**
([issue #10775](https://github.com/2AMLogic/klayout-tools/issues/10775)). From
Yosys 0.69, `dfflibmap` maps latches as well as flip-flops, so a latch no
`latch_map` entry covers does not stay a `$_DLATCH_*_` primitive. What
replaces it is Yosys's decision, within the cells `dont_use` leaves it:

| Resolved liberty | What `dfflibmap` does with an uncovered `$_DLATCH_P_` |
| --- | --- |
| Has a transparent-high latch cell | Maps it to the smallest-area one not excluded. In `sky130_fd_sc_hd` with the built-in exclusions that is `sky130_fd_sc_hd__dlxtp_1`; a `$_DLATCH_N_` becomes `sky130_fd_sc_hd__dlxtn_1` (both 15.01 µm²). |
| Has no latch cell, but a flop with async set and reset | Rewrites the latch into set/reset logic around that flop. |
| Has neither | Fails with `cannot be legalized: D latches are not supported`, so the run exits `1` with the engine's error. |

The `sky130_fd_sc_hd` smallest positive latch is a power-isolation latch whose
enable pin is `SLEEP_B`, not the general-purpose `dlxtp_1` (15.01 µm²). The
built-in `sky130_fd_sc_hd__lpflow_*` exclusion now reaches `dfflibmap` (issue
#11930), which rules it out; it is chosen only under `dont_use_mode`
`"replace"` or `"none"`. Request exclusions rule out other latch cells the
same way ([Sequential cells](#sequential-cells-and-flip-flop-drive-strength)).
To name the cell outright, use `latch_map`.

The verdict does not depend on it. `structural.latches` is counted before
`dfflibmap`, so on any run that completes an uncovered latch still counts,
still sets `has_critical` unless `expected_latches` covers it, and still
exits `3` when unexpected — on every supported Yosys. Only the netlist
differs: on Yosys 0.69+ it carries a library latch cell where an older Yosys
leaves the primitive, so no `netlist_behavioural_latch` warning is raised for
it and place-and-route is not blocked.

**The entry is a 1:1 pin substitution, inverting the enable only on request**
([issue #9215](https://github.com/2AMLogic/klayout-tools/issues/9215)). The
generated rule instantiates the named cell in place of the `$_DLATCH_*_`
primitive, wiring the primitive's enable, data and output onto the entry's
three pins and nothing else: without `invert_enable` no inverter is inserted
on the enable, so the latch has the polarity of the **cell**, not of the key
it is listed under:

- `positive` must name a latch that is transparent while its enable is
  **high** (sky130 `dlxtp_*`: liberty `enable : "GATE"`); `negative` one that
  is transparent while its enable is **low** (sky130 `dlxtn_*`: `enable :
  "!GATE_N"`).
- When the resolved liberty declares the cell's latch `enable` expression and
  it is a single pin, `klt synthesize` **refuses a mismatched entry**: a
  `negative` entry naming an active-high latch, or a `positive` entry naming
  an active-low one, exits `1` with an error naming the entry, the cell and
  the cell's actual polarity. No `<top>_latch_map.v` is written.
- When the liberty does not say — the cell has no `latch` group, or its
  `enable` is not a pin name, `!pin` or `pin'` — the entry is accepted
  unchecked, so **the request author owns polarity**: check the cell's
  datasheet.

Without that Liberty declaration a wrong-phase mapping is invisible in the
report, because the rewrite succeeds either way: the run exits `0` with
`structural.latches: 0`, no `$_DLATCH_*_` in `instance_counts_by_type` and
`latch_map.validated: true`, while the latch is now transparent on the
opposite clock phase. `latches: 0` means "mapped", never "mapped correctly".

**`invert_enable: true` maps onto the opposite polarity through a library
inverter** ([issue #9411](https://github.com/2AMLogic/klayout-tools/issues/9411)).
The entry's optional boolean `invert_enable` lets it name a latch of the
*opposite* polarity: `negative` an active-high-enable latch, `positive` an
active-low one. The generated rule then feeds the primitive's enable through
a Yosys `$_NOT_` before the cell's enable pin:

```
module \$_DLATCH_N_ (input E, input D, output Q);
  wire enable_inv;
  \$_NOT_ enable_inverter (.A(E), .Y(enable_inv));
  gf180mcu_fd_sc_mcu7t5v0__latq_1 _TECHMAP_REPLACE_ (.E(enable_inv), .D(D), .Q(Q));
endmodule
```

`dfflibmap` leaves that gate alone and the later `abc -liberty` maps it with
the surrounding logic, so no inverter cell or pin needs to be configured. The
worked example's clock gate (a transparent-low latch plus AND), mapped onto
gf180mcu's `latq_1` under `negative` with `invert_enable`, yields `latq_1` ×1,
`clkinv_1` ×1 and an `and2_*` ×1 in `instance_counts_by_type` — library cells
only, `structural.latches == 0` — and in `<top>_synth.v` the latch's `E` is
driven by the inverter's output while the inverter's input is `clk`, so the
latch stays transparent while `clk` is low. Which inverter ABC picks is its
own mapping decision (`clkinv_1` here, not `inv_1`), and when the enable comes
from logic rather than a primary input ABC may fold the inversion into the
driving gate — a NAND for `!(a & b)` — instead of a separate inverter cell.
With the flag the polarity check above is **inverted**: the cell must be the
opposite of the key, so `negative` with `invert_enable: true` names an
active-high-enable latch, and naming an active-low one — the cell `negative`
takes without the flag — exits `1` with an error naming the entry, the cell
and the cell's actual polarity. The pin checks below are unchanged, and so is
the rule for a liberty that declares no polarity. The flag is echoed as
`invert_enable: true` in `latch_map.mapped`; omitted or `false` it is absent
from the response and the rule file is exactly as before #9411.

**The three pin names are checked against the cell the liberty declares**
([issue #9245](https://github.com/2AMLogic/klayout-tools/issues/9245)). The
cell check above only proves the cell exists. An entry whose pins the cell
does not have, or has in another role, used to exit `0` with
`latch_map.validated: true`: the unknown-pin case silently dropped the latch
and left its output wire undriven, and the swapped-pin case (`enable: "D",
data: "GATE_N"` on `sky130_fd_sc_hd__dlxtn_1`) wired the clock to the data
input. So, before the techmap is written or Yosys runs, `klt synthesize`
**refuses**, after the cell and polarity checks:

- an `enable`, `data` or `q` naming a pin the cell does not have —
  `request.latch_map.negative.q 'NOPE' is not a pin of cell
  'sky130_fd_sc_hd__dlxtn_1' in the resolved liberty '…lib' (its pins are D,
  GATE_N, Q)`;
- an `enable` or `data` that names a real pin of the cell but not the one the
  cell's `latch` group names for that role — `enable` where it is a single
  pin (`"GATE_N"`, `"!GATE_N"`, `"GATE_N'"`), `data_in` where it is a single
  pin (`"D"`, or gf180mcu's `"(!D)"`) — `request.latch_map.negative.enable
  'D' is not the enable pin of cell '…' (its latch enable is 'GATE_N');
  latch_map.enable must name that pin`;
- a `q` whose `pin` group declares a direction other than `output` —
  `request.latch_map.negative.q 'D' has direction 'input' in cell '…';
  latch_map.q must name an output pin (expected direction 'output')`.

Each message names the request field, the supplied pin and the cell. Where
the liberty says nothing about a pin or a role, that check is skipped and the
others still run, so **the request author owns what the liberty does not**: a
cell with no `pin` groups is not checked at all; a compound or missing
`enable` (`"E&EN"`) or `data_in` (`"D|DL"`), or several `latch` groups that
disagree, leaves that role unchecked; a `q` pin with no declared `direction`
is accepted. Which output pin carries the latch is not inferred — `q` may
name any output pin, so a latch with complementary outputs takes either.

**A library with only one latch polarity maps the other through
`invert_enable`.** gf180mcu's `gf180mcu_fd_sc_mcu7t5v0` ships active-high-enable
latches only (`latq_*`, `latrnq_*`, `latrsnq_*`, `latsnq_*`: `enable : "E"`),
so an active-low latch — the usual behavioural integrated-clock-gate shape —
has no 1:1 `latch_map.negative` target there: every latch cell in that library
is refused under `negative`, and the latch left uncovered still counts in
`structural.latches` — on Yosys before 0.69 it also stays a primitive and
adds the `netlist_behavioural_latch` warning. Name one under `negative` with
`invert_enable: true` instead (issue #9411), which inserts the enable inverter
described above; the alternatives are a cell library that has the other
polarity, or RTL edited so the latch has the polarity the library does:

```json
{
  "sources": ["clk_gate.v"],
  "hdl_toplevel": "clk_gate",
  "pdk": {"cell_library": "gf180mcu_fd_sc_mcu7t5v0"},
  "latch_map": {
    "negative": {"cell": "gf180mcu_fd_sc_mcu7t5v0__latq_1", "enable": "E", "data": "D", "q": "Q", "invert_enable": true}
  }
}
```

**Latches with a reset or a set: the four single-control keys**
([issue #11072](https://github.com/2AMLogic/klayout-tools/issues/11072)). A
latch with a reset or a set does not infer as `$_DLATCH_P_`/`$_DLATCH_N_`:

```verilog
always @* if (rst) q = 1'b0; else if (!clk) q = d;   // $_DLATCH_NP0_
```

so neither plain key matched it, and it stayed unmapped -- counted in
`structural.latches`, exit `3` -- even where the library had the cell
(gf180mcu's `latrnq_1`). Four more keys cover it, named by enable polarity
and by what the control forces `q` to:

| Key | Rewrites | The control forces `q` to |
| --- | --- | --- |
| `positive_reset` | `$_DLATCH_PP0_`, `$_DLATCH_PN0_` | 0 |
| `negative_reset` | `$_DLATCH_NP0_`, `$_DLATCH_NN0_` | 0 |
| `positive_set` | `$_DLATCH_PP1_`, `$_DLATCH_PN1_` | 1 |
| `negative_set` | `$_DLATCH_NP1_`, `$_DLATCH_NN1_` | 1 |

An entry is the plain entry plus its control pin -- `{cell, enable, data, q,
reset}` under a reset key, `{cell, enable, data, q, set}` under a set key --
and takes the same optional `invert_enable`. Enable polarity and
`invert_enable` behave exactly as on the plain keys, and the cell, enable
polarity and `enable`/`data`/`q` checks above run on these entries under
their own key name.

One key covers both polarities of the primitive's control -- `...P0_` is
reset while `R` is high, `...N0_` while low -- because the key states no
control polarity. The active level of the cell's control pin is read from
the Liberty instead: the cell's `latch` group's `clear` for a reset or
`preset` for a set, where it is a single pin (`"(!RN)"`, `"!RESET_B"`,
`"R"`). The rule wires the primitive's `R` straight to that pin where the two
levels agree and through a `$_NOT_` where they differ, which `abc -liberty`
maps onto a library inverter exactly as for the enable. No flag states it.

Which Liberty attribute is the reset is decided at `q`. `clear` forces the
latch's state variable to 0, and `q` carries that variable only where its
`function` names it (`"IQ2"`); a cell whose `q` is the complement
(`function : "IQN2"`, `"!IQ2"`) has its `clear` **set** `q`, so under a
reset key `reset` names that cell's `preset` pin. A `q` with no declared
`function` is taken at face value.

Worked example -- the issue's reproducer on gf180mcu, a latch transparent
while `clk` is low and reset while `rst` is high (`latrnq_1` is
`enable : "E"`, `clear : "(!RN)"`, `Q = IQ2`):

```json
{
  "sources": ["lat.v"],
  "hdl_toplevel": "lat",
  "pdk": {"cell_library": "gf180mcu_fd_sc_mcu9t5v0"},
  "latch_map": {
    "negative_reset": {"cell": "gf180mcu_fd_sc_mcu9t5v0__latrnq_1", "enable": "E", "data": "D", "q": "Q", "reset": "RN", "invert_enable": true}
  }
}
```

The rule for `$_DLATCH_NP0_` inverts both controls: `E`, because the cell's
enable is active high while the primitive is transparent while low, and `R`,
because the cell's reset is active low while the primitive's is active high
(the `$_DLATCH_NN0_` rule, for an active-low reset, inverts `E` only):

```
module \$_DLATCH_NP0_ (input E, input D, input R, output Q);
  wire enable_inv;
  \$_NOT_ enable_inverter (.A(E), .Y(enable_inv));
  wire reset_inv;
  \$_NOT_ reset_inverter (.A(R), .Y(reset_inv));
  gf180mcu_fd_sc_mcu9t5v0__latrnq_1 _TECHMAP_REPLACE_ (.E(enable_inv), .D(D), .Q(Q), .RN(reset_inv));
endmodule
```

The result has `latrnq_1` ×1 and two inverter cells (`inv_*` here) in
`instance_counts_by_type`,
no `$_DLATCH_*_` type, `structural.latches == 0` and exit `0`, and in
`<top>_synth.v` the latch's `E` is driven by an inverter of `clk` and its
`RN` by an inverter of `rst` -- transparent while `clk` is low, cleared while
`rst` is high, as the RTL says. A set latch (`if (set) q = 1'b1;`) maps the
same way, onto `latsnq_1` under `negative_set` with `"set": "SETN"`.
sky130's `dlrbp_1`/`dlrbn_1` (`clear : "!RESET_B"`) take `positive_reset`/
`negative_reset` without `invert_enable`, and one key serves a design that
has both an active-high and an active-low reset. Each bit of a multi-bit
latch is its own primitive and its own cell instance.

**A single-control entry is refused, never guessed.** Each of these exits
`1` with a message naming the request field, before any techmap is written
or Yosys runs:

- the wrong kind -- a reset key naming a set-only cell: `latsnq_1` under
  `negative_reset` gives `request.latch_map.negative_reset.cell has no latch
  clear in cell '…latsnq_1' … only preset '(!SETN)', so its control sets the
  latch; map this cell under 'negative_set' or name a latch with a clear`;
- a cell with both controls (`latrsnq_1`): `latch_map connects only the
  reset, so the cell's preset pin would be left unconnected -- name a latch
  with a clear and no preset`;
- a control the Liberty does not state as one pin: a plain latch such as
  `latq_1` under a reset key (`'negative_reset' needs a latch with a
  single-pin clear -- for a latch with neither, use the 'negative' key`), or
  a compound expression such as `clear : "RN&EN"` (`names no single pin`);
- a `reset`/`set` that is not a pin of the cell, or is a pin the cell's
  `clear`/`preset` does not name -- the issue #9245 pin checks, under the
  control key's name;
- a `q` whose `function` is not a single pin (`"IQ2&EN"`), since the kind
  cannot be read against it;
- a resolved Liberty that cannot be read at all. A plain entry is then
  accepted unchecked, as before; a single-control key has nothing to read
  its control from, so it is refused.

**A latch with both a reset and a set needs no single-control key.** Written
as a priority chain, it does not infer a set/reset primitive:

```verilog
always @* if (rst) q = 1'b0; else if (set) q = 1'b1; else if (!clk) q = d;
```

Yosys reduces this to a plain `$_DLATCH_N_` with gating logic on the data and
enable, which `negative` already maps (verified on Yosys 0.67), so the plain
keys serve it and none of the four keys matches it.

**A plain entry on a latch that has a reset or a set ties that control**
([issue #11883](https://github.com/2AMLogic/klayout-tools/issues/11883)).
The plain primitive has no `R`, so a `positive`/`negative` entry naming a cell
with an asynchronous control — the only transparent-low latch in IHP
`sg13g2_stdcell` is `sg13g2_dllrq_1` (`enable : "!GATE_N"`, `clear :
"!RESET_B"`) — used to instantiate the cell with `enable`, `data` and `q`
alone and leave the control pin open: `status: "ok"` with
`structural.latches: 0`, but `open_input_pins: 1` on `RESET_B`,
`has_critical: true`, exit `3`, and a netlist `klt place-and-route` refuses.
The rule now holds each such pin at its **inactive** level, read from the
same Liberty attributes the single-control keys read — a `clear` or
`preset` that is a single pin (`"!RESET_B"`, `"(!RN)"`, `"R"`) — at the
level that control is *not* active: `1'b1` for an active-low pin, `1'b0`
for an active-high one. The latch keeps its enable, data and `q` behaviour;
the control simply never fires. Nothing is configured and nothing is
guessed: a `ties` key on an entry is an unknown field like any other.

```
module \$_DLATCH_N_ (input E, input D, output Q);
  sg13g2_dllrq_1 _TECHMAP_REPLACE_ (.GATE_N(E), .D(D), .Q(Q), .RESET_B(1'b1));
endmodule
```

The constant goes through the script's `hilomap` like any other, so where the
`cell_library` has a tie-cell mapping the pin is driven by a tie cell — on
`sg13g2_stdcell`, `sg13g2_tiehi.L_HI`:

```
  sg13g2_dllrq_1 _1_ (
    .D(d),
    .GATE_N(gate_n),
    .Q(q),
    .RESET_B(_0_)
  );
  sg13g2_tiehi _2_ (
    .L_HI(_0_)
  );
```

For the issue's reproducer — a transparent-low latch, `latch_map.negative`
onto `sg13g2_dllrq_1` — the result has `sg13g2_dllrq_1` ×1 and
`sg13g2_tiehi` ×1 in `instance_counts_by_type`, `instance_count: 2`,
`area_um2: 36.288` (29.0304 + 7.2576), `structural.open_input_pins: 0`,
`undriven_nets: 0`, `has_critical: false`, exit `0`, and `klt
place-and-route`'s open-input pre-flight accepts the netlist. A library with
no tie-cell mapping keeps the constant as written (`.RESET_B(1'b1)`), which
both scans accept the same way.

**Finding the effective tie.** The response echoes it on the entry:
`latch_map.mapped.<key>.ties` is `{<pin>: <level>}`, one entry per tied pin,
present only when the cell has a control to tie:

```json
"latch_map": {
  "mapped": {
    "negative": {"cell": "sg13g2_dllrq_1", "enable": "GATE_N", "data": "D", "q": "Q", "ties": {"RESET_B": "high"}}
  },
  "validated": true, "techmap_path": "…"
}
```

`"high"`/`"low"` is the level the pin is held at. A cell with both a reset
and a set (gf180mcu's `latrsnq_1`) ties both, each at its own inactive
level, and a `q` that carries the state variable's complement (`function :
"IQN2"`) does not change the level: `clear` and `preset` swap *kinds* as
`q` sees them (above), but a pin is idle at the same level either way.

**What stays untied, and what to expect then.** A pin is tied only when the
Liberty names it as the cell's control, so each of these leaves it as before
— an open input the scan reports by pin (`open_input_pin` on that port),
`has_critical: true`, exit `3`, and a refusal in `klt place-and-route`:

- a control the Liberty does not state as one pin — `clear : "RN&EN"`, or
  several `latch` groups that disagree on the pin — which is not tied rather
  than guessed;
- an input the `latch` group does not name at all (a scan or test input):
  `latch_map` has nothing to tie it to, so connect it in the RTL or name a
  cell without it;
- a pin the entry itself maps (`enable`, `data`, `q`), or one named as both
  `clear` and `preset`;
- a resolved Liberty that cannot be read: `validated` is then `false` and
  nothing is tied, as nothing else is checked.

The plain-key checks above are unchanged — the cell, its polarity and its
`enable`/`data`/`q` pins are still refused — and an unrelated omitted input
is still critical; the tie clears only the pin it names.

The response gains an additive `latch_map` object **only when the request sets
it**: `{mapped, validated, techmap_path}`. `mapped` echoes the resolved
entries, plus `invert_enable: true` on an entry that requested inversion,
`ties: {pin: level}` on a plain entry whose cell has a control pin (issue
#11883), and nothing for an omitted or `false` flag; `validated` is `false`
when the liberty's cell list could not be read (the cell-existence and pin
checks were skipped) and covers those checks only — a polarity or pin
mismatch is an error, never a `validated: false`; `techmap_path` is the rule
file. Out of scope: latches that infer with both a set and a reset
(`$_DLATCHSR_*`), ICG-cell substitution, a user-chosen inverter cell (ABC
maps each inserted `$_NOT_`), inversion without the flag, a request-stated
tie (ties are read from the Liberty), and replacing a named module with a
cell.

## Hard macros (`request.macros`)

Issue #2635 adds an optional `macros` array — a **shared shape**, accepted
identically by `klt synthesize`, `klt sta`, and (plus its own
placement-specific fields) `klt place-and-route`, documented once in
`klayout_tools.macros` rather than three times. A hard macro is a
pre-characterized block the design instantiates but carries no RTL for: a
compiled SRAM, an analog block `klt lef-abstract` emitted, a third-party IP
core shipped as LEF + liberty + GDS.

| `macros[]` field | Type | Description |
| --- | --- | --- |
| `lef` | string \| omitted | Path to the macro's LEF abstract; must declare exactly one `MACRO`. Resolved relative to the request file's own directory. Required by `klt place-and-route` and ordinary `klt sta` macro entries, but **`klt synthesize` alone accepts an entry that omits it** (issue #5612) when `verilog_blackbox` is given — the macro's identity then comes from `cell`, or from the blackbox's single declared module (several modules and no `cell` is a request error listing them; a `cell` not among them is rejected). The response echoes `lef` as `{"path": null, "scope": "absent"}`, `area_um2` still excludes the macro and `cells_without_area` still names it. A `lef` that is present but unusable (empty, missing file, multi-`MACRO`) is still an error, never treated as omitted. |
| `cell` | string \| omitted | The macro's cell/master name. Derived from the LEF's own `MACRO` name when omitted; when given, must match it exactly — a `cell` that disagrees with its own `lef` is always a mistake and is rejected rather than silently reconciled. |
| `lib` (alias `liberty`) | object\<string, string\> \| omitted | A **per-corner** liberty map, `{"<corner>": "<path>"}`, keyed the same way `pdk.corner` names a corner. The reserved key `"default"` applies to any corner with no exact entry. Give at most one of `lib`/`liberty` — they are two spellings of the same field, never two independent values. Omitted means a LEF-only macro: legal, and handled as an untimed blackbox. |
| `gds` | string \| omitted | The macro's GDS view. Unused by `klt synthesize` itself (no layout step here); accepted so one declaration serves all three verbs without per-verb pruning. |
| `verilog_blackbox` | string \| omitted | A hand-written `(* blackbox *)` Verilog module declaration. Must declare a module named exactly the macro's `cell` (other modules may sit beside it); otherwise the request is rejected naming both, since `macro_instance_count*` is keyed on the cell. Only `klt synthesize` consumes this field — see "Making the macro visible to Yosys" below. |

When `constraints.multicycle_paths` requests mapped-netlist STA, a macro
with only a Verilog blackbox is linked by cell name and has no timing arcs.
To use a macro liberty in that analysis, also supply its LEF.

**Making the macro visible to Yosys.** Before `hierarchy -check -top`, this
command emits one line per declared macro, in precedence order:

1. A `lib` entry matching this run's resolved corner (falling back to
   `"default"`) → `read_liberty -lib <macro liberty>`. Preferred: the macro
   liberty itself carries the macro's real timing and area, so a later
   `klt sta`/`klt place-and-route` run on the same declaration sees the same
   numbers. (Loading it here only makes the macro visible to Yosys as a
   blackbox; it does not feed `area_um2` — see "Area accounting" below.)
2. `verilog_blackbox`, when given → `read_verilog -lib <blackbox>`.
3. Neither → a `(* blackbox *)` module is **generated** from the macro's own
   LEF `PIN DIRECTION`s and written into the run directory as
   `<cell>_blackbox.v`, then loaded the same way. A caller with only a LEF
   never has to hand-write (or hand-maintain, against a vendor's own port
   list) a stub. A pin, bus base or cell name that is a Verilog reserved
   word (`reg`, `wire`) or not a simple identifier is written as a
   whitespace-terminated escaped identifier (`input \reg ;`), so the stub
   parses under the vendor's exact name (issue #11634). Disposition 3 is
   unreachable for a LEF-less entry (issue #5612) — with no LEF there is
   nothing to generate the stub from, so such an entry always takes
   disposition 1 or 2.

Every disposition has the same effect: the macro survives
`hierarchy`/`synth`/`abc`/`clean` as one opaque instance in
`write_verilog`'s netlist and in `stat`'s own `num_cells_by_type`, instead of
being implemented out of standard cells — the entire point of a hard macro,
and the opposite of what feeding the vendor's behavioural Verilog through
`sources` does. **A macro referenced by the netlist but absent from
`request.macros`** fails `hierarchy -check -top` with Yosys's own `Module
`\<cell>' referenced in module `\<top>' in cell `\<inst>' is not part of the
design` — this command's own error message appends a hint naming the
`request.macros` entry that would fix it, rather than leaving a caller to
guess between "missing RTL source" and "undeclared hard macro". Every
declaration is read after the cell library and all of `sources`
([Read order](#read-order-and-generated-name-numbers)). The stub is therefore
read after the sources' `setattr -mod -unset whitebox =A:whitebox`
("Generated `.ys` script"), so a `verilog_blackbox` file marked
`(* whitebox *)` keeps the attribute and the macro stays opaque: its stub
body is never synthesized (issue #10949).

**A parameterised blackbox keeps its overrides.** The written netlist carries
them (`ram #(.P(32'sd4)) u0 (...)`), and `netlist_sha256` hashes that file.
OpenSTA cannot read the form, so `klt sta` and `klt place-and-route` read a
copy without it and record the removed values
([details](sta.md#parameter-overrides--issue-11854)).

**A macro `lib` map with no entry for the run's corner (and no `"default"`)
is a request error**, naming the macro, the corner, and the keys that are
available — never a silent fallback to another corner's timing.

**Area accounting.** `stat -liberty`'s `area_um2` sums only the one
standard-cell liberty this run loaded. A macro's own `lib` is read with
`read_liberty -lib` for blackboxing only; it is never passed to
`stat -liberty`, so a blackboxed macro contributes a silent `0` whether it
was declared with a `lib`, a `verilog_blackbox`, or LEF only. To get a
macro's area, read it from its own liberty (`response.macros[].lib`) and add
it to `area_um2` yourself. `cells_without_area` above names every
instantiated type (macro or otherwise) `area_um2` does not account for, and
a non-empty result also surfaces as a `macro_area_excluded` /
`cells_without_liberty_area` entry in `warnings` — see "`warnings`" below.
The `macro_area_excluded` text sends the caller to `response.macros[].lib`
only for macros that have one; a LEF-only, `verilog_blackbox`-only or
abstract-less macro has `lib: null`, so the warning says no area is
available for it here.

See `docs/cli/sta.md`'s and `docs/cli/place-and-route.md`'s own "Hard
macros"/"Hard-macro placement" sections for how the other two verbs consume
the same declaration.
## `memory_mapping`: inferred-memory evidence

[Issue #2745](https://github.com/2AMLogic/klayout-tools/issues/2745) (part of
#2281). `area_um2` and `instance_count` come from the final `stat`, after
`synth` has already run `memory_map`, so they alone cannot say whether the RTL
inferred a memory, whether it became flip-flops and muxes, or whether
optimization removed it first. `memory_mapping` records what Yosys's own
statistics show at three stages:

| Stage | Where it is captured | What is counted |
| --- | --- | --- |
| `elaborated` | Side invocation, after `hierarchy -check -top <top>` and `proc` | `stat`'s `num_memories` (unconsolidated memories) plus `$mem`/`$mem_v2` cells; `num_memory_bits` is reported as `elaborated_memory_bits` |
| `pre_lowering` | Side invocation, after `synth -top <top> -run :fine` — `synth`'s `begin` and `coarse` labels, every pass the production `synth` runs before `fine`'s `memory_map` | `$mem`/`$mem_v2` cells (plus any `num_memories`) |
| `final` | The production run's own `<top>_stats.json` — no extra work | `$mem`/`$mem_v2` cells (plus any `num_memories`) left after mapping |

Each module definition with a memory at any stage gets one `modules` row,
classified from its three counts `e`, `p` and `f`:

| `status` | Rule | Meaning |
| --- | --- | --- |
| `none_detected` | `e = p = f = 0` | No inferred memory (such modules have no row). |
| `optimized_away` | `e > 0`, `p = 0`, `f = 0` | Every detected memory was gone before lowering. Optimization removed it: dead (never read), or folded into constants or logic by a `coarse` pass. It was **not** lowered by `memory_map`. |
| `lowered_to_logic` | `p = e > 0`, `f = 0` | Every detected memory reached `memory_map` and none survived mapping. Its function is now in ordinary cells counted in `area_um2`. |
| `surviving` | `f = p = e > 0` | Every detected memory is still an unmapped memory cell after mapping. |
| `mixed` | Any other non-increasing combination | For example, one memory optimized away and another lowered (`e = 2`, `p = 1`, `f = 0`). |
| `indeterminate` | `p > e` or `f > p` | A later stage has more memories than an earlier one, such as a memory inferred by a `coarse` pass. Its earlier state was never observed. |

The top-level `status` folds the rows. It is `none_detected` with no rows, the
shared status when every row agrees, and `mixed` when rows differ. It is
`indeterminate` when any row is indeterminate, with that row's reason in
`reason`.

**Incomplete evidence is never classified.** If the side invocation fails or
times out, a stage file is missing or unreadable, or the production stats
cannot be re-read, `status` is `"indeterminate"`. `reason` names the failure
and `modules` is `[]`. A partial chain never yields a guessed outcome.

### Overhead and failure behaviour

The evidence comes from **one extra Yosys invocation**,
`<top>_memory_evidence.ys`. It runs only after the production run has
succeeded. It uses the same sources, `hdl_toplevel` and arithmetic `techmap`
insertion, and stops before `fine`. It reads no liberty and runs no
`dfflibmap`/`abc`. The cost is roughly one RTL front end plus `synth`'s
coarse passes, which is usually a small fraction of a full mapping run. It
shares the per-invocation Yosys timeout. The production script (`script_path`
/ `run_script_path`), netlist, stats and every existing metric are byte-for-byte
what they were before this field existed. A production failure keeps its
existing error, and the evidence invocation never runs. An evidence failure
never fails the run: it yields `indeterminate`, `blackbox_modules: null` and
the usual `status: "ok"` envelope.

### `blackbox_modules`

`blackbox_modules` lists modules carrying a `blackbox` or `whitebox`
attribute (from the evidence script's `select -list`, read after `hierarchy`)
that still have instances in the production run's final stats. The evidence
script reads the sources with `-nowb` and the same `setattr` as the production
script, so a `(* whitebox *)` module of `sources` is logic there too and is
never listed; the attribute survives only on a `(* blackbox *)` RTL module or a
declared macro's `-lib` stub (see "Generated `.ys` script"). Membership
comes from the attribute, never the name, so a macro named `sram_*` is not a
memory. A declared blackbox that optimization disconnected and removed is not
listed. **Blackbox area is excluded from `area_um2`.** This command does not
account for it, and an undefined, non-blackbox module is still the existing
hard `hierarchy -check` error. Macro inputs and generic missing-area
accounting belong to #2635.

### Limitations

- Counts are per module **definition**, not scaled by instance count. A
  module instantiated twice reports its memories once.
- No ROM/RAM identity is reported. A memory with no write port is not called
  a ROM, and mapped cells are never attributed to a particular memory. Final
  counts cannot support either claim.
- `elaborated_memory_bits` is the only bit count. `stat` reports none for a
  consolidated `$mem_v2` cell.
- The `pre_lowering` stage relies on `synth`'s documented label layout, with
  `memory -nomap` in `coarse` and `memory_map` in `fine`. This was verified
  against Yosys 0.69 with the ROM, RAM, unused-memory, mixed and blackbox
  fixtures in `tests/test_synthesize_memory.py`. A Yosys build that lowered
  memories before `fine` would report them as `optimized_away`. Re-run those
  fixtures when changing the pinned Yosys.

## `elaborated_design`: the design before mapping

A structural rule often has to be checked twice: on the elaborated design,
before technology mapping (which word-level operator cells exist), and on the
mapped netlist. `netlist_path` is the second. `outputs.elaborated_design`
(issue #11250) asks the same run for the first, so it comes from the sources,
`defines` and `parameters` the request used, not from a hand-written `yosys`
script that can drift from them:

```json
{ "outputs": { "elaborated_design": true } }
```

**What it is.** After production synthesis succeeds, two more Yosys invocations
elaborate the design. The first, `<top>_elaborated_cells.ys`, reads the same
inputs in production order and finds the Liberty blackboxes reachable from
the top. KLT probes `help write_rtlil` for the sort option. Older writers
sort by default. The export commands run once per Liberty input, numbered `N`.

```
read_liberty -lib -setattr $klt_liberty_0 <standard-cell liberty>
read_verilog -nowb … <each source>     # the same -sv / -defer / -D / -I flags
setattr -mod -unset whitebox =A:whitebox
read_liberty -lib -setattr $klt_liberty_N … | read_verilog -lib …  # each macro in order
chparam …
hierarchy -check -top <top> -purge_lib
select =A:$klt_liberty_N =A:\$klt_liberty_N %d
setattr -mod -unset $klt_liberty_N
write_rtlil -sort -selected <top>_elaborated_cells_<N>.il
select -clear
```

The file tag is a private RTLIL identifier. Verilog attributes use public
identifiers, even when a user spells one `$klt_liberty_0`. The selection
excludes that public spelling before exporting the interfaces. Each numbered
file holds the surviving declarations from its input, with their original
port numbers. KLT removes the discovery run's generated-name counter and builds a combined interface file with ports
renumbered in Yosys's sorted wire order.

The second invocation, `<top>_elaborated.ys`, substitutes each numbered
interface file at the corresponding Liberty read.

```
read_rtlil -overwrite <top>_elaborated_cells_0.il
read_verilog -nowb … <each source>
setattr -mod -unset whitebox =A:whitebox
read_rtlil -overwrite <top>_elaborated_cells_<N>.il | read_verilog -lib …  # each macro
chparam …
hierarchy -check -top <top> -purge_lib
read_rtlil -overwrite <top>_elaborated_cells.il
proc
write_json <top>_elaborated.json
```

The fresh process sees only the retained cell and pin names. This matters
because Yosys assigns internal identifiers on first use. An unused cell can
otherwise change a register's generated name or a retained cell's port
number. Hierarchy binds positional instances using the production port
numbers. Once instance connections name their pins, loading the combined
interfaces gives the JSON stable port ordering while preserving those
connections (issue #11304).

No `techmap`, `synth`, `abc`, arithmetic substitution or `latch_map` runs, so
word-level cells such as `$add` are present and the module hierarchy is not
flattened: a two-module design elaborates to its top module and, under a
generated name, the specialised copy of its submodule
(`$paramod\adder\WIDTH=…` for a parameterised `adder`). A `(* whitebox *)`
module of the sources is written as logic, with its processes lowered and no
`whitebox` attribute (issue #10949). The file is what
Yosys's `write_json` writes, verbatim: modules with their `ports`, `cells`,
`netnames` and attributes, each object carrying the `src` location it came
from. Two properties matter to a rule that walks it:

- `hierarchy -purge_lib` drops every blackbox the design does not
  instantiate, so `modules` holds the design and only the blackboxes it
  instantiates (issue #11304): an instantiated library cell or hard macro is
  one module with a `blackbox` attribute, its ports and no cells, which is
  what makes it recognisable to a rule over the design, while an unused
  library cell, declared macro or `(* blackbox *)` module is absent. Without
  the flag `hierarchy` keeps every blackbox it was given — with a sky130
  liberty, over 400 empty modules, almost all of the file.
- `creator` names the Yosys build, so **`elaborated_design_sha256` depends
  on the Yosys build**: the same design on another build hashes differently,
  as `netlist_sha256` does. Compare hashes across runs of one build only.

**Reproducibility.** Yosys records the spelling of each path it is given in
`src` attributes and in auto-generated cell names (`$add$rtl/adder.v:6$4`),
so the side script names every input the way the production script does —
repo-relative inside the repository, absolute outside it — and both side
scripts run from the repository root, as the production run does. With sources inside the
repository the file therefore contains no absolute host path, and two
checkouts of the same tree give the same `elaborated_design_sha256` on the
same Yosys build with a defaulted `run_id`.

Files this run *generates into the run directory* are the one exception. An
`sv2v` conversion (`<top>_sv2v.v`) or a blackbox stub derived from a LEF
(`<cell>_blackbox.v`) has a path carrying the `run_id`, which would put the
run into the hash. Whenever the design has such an input both side scripts
run from the run directory instead, naming those files bare
(`top_sv2v.v:12.5-12.9`, resolvable next to the JSON itself) and every other
in-repository path relative to it (`../../../rtl/top.v`); the same rule
applies to the two side scripts' own paths, so each runs from the directory
it names files relative to — the repository root, or the run directory. The
hash stays a function of the inputs.

What the hash still follows, beyond the inputs and the build: the source
locations *relative to the repository root* (`src` is `rtl/top.v`, so moving
a file within the repository changes it), and the liberty files' content
*through the cells the design instantiates* — their ports and attributes. With
named pins, adding or changing an unused Liberty cell leaves the bytes and digest unchanged. For a positional Liberty
instance, some Yosys builds change the actual pin binding when an earlier
cell introduces a pin name. The artifact records the same wiring as production,
so its digest changes if that wiring changes. A Liberty blackbox records no
file path. A Verilog or LEF-derived macro
declaration is different: it is read in full beside the sources, so although
an unused one is absent from the file, editing it can still move the hash. A
source outside the repository keeps its absolute path in `src`, so such a
design's hash follows its location.

**Failure behaviour.** The field asks for a file, so a run that cannot
produce it fails: a Yosys error or timeout in either side invocation, or a
missing, unreadable or module-less `<top>_elaborated.json`, is the usual
error envelope (exit `1`) — never a `status: "ok"` report without the
artifact. The production artifacts of that run are retained. The three
fields are absent from the exit-4 `abc_timeout` response, whose run stopped
before this stage. With the field absent or `false` there is no extra
invocation, and `netlist_path`, `script_path`, `netlist_sha256` and every
other field are what they were. In `--format text` the design prints as one
`elaborated_design_path:` line.

**Verification.** `--rerun` replays the side invocations too and compares
`elaborated_design_sha256`, so it verifies that the design reproduces;
`elaborated_design_path` and `elaborated_design_script_path` are dropped
from that diff as run-scoped bookkeeping. One caveat follows from the
run-directory rule above: `--rerun` always writes to
`.klt/synthesize/run-<uuid>/`, so a committed run that used `outputs.dir` at
another depth *and* has a generated input names its other in-repository files
relative to that other directory, and such a pair reports `drifted` on
`elaborated_design_sha256` alone. Cheap `--check` does not re-hash the file.
Checking a structural rule against the file is out of scope here: it is an
input to whatever checker the design repo runs.

## `modules`: per-module area and cell counts

[Issue #10755](https://github.com/2AMLogic/klayout-tools/issues/10755). `area_um2`
and `instance_count` describe the whole design. `modules` says what each
module contributes: the cost of the module whose memory `memory_mapping`
reports as `lowered_to_logic`, for example, without reading
`<top>_stats.json` from the run directory, which is Yosys's own format and
not part of this contract. The rows come from the same final `stat` as those
totals — no extra Yosys invocation — so the script, the netlist and every
other figure are what they were before the field existed.

| `modules[]` field | Type | Description |
| --- | --- | --- |
| `module` | string | The module definition's name with its leading `\` dropped, spelled as `memory_mapping.modules[].module` spells it. A parameterised instance is a definition of its own: `leaf #(.W(6))` is `$paramod\leaf\W=s32'00000000000000000000000000000110`. |
| `instances` | integer | How many times the definition is instantiated under `hdl_toplevel`, through every level. The top module is `1`. |
| `area_um2` | number \| null | The liberty area of **one instance of the module, its submodules included**. |
| `sequential_area_um2` | number \| null | The sequential part of that area, with the meaning the top-level field has. |
| `instance_count` | integer | The cells of one instance of the module, submodules included, counted as the top-level `instance_count` counts them: leaf standard cells only, so a submodule instance is not one cell and a blackbox instance is. |

`top` instantiates `mid` once and `leaf #(.W(6))` once, and owns one
flip-flop and five XOR gates; `mid` instantiates `leaf` twice; `leaf` holds a
flip-flop and an XOR gate per bit. On Yosys 0.67+post against gf180mcu
`gf180mcu_fd_sc_mcu9t5v0`:

```json
"modules": [
  {"module": "$paramod\\leaf\\W=s32'00000000000000000000000000000110", "instances": 1, "area_um2": 762.048, "sequential_area_um2": 474.1632, "instance_count": 12},
  {"module": "leaf", "instances": 2, "area_um2": 508.032, "sequential_area_um2": 316.1088, "instance_count": 8},
  {"module": "mid", "instances": 1, "area_um2": 1016.064, "sequential_area_um2": 632.2176, "instance_count": 16},
  {"module": "top", "instances": 1, "area_um2": 2097.0432, "sequential_area_um2": 1185.408, "instance_count": 34}
]
```

**Every figure is per instance and includes submodules.** `top`'s row is this
run's own `instance_count`, `area_um2` and `sequential_area_um2`. The rows do
not sum to those totals: `leaf` has one row although the design holds three
instances of it, and each of their cells is in `mid`'s row and in `top`'s
too. To attribute area to exactly one module, take its row and subtract each
direct submodule's row multiplied by how many times the module instantiates
it. `memory_mapping`'s counts are per definition in the same way, and its
rows join these on `module`.

**What has a row.** Every module definition under `hdl_toplevel` has one. A
blackbox has none: a declared macro, a `(* blackbox *)` module or a liberty
cell gets no block from `stat` (checked on both builds below), and its
instance is a cell with no area of the module that instantiates it
(`blackbox_modules` names the ones that survived). A definition nothing under
the top instantiates has none either; Yosys removes it before `stat`. `[]`
when `stat` names no module block for the top module.

**Which cells a module's figure covers is read off the run, not off the
Yosys version.** `stat`'s per-module `area` does not mean the same thing on
every supported Yosys build. Both readings were captured live (2026-12-23)
on the example above:

| | Yosys 0.67+post (`b8e7da6f4`) | Yosys 0.33 (`2584903a0`, Ubuntu 24.04) |
| --- | --- | --- |
| `top`'s own block | `area: 2097.0432`, the whole design | `area: 248.3712`, its own cells only |
| `mid`'s own block (`mid` owns no cell) | `area: 1016.064`, two `leaf` | no `area` key |
| `sequential_area` | written per module, submodules included | written nowhere |
| `design` block | `area: 2097.0432` | `area: 1828.9152` |

`design` is the hierarchy-wide rollup, scaled by instance count, on both.
`modules` uses it to read the scope off the document. A top block whose
figure equals `design`'s already covers submodules, and each row passes
Yosys's figure through. Any other top block covers its own cells, and each
row is that module's own figure plus its submodules' rows, each scaled by its
count: on Yosys 0.33 above, `mid` is `2 × 451.584` and `top` is
`248.3712 + 903.168 + 677.376`, which is `design.area`. If that sum does not
reproduce `design`, or if there is no `design` block and no module of the
design shows which reading holds, a module with submodules has two candidate
scopes and both its figures are `null`; a module without submodules has one
scope and keeps its figure. No Yosys build checked produces that case.

The same rollup corrects the top-level `area_um2`. Before this field, a
Yosys 0.33 run whose top module owned cells reported their area alone as the
design's — `248.3712` above, for a `1828.9152` design — while
`instance_count` was already the hierarchy-wide count. A top that owns no
cell was already covered by the `design` fallback. A report written by an
earlier release on such a build carries the own-cell figure.

**`0.0` and `null`.** `0.0` is a reported zero. Yosys omits `area` from a
block with no liberty-recognised cell, an inferred latch for example, and
that is zero, as it is for the top-level `area_um2`. `sequential_area_um2` is
`null` on every row when the build writes that field nowhere, as the
top-level field is; where the build writes it, a module without a flip-flop
has `0.0`.

The rows describe a completed mapping. The exit-4 `inconclusive` response,
which has no mapped figures, does not carry the field. `--rerun` against a
report committed before this field lists `modules` as drift, as it does any
field a report grows.

### Child instance names after linking

With the default hierarchical mapping, `synth -top <hdl_toplevel>` maps each
module once. The child instances in `<top>_synth.v` keep their RTL names.

```verilog
module child(...);
  sky130_fd_sc_hd__xor2_1 _01_ (...);
  ...
endmodule
module top(...);
  child u_child_0 (...);
  child u_child_1 (...);
endmodule
```

When OpenROAD links that netlist (`link_design`), each child cell takes its
instance path as a prefix: `u_child_0/_01_`, `u_child_1/_01_`, and that is the
name in the placed DEF. Cells of the top module keep bare names. `klt
place-and-route`'s `instance_groups` globs match these names, so
`"u_child_0/*"` names one child instance's cells; see
[Placement regions](place-and-route.md#placement-regions) (issue #11289).

With [`synthesis.flatten`](#flattening-before-mapping-synthesisflatten), a
child dissolved during mapping loses its instance path, so a placement glob
such as `"u_child_0/*"` no longer selects its logic. To retain that boundary
for placement, mark the module or instance `(* keep_hierarchy *)`.

## Named sources the top does not use

`hierarchy -check -top` removes every module the requested top cannot reach.
A named source whose modules all go that way is in neither the netlist nor
`modules`, and before issue #10945 nothing in the report said so. That
matters because the mapping of the modules that *stay* depends on which
sources are named and on their order: appending a source the top never
instantiates, or naming the same files in another order, can move
`instance_count`, `area_um2` and `netlist_sha256` (reproduced on one
hierarchical design with one cell library and corner). `--order-sensitivity`
does not see it — that permutes declarations inside modules and leaves the
source list as written.

`sources_unused` names such sources. It costs no second engine invocation:
the evidence is in the run's own Yosys log, in the lines each `read_verilog`
front-end section prints for the modules it defined and the lines the
`hierarchy` pass prints for the modules it removed.

**Entry shape.** One entry per unused source, in request order, each a
`{path, scope}` envelope. A source the request spelled relatively is
`{"path": "<as declared>", "scope": "request"}`: join it to the request
file's directory, exactly as the request's own entry is resolved. A source
spelled absolutely is the envelope every other path field uses — `repo` with
the checkout-relative path, or `external` with no path — so a committed
report never gains a host path. In `--format text` the list is one line,
`sources_unused: <name>, <name>`, absent when nothing is unused.

**What it establishes.** A source is listed when it defined at least one
module in its own read and every one of them was removed, and none was
derived:

- A source with a retained module is never listed, whether its other modules
  were removed or not.
- A module that `hierarchy` derived for a parameterised instance counts as
  retained. It removes the unspecialised definition by name once the
  `$paramod` specialisations exist, so the removal line alone would read as
  unused.
- Sources read with `-defer` (a module-qualified `parameters` entry) are read
  the same way: there the front end stores an AST per module and `hierarchy`
  removes the stored definitions, the derived ones included.
- The front-end section is matched to a source by the path text the script
  wrote, absolute or repo-relative.

**What it does not claim.** The diagnostic fails silent. It lists nothing
when the log carries no front-end sections or no `hierarchy` pass, and
nothing in these cases, each of which removal lines cannot settle:

- A source whose only modules are blackboxes. An empty module is one, and
  `hierarchy` keeps an unused blackbox without logging a removal.
- A source that defined no module in its own read — a header of macros, or a
  file whose modules sit under a false `` `ifdef ``.
- A source that any other named source reads through `` `include ``, directly
  or through the headers it names. Its modules can all be removed while its
  macros still reach the elaboration through the preprocessor. The include
  graph is followed through literal file names, looked up beside the
  including file; an include that resolves nowhere is under a false branch
  (a reached one that is missing fails the run). When an `` `include ``
  names its target through a macro the graph cannot be read, and nothing is
  listed for that run.
- A run with `sv_frontend: "sv2v"`. Yosys reads one converted file, so no
  module can be attributed to a named source: the list is `[]`.
- A request with one source: the top comes from it, so the list is `[]`.

Naming fewer sources or reordering them can still change the mapped netlist;
this field makes the unused ones visible and
`provenance.input.ordered_content_hash` records the order a report was
produced from. Making the mapping itself independent of the source list is
not done here.

## `warnings`: engine diagnostics and missing library capabilities

A bounded, deterministic summary of every `Warning: ` line in the captured
Yosys run log — never the raw log itself, which is typically thousands of
lines of interleaved pass output. Engine warnings are counted per raw line
(deliberately not deduplicated the way `structural.comb_loops`/`multi_driven` are — this
answers "how noisy was this run"); `by_category`/`representatives` group
into a small, sorted taxonomy (`latch_inferred`, `logic_loop`,
`multiple_drivers`, `undriven_wire`, `other`), capped at 10 representative
entries. The summary also includes one `unsupported_cell_library` warning
when a library lacks a verified constraint or tie-cell mapping. Its text
names the library and every skipped capability; `total` counts this
warning in addition to engine warning lines. These warnings are emitted
with or without a clock period. Missing constraint and tie mappings are
checked independently, so a partially supported library reports only
what it lacks. gf180's absence from the shared `-dont_use` table is
intentional (its only default is the synthesis-only delay-cell glob) and does
not trigger this warning.

When the **tie-cell** mapping is the missing one, the text carries a
further hint ([issue #5074](https://github.com/2AMLogic/klayout-tools/issues/5074)):
the `cell_library` keys that *do* have a verified tie-cell mapping, led by
the closest one to the key you passed. The tie-cell table is looked up by
**exact** string match, while a `klt-pdk.json` descriptor may map any name
to a Liberty file — so a key one character off a verified one
(`asap7sc7p5t_28_RVT` for `asap7sc7p5t_28_R`) silently loses the `setundef
-zero`/`hilomap` pass, and without the hint a near miss is
indistinguishable from a genuinely unsupported library:

```
cell_library 'asap7sc7p5t_28_RVT' has no verified mapping for: ... setundef
-zero/hilomap (bare 0/1/x constants may remain unroutable in
place-and-route). These capabilities were skipped. The closest cell_library
with a verified tie-cell mapping is 'asap7sc7p5t_28_R'; the keys that do
have one are: asap7sc7p5t_28_R, asap7sc7p5t_rvt, gf180mcu_fd_sc_mcu7t5v0,
gf180mcu_fd_sc_mcu9t5v0, sg13cmos5l_stdcell, sg13g2_stdcell, sky130_fd_sc_hd
-- pass one of these as pdk.cell_library if it is the library you meant.
```

With no close name the hint says so rather than suggesting an unrelated
library, and it is **best-effort**: if building it fails the original
warning text is still emitted intact. The hint is advisory — it never
substitutes a library or folds a flavour suffix, because tie cells differ
per flavour (`TIEHIx1_ASAP7_75t_R` *is* the RVT cell), so a blanket fold
would emit the wrong cell silently. Nothing about the `warnings` JSON shape
changes: the category stays `unsupported_cell_library`, only the message
text grows.

These capability entries follow the shared
[requested-but-unperformed analysis contract](../json-contract.md#requested-but-unperformed-analysis).
They retain the existing `{category, count, text}` shape inside
`warnings.representatives`; a successful netlist with a capability warning
does not verify the skipped analysis or guarantee downstream routability.

A `netlist_x_constants` warning (issue #5074) is added when the written
netlist still contains a bare x-valued constant assign (`assign w =
24'hxxxxxx;`) after `setundef -zero`/`hilomap` ran. It is found by the same
pattern `klt place-and-route`'s netlist pre-flight uses, names the count, the
first five line numbers and the first offending line, and means P&R will
refuse the netlist; re-running `klt synthesize` will not clear it.

Its closing **advice depends on the cause**, because the two causes need
opposite fixes. With a `cell_library` that *has* a verified tie-cell
mapping, `setundef -zero`/`hilomap` did run and the x bits survived it, so
the advice is to remove or drive the undriven source signal in the RTL.
With a `cell_library` that has **no** tie-cell mapping, that pass never ran
at all — the advice then names the unsupported library as the cause and
points at the companion `unsupported_cell_library` warning for the keys
that would have worked, rather than sending you after RTL that is not at
fault. Check `warnings.by_category` for `unsupported_cell_library`
alongside `netlist_x_constants` to tell the two apart programmatically.

A `netlist_behavioural_latch` warning (issue #5792) is added when the
written netlist carries a behavioural Verilog statement — a `reg`
declaration or an `always` block — instead of gate-level cell instances.
That is the shape `write_verilog` renders when an inferred latch survived
synthesis unmapped: Yosys before 0.69 leaves every uncovered latch this way,
and from 0.69 an uncovered latch becomes a library cell instead (see
"Automatic latch mapping"). It is found by the same pattern `klt place-and-route`'s netlist
pre-flight uses, names the count, the first five line numbers and the first
offending line, and means P&R will refuse the netlist with its own named
error (not a raw `STA-0171`); re-running `klt synthesize` with the same
inputs will not clear it. A clean netlist — including a `latch_map`-mapped
one, where the mapped latch is a cell instance — emits none.

A `tri_state_drive` warning ([issue
#11416](https://github.com/2AMLogic/klayout-tools/issues/11416)) is added for
every tri-state drive whose output enable synthesis may have discarded, so
that a netlist which drives a bus unconditionally is never reported as a
clean success. **What it means for the mapped netlist:** Yosys has only
limited support for tri-state logic, and `assign bus = oe ? data : 8'bz;`
synthesizes to `assign bus = data;` with `oe` unused — the netlist drives
`bus` whatever `oe` is, and `status: "ok"` with exit 0 does not mean the
enable survived. The diagnostic does not lean on a `z` literal in the
netlist (none is left) or on RTL text: it is read from the two places the
drive is still visible before optimization. Yosys's Verilog frontend prints
an "only limited support for tri-state logic" warning for a `z`-valued
conditional, **source-prefixed** (`tri.v:2: Warning: ...`), so the line does
not start with `Warning: ` and the `Warning: ` scan above never counted it;
the summary now recognises that one prefixed line and classifies it, like
its bare form, as `tri_state_drive` rather than `other`. The primitive forms
(`bufif1`, `bufif0`, `notif1`, `notif0`) print nothing at all, so the side
evidence invocation that already elaborates the design for `memory_mapping`
additionally dumps the design's `$mux`/`$pmux` cells right after `proc` — a
read-only pass that leaves the memory evidence untouched — where every
tri-state drive, whichever way it was written, is a mux with a `z`-valued
data input. `by_category.tri_state_drive` is the number of drives: each
engine line counts once, plus the dumped cells the log did not already
account for, never both for one drive; the category's single representative
is the actionable explanation, not Yosys's wording. A bus declared `inout`
is reported exactly like an `output` one. Conversely a disabled branch
replaced by a constant (`oe ? data : 8'b0`) maps the enable onto real cells
and emits nothing — even with the original tri-state expression left in a
comment. **Workaround:** synthesize the logic below the tri-state wrapper
and keep the external tri-state driver in the wrapper, outside this
standard-cell synthesis run; automatic tri-state cell mapping is not part of
this flow (Yosys's `tribuf` leaves `$_TBUF_` cells that ABC does not extract
against a liberty).

## Declaration-order sensitivity: the `sensitivity` block

[Issue #10226](https://github.com/2AMLogic/klayout-tools/issues/10226).
`instance_count` and `area_um2` are presented as properties of the design,
but they are also properties of the **order of the declarations in the
source**. Permuting only the module-level single-line `reg` declarations of
a Verilog source — the same multiset of lines, every variant elaborating —
leaves the netlist handed to ABC identical by every `stat` figure after
`synth -noabc` (cell count, wire count, the per-cell-type counts) and still
moves the mapped instance count by several percent, in both directions. The
as-written ordering is not an extreme of its own reorderings, so a
difference of a few tens of cells between two versions of an RTL file
cannot be told apart, on single runs, from an ordering artifact. The spread
arises in ABC's mapping pass itself; it was not attributed further inside
ABC.

`--order-sensitivity N [--seed S]` measures that noise floor instead of
removing it. It re-runs **this run's own mapping** on `N` seeded
permutations of the eligible declarations and returns the band beside the
as-written run:

```
klt synthesize request.json --order-sensitivity 6 --seed 0 --format json
```

```json
"sensitivity": {
  "n": 6,
  "seed": 0,
  "status": "ok",
  "reason": null,
  "movable_declarations": 24,
  "modules_not_permuted": [],
  "as_written": { "instance_count": 1558, "area_um2": 14866.7584 },
  "variants": [
    {
      "index": 0,
      "status": "ok",
      "instance_count": 1583,
      "area_um2": 14905.5456,
      "reason": null,
      "source_path": { "path": ".klt/synthesize/run-example/order_sensitivity/variant_0/top.v", "scope": "repo" },
      "source_paths": [ { "path": ".klt/synthesize/run-example/order_sensitivity/variant_0/top.v", "scope": "repo" } ],
      "script_path": { "path": ".klt/synthesize/run-example/order_sensitivity/variant_0/synth_top.ys", "scope": "repo" },
      "netlist_path": { "path": ".klt/synthesize/run-example/order_sensitivity/variant_0/top_synth.v", "scope": "repo" }
    }
  ],
  "measured": 6,
  "failed": 0,
  "instance_count": { "min": 1560, "median": 1584.5, "max": 1600 },
  "area_um2": { "min": 14759.1552, "median": 14873.0144, "max": 14940.5792 }
}
```

(measured on Yosys 0.67 against `sky130_fd_sc_hd`; `variants[]` abbreviated
to its first row.) `source_paths` lists the staged copy of every source the
variant rewrote — one here — and `source_path` is its first entry.

**The control is the as-written run, and it is not part of the band.** The
top-level `instance_count`/`area_um2` never change — they remain the
measurement of the netlist `netlist_path` names — and
`sensitivity.as_written` repeats them. `instance_count`/`area_um2` inside
the block are `min`/`median`/`max` over the permutations alone (the median
of an even count is the mean of the two middle values). Folding the control
into the band would hide the one case worth seeing: above, the as-written
count of `1558` is *below* the whole band `[1560, 1600]`, while its area
sits *inside* `[14759.16, 14940.58]` — the smallest count is not the smallest
area, so each metric gets its own band. A cell-count comparison between two
versions of an RTL file is therefore made band against band, with the same
seed and `N` on both sides; a single-run difference inside the band is not
a result.

**What moves.** Only lines that are provably neutral to reorder, whole
lines at a time:

- a complete single-line `reg` declaration with no initializer —
  `reg [W-1:0] a, b;`, `reg signed [3:0] c;` — so an initial value can never
  end up ahead of the statement meant to follow it;
- inside the body of a module the design uses, past its header: ports and
  parameters never move, a module's lines are reordered within that module
  alone, and every other module stays exactly where it is;
- outside every comment and string literal;
- at the module's unconditional scope: not inside any `begin`/`end`,
  `function`, `task`, `generate` or `case` block, not inside a
  `` `ifdef ``/`` `ifndef `` region, not the single item of a bare
  generate-level `if`/`else`/`for`, and carrying no compiler directive of
  its own.

A construct the scanner does not recognise is left in place; that can only
narrow the band, never make a variant mean something different from the
source. Every variant is the same multiset of lines as the source by
construction, is checked against it again before anything runs, and is
kept as a debuggable artifact under
`.klt/synthesize/<run_id>/order_sensitivity/variant_<i>/` beside the
script and netlist it produced.

**Which modules move** (issue #10756). Every module the design uses under
`hdl_toplevel`, since each is mapped by its own ABC run — in a hierarchical
design the registers usually sit below the top, where only the top's
declarations moving left nothing to permute. The used modules are read from
the as-written run's own `<top>_stats.json` (with
[`synthesis.flatten`](#flattening-before-mapping-synthesisflatten), from
`<top>_hierarchy_stats.json`, taken before the hierarchy is dissolved):
`stat -top` lists the top and
the modules under it, so a module nothing instantiates is absent, left
exactly as written and not counted. A module instantiated more than once is
one entry, and one elaborated with overridden parameters appears there
under a derived `$paramod…` name that is resolved to the declaration its
source holds — it is reordered once, however many ways it was instantiated.
`movable_declarations` is the total of eligible lines over those modules.

klt reads declarations from the text of the files in `sources`, so a module
is permuted only if they declare it literally and exactly once. A module
that comes from an `` `include `` or a macro, or has an escaped name, is not
permuted; nor is one declared more than once (say under
`` `ifdef ``/`` `else ``), since klt does not evaluate which is compiled.
Such modules are neither reordered nor counted, and are listed by name in
`modules_not_permuted`. **The band says nothing about their declarations**:
while that list is non-empty, a flat or narrow band is not evidence that the
design is insensitive to them. Two limits are not detected or listed:
declarations that an `` `include `` or macro writes *inside* a module's body
stay where they are, and a module declared once in an inactive `` `ifdef ``
branch, the compiled definition coming from an include or macro, is counted
and reordered in the inactive text.
When several source files carry them, one copy of each is staged in the
variant's directory under the source's basename (a position prefix, `1_leaf.v`, only
when two sources share a name), and each copy is read with `` -I `` its *own* original
directory, so an `` `include `` resolves exactly as it did in the as-written
run — a directory list shared between the copies would let one pick up the
other's same-named header (verified live on Yosys 0.67). A design whose
only module is the top is permuted exactly as before this change.

**What a reorder can still change** is the one positional thing Verilog
has: a `` `define `` takes effect from its own line onward, so a moved line
that uses a macro can land above the macro's definition. Yosys rejects that
variant (`Non-constant range in declaration`); it is then listed in
`variants[]` with `status: "failed"` and the engine's message in `reason`,
excluded from the band, and counted in `failed` — reported, never silently
dropped. (A `parameter`/`localparam` referenced before its declaration is
accepted by Yosys and elaborates to the same design.) A failed variant does
not change the exit code: it is a finding inside `sensitivity`, not a tool
failure.

**Statuses.** `"ok"` — at least one variant measured; the band covers
exactly the measured ones. `"no_movable_declarations"` — no module the
design uses and klt can permute has two or more eligible lines, so there is
only one ordering to run (`reason` gives each such module's count and names
those in `modules_not_permuted`). `modules_not_permuted` is present, possibly
empty, under every status but `"top_module_not_found"` and `"not_run"`.
`"top_module_not_found"` — no source declares `module <hdl_toplevel>`
literally (a macro or an `` `include `` produces it). `"all_variants_failed"`
— every variant was excluded. In each of the last three cases `variants[]`
and both bands are as the reason says and the bands are `null` — never a
copy of the control standing in for a measurement — and `reason` is a
free-text explanation (`null` exactly when `status` is `"ok"`). On an
exit-4 `inconclusive` response (generic ABC timeout) the block is
`{"status": "not_run", "reason": "abc_timeout"}`: there is no control to
measure against.

**Cost and reproducibility.** Each variant is one more full mapping run
with the same liberty, exclusions, ABC constraints/script/budget, tie
cells, latch map, macro declarations, parameters and defines as the
as-written run, so choose `N` for the design's synthesis time. Each
module's permutations are a pure function of `(seed, index, number of its
eligible lines)` — a Fisher–Yates shuffle driven by SHA-256, independent of
the Python version and of `N` — so the same seed gives the same permutations
on every host, and a larger `N` extends a smaller one
(`--order-sensitivity 4 --seed 0` is a prefix of `--order-sensitivity 8
--seed 0`). The top module draws from `seed` itself; every other module
draws from its own stream, seeded by `sha256("<seed>:<module>")`, so two
modules with the same number of eligible lines are not shuffled in
lockstep. The measurement is of
ABC's mapping, not of `synth`: under `sv_frontend: "sv2v"` the permutations
are applied to the converted Verilog Yosys reads. `--check --rerun` does
not replay it: see "Full mode" below.

## `baseline`: optional QoR delta against a prior run

[Issue #1588](https://github.com/2AMLogic/klayout-tools/issues/1588):
comparing a synthesis run against a prior one — "did this RTL change make
the design bigger or slower?" — without diffing two JSON files by hand.
`null` unless `request.baseline` names a prior run via **exactly one** of:

- `baseline.response_path` — a previously captured `klt synthesize --format
  json` response file (the common case: compare against a committed report
  from an earlier run, e.g. from `main`).
- `baseline.netlist_path` — a bare prior netlist, for a caller that saved
  only the mapped netlist, not a full response. Re-`stat`s it against this
  run's own resolved liberty (`read_liberty -lib <liberty>` first, so the
  netlist's standard-cell instances resolve rather than erroring `hierarchy
  -check`) to recover `instance_count`/`area_um2`, and re-times it via the
  same `klt_statime_native` engine `sta` uses for `critical_path_ns` (`null`
  when that optional extension is not installed, mirroring `sta`'s own
  degradation).

`baseline.ref` labels what was compared against (e.g. a git ref) — defaults,
when omitted, to the resolved `response_path`/`netlist_path`'s
repo-relative form (or `<outside repo>` when it resolves outside the
invocation's repo — issue #1844, never the literal, potentially-absolute
request string), so `baseline.ref` is never `null`. `critical_path_ns` (both this run's own and
the baseline's) prefers the real `sta` stage's `worst_path.delay_ns`
(already nanoseconds); falls back to `timing`'s ABC `stime -p` estimate,
converted, when `sta` is unavailable on either side. `delta_pct` is `(current
- baseline) / baseline * 100` per metric, `0.0` when both sides are `0`
(no change), and omitted for a metric where the baseline value is `0` but
the current value is not (an undefined percentage change from a zero base,
never fabricated as an infinite or arbitrary number).

Running the exact same design twice against its own prior response produces
a `delta_pct` of `0.0` on every metric — see `tests/test_synthesize.py`'s
`test_run_synthesize_baseline_response_path_zero_delta`.

## `leakage_power_nw`/`leakage_by_type_nw`: static leakage power

[Issue #1626](https://github.com/2AMLogic/klayout-tools/issues/1626): the
same resolved liberty this command already loads for `dfflibmap`/
`abc -liberty` carries a `cell_leakage_power` entry per cell — `klt
synthesize` sums it the same way `area_um2` is already summed, from the same
two inputs (the mapped netlist's `instance_counts_by_type` and that
liberty), rather than requiring every caller to re-derive a Liberty-parsing
step this command already performs internally.

`leakage_power_nw` is `sum(cell_leakage_power[cell_type] *
instance_count[cell_type])` over the response's own
`instance_counts_by_type`, in nanowatts (the liberty's own
`leakage_power_unit`, converted when it names a different magnitude —
`"1nW"`/`1uW`/etc. — and assumed already-nanowatts when the liberty declares
no `leakage_power_unit` at all). `leakage_by_type_nw` is the per-cell-type
breakdown that sum is built from — the bonus the issue asks for, which
doubles as a free sanity check: diff its keys against
`instance_counts_by_type`'s to spot an instantiated cell type with no
leakage data (e.g. a `-dont_use`d or otherwise-unmapped type).

**Static leakage only — never switching/dynamic power**, which needs an
activity factor (a testbench, vectors, a toggle-rate estimate) this command
has no way to know; that is a different ask entirely, deliberately out of
scope here (see "Out of scope" below).

**`null` — never a fabricated or partial-looking number — when the
resolved liberty reports no `cell_leakage_power` for *any* instantiated
cell type.** Not every cell library populates the scalar field:
`gf180mcu_fd_sc_mcu9t5v0` reports leakage only via per-input-state
`leakage_power () { when: "..."; value: "..."; }` groups instead, and this
command deliberately does not average those into one number — doing so
would assume a state probability with no vector data behind it, the same
"no activity factor available" gap dynamic power is out of scope for. When
*some* (not all) instantiated cell types have a `cell_leakage_power` entry,
the total sums exactly those, and `leakage_by_type_nw` names which types
were covered.

## `--check` / `--rerun` (issue #2224)

A `klt synthesize --format json` report is committed as evidence alongside a
design (a `klt signoff` manifest citation, a block repo's flow record), but
until issue #2224 nothing let a consumer verify that a committed report still
reproduces — the affordance [`klt drc`](drc.md#--check----rerun) has had since
issue #1106. `--check` closes that gap for the flow verbs:

```
klt synthesize request.json --check gcd.synth.json            # cheap mode (default)
klt synthesize request.json --check gcd.synth.json --rerun     # full mode
```

**The positional `request` stays required**, unlike `klt drc --check` (which
is mutually exclusive with its input). A `klt synthesize` report echoes its
*outputs* (`netlist_path`, `script_path`) and its provenance hashes, but never
the request document or the RTL source paths it resolved — there is nothing to
reconstruct the inputs from. The question `--check` answers is therefore "does
this committed record still reproduce **from this request**", which is exactly
what a repo committing the record next to its request needs to know.

### Cheap mode (default)

Re-resolves the request's RTL sources and standard-cell liberty — through the
same `_resolve_sources()`/`_resolve_liberty()` a real run uses, so the two can
never disagree about what gets hashed — re-hashes both, and compares against
`provenance.input.content_hash`/`provenance.deck.content_hash` as recorded.
**No Yosys invocation.** Response shape is the shared `--check` payload
(`schema_version`, `mode: "check"`, `report`, `status`, `checks[]`) documented
under [`klt drc`](drc.md#cheap-mode-default).

A third check, `parameters`, compares the request's `parameters` override
against the report's recorded `parameters` (a report predating the field counts
as `{}`), so the same sources elaborated with different overrides report
`drifted` rather than `match`. A fourth check, `defines`, does the same for the
request's `defines` (issue #4196): a changed, added or removed define reports
`drifted`.

For a request with several sources, `provenance.input.content_hash` changed
value in #9036 (the per-file digests are sorted now, not the paths), so a
report recorded by a release through 0.10.0 carries the earlier digest. The
check accepts either one for the same source bytes (issue #9738): such a
report is `match`, with the earlier digest as the entry's `expected` and the
current one as its `actual`, until it is regenerated with `klt synthesize`.
Full mode (`--rerun`) also accepts the earlier digest when the same bytes in
the same relative path sort order reproduce it. The embedded `fresh` report
carries the current digest. An edited, added or removed source still reports
drift, as does a change in any other verdict-bearing field.

For a [generic target](#generic-target-synthesis-without-a-standard-cell-library)
there is no liberty: the deck row is replaced by a `target` row.

A seventh row, for several sources, `provenance.input.ordered_content_hash`
(issue #10945), compares the request-order pin a multi-source report records
beside the shared digest. The same files in another order are `drifted` on
this row alone: the shared digest does not depend on order and the committed
netlist still re-hashes. So cheap mode no longer reads `match` for a
reordered request. A report recorded before the pin has no order to compare;
the row is then absent from `checks[]` and named in `skipped[]` with a reason
saying that the source bytes were verified and their order was not:

```json
"skipped": [{"field": "provenance.input.ordered_content_hash",
             "reason": "report records no provenance.input.ordered_content_hash: source bytes were verified, their order was not (predates issue #10945); rerun klt synthesize and commit the new report to pin the order"}]
```

Such a report — whichever of the order-independent digests it carries — is
`match` for any order of the request, and only `--rerun` can see a reorder.
To get an ordered pin, run `klt synthesize` again and commit the new report
in place of the old one. Neither older-digest tolerance reaches the pin: it is
hashed under its own label and never equals either of them, so a report that
carries a pin still drifts on a reorder whatever its `content_hash` says.

The `synthesis` check compares the fast flag, reduced passes, custom script
SHA-256, `memory_nordff`, `preserve_state` and `flatten`. A legacy report with
no block uses default mapping. A malformed block or a change in mapping
effort, script content, `memory_nordff`, `preserve_state` or `flatten`
reports `drifted`. Full
`--rerun` compares both the original and restructured netlist proof verdicts
and ignores the elapsed time of each proof.

The `netlist_sha256` check (issue #4313), re-hashes the committed
gate-level netlist (SHA-256 of its bytes, bare lowercase hex) and compares it
with the report's recorded top-level `netlist_sha256`, so a hand-edited or
stale-after-resynthesis netlist reports `drifted` with no Yosys and no extra
tooling. The file is `--netlist FILE` when given (it always wins); otherwise
the report's own `netlist_path`, resolved from this checkout when it is
`scope: "repo"`. This proves the committed bytes are the ones the report
recorded; it does **not** prove those bytes are what Yosys would produce from
the sources today — that is `--rerun`.

The netlist is run output, so a fresh clone that holds the committed report
has none (issue #10946). When the report records a `netlist_sha256` and the
file cannot be read here — missing, `external`/`absent`, or a `--netlist`
naming no file — that `checks[]` entry is neither a match nor drift. It
carries `actual: null`, `match: false`, `status: "unverifiable"` and a
`reason` naming the file that was looked for, or the path that cannot be
resolved, and how to supply it. `--format text` marks the row
`[UNVERIFIABLE]` and prints the reason. Unless another check drifted,
`status` is then `"unverifiable"` and the exit code is `4`. Nothing moved, so
this is not `drifted`; the bytes were not compared, so it is not `match`
either. A gate on a fresh clone that accepts an absent netlist accepts exit
`4`; exit `0` always means the netlist's bytes were re-hashed. Supply them
with a plain `klt synthesize` run or `--netlist FILE`. `--rerun` does not
supply them: it synthesizes into a scratch directory and leaves nothing at
`netlist_path`.

`status` is `"match"` only when every `checks[]` entry matches, and
`"drifted"` as soon as one that could be compared does not — drift wins over
an entry that could not be compared. A recorded hash that is itself `null`
always renders `match: false` — a missing baseline is never a pass — and so
`drifted`: a report with no recorded `netlist_sha256` (one predating the
field, or an `abc_timeout` partial) keeps exit `3`. There is nothing to
compare in that case, which differs from a recorded digest whose file cannot
be read.

#### `--skip-deck`: PDK-less cheap mode (issue #4315)

`--check REPORT --skip-deck` never resolves the standard-cell liberty, so it
runs on a host with no PDK install (e.g. a signoff CI job with `PDK_ROOT`
unset). The `provenance.deck.content_hash` entry is omitted from `checks[]`
and the response gains an additive `skipped` list naming it:

```json
"skipped": [{"field": "provenance.deck.content_hash",
             "reason": "--skip-deck: liberty not resolved"}]
```

`status` is computed over the checks that ran (RTL sources, `parameters`,
`defines`, `netlist_sha256`). An absent netlist is `unverifiable` (exit 4)
here as well, exactly as without the flag, and `skipped` is still reported.
Without the flag the payload is unchanged and has no `skipped` key. In
`--format text` each skipped check prints as `[SKIPPED] <field>: <reason>`.

A `--skip-deck` `match` proves the committed report still corresponds to these
RTL bytes, parameters and defines, and that the committed netlist is the one the
report recorded. It does **not** prove the standard-cell library is the one the
report was mapped against: a changed liberty is `drifted` on a normal `--check`
and invisible under `--skip-deck`. Run a normal `--check` (or `--rerun`) on a
PDK host for that. `--skip-deck` is a usage error without `--check` and with
`--rerun` (a rerun runs Yosys and needs the liberty). A CI that holds a liberty
copy can instead point the unchanged `--check` at it with `--pdk-root`/`--pdk`.

Tool identity is deliberately **not** among the checks: a Yosys upgrade that
leaves the synthesis result untouched is tool churn, not evidence drift, and
reporting it as drift would train a consumer to ignore the verdict. Full mode
excludes it from the diff for the same reason (`engine_version`, alongside
`provenance.klt_version`/`klayout_version`/`pdk.version`).

### Full mode (`--rerun`)

Actually re-synthesizes from the request and diffs the fresh report against
the committed one, field by field, reporting `status: "drifted"` with a
`drift[]` list of `{field, committed, fresh}` entries. A moved
`instance_count`/`area_um2`/`timing`, a newly inferred latch or open input
under `structural`, a changed `provenance.input.content_hash` — all drift. The
optional flags are not echoed in the report, so re-pass them (including
`--equiv-engine`, like `--equiv-timeout-s`); a different engine shows up as
drift on `equivalence.engine`.

Run-scoped bookkeeping is dropped from **both** sides before the diff:
`run_id`, `netlist_path`, `script_path`, `run_script_path`, `fsm_encoding_path`,
`elaborated_design_path`, `elaborated_design_script_path`,
`restructuring.restructured_netlist_path`, `preplacement_repair.repaired_netlist_path`,
`arithmetic.candidates[].measured.{netlist_path,script_path}`,
`equivalence.artifacts.*`, and
`preplacement_repair.verification.equivalence.{artifacts,elapsed_s}`. Each is minted fresh per invocation (every run gets
its own `.klt/synthesize/<run_id>/`), so leaving them in would make `--rerun`
report `"drifted"` unconditionally. The embedded `fresh` report in the
response is never canonicalized — read the real paths off it.

The request-order pin (issue #10945) is compared whenever the committed report
carries it: a reordered request is `drifted` on
`provenance.input.ordered_content_hash` even when the mapped netlist comes out
identical. On a report recorded before the pin, that field and
`sources_unused` are dropped from the fresh side of the diff instead of
drifting, so an older report is still compared on every result it records. A
list of unused sources that appears, disappears or changes is drift on
`sources_unused`.

The opt-in `sensitivity` block (issue #10226) is dropped from both sides
too: `--rerun` does not replay `--order-sensitivity` — comparing band
against band is a follow-up — so a committed report that carries one is
verified on everything else and the block is simply not compared.
`--order-sensitivity` together with `--check` is refused (exit `1`) rather
than ignored.

**Known limitations.** `--verify-equivalence`/`--restructure-timing` and
their tuning knobs are not echoed anywhere in the response, so they cannot be
recovered from the committed report; the CLI passes whatever flags you give
this invocation, and the corresponding blocks legitimately drift if they
differ. A request pinning an explicit `run_id` cannot be re-run at all — the
run directory is retained and never reused — and that refusal surfaces as a
clean exit `1` ("could not verify"), never a false `"match"`. A request using
`outputs.dir` *can* be re-run: `--rerun` ignores that stable directory (already
populated by the first run) and writes to a fresh `.klt/synthesize/run-<uuid>/`
scratch directory, leaving the committed artifacts untouched.

### Exit codes for `--check` / `--rerun`

`0` when `status` is `"match"`, `3` when `"drifted"`, `1` for a missing or
unparseable report or an unresolvable request. `--rerun` without `--check` is
a clean exit `1`, not a usage error.

Cheap mode alone also exits `4`, when `status` is `"unverifiable"`: the
report records a `netlist_sha256`, its netlist cannot be read here, and no
check drifted (issue #10946). Before, that case read `"drifted"` and exited
`3`. Drift still takes precedence — `3`, with the unverifiable row listed
beside the drifted one — and `--rerun` never reports `"unverifiable"`, since
it re-synthesizes instead of reading the committed netlist.

## Exit codes

| Code | Meaning |
| --- | --- |
| `0` | Synthesis succeeded, netlist written (and, with `--verify-equivalence` and/or `--restructure-timing`, proven equivalent to its source RTL), and `structural.has_critical` is `false`. |
| `1` | Failed to run — bad request, unreadable RTL source, elaboration/hierarchy error, unresolvable `pdk.cell_library`/`corner` (no matching liberty via `find_pdk()`), a Yosys/ABC engine error — or, with `--verify-equivalence`, a non-equivalent (`"counterexample"`) or inconclusive (timeout) `klt equiv` verdict against the produced netlist — or, with `--restructure-timing`, a missing `constraints.clock_period_ns`/`sta` stage, or a non-equivalent verdict against a netlist it actually resized. |
| `2` | Usage error (missing argument, bad `--format` value) — from argparse. |
| `3` | Synthesis succeeded (netlist written, `status` stays `"ok"`), but `structural.has_critical` is `true` — an inferred latch beyond `structural.expected_latches`, a combinational loop, a multiply-driven net (issue #1588), and/or an open input: an instance input port nothing connects, or an undriven net with a live load (issues #11674, #11884). Follows `klt drc`'s own convention of a nonzero exit on findings from an otherwise successful run — `status`/exit `0`/`1`/`2` are unaffected. |
| `4` | Generic ABC exceeded `synthesis.abc_timeout_s`. The report carries the pre-ABC checkpoint and `status: "inconclusive"`. Under `--check` without `--rerun`: the report records a `netlist_sha256` whose netlist is not on disk, and no check drifted (`status: "unverifiable"`, issue #10946). |

`instance_count`/`area_um2` are still not a pass/fail gate themselves — a
caller wanting a threshold on them composes this contract into `klt eval`'s
descriptor, the same way `docs/cli/eval.md`'s own example already thresholds
`layout-metrics`'s `cell_count`. This reverses this command's own prior "no
exit code 3" decision (recorded in `docs/design/
digital-flow-contracts-spike.md` section 4): that decision held while
synthesis had no structural pass/fail concept of its own to report: issue
#1588 gives it exactly one, in `structural.has_critical`, following the
`docs/json-contract.md` rule that a command may define additional exit codes
above `2` for outcomes that are neither success nor tool failure — `0`/`1`/`2`
keep their shared meaning.

**Gate on `status`/`structural.has_critical`, not the exit code.** These
codes are additive — a future release may add a new one above `3` — and the
exit code is only a shortcut derived from the payload's own fields, which
are authoritative. See
[`docs/json-contract.md`](../json-contract.md#exit-codes)'s "Exit codes"
section.

## Worked example

The GCD RTL used in the Yosys survey's own worked example, synthesized
against `sky130_fd_sc_hd`'s typical corner:

```console
$ klt synthesize request.json --format json
{
  "schema_version": 2,
  "engine": "yosys",
  "engine_version": "0.67+post",
  "hdl_toplevel": "gcd",
  "run_id": "run-example",
  "status": "ok",
  "instance_count": 347,
  "area_um2": 3119.2416,
  "sequential_area_um2": 1251.2,
  "timing": {
    "source": "abc_stime",
    "scope": "region_local",
    "scope_note": "ABC uses the configured output load in place of actual sink load across region boundaries. Design-wide timing closure requires a separate check even when every region meets the target.",
    "wire_load_reported": true,
    "wire_load": null,
    "critical_path_ps": 2482.53,
    "delay_target_ps": null
  },
  "structural": {
    "latches": 0,
    "expected_latches": 0,
    "unexpected_latches": 0,
    "comb_loops": 0,
    "multi_driven": 0,
    "open_input_pins": 0,
    "undriven_nets": 0,
    "unchecked_cells": [],
    "open_inputs": [],
    "has_critical": false
  },
  "warnings": { "total": 0, "by_category": {}, "representatives": [] },
  ...
}
```

347 standard-cell instances, 3119.2416 µm² total (1251.2 µm² sequential),
2482.53 ps ABC-estimated critical path, and **zero** cells matching any of
the five default exclusions. These values were measured on Linux x86_64 with
Yosys 0.67+post (GCC) and the CI-pinned `sky130A` typical-corner Liberty
from `scripts/fetch-sky130-liberty.sh`. Note this particular
design is **sequential** (it has a clocked `always` block) — see
"Equivalence gate" above, `--verify-equivalence` needs
`--equiv-engine yosys-sequential` on it. GCD
carries no latches/comb loops/multi-driven nets, so `structural.has_critical`
is `false` and the exit code is `0`.

**Build-platform sensitivity (issue #967):** ABC's greedy sizing
heuristics depend on the compiler and OS used to build Yosys. For example,
with the former two exclusions, the same Yosys 0.67 source mapped GCD to
3126.7488 µm² at 2485.44 ps on macOS ARM64/AppleClang and 3238.1056 µm²
at 2485.93 ps on Linux x86_64/GCC. The worked-example regression in
`tests/test_synthesize.py` uses the Linux measurement with the current exclusions.

Before the ABC constraint/exclusion flags landed (issue #807), the same
request — issue #807's own pre-change measurement — mapped to
**335 instances / 2951.5808 µm²** with no delay number at all and 19
`lpflow_*` power-isolation instances in the netlist. The ~6% area
difference is the cost of ABC's `buffer`/`upsize`/`dnsize` sizing plus the
exclusion list; supplying `constraints.clock_period_ns` gives the caller
the knob to trade it back (see the request table above). Yosys's own
mapping result also moves between releases — the same pre-#807 flow maps
this design to 326 instances on Ubuntu 24.04's Yosys 0.33 — so treat these
figures as anchored to the build named here, not as invariants.

With the optional `klt_statime_native` extension built (`uv sync --group
statime`), the same run additionally reports the native critical path.
Measured live on Yosys 0.68+post against a volare `sky130A` install
(`examples/functional-verification/gcd.v`, 402 instances / 3244.3616 µm²
on that build):

```console
$ klt synthesize request.json
...
critical_path_ps: 2584.58 (region-local pre-layout estimate, source: abc_stime, target: none, wire_load: none, output_load: 5 fF)
  ABC uses the configured output load in place of actual sink load across region boundaries. Design-wide timing closure requires a separate check even when every region meets the target.
sta.worst_path: 2.8642 ns (_721_/Q -> _019_, source: klt_statime_native)
sta.worst_reg_to_reg_path: 2.8642 ns (_721_/Q -> _019_)
```

The two numbers **do not agree, and are not supposed to** — 2584.58 ps is
ABC's own estimate over the largest combinational cone it mapped, while
2.8642 ns is a whole-netlist register-to-register walk (13 hops, each cell
listed under `sta.worst_path.hops` in the JSON output). See "`timing`" and
"`sta`" above for what each one is and is not.

A 4-bit ripple-carry adder (`adder4.v`, combinational — no clock, so it is
in-scope for the gate — the same design [`docs/cli/equiv.md`](equiv.md)'s
own worked example uses), synthesized with the gate enabled:

```console
$ klt synthesize adder4_request.json --verify-equivalence --format json
{
  "schema_version": 2,
  "engine": "yosys",
  "hdl_toplevel": "adder4",
  "status": "ok",
  ...
  "equivalence": {
    "status": "equivalent",
    "engine": "yosys",
    "engine_version": "0.67+post",
    "timeout_s": 60.0,
    "elapsed_s": 0.08,
    "artifacts": {
      "script_path": "/abs/path/.klt/synthesize/<run_id>/.klt/equiv/equiv.ys",
      "netlist_path": "/abs/path/.klt/synthesize/<run_id>/.klt/equiv/equiv_netlist.v",
      "log_path": "/abs/path/.klt/synthesize/<run_id>/.klt/equiv/equiv.log"
    }
  }
}
```

A synthesized netlist that diverges from its own source RTL (e.g. a
corrupted/mis-synthesized output) makes the gate fail hard instead —
`klt synthesize` exits `1` with a message naming the diverging outputs,
never a `status: "ok"` response — see `tests/test_synthesize_equiv_gate.py`
for the full seeded-mismatch demonstration.

A design with a missing `else` branch (an inferred latch) — `structural`
(issue #1588) still lets the run succeed, but reports the finding and exits
`3`:

```console
$ klt synthesize latch_request.json --format json
{
  "schema_version": 2,
  "engine": "yosys",
  "hdl_toplevel": "latch_bad",
  "status": "ok",
  "instance_count": 1,
  "area_um2": 0.0,
  "instance_counts_by_type": { "$_DLATCH_P_": 1 },
  "structural": {
    "latches": 1,
    "expected_latches": 0,
    "unexpected_latches": 1,
    "comb_loops": 0,
    "multi_driven": 0,
    "open_input_pins": 0,
    "undriven_nets": 0,
    "unchecked_cells": [],
    "open_inputs": [],
    "has_critical": true
  },
  "warnings": {
    "total": 1,
    "by_category": { "latch_inferred": 1 },
    "representatives": [
      { "category": "latch_inferred", "count": 1, "text": "Latch inferred for signal `\\latch_bad.\\q' from process ..." }
    ]
  },
  ...
}
$ echo $?
3
```

`status` stays `"ok"` (a netlist really was produced), but exit `3` signals
the finding. A design that intentionally infers this one latch sets
`request.structural.expected_latches: 1`, which drops `unexpected_latches`
to `0` and `has_critical` to `false` — exit `0`, same response otherwise.

Comparing against a prior run via `baseline.response_path` (issue #1588):

```console
$ klt synthesize request.json --format json > baseline.json
$ # ... modify the RTL, e.g. relax constraints.clock_period_ns ...
$ klt synthesize request2.json --format json
...
  "baseline": {
    "ref": "baseline.json",
    "instance_count": 335,
    "area_um2": 2951.5808,
    "critical_path_ns": 2.48593,
    "delta_pct": {
      "instance_count": 3.5820895522388063,
      "area_um2": 9.699442071583754,
      "critical_path_ns": -19.4834...
    }
  }
```

`request2.json`'s own `baseline.response_path` names `baseline.json`
(resolved relative to `request2.json`'s own directory); running the exact
same request against its own just-produced response instead (`baseline.json
== <this run's own output>`) produces `delta_pct: {instance_count: 0.0,
area_um2: 0.0, critical_path_ns: 0.0}` — see
`tests/test_synthesize.py::test_run_synthesize_baseline_response_path_zero_delta`.

## Pinned golden: gf180 operator probe (issue #3069)

`tests/test_synth_gf180_operator_probe.py` pins a `klt synthesize` area /
cell / `dffq_1` regression on the vendored gf180-dx7 operator probe
(`tests/corpus/synth_gf180_operator_probe/`, Apache-2.0, pinned to upstream
commit `eb74e94f`). The fixture hashes are checked offline; the synthesis test
needs `yosys` plus the gf180mcu `gf180mcu_fd_sc_mcu7t5v0` / `tt_025C_5v00`
liberty (e.g. `volare enable --pdk gf180mcu`, `PDK_ROOT`/`PDK=gf180mcuD`) and
**skips with that reason otherwise** -- default CI does not provision it.

Reading the baseline: the historical reference (46,939.96 um2, 2,407 cells, 99
`dffq_1`) is *not* the assert target. The golden is today's `klt synthesize`
result (49,975.92 um2, 2,573 cells, 99 `dffq_1`). It is ~7% above the upstream
script's plain `abc -liberty` result (46,766.54 um2, 2,381 cells) because klt
adds the ABC driving-cell/load constraints for this library and the post-ABC
tie-cell passes (`setundef -zero`/`hilomap`/`clean`, which on this design leave
13 tie cells that each drive a real pin); the flop count is unchanged. The
step-by-step measurements, tolerance rationale and the unexplained residual
against the historical number are in that directory's `README.md`. Note that
the RTL `$readmemh`s its ROM tables relative to the synthesis cwd, which
`klt synthesize` sets to the request's repo root on a native `yosys` (the
engine this golden was measured with). Default WASI capture without a generic
ABC timeout runs the whole script from the run directory, so this layout
does not resolve there (see "Which `yosys` matters").

## Out of scope

- **Named cell substitutions.** `dont_use` leaves the choice of replacement
  to ABC. Mapping an excluded master to a specific replacement is unsupported.
- **Switching/dynamic power.** `leakage_power_nw`/`leakage_by_type_nw`
  (issue #1626) are static leakage only. Dynamic power needs an activity
  factor — a testbench, vectors, or a toggle-rate estimate — this command
  has no way to know; that is a different, unaddressed ask.
- **Induction depth, resume and port-map plumbing for sequential
  equivalence.** `--equiv-engine yosys-sequential` runs `klt equiv`'s
  sequential engine with its defaults; `--restructure-timing`'s internal
  equiv check and `klt techmap --verify-equivalence` stay combinational.
  Running the default `yosys` engine against a design with flip-flops,
  latches, or memories still fails the gate with a clear scope error.
- **Signoff timing.** Neither delay this command reports is signoff STA.
  `timing` is ABC's pre-layout, region-local combinational delay estimate
  (see "`timing`" above); `sta` walks the whole netlist and does report
  register-to-register paths, but is still wire-free and still models no
  clock at all — a path delay, never slack (see "`sta`" above). Real STA
  (wire RCs, slack against an SDC) is Phase 4's OpenROAD/OpenSTA step.
- **Buffer insertion and re-mapping.** `--restructure-timing` (issue #926,
  Epic #704 Phase 3) implements exactly one restructuring technique — cell
  resizing to a faster same-family liberty variant. Buffer insertion and
  re-mapping the violating path's cells (the acceptance criteria's two
  named extensions) are not implemented in this increment.
- **Hold-time closure.** The `sta` stage reports only the worst (longest)
  path; there is no minimum-delay/short-path check, so
  `--restructure-timing` addresses setup violations only, despite issue
  #926's "setup/hold" framing.
- **Direct #700 (`klt place-and-route`) integration.**
  `--restructure-timing`'s `restructured_netlist_path` is a documented
  handoff contract for a future timing phase of #700 to consume (see
  "Timing-driven restructuring" above), not a live integration — #700 does
  not read this field today.
- **Place-and-route.** `netlist_path` is this command's own deliverable and
  the input to Phase 4's `klt place-and-route` (`netlist_path` becomes that
  contract's `netlist` request field) — this command does not floorplan,
  place, or route. Since issue #1844 that handoff is the `{path, scope}`
  object, not a bare path string, and its `path` (when populated) is not
  usable as-is: `netlist_path.path` is repo-root-relative (`scope: "repo"`,
  from `env_provenance.repo_relative_path()`) or absent (`scope:
  "external"`), while `klt place-and-route`'s own `netlist` request field is
  resolved against the *request file's* directory (see
  [`docs/cli/place-and-route.md`](place-and-route.md)) — a different base
  in the common case where the request file does not sit at the repo root.
  Resolve a populated `netlist_path.path` against the repository root, or
  use `<request_dir>/.klt/synthesize/<run_id>/<hdl_toplevel>_synth.v` with
  this response's `run_id`. `klayout_tools.digital_fleet` prepares a unique
  safe ID per job, passes it in the synthesis request, and pins the P&R
  request to that exact directory. Its first eval gate completes synthesis;
  the metrics stage reuses the same cached result. A directory collision
  refuses the run before P&R can consume previous evidence.
- **Fleet-scale evaluation of many design-space candidates (experimental).**
  See [`docs/cli/place-and-route.md`](place-and-route.md)'s "Fleet evaluation
  of digital candidates" section (Epic #391 Phase 6). `klayout_tools.digital_fleet`
  is an **experimental library**, not a shipped fleet path: no `klt` verb
  drives it, and its planned consumer is live digital fleet validation
  ([#485](https://github.com/2AMLogic/klayout-tools/issues/485)). It would
  compose this command with `klt place-and-route`/`klt eval` into one
  fleet-scheduled candidate job; this command itself takes no `--backend`/
  `--hosts` flag.
- **Observability stripping and negative controls.** This command has no
  flag, request field or pre-pass that removes debug or probe logic, and it
  does not report a "before and after" flop delta. By default synthesis is
  not flattened: the generated script runs `synth -top` and leaves the
  hierarchy intact.
  One consequence matters for anyone building an observability negative
  control. Suppose you write a wrapper top that leaves a module's debug
  outputs unconnected and synthesize it here. The probe-only state inside
  that module is **not** removed, because the module is still optimized
  on its own with every output live. The run shows no collapse, which is
  a false negative.
  The design spike
  [`docs/design/synthesize-observability-spike.md`](../design/synthesize-observability-spike.md)
  (issue #2746) records reproducible experiments. It rejects a
  general-purpose pre-pass driven by signal names or by attributes, and
  proposes a bounded alternative: a caller-authored wrapper, measured as a
  flatten-matched pair.
  [`synthesis.flatten`](#flattening-before-mapping-synthesisflatten) (issue
  #11986) provides the flattening such a pair needs; the wrapper and the
  comparison remain the caller's. The spike is not a shipped feature.
- **A second synthesis engine.** `request.engine` exists from day one so a
  later backend (e.g. a Siemens tool) is an additive enum value and a new
  glue module, never a contract-shape change — but only `"yosys"` is
  implemented today.
