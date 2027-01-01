# `klt equiv`

Prove or refute **combinational** (`"yosys"` engine, Phase 0/1) or
**register-correspondence sequential** (`"yosys-sequential"` engine, Phase
2, #1313) equivalence between two RTL/gate-level netlists (`gold` and
`gate`) via Yosys's own built-in equivalence-checking primitives — part of
the formal-equivalence epic
[#707](https://github.com/2AMLogic/klayout-tools/issues/707), the
correctness loop-closer
[#704](https://github.com/2AMLogic/klayout-tools/issues/704) (RTL
synthesis) and [#700](https://github.com/2AMLogic/klayout-tools/issues/700)
(place-and-route) both name as their own verification step.
[`klt synthesize --verify-equivalence`](synthesize.md#equivalence-gate)
wires this command's combinational engine in directly as `klt synthesize`'s
own acceptance gate (#704 Phase 1) — see that flag's docs for the wired,
one-command version of the "synthesize, then check" flow this document
describes standalone.

```
klt equiv <request> [--timeout-s <seconds>]
                    [--sim-backend iverilog|verilator|both]
                    [--resume]
                    [--check <report> [--rerun]]
                    [--format text|json]
```

Like `klt lvs`/`klt sim`/`klt synthesize`, `klt equiv` takes a **request
document**, not positional netlist file args — two RTL/gate-level sides
plus optional I/O mapping and a timeout is richer than a flag line carries
cleanly.

- `<request>` — a request document (see "Request" below), in any of three
  forms, mirroring `klt lvs`'s path-or-stdin-or-inline convention:
  - a **path** to a request JSON file, e.g. `klt equiv request.json`.
  - `-` to read the request JSON document from **stdin**.
  - an **inline JSON object** string, e.g.
    `klt equiv '{"gold": {...}, "gate": {...}}'`. An existing file always
    wins first.
  - **Relative paths inside the request** (`gold.sources`, `gate.liberty`,
    etc.) resolve against the **request file's own directory** for the
    path form, but against the **current working directory** for the
    stdin and inline-JSON forms.
- `--timeout-s` — overall wall-clock timeout in seconds for the whole
  Yosys proof (default: `60`, or the request's own `timeout_s` field);
  overrides the request field when given. A run that does not finish
  within this budget is reported `"inconclusive"` — **never**
  `"equivalent"`. See "Timeout and the inconclusive verdict" below.
- `--sim-backend` — which simulator **replays** a counterexample
  (`iverilog`, default; `verilator`; or `both`), overriding the request's
  own `sim_backend` field when given. See "Replay backend" below.
- `--resume` — resume from committed stage artifacts under `.klt/equiv/`
  (issue #2280) instead of always starting from scratch. See
  "Resumable runs" below, and
  [`guides/remote-evidence-runs.md`](../guides/remote-evidence-runs.md)
  for the agent-fleet operations contract this is part of.
- `--check <report>` (with optional `--rerun`) — verify a previously
  committed `--format json` report instead of running a fresh proof
  (issues #2224 + #2280). See "--check / --rerun" below.
- `--format` — `text` (default) or `json`.

## Scope

Two engines, both proving/refuting **functional** (Boolean) equivalence —
timing is out of scope for both, see "Out of scope" below.

- **`"yosys"`** (default, Phase 0/1): **combinational only**. A design
  containing flip-flops, latches, or writable memories on either side is
  rejected up front with a clear scope error (exit `1`) — not silently
  checked per-cycle and reported with a misleadingly confident verdict.
  Read-only memories (no write port), such as a `case` table that Yosys
  infers as a ROM or an array filled only by `initial`, are lowered to
  logic and accepted (issue #11164). A word that is never initialised
  reads as `x`, so two outputs that only ever read such words match.
  The proof is two-state by default; see
  [Don't-care `x` on the gold side](#dont-care-x-on-the-gold-side-requestignore_gold_x-issue-11742).
- **`"yosys-sequential"`** (Phase 2, #1313): **register-correspondence
  sequential equivalence** — `gold`/`gate` may contain flip-flops, as long
  as both sides share an identical, 1:1-by-name set of state elements
  (registers). Latches are in scope as well: stage 1 models them, and so
  does the register-transition check for latches without a set or reset
  (issue #12095; see "Latches in the register-transition check" under this
  engine below). This is the case this repo's own
  `klt place-and-route` pipeline actually, measurably produces (buffer
  insertion and drive-strength resizing only — zero register-count change; see
  `docs/design/sequential-equivalence-survey.md` §2.2). **Preparation
  attempts to lower inferred memories before any pairing** (issue #5369),
  so a memory does not by itself make a pair unsupported; the `"yosys"`
  engine above still rejects a writable one. Each side runs Yosys's
  `memory_map` right after `proc`. In a RAM whose writes all use the same
  clock edge, each bit becomes a flip-flop (`mem[3][1]` is bit 1 of word 3
  of an array `mem`), paired by name like any other register, so state and
  proof cost grow with depth × width. A level-sensitive array becomes
  latches instead, under the same rules as any other latch. An array that is
  never written, such as an initialized ROM, becomes read logic, with no
  array registers to pair. Some memories cannot be lowered: write ports on
  different clocks, or on opposite edges of one clock, leave the memory in
  place, and the run fails in `equiv_make` (exit `1`).

  The engine also supports a state machine synthesis **re-encoded** when
  `request.fsm_encoding` describes the state correspondence (#10176, see
  "FSM encoding map" below), also in a netlist with generated names when
  `request.register_map` states the flip-flops (#12355). General sequential equivalence, including
  retiming, register cloning, and unmapped recoding, is out of scope. See
  the survey's §4.4 for the staged follow-on.

## Engine

`request.engine` is a data field, not a code path (matching every other
digital-flow verb's own precedent — `synthesize.py`,
`functional_verification.py`) — `"yosys"` and `"yosys-sequential"` are
both implemented. An unsupported value is an application error (exit `1`).

**Which binaries are run (issue #2423).** `yosys`, `iverilog`, and `vvp` are
each resolved, not hardcoded — first runnable candidate wins:

1. `request.yosys_binary` / `request.iverilog_binary` / `request.vvp_binary`,
   when given (see the request field table below);
2. `$KLT_YOSYS_BINARY` / `$KLT_IVERILOG_BINARY` / `$KLT_VVP_BINARY`, when set;
3. the bare name (`yosys` / `iverilog` / `vvp`) on `$PATH`.

An explicitly-named binary (option or env var) that is not runnable is a
clear, actionable error naming which source named it — never a silent
fallback to the next source. This is the concrete fix for a host whose
`yosys` on `$PATH` is a WASI-sandboxed build (e.g. `yowasp-yosys`) that
cannot read this command's own generated `.ys` script off disk: point
`request.yosys_binary`/`$KLT_YOSYS_BINARY` at a native build elsewhere
instead of reshaping `$PATH`. The resolved `yosys` path is recorded in the
response as `yosys_binary` (alongside `engine_version`); the resolved
`iverilog`/`vvp` paths (when the counterexample-replay path actually ran
them) are recorded in `counterexample.simulation.iverilog_binary`/
`vvp_binary`. `iverilog`/`vvp` absence with **no** explicit override is
*not* an error — it degrades to the pre-existing `simulation_unavailable`
diagnostic (see "Counterexample shape" below), since the solver's own
verdict still stands without independent confirmation. Mirrors `klt lvs`'s
`options.netgen_binary`/`$KLT_NETGEN_BINARY`/`environment.netgen_binary`
(issue #2373).

**Wasm builds have a ~4 GiB memory ceiling (issue #5804).** A
WASI-sandboxed `yosys` runs inside a wasm32 guest whose linear memory is
capped at ~4 GiB. A heavy query — `sat -seq <depth>` over a flattened,
liberty-modelled netlist of tens of thousands of cells, for example —
allocates roughly with design size × unroll depth and can exceed that
ceiling: the run dies mid-flight with a bare
`wasmtime._trap.Trap … thrown Wasm exception` traceback and **no yosys
`ERROR:` line at all**, and a caller cannot tell a solver limit from a
broken install. The identical script completes under a native build of the
same version, which has no such ceiling. `klt equiv` and `klt synthesize`
detect that trap signature in a failed run that produced no `ERROR:` line
and append a hint naming the ceiling and the
`request.yosys_binary`/`$KLT_YOSYS_BINARY` native-build remedy above. No
numeric cell-count or depth ceiling is claimed — the boundary is
design-dependent, so pick a native build for large queries rather than
reasoning from a threshold.

**Sandboxed builds do not follow symbolic links (issue #10195).** A
WASI-sandboxed `yosys` resolves paths inside its preopened directory tree
and does not follow a symbolic link whose target is an absolute path, so an
input reached through such a link fails as
`ERROR: File '<path>' not found or is a directory` even though the file is
readable on the host — request validation read it one step earlier — and
the same request passes under a native build. `klt equiv` therefore hands
the engine the **liberty** inputs (`liberty`, `liberty_fallback` and every
`blackbox_liberty` entry) with every symbolic link resolved
(`os.path.realpath`) where the target can be represented in a Yosys script.
Resolved paths containing spaces are quoted for Yosys. If a link's resolved
path contains a double quote, a line break, wildcard characters (`*`, `?`,
`[`, `]`) or a backslash, `klt equiv` keeps the supplied link path. Yosys
expands filename patterns and escapes even within quotes, which could select
a different library. The script also uses the supplied link path when the
resolved name cannot be encoded as UTF-8. Native Yosys can still follow the
link. If a sandboxed build cannot read it, `klt equiv` appends the hint below.
Yosys ignores liberty `include_file(...)`, so the link and its resolved path
read the same file. The report's `gold` / `gate` path
fields are unchanged and still echo the path as given. **Verilog** inputs
(`sources`, `blackbox_verilog`) are *not* resolved: a source's
`` `include `` lookup follows the file it is named by, so handing the
engine a link's target would break an `` `include `` that sits beside the
link. A linked Verilog input therefore still fails under a sandboxed build,
and that error appends a hint naming the path. To make it work, replace the
link with a copy of the file, or point `request.yosys_binary` /
`$KLT_YOSYS_BINARY` at a native build. A link with a *relative* target is
followed only while its target stays inside the same top-level directory.
If the sandbox mounts its own private `/tmp` directory, place any copy
outside `/tmp` so the engine can read it.

**File names in the engine script (issue #10258).** `klt equiv` quotes
paths containing whitespace, `;` or `#` so Yosys reads each as one filename.
Yosys expands filename patterns inside quotes. For declared inputs, klt
escapes `*`, `?`, `[` and backslashes so Yosys opens the literal filename.
The request directory must omit those characters because generated files
in it are passed to both readers and writers. A double quote, line break or
undecodable byte in a script path produces a request error naming the
field and path (exit `1`).
Liberty inputs can reach Yosys through a representable link target while
reports retain the supplied path.

In a quoted run directory, sequential proofs elaborate the Verilog in
the invocation directory before using the resulting RTLIL in later passes.
This preserves the usual lookup order for relative includes and memory
images. A pass using an `equiv_make` option file starts in the run directory
so that it can use the bare filename for `-blacklist` or `-encfile`.
Opaque-cut proofs already prepare their own RTLIL.

### `"yosys"` (default) — combinational

Orchestrates Yosys's own built-in equivalence-checking primitives directly
— the same `miter -equiv` / `sat -prove-asserts` recipe the Yosys manual's
own equivalence-checking chapter documents (built-in MiniSat SAT solver,
no external SAT-solver or `sby`/SymbiYosys dependency). Two subprocesses
run:

1. `yosys -s <script>` builds a miter circuit (`gold != gate` for some
   legal input assignment) and asks Yosys's SAT backend to prove or
   refute it.
2. **On a refutation, the counterexample is independently confirmed by
   simulation before it is ever reported.** `iverilog`/`vvp` (already a
   first-class dependency via `klt functional-verification`) compiles the
   two flattened netlists Yosys itself just proved diverge, drives the
   *exact* concrete input vector the solver reported, and confirms the
   divergence actually reproduces — `counterexample.confirmed_by_simulation`
   in the response. This is the epic's own "a counterexample is
   executable, never solver-output trusted uncritically" discipline.
   `klt sim`'s own simulation-invocation path (`sim.py`) is SPICE/analog
   (`ngspice -b` on a resistor/transistor-level netlist) and is not the
   right tool for a gate-level RTL vector — `iverilog`/`vvp` is the
   digital equivalent, reused here.

**Why plain Yosys, not SymbiYosys.** SymbiYosys's main value (orchestrating
multi-step *sequential* proofs) is exactly what this MVP's
combinational-only scope does not need — this engine runs the same recipe
SymbiYosys's own `mode bmc`/`mode prove` internally expand to for a
single-cycle proof, orchestrated directly rather than through `sby`.

### Assumptions and unknown values (`"yosys"` only, issue #11739)

Two request fields change **what is compared**. Both are off by default, both
are refused by `"yosys-sequential"` (exit `1`, naming the field), and the report
echoes each one only when the request turned it on, so a verdict that is
relative to one always says so (`--format text` prints it under `status`).

**The default comparison solves an unknown (`x`) that comes out of logic as
`0`.** The proof runs `sat` without `-enable_undef`, so an output computed as
`x` (an out-of-range select, `a ? 1'bx : 1'b0`, an undriven net read by a gate)
passes as `equivalent` against a constant `0` and is a `counterexample` against
a constant `1`. The exception is a whole output port that is a constant or
undriven, with no logic in between (`assign y = 1'bx;`, `1'bz`, an output
nothing drives), against a constant on the other side: the two are compared as
written, so it is a `counterexample` against `0` as well as `1`. An unknown bit
beside a signal on a bus (`{a, 1'bx}`, `{a, 1'bz}`) is solved as `0`.

#### `assume`: compare only the inputs that satisfy a condition

`"assume": "sel != 3"` proves the two sides equal **for every input assignment
on which the expression is `1`**, and says nothing about the others. A
`counterexample` reports inputs that satisfy it.

The value is a Verilog expression over **`gold`'s input ports** (by their
`gold` names, when `port_map` renames any), read with those ports' widths and
signedness, and it must be exactly 1 bit wide. It may use:

- input port names matching `[A-Za-z_][A-Za-z0-9_$]*`, including keywords.
  For a port declared as `\input `, write `"assume": "input"`.
- decimal literals, and `'b` / `'o` / `'d` / `'h` literals with or without a size
  and `s` (no `x`, `z` or `?` digits);
- `! ~ & | ^ ~& ~| ~^ ^~ && || == != < <= > >= << >> <<< >>> + - ?:`,
  parentheses and concatenation / replication `{}`.

**Bit and part selects (`a[0]`, `a[3:2]`) are refused.** The elaborated design
keeps a port only as a flat vector, so on `input [1:0][1:0] a` a select could
not tell the source's two-bit `a[1]` from bit 1. Mask or shift the whole port
instead: `(d & 3'b001) != 0` for bit 0 of a three-bit `d`.

Anything else is an application error (exit `1`, naming `request.assume`): a
name that is not a port of `gold`, a port that is not an input, a result that is
not 1 bit (`"sel"` on a two-bit `sel`; write `"sel != 0"`), a select,
unreadable syntax, or a value that is not a string
(including `null`). An assumption is never dropped. It cannot name internal
signals, outputs, or anything that depends on time.

**An assumption no input satisfies** (`"sel != sel"`) is never `"equivalent"`:
a proof over no inputs would succeed vacuously, so the run first asks the solver
for one satisfying input and otherwise reports `"inconclusive"` (exit `4`) with
the `assumption_unsatisfiable` diagnostic.

With `assume`, two short Yosys runs precede the proof (one reads `gold`'s ports,
one compiles the expression), each with the full `timeout_s`; a timeout in
either is `"inconclusive"` with `process_timeout`, and `artifacts.script_path`
then names that run's script. The generated module is kept as
`.klt/equiv/equiv_assume.v`.

#### `three_valued`: compare `x` as a value

`"three_valued": true` compares every output bit in three-valued logic
(`0`, `1`, `x`; `sat -enable_undef`):

| `gold` | `gate` | Result |
| --- | --- | --- |
| `x` | `0` or `1` | not equivalent |
| `0` or `1` | `x` | not equivalent |
| `x` | `x` | equal |

- **Inputs are constrained to `0` and `1`** (`sat -set-def-inputs`): an unknown
  only arises inside a design.
- **The designs are proven without logic optimization.** It would rewrite
  `v & ~v` to `0` although `v` can be `x`, so these runs elaborate with
  `proc -noopt` and build the miter without `-flatten`. `ignore_gold_x` does the
  same. Only the logic behind a memory's initial contents is folded, and the
  miter's own comparison of two constants.
- **Processes are read as simulation reads them** (`proc -ifx -norom`, also
  under `ignore_gold_x`): an `x` condition takes `else`, and an `x` selector
  reaches `default` even where the listed values cover every `0`/`1` pattern.
  So a `case` **without** a `default` is a latch here (it holds its value when
  the selector is `x`) and is refused as sequential (exit `1`), even though the
  default comparison accepts a complete one. Add a `default`.
- **`casex` is not modelled.** An `x` selector matches several of its arms and
  the first one wins, an order the lowering does not keep. A `casex` anywhere in
  either side's sources makes the run `"inconclusive"` with
  `casex_unsupported`, also under `ignore_gold_x`, even where the selector is
  never `x`.
- **A `casez` needs disjoint labels across arms.** For example, `2'b?0` and
  `2'b0?` both match `00`. Verilog takes the first arm, but Yosys can lose its
  priority even on fully defined inputs. The check accepts literal labels
  when at least one fixed binary bit distinguishes each pair in different
  arms. Overlapping labels or a nonliteral label give `"inconclusive"` with
  `casez_priority_unsupported`. Use ordered `if`/`else` for priority logic.
  An undriven net or a `z` connected to logic on either side also gives
  `casez_undriven_unsupported`, because `casez` treats `z` as a wildcard
  in the selector. Both checks also apply under `ignore_gold_x`.
- **Memory reads** are modelled only where the address cannot be `x` or out of
  range: each address bit is wired to an input or a constant, and every value
  of those bits is inside the memory. Any other read (a computed address, a
  memory shallower than its address) makes the run `"inconclusive"` with the
  `memory_read_unsupported` diagnostic, also under `ignore_gold_x`, on either
  side, and whether or not an `assume` excludes the bad addresses. This also
  covers unpacked arrays that Yosys turns into individual registers, such as
  a `wire r [0:1]` driven by continuous assignments. Yosys can discard the
  high bits of `r[i]` or fold `r[1'bx]` to element zero. The check accepts a
  defined, nonnegative literal index such as `r[1]`. It declines a dynamic
  read or a scalarized array whose name has a more complex subscript in
  either source, even when an input assumption puts the index in range.
- A **signed index** with its top bit set is negative, which the elaborated
  address no longer shows. Where either side's sources hold a value that may be
  signed and narrower than an `integer` (a `signed` declaration, `$signed`, a
  `'s` literal, any size or type cast, or a word of a `signed` memory used in
  an index), the top address bit of every memory read must also be a constant
  `0`, or the run is `memory_read_unsupported`. This is judged for the sources
  as a whole, not for each index.
- **Two-state types are not modelled.** A `bit`, `byte`, `shortint`, `int`,
  `longint` or two-state `enum` turns `x` into `0` in simulation, and the
  lowered design keeps the `x`. One anywhere in a side's SystemVerilog sources
  (a variable, a port, a cast, a `for (int i ...)` loop) makes the run
  `"inconclusive"` with `two_state_unsupported`, also under `ignore_gold_x`.
  Use `logic` or `integer`. A `parameter`/`localparam` of such a type is
  accepted only where its value is certainly defined: every name in the
  declaration is set to a single integer literal without `x` or `z`
  (`parameter int W = 8`), and nothing on that side can override it. A computed
  value (`C[2]`, `W * 2`) is refused, and so is every such constant on a side
  with a `defparam` or a `#` outside a module header (a parameterized
  instance; a delay reads the same).
- **The sources are parsed once more** (one Yosys run per side) to find the
  above. If one of these runs exceeds `timeout_s`, the run is `"inconclusive"`
  with `process_timeout`. Their time is part of `elapsed_s`.
- **Writes through a bit index** (`y[i] = d` in a process, `i` not constant) are
  likewise modelled only where `i` is wired to inputs or constants. Otherwise
  (a computed or conditionally executed index) the run is `"inconclusive"` with
  `variable_write_unsupported`, because simulation writes nothing through an
  `x` index and the proof's model does not.
- **Tri-state logic is not modelled.** A `z` that passes through anything on its
  way to an output (`a ? 1'bz : 1'b0`, `bufif0`, a gate reading a `z`) makes the
  run `"inconclusive"` with the `tristate_unsupported` diagnostic, whether or
  not an `assume` excludes the inputs that select it. The model checks run
  before counterexample replay. If a check rejects the lowered netlists,
  the report has `"counterexample": null`.
- **Some gate primitives can become plain wires**, which keep a `z` that the
  gate would turn into `x`: `buf`, `bufif0`/`bufif1`, and `and`/`or`/`xor` with
  one input. Where either side's sources hold one and either side has a literal
  `z` or an undriven net, the run is `"inconclusive"` with
  `tristate_unsupported`.
- **A `z` wired straight to an output** differs from `0`, `1` and `x` when the
  whole port is a constant on both sides. Beside a signal on a bus (`{a, 1'bz}`)
  the solver reads it as `0`, so a run that would be `"equivalent"` while only
  one side has a literal `z` on that bit is `"inconclusive"` with
  `tristate_unsupported`. The same `z` on both sides is equal.
- The comparison is **symmetric**: an `x` in `gold` is not a don't-care, unless
  [`ignore_gold_x`](#dont-care-x-on-the-gold-side-requestignore_gold_x-issue-11742)
  is also set, whose gold-side mask then applies.
- An **undriven** bit is `x` (Icarus reads it as `z`). A `z` written as such
  (`1'bz`) is **not**: see above.
- A net with **conflicting drivers** is not modelled as `x`: Yosys merges the
  drivers before the proof, in either mode.
- The proof uses Yosys's model of how `x` propagates, and each counterexample is
  still replayed. Where the two models differ, so the replay does not reproduce
  it, the status is `"inconclusive"`. A two-state replay (`sim_backend:
  "verilator"`) reads `x` as `0`, so it cannot confirm an `x` difference, and
  `"both"` reports the backends' disagreement: use `"iverilog"` (the default).

#### Combining the fields

`assume` restricts the inputs of any comparison: the default one,
`three_valued`, or `ignore_gold_x` (#11742), which keeps its own miter and
undefined-value modelling under it. `gold_x_outputs` is **not** narrowed by
the assumption: it lists the outputs that can be `x` for any input, so it may
name one the assumed proof never masked.

None of these fields gets a proof past a declared blackbox instance: the
[opaque-instance check](#opaque-instances-issues-9652-10887-10911) ends the run
`"inconclusive"` before any proof is built. An `assume` on such a run is still
checked against `gold`'s ports, so one that cannot be applied is exit `1`.

For `gold` = `sel == 3 ? 1'b0 : d[sel]` and
`gate` = `d[sel]` over a three-bit `d`, the pair is a `counterexample` at
`sel == 3` under `three_valued`, and `equivalent` once `"assume": "sel != 3"`
is added.

### `"yosys-sequential"` — register-correspondence sequential

Orchestrates Yosys's own `equiv_make`/`equiv_simple`/`equiv_induct`/
`equiv_status` command family — **not** SymbiYosys (`sby`): as of the
pinned `v0.67` this repo's CI installs (`scripts/install-symbiyosys.sh`,
#1312), `sby` implements only `bmc`/`prove`/`cover`/`live`/`prep` modes —
there is no `sby mode equiv`. The `equiv_make`/`equiv_induct` family are
plain built-in Yosys passes, invoked directly via `yosys -s <script>`, the
same "orchestrate Yosys's own primitives directly" choice the `"yosys"`
engine already made for `miter`/`sat`. Two stages:

1. **Stage 1 (first by default).** `equiv_make` pairs corresponding gold/gate
   wires by name; `clk2fflogic` lowers every clocked flip-flop to Yosys's
   formal-verification `$ff` model (uniform single-/multi-clock,
   sync-/async-reset handling); `equiv_simple` resolves what it can with
   plain per-cell SAT; `equiv_induct` resolves the rest by temporal
   induction over the design's own state elements
   (`request.induction_depth` cycles, default `4`); `equiv_status` reports
   the tally. When all cells are proven, an `opaque_cut` also requires the
   register-transition check below, and an FSM map requires its reset base
   case. Once the applicable checks pass, the status is `"equivalent"`.
2. **Stage 2 (only when stage 1 leaves cells unproven).** Register
   correspondence via induction is a *proof* technique, not a
   counterexample-*finding* one — an "unproven" cell honestly means "could
   not decide," not "these differ." Stage 2 rebuilds the same pairing with
   `equiv_make -make_assert` and runs a bounded
   `sat -seq <induction_depth> -set-init-zero` search for a violating trace.
   After stage 1 blacklists an internal wire, stage 2 compares the gold and
   gate output ports directly. Otherwise it uses `-prove-asserts` on the
   original pairing. `-set-init-zero` sets registers without explicit
   initial values to zero on both sides. Without it, an
   *unconstrained* free initial state diverges trivially regardless of
   whether the designs actually differ once reachable from reset (a known
   formal-verification pitfall, `docs/design/sequential-equivalence-survey.md`
   §3.5). A violation found within the bound is a **real, demonstrated**
   counterexample; finding none is `status: "inconclusive"` (a bounded,
   all-zero-start search finding nothing does not establish the general,
   unbounded claim induction itself could not prove) — **never** silently
   upgraded to `"equivalent"`.

**Trying the transition proof first.** Set `"transition_first": true` in
a sequential request when you expect the registers to correspond, for
example after buffering an enable net. The engine runs the register-transition
check after input preparation and before stage 1. A proof skips both numbered
stages. An FSM encoding map still requires its reset base case. Every other
transition outcome continues to stage 1, then to stage 2 if cells remain
unproven. The engine uses the first check's result throughout the attempt,
including for an opaque cut. Each proof stage keeps its own timeout budget.

**Starting stage 2 from a reset (`request.reset`, issue #11563).** The zero
start is not where a design with a reset is used from, and the replay,
which starts from `x`, cannot show a divergence that only the zero state
has: the search has no reason to assert a reset the zero state makes
unnecessary, so its trace may never clock one, every register stays `x`
in the replay, and a real change ends `"inconclusive"` with
`counterexample_not_reproduced`. A request that names the reset -- the
input port and the level that asserts it -- starts the search from that
reset's state instead. Stage 2 holds the input at its active level for
three steps while every input port that clocks a register is driven `0`,
`1`, `0` (one rising and one falling edge, so a synchronous or
asynchronous reset on either edge has taken effect), leaves those steps'
assertions out (`-prove-skip 3`) and proves the `induction_depth` steps
after them. The trace it reports begins with the same three cycles, shown
as `counterexample.reset_cycles: 3`, and the replay reaches the reset
state through the design's own reset logic: no register is ever forced to
a value neither the request nor the design gives it. A register the reset
does not define is `0` in the search and `x` in the replay, so a
divergence that depends on one is still not reproduced. The verdict rule
is unchanged: a divergence is `counterexample` only when the replay
reproduces it, and a search from the reset state that finds nothing is
`inconclusive` (`unproven_by_induction`, naming the start). A map-based
run's trace is still never `counterexample` (see "FSM encoding map"). A
name that is not a one-bit `input` port of the flattened `gold` module is
exit `1` naming `request.reset.input`, checked as soon as stage 1 has
written that netlist (live or resumed). A transition-first proof checks
the same port in the analyzed gold module before it can skip stage 1.

**Register-transition check (issue #8185).** Stage
1's correspondence is only as good as the wire *names*: a mapping step that
renumbers instances leaves the registers under different auto-generated
names (`xycontroller._34_` vs `xycontroller._50_` for the same flop), so
`equiv_make` never pairs them, the cut-point refinement blacklists the true
register pairs along with the false ones, and an equivalent pair ends
`"inconclusive"`. By default, when stage 1 times out or has unproven cells
(live or resumed), the engine tries to prove the pair from its
**transition relation** (`src/klayout_tools/equiv_transition*.py`):

1. *Analyze.* The same preparation as stage 1, then `simplemap` (every
   flop a one-bit `$_DFF*`/`$_SDFF*`/`$_ALDFF*` cell, every latch a one-bit
   `$_DLATCH*` cell), `check -assert` (no combinational loop, conflicting
   driver or used-but-undriven wire) and a Yosys JSON export, in which an
   alias is literally a shared bit id. Latches are then rewritten in that
   export (see "Latches in the register-transition check" below).
2. *Map.* Two registers correspond when a **stable** public name -- one with
   no auto-generated `_<n>_` hierarchy component -- aliases both Q nets, or
   when `request.register_map` states the pair ("Stating the register map"
   below).
   When the exact names leave no usable map, the map is built once more with
   every `/` of a name read as `.` (issue #11218): a flattened gate netlist
   from a P&R tool commonly spells the register `u_c/q` where this engine's
   own flattening of the gold writes `u_c.q`, and the two never paired. That
   reading is used only when it yields a total map, the
   auto-generated-component rule judges the read name (`u_c/_34_/q`
   identifies nothing), and a side holding both `a/b` and `a.b` as two
   registers is never paired through it unless the two prove duplicates
   (below) -- reading them alike joins the two, the map is ambiguous, and the
   exact names' own `unsupported` reason stands.
   `transition_check.hierarchy_separator_normalised` records when it was
   applied. **Limit:** the reading is the register map's alone. It does not
   change stage 1's `equiv_make` matching (which is why such a run reaches
   this check at all) or top-level port names: a netlist whose *ports* are
   spelled with `/` still fails the identical-interface requirement.

   The map must be total and the primary interfaces identical. Each pair
   must have the same input ports and compatible `init` values. Its two
   flip-flops normally have the same type, with inverted storage described
   below. The map is one-to-one unless one stable name covers several
   flip-flops on a side only (issue #11227): synthesis -- and the
   preparation's own `opt -noff` -- merges flip-flops whose inputs are
   visibly identical and leaves `assign b = a`, so the RTL has `a` and `b`
   where the netlist has one flip-flop under both names. Such a group is
   not paired as it stands (a plain N-to-1 map would prove two independent
   toggles against one flip-flop).

   A join is never judged on the merged design. `opt -noff` has by then
   merged registers that can start apart, so as soon as the map needs a join
   the check analyzes both sides a second time without that pass
   (`equiv_seq_transition_stored.ys`, `.log` and
   `equiv_seq_transition_stored_design.json`; with `opaque_cut`, from
   `equiv_opaque_cut_ready_<side>_stored_<digest>.il`), and maps, proves,
   startup-checks and compares the registers as each design stores them. The
   reported flip-flop counts are those. A common pre-elaborated design
   (`fsm_encoding`) no longer holds them, so nothing is joined there and the
   check is `unsupported`. Before a group counts as one state bit the
   check proves its members duplicates: a circuit of that side alone, every
   flip-flop removed and every state bit a free input of its own, asserts
   each member's input ports equal to the first member's, and one `sat`
   run per side settles every such group at once (a found model names the
   members that differ; those are given up and the rest asked again). The
   map is then tried again with the joined groups, since a duplicated
   pipeline stage is provable only once the stage before it is one state
   bit. Groups are looked for under the exact names first and, when those
   join nothing, with `/` read as `.`, so a flattened netlist's `u_c/a` and
   `u_c/b` on one flip-flop can join gold's `u_c.a` and `u_c.b`.

   The check also verifies that one bit can represent the group's allowed
   initial states. Members with the same declared `init` of 0 or 1 start
   equal. Without a defined initial value, at most one member's Q may feed
   a primary output or a cell input. The shared bit can then take that
   member's initial value. This structural test includes clocks, enables
   and resets and works even if a clock never runs. For example, when
   `p = a` and `q = b`, independent uninitialized registers can expose
   `(p, q) = (1, 0)` before the first edge. One register driving both ports
   cannot reproduce that trace, so the transition check falls back. It also
   falls back when separate reads would be harmless but this test cannot
   establish that.

   A join also has to stay two-valued. A register that starts at 0 can
   load `x` on a later edge, a state the induction below never visits. So a
   map made on the stored registers adds one assertion per pair and
   flip-flop input that the input is not `x` for any defined state and
   input. A model breaking one is `not_proven`, and the `reason` names the
   inputs, including for a don't-care `x` that would be harmless. Bit
   lowering resolves an asynchronous reset to `x` as 0 or 1, so the stored
   analysis also reads the reset values before it (its `_unmapped.json`
   export) and is `unsupported` if one holds `x` or `z`. This comparison
   first shares identical combinational cells across the two sides
   (`opt_merge`, assertions excepted), since no `opt -noff` has.
   **Registers stored inverted (issue #12065).** A library with only
   reset-to-0 flip-flops holds a bit that resets to 1 complemented: an
   inverter on D, another on Q (`dfflibmap` does this). The RTL name then sits
   on the second inverter's output or nowhere at all, so no name identifies
   the flip-flop. Two things cover it:

   - A pair may differ in its reset value alone (`$_DFF_PN1_` against
     `$_DFF_PN0_`), any declared `init` values then being complements. It is
     compared as one bit stored inverted: gate's Q is the complement of the
     shared input and gate's D is compared with the complement of gold's.
   - Flip-flops the names leave over are paired by random simulation, when
     each side leaves over as many and at least one has a reset value. Those
     of one shape start as one class holding one value relative to reset,
     which also fixes each pair's polarity; a class splits when its members
     compute different next values or control inputs under that assumption.
     The pairs are used only when every class ends with exactly one flip-flop
     per side. The export is lowered to gates for this
     (`equiv_seq_transition_pairing.ys`, `.log` and
     `equiv_seq_transition_pairing_design.json`), charged to the check's
     budget. No duplicate proof may still be pending.

   Both are hints, like a name: step 3 asserts every output and flip-flop
   input, so a wrong pairing fails to prove. **Limit:** registers that no
   random vector tells apart, such as two flags whose next values depend on
   different rarely-true wide comparisons, stay unpaired and the map is
   `incomplete`. The reason names inverted storage as a possible cause when
   the unpaired reset values show it. Resetting such registers to 0 in the
   RTL, where the reset value is not observable, avoids the inversion.

3. *Prove.* Every flip-flop (and every latch's stored value) is removed,
   each pair's Q becomes one shared module *input*, and every primary output
   bit and every flip-flop or latch input bit (D, C, R, E, ...) of each pair
   becomes a case-equality assertion.
   One `sat -set-def-inputs -prove-asserts` run then proves them equal for
   *every* state and input, or, when that runs out of time, several runs over
   parts of the circuit do ("Proving in groups" below). Matching types turn
   equal inputs into equal next states, so by induction the designs are
   equivalent from every corresponding initial state -- the claim stage 1
   makes, without the names.
   For an inverted pair the proof preserves `gate Q == not gold Q`.
   Corresponding initial states are complementary, and opposite reset
   values establish this relation after reset.
   The startup check covers the base case for each joined group. Equal
   inputs preserve the equality of initialized members. For an uninitialized
   group, substituting the shared value for unread Qs preserves every output
   and every cell input from the start.

**Proving in groups (issue #12078).** One query over every compared bit
reports nothing when a single cone is too hard, so it is only the first
attempt. A *bit* here is one primary output bit, or one register pair with
all its flip-flop input assertions.

- **The first query** asks about the whole circuit. It gets the whole
  remaining budget when nothing could be told apart by asking in parts (a
  single bit, or every comparison a net against itself or between two nets
  no logic drives), and half of it otherwise, as both its process timeout and
  its `sat -timeout`.
- **If it runs out of time** (killed, or the solver's own `-timeout`), the
  bits are asked again in groups. Those needing no search go first, together;
  the others are ordered by the depth of their logic and then by bit position,
  and split into groups of at most half of them and at most 256 bits. Each
  group's circuit holds only its assertions and the logic driving them.
- **Sharing the budget.** Each query gets an equal share of what is left with
  the groups still queued (a group that can still be halved gets at most half),
  and at least a second while that much is left. A group that runs out of time
  is halved and queued behind the others, down to a single bit.
- **What counts.** A bit is proven only by a successful query that asserted
  all of its comparisons; a killed, failed or never started query proves
  nothing. The check is `proven` only when every bit is. A model found by any
  query ends the search with `not_proven`, whatever else timed out. A Yosys
  error on the first query ends the check; on a group it leaves that group
  unproven and the others are still asked.

Each group writes `equiv_seq_transition_group_<n>.json`, `.ys` and `.log`
(`<n>` from 1) beside the first query's artifacts, which remain the ones
`artifacts.transition_*` name.

A register mapping inferred from names or simulation must pass the SAT
proof. A joined group requires its own duplicate proof, which quantifies
over the members' states independently. Together these proofs establish
equivalence of the original designs.

##### Latches in the register-transition check (issue #12095)

Two level-sensitive latch primitives are modelled, both without set or reset:
`$_DLATCH_P_` (open while its enable is high) and `$_DLATCH_N_` (open while it
is low). They are what an inferred latch lowers to, and what a `dlxtp` /
`dlxtn` style library latch flattens to. Each one is rewritten into two parts:

- a **stored value**, which is the latch's own Q net. It keeps its names and
  `init` value, is paired like a register, and becomes a shared module input
  like a flip-flop's Q;
- a **next value**, `enable ? D : stored`, which becomes the latch's output.
  Every cell, other latch, flip-flop data, clock or reset pin and primary
  output that read Q reads this instead.

Logic is therefore compared with the latch transparent wherever it is open, a
gated clock `clk & en_l` included, and not on the stored value alone. Each
pair asserts its `D` and `E` equal, where `E` is the active-high condition
under which the latch is open. An active-low latch gets an inverter on its
enable, so both polarities are listed as type `$_DLATCH_` in `register_types`
and `mapping`, and an RTL `if (!clk)` latch pairs with an active-high library
latch driven through an inverter.

**Why that is sound.** A latch's next stored value is the output it has now.
When every pair's `D` and `E` are equal for every stored value, flip-flop
state and input, both sides compute equal latch outputs in every state, and so
equal nets, equal flip-flop inputs and equal next stored values: the induction
of step 3 carries over from equal initial states. As everywhere in `klt
equiv`, the claim is untimed. It says nothing about glitches, a race between
`D` and the closing edge, or pulse widths.

**Loops through a latch.** That argument needs each latch output to be a
function of state and inputs. A combinational path from a latch output back to
its own `D` or enable (`if (en) q = ~q;`) gives no such function, and a solver
handed a circuit that cannot be satisfied would report every assertion proven.
So a combinational loop left after the rewrite makes the pair `unsupported`,
naming the latch. The test is structural: it also refuses loops that are never
open all the way round, such as two latches of opposite phases feeding each
other.

**What stays unmodelled.** A latch with a set or reset (`$_DLATCH_PP0_`,
`$_DLATCHSR_*`), which includes what Yosys infers from a constant branch such
as `if (!rst_n) q = 0; else if (en) q = d;`, and an `$_SR_*` latch are
`unsupported`. The other rules for flip-flops apply to latches as well: a
latch needs a stable name on its Q net or a `request.register_map` entry (or
the map is incomplete) and the same `init` value on both sides, and a latch on one side under the name of a
flip-flop on the other is a type mismatch. Latches take part in the duplicate
joins of step 2, but a group of latches without a shared `init` value of 0 or 1
is not joined. The simulation pairing for inverted storage (issue #12065) never
guesses a latch: it pairs nothing while one is left over. Flip-flops beside
named latches are still paired that way, but the simulation reads a latch's
output as its stored value, so it can miss a pair whose next values agree only
because the latch is open. Such a miss leaves the map incomplete and proves
nothing. A re-encoded state register held in latches is not re-encoded by the
check ("A re-encoded state machine with generated names" below).

A `proven` transition check establishes equivalence for a cut. For a mapped
run the reset base case must also pass. A model that violates a comparison
names the differing bits in `violations`. If stage 1 left unproven cells,
that model, an unsupported register map, a timeout or a Yosys error leads
to the stage-2 counterexample search. If stage 1 timed out, or if it
discharged every cell for an `opaque_cut`, the run ends at the transition
check. A check that cannot prove the pair then yields `"inconclusive"`.
Set/reset latches, loops through a latch, memories and formal cells make a
pair unsupported rather than proven. Here "memories" means a memory cell still
present after the lowering described under "Scope" (such a pair normally
fails earlier, in stage 1's `equiv_make`). Of what lowering produces,
flip-flops and latches are mapped as registers, and read logic has no state
to map. The proof is two-valued like the
rest of `klt equiv`, except that `x` constants are modelled, so two sides
that resolve an `x` differently do not prove. A join, or a one-to-one map
made on the stored registers, additionally requires that no register can load
`x` (step 2).

A genuine stage-2 counterexample is independently confirmed by simulation
exactly as the combinational engine's own counterexample is (see above),
generalised to multi-cycle: the confirmation testbench replays the *entire*
captured cycle-by-cycle input sequence (not a single vector) through the
same flattened gold/gate netlist via `iverilog`/`vvp`, and checks the
solver-reported divergence reproduces *somewhere* in the replayed trace —
not necessarily at the identical cycle index, since a real Verilog
simulation's registers start at `x` (undefined), unlike `-set-init-zero`'s
SAT-side assumption, so the first cycle or two can legitimately disagree on
settling details even for a fully accurate replay.

**Drive order (issue #10948).** Each replayed step drives its inputs in
two phases, a delay apart: the clock inputs first, then every other input,
and only then are the outputs displayed. The solver's `clk2fflogic` model
holds at step *t* the state that the clock edge from step *t − 1* to *t*
produced from the *data of step t − 1*, so an edge has to fire while the
other inputs still hold the preceding step's values; once the registers
hold defined values, the replayed cycles are the solver's own. A clock is
an input port that a flip-flop of the flattened netlist is sensitive to an
edge of. An asynchronous set, reset or load is driven after the edge with
the data, which is where the solver's model has it act: at once in its own
step, and as the value in place of data at an edge that follows a step in
which it was asserted. Each clock starts at the level its first replayed
step holds, so that step is no edge: the solver's model has a first-step
edge load nothing, since every register starts at zero. Driving a step's
clock and data in one time step, as the replay used to, let the edge load
either step's data, by the simulator's ordering of the register's `always`
block against the logic feeding it: a genuine counterexample then did not
reproduce (`inconclusive`, `counterexample_not_reproduced`), or under
`sim_backend: "both"` the two backends disagreed. A register clocked by an
internal net (a gated clock) names no input port, so such a design is still
replayed in a single phase.

**`request.induction_depth`** (integer, default `4`, must be positive) —
overrides both stage 1's `equiv_induct -seq` depth and stage 2's `sat -seq`
bound. `4` matches `equiv_induct`'s own Yosys-internal default. Under
`request.reset` stage 2's bound is three steps longer than this, for the
reset's own cycles, which are not searched.

#### Stating the register map (`request.register_map`, issue #12115)

A flat standard-cell mapping can leave no stable RTL name on most state nets,
so the register-transition check has no names to pair by. Where simulation
cannot pair the flip-flops either ("Registers stored inverted" above; it needs
a reset value), it ends `unsupported` with an `incomplete register map`. State
the pairs instead, as
`{gate flip-flop: gold flip-flop}` (`port_map`'s direction):

```json
{
  "engine": "yosys-sequential",
  "gold": {"sources": ["ctrl.v"], "top": "ctrl"},
  "gate": {"sources": ["ctrl_synth.v"], "top": "ctrl", "liberty": "cells.lib"},
  "register_map": {"_20_": "state[1]", "_21_": "state[0]", "_22_": "busy"}
}
```

**Identifiers.** Each side of an entry names one flip-flop of that side, by
either:

- its cell's **instance name**, as the netlist spells it (`_20_`), with
  hierarchy joined by the side's `flatten_separator` (`u_core._20_`), when
  that instance holds exactly one flip-flop. This works for a `QN`-only cell
  too; or
- a **net on its Q**: `name[index]`, or `name` for a one-bit net. `index`
  counts from the least significant end starting at 0, whatever range the
  net declares, as `transition_check.mapping[].names` spells it. An inverted
  copy of Q, such as the net on a `QN` pin, is another net and names no
  flip-flop.

A latch (issue #12095) is named and stated like a flip-flop. Simulation never
guesses one, so a latch that no name pairs needs an entry.

Yosys drops a netlist's own `_<n>_` net names while preparing it, so use the
instance name for those. When the map is incomplete and either a flip-flop has
no stable name or the request gave a `register_map`, `transition_check.reason`
lists the flip-flops still unpaired on each side under names the field accepts
(the first 32 of each). The preparation also merges flip-flops whose inputs are
identical: the one merged away keeps its net names (`_20_.IQ`) but not its
instance name.

A listed gate flip-flop is paired as the map says and no longer by its own
names, so the map also corrects a name that points at the wrong register.
Every other flip-flop is still paired by name, so list only what the names
leave over. Flip-flops that neither a name nor the map pairs are then tried by
simulation, as above. In `transition_check.mapping`, `names` are gold's and a
listed gate flip-flop appears under its own name in `gate`.

**Polarity.** A pair holds the same value: the gate flip-flop's stored state,
which is the liberty `ff`'s first state variable (`IQ`), equals the gold bit.
It is not the value on a `QN` pin. The exception is the inverted storage
described above (issue #12065): two flip-flop types that differ in reset value
alone, with complementary `init` values, are compared as one bit stored
inverted, and the pair is listed in `complemented_registers`. Storage inverted
without a reset value cannot be stated: it is refused for a differing `init`,
or its proof fails.

**Inactive asynchronous controls.** A mapped `$_DFFSR_*` flip-flop can
match a single-control flip-flop on the other side when its set or reset pin
has a defined, permanently inactive value. The check follows literals from
tie cells and RTL through supported one-bit gates. Dropping set leaves a
reset to 0. Dropping reset leaves a set to 1. The SAT proof compares when the
remaining control asserts, even if an inverter changes its active level.
The same rule applies to complemented storage.

**The map is a hint, not evidence.** `"equivalent"` still needs a total map,
compatible effective flip-flop types, ports and `init` on each pair, and the
successful SAT proof over every primary output and flip-flop input. A wrong
entry therefore cannot prove anything false; it reads `not_proven`, and stage 2 decides as
usual. An entry naming no flip-flop, or more than one, makes the check
`unsupported` and names the entry. Two gate flip-flops stated as one gold
register pair only if they prove duplicates, as two same-named ones do.
A malformed field is exit `1`. The `"yosys"` engine ignores it.

##### A re-encoded state machine with generated names (issue #12355)

A one-hot state register has more bits than the RTL's, so no one-to-one
statement describes it, and a netlist with generated names has no `state` net
for the [encoding map](#fsm-encoding-map-requestfsm_encoding-10176) alone to
apply to. Give **both** fields:

```json
{
  "engine": "yosys-sequential",
  "gold": {"sources": ["ctrl.v"], "top": "ctrl"},
  "gate": {"sources": ["ctrl_synth.v"], "top": "ctrl", "liberty": "cells.lib"},
  "fsm_encoding": "ctrl_fsm.enc",
  "register_map": {
    "_20_": "state[0]", "_21_": "state[1]", "_22_": "state[2]", "_23_": "busy"
  }
}
```

**The state-bit statement.** With `fsm_encoding`, a `register_map` value
`<signal>[<bit>]` naming a state machine the map lists is a bit of that
register **as the map encodes it**, not as the RTL declares it: `<bit>`
counts from the least significant end of the map's *gate* pattern, its
rightmost character being bit 0. Under

```
.fsm ctrl state
.map 00 --1
.map 10 -1-
.map 01 1--
```

`state[0]` is the flip-flop that is set in RTL state `00`, `state[1]` in `10`
and `state[2]` in `01`; `state` has three encoded bits although the RTL
declares two. State every encoded bit, and pair the other registers as
before. A netlist that does keep its `state` nets needs no entry for them:
their `state[<bit>]` names pair.

**What the check does.** It re-encodes gold's state register: one flip-flop
per encoded bit, gold's logic reading the RTL's code decoded from them, and
each next value the encoding of gold's next state. These are then paired and
compared like any other register. Two conditions are added to the SAT proof:

- the shared state is one that **exactly one** `.map` row matches. A zero-hot
  or two-hot value stands for no RTL state and is not assumed to be one;
- every state bit's next value is defined, which fails when gold's next
  state is one the map does not list.

So the induction preserves "gate holds a listed code and gold holds the state
it decodes to", and a netlist that can leave the listed codes is
`not_proven`. A wildcard bit of a gate pattern is encoded as `0`, as Yosys's
own encoder does. The proven pairs are then spelled as names for the
[reset base case](#fsm-encoding-map-requestfsm_encoding-10176), which runs
its faithfulness proof and start proof over exactly those pairs
(`reset_check`), on an asynchronous or a synchronous reset. A verdict needs
both; neither is skipped. The attempt directory keeps the two designs:
`equiv_seq_transition_recoded.json` (gold re-encoded) and
`equiv_seq_transition_named.json` (the pairs as names).

The check is `unsupported`, with a reason naming the register or flip-flops,
when a listed state register cannot be re-encoded (its width is not the
map's; its bits are not one flip-flop each, on one clock and reset; it is a
top-level port; its reset or initial value has no code; the map lists one RTL
code twice, uses a wildcard in an RTL code, or gives a state a gate code
another row also matches) and when the statement is incomplete or names a
flip-flop that does not exist. A signal of the map that is no register of the
flattened gold is left alone, so a state machine in a submodule still needs
the map rewritten to the flattened name. A request giving only one of the two
fields behaves as it does without this.

Yosys 0.67's `equiv_make -encfile` crashes on a mapped signal that only one
side has a net for. A request giving both fields therefore passes stage 1 and
stage 2 only the entries both sides have (the file
`equiv_seq_fsm_encoding_paired-*.enc` in the attempt directory). A request
with `fsm_encoding` alone on such a netlist still fails in Yosys (exit `1`).

#### Latches: a clock gate built from a mapped latch (issue #10870)

[`klt synthesize`'s `latch_map`](synthesize.md#latch_map-map-inferred-latches-onto-a-library-cell)
maps an inferred latch onto a library cell, but `latches: 0` says the latch
was mapped, never that it was mapped correctly. That check is this engine's,
and it needs no engine change: stage 1 is not limited to flip-flops.
`clk2fflogic` gives a latch the same kind of model it gives a flip-flop —
`$ff` cells that sample the data, the output and the enable, and a `$mux`
that takes the sampled data while the enable is at its transparent level and
the held output otherwise. The liberty cell arrives as the same
`$_DLATCH_*_` primitive the RTL's `$dlatch` lowers to, because the liberty's
`function` and `latch` groups are read as logic, so both sides get the same
model and `equiv_induct` proves the latch output, the gated clock and the
register behind it equal in every step.

**Recipe.** Synthesize with `latch_map`, pinning `run_id` so the netlist
path is stable (a `run_id` is single-use: to synthesize again, pick a new one
and update the `gate` path below):

```json
{
  "sources": ["clk_gate.v"],
  "hdl_toplevel": "clk_gate",
  "pdk": {"cell_library": "sky130_fd_sc_hd"},
  "latch_map": {
    "negative": {"cell": "sky130_fd_sc_hd__dlxtn_1", "enable": "GATE_N", "data": "D", "q": "Q"}
  },
  "run_id": "clk_gate-v1"
}
```

Then prove the netlist against the RTL with this engine and a top-level
`pdk` selector, which supplies the liberty the gate netlist needs to
elaborate (see "Resolving a side's liberty from the PDK" below):

```json
{
  "gold": {"sources": ["clk_gate.v"], "top": "clk_gate"},
  "gate": {"sources": [".klt/synthesize/clk_gate-v1/clk_gate_synth.v"], "top": "clk_gate"},
  "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
  "engine": "yosys-sequential"
}
```

Name the `cell_library` the synthesis used, so the cells in the netlist are
the cells the proof reads; omit `corner` for the library's nominal one.
`klt synthesize --verify-equivalence --equiv-engine yosys-sequential`
([`synthesize.md`](synthesize.md#equivalence-gate)) runs the same proof in
one command — `gold` is the RTL just synthesized, `gate` the netlist just
written with the synthesis's own liberty — and the verdict is
`equivalence.status` in the synthesis report. Without `--equiv-engine` the
gate uses the combinational engine and fails on the design's latch and
flip-flop.

**Worked example.** A transparent-low latch plus an AND — the usual
behavioural clock gate — driving one register from the gated clock, which is
itself a port:

```verilog
module clk_gate (input clk, input en, input d, output gclk, output reg q);
  reg en_l;
  always @* if (!clk) en_l = en;
  assign gclk = clk & en_l;
  always @(posedge gclk) q <= d;
endmodule
```

Synthesized with the request above, the netlist is one
`sky130_fd_sc_hd__and2_1`, one `sky130_fd_sc_hd__dlxtn_1` and one
`sky130_fd_sc_hd__dfxtp_1`, and keeps the RTL wire names `en_l`, `gclk` and
`q`. Proved with the request above:

```console
$ klt equiv equiv.json --format json
{
  "schema_version": 1,
  "engine": "yosys-sequential",
  "engine_version": "0.67+post",
  "status": "equivalent",
  "induction_depth": 4,
  "transition_check": null,
  ...
}
```

Stage 1 decides it: `equiv_make` pairs `en_l`, `gclk` and `q`,
`equiv_simple` proves none of the three (each depends on state), and
`equiv_induct -seq 4` proves all three. Stage 2 and the register-transition
check never run (`transition_check: null`). The same request on an edited
copy of that netlist gives the statuses below (measured on Yosys
`0.67+post` and Icarus Verilog 13.0). The first six rows are also the
`clock_gate_equiv` tests in `tests/test_synthesize_latch_map.py`, which
require `equivalent` for the matched design and only "not `equivalent`" for
the five edits; the last row has no test:

| Gate-side change | Status |
| --- | --- |
| as synthesized | `equivalent` |
| `dlxtn_1` replaced by the active-high `dlxtp_1` (`GATE_N` wired to `GATE`): transparent while `clk` is high | `counterexample` |
| `and2_1` replaced by `or2_1` | `counterexample` |
| latch bypassed: the AND's `.B` wired to `en` instead of `en_l` | `counterexample` |
| latch data replaced: its `.D` wired to `d` instead of `en` | `counterexample` |
| register input replaced: the `dfxtp_1`'s `.D` wired to `en` instead of `d` | `inconclusive` |
| latch net `en_l` renamed by hand | `equivalent` |

**Transparent phase, hold phase and enable polarity.** `always @* if (!clk)
en_l = en;` infers a latch whose enable is active low. It is **transparent
while `clk` is low** (`en_l` follows `en`) and **holds while `clk` is high**
(`en_l` keeps the value it had when `clk` rose). The gated clock `clk &
en_l` is low for the whole transparent phase, so nothing downstream sees
`en` change, and carries the latched enable for the high phase: the register
behind it takes one rising edge per `clk` rising edge at which the latched
enable is high. In the model the transparent phase is the `$mux` select and the
hold phase its other input, so both are proved, along with what the register
captures on the gated clock's edge. The `latch_map` entry must have the
polarity the RTL inferred — `negative` for `if (!clk)`, here
`sky130_fd_sc_hd__dlxtn_1` (liberty `enable : "!GATE_N"`) — and the proof
checks that phase rather than the cell's name. The unmapped netlist (no
`latch_map`: before Yosys 0.69 the latch stays a behavioural `always` block,
which the proof lowers to `$_DLATCH_N_`, and from 0.69
[`dfflibmap` maps it itself](synthesize.md#latch_map-map-inferred-latches-onto-a-library-cell))
and the same RTL mapped onto `dlxtp_1` with `invert_enable: true` (an
inverter on the enable) both reach `equivalent`,
whereas `dlxtp_1` wired to `clk` directly is the `counterexample` above:
transparent while `clk` is high, it passes the live enable to the AND during
the high phase, and every rise of `en` in that phase becomes an extra edge
on the gated clock.

**What the recipe relies on.**

- **Declared macros.** An opaque instance outside the selected cut stops
  either engine before proof, even when its outputs are unused (#10887).
- **A pair stage 1 cannot decide goes to the register-transition check**,
  which models the latch (issue #12095; see "Latches in the
  register-transition check" above). It needs a stable name on every
  register's and latch's Q. With `"transition_first": true` it runs before
  stage 1, and a proof gives `transition_check.status: "proven"`. For example,
  a netlist flattened with `/` separators (`u_c/s0` against the RTL's
  `u_c.s0`), which stage 1 cannot pair, is proven this way.
- **Register names must survive synthesis.** `equiv_make` pairs by name and
  `equiv_induct` can assume only what is paired, so every register's net
  must keep its RTL name in the netlist — the same restriction as any
  register-correspondence proof ("State/register mapping" below). The
  latch's own net matters less: in the worked example, renaming `en_l` by
  hand still reaches `equivalent`, because the paired `gclk` lets the
  induction recover it. With `gclk` internal and two registers on it
  (`s0 <= d; q <= s0 ^ d;`), the netlist as synthesized is `equivalent`, but
  renaming the `s0` net by hand — a change with no functional effect — ends
  `inconclusive`.
- **A negative check can assert only "not `equivalent`".** A real gate-side
  break can end `inconclusive` rather than `counterexample`: after the
  register-input change above, stage 1 leaves a cell unproven and the trace
  stage 2 finds does not reproduce in simulation
  (`counterexample_not_reproduced`). Require an altered netlist to be *not*
  `equivalent`; only `counterexample` additionally means the difference was
  demonstrated.
- **Logic only.** This is the document's two-valued, untimed proof. It says
  which phase is transparent, what the latch captures and what clocks the
  register — nothing about glitches, clock skew, minimum pulse widths, or a
  latch that has no reset before its first capture. One consequence: with the
  latch visible only through the gated clock, replacing it by a flip-flop that
  samples the enable on the closing edge (a rising-edge `dfxtp_1` for the
  `dlxtn_1`) gives the same settled values, and stage 1 alone reports
  `equivalent`, although that netlist can glitch the gated clock. The
  register-transition check does not prove it (a latch against a flip-flop is a
  type mismatch), but it runs only when stage 1 does not decide, or first under
  `transition_first`, where its refusal still falls through to stage 1. With
  the latch output at a port the two are told apart.

### FSM encoding map (`request.fsm_encoding`, #10176)

`synth` re-encodes every state machine it detects (`fsm_recode`, `auto` to
one-hot), so a synthesized netlist's state register has another width and
another code than the RTL's — and the 1:1-by-name register correspondence
above never forms: `equiv_make` pairs the RTL's two `state` bits with two of
the netlist's three, a correct synthesis run fails its own
`--verify-equivalence` gate, and the run ends `"inconclusive"`. The same
recoding Yosys performs is the thing that repairs it: `synth -encfile`
records it (`.fsm <module> <signal>` then one `.map <gold bits> <gate
bits>` per state) and `equiv_make -encfile` consumes it, replacing the
gold's state register with a **decode** of the gate's. `klt synthesize`
always writes the map as `<top>_fsm.enc` and reports it as
`fsm_encoding_path`; name that file as `request.fsm_encoding` to prove the
RTL against that netlist or anything derived from it (a post-route netlist
keeps the synthesized encoding), and `klt synthesize --verify-equivalence
--equiv-engine yosys-sequential` passes it through on its own. The file
format is Yosys's own (`yosys -h fsm_recode`); klt validates it up front —
a malformed line, a pattern of the wrong width or a file naming no state
machine is a request error, not a Yosys abort inside stage 1. `<module>` and
`<signal>` accept names such as `g[0].state` and escaped identifiers such as
`\state`. Each run reads the map once and keeps a snapshot named
`equiv_seq_fsm_encoding-*.enc` under its `artifacts.attempt_dir`. Every Yosys
stage uses that snapshot, and its bytes determine the stage fingerprint and
the report's auxiliary-input digest. The report echoes the original path,
which `--check` reads to detect edits made after the snapshot was taken.

For a mapped proof or a sequential proof with a quoted run directory,
Yosys elaborates both sides once into `.klt/equiv/equiv_seq_inputs.il`.
The RTLIL carries resolved includes, library logic, parameter values and
register initialization. A mapless proof also prepares
`.klt/equiv/equiv_seq_inputs_stored.il` for duplicate-register checks before
register coalescing. The digest of the prepared input or input pair is
recorded as `provenance.input.elaboration_hash` and used to validate resumes.
Opaque cuts use their own prepared inputs.

Sequential runs acquire the output-directory lock for their shared scripts
and resume records. A competing run using the same directory exits with an
error.

With a map, and only then, the engine changes in three ways:

1. **Stage 1 decodes and models undef values.** Every refinement pass runs
   `equiv_make [-blacklist …] -encfile <map>`, and `equiv_simple` and
   `equiv_induct` both carry `-undef`. That flag is load-bearing: the
   decoder turns a gate state that is *not* one of the mapped codes (two
   bits set, or none) into an undefined value, and a solver that does not
   model undef resolves it to some valid code — then evaluates the gate's
   own logic on that clean re-encoding instead of on the state the gate is
   really in, and **proves a wrong netlist**. The issue's own mutant (the
   `and2` driving one state bit's D input swapped for an `or2`, which
   reaches a two-hot code and diverges from the RTL on `din = 1, 1, 0`) is
   proven by this recipe without `-undef` and left unproven with it; a
   gate that falls to the zero-hot code is too. A mapped state register is
   never blacklisted by cut-point refinement — dropping it would drop the
   correspondence the map supplies.
2. **Stage 2 rebuilds the pairing with the same map** (`equiv_make
   -make_assert -encfile`), so both stages speak of one correspondence.
   Its start stays the all-zero anchor, which a re-encoded register does
   not correspond on, so **a map-based run never reports
   `"counterexample"`**: the failing assertion can be an internal one, and
   neither the solver's trace nor a replay from unreset registers shows
   that the outputs differ from a corresponding start. A found trace is
   `"inconclusive"` with the `warning`
   `fsm_counterexample_start_unverified`, the trace still attached as
   `counterexample` — whether or not a replay simulator is installed.
3. **The re-encoding and the start are proven** (below) before any
   map-based `"equivalent"` verdict is returned.

The register-transition check (issue #8185) reads the map only when the
request also gives `register_map` (issue #12355, "A re-encoded state machine
with generated names" above). Without it, for a re-encoded pair whose names
do not already match, the check's register map is incomplete and it reports
`unsupported`, and stage 2 decides. With it, the check also runs when stage 1
proves a pair whose state register has no net under its signal's name, since
the reset base case then takes the state bits' names from the check's proof. A map that matches no state register in the flattened pair is
silently ignored by Yosys — which is what happens for a state machine in a **submodule**:
`synth -encfile` names the submodule's bare signal (`state`), the
flattened netlists carry the instance-qualified one (`u.state`), and the
pair then stays unproven, i.e. `"inconclusive"`. Hierarchical designs need
the map rewritten to the flattened names by hand.

**Reset base case.** `equiv_induct` proves a step, not a start, and under a
map it proves that step about a gate whose logic reads the register *decoded
and encoded again* in place of the register itself. So every map-based
`"equivalent"` verdict passes one more check, `reset_check` in the response:

1. *Analyze.* The same elaborated designs as stage 1 are paired with
   `equiv_make -make_assert -encfile` — and with the stage-1 proof's own
   `-blacklist` when cut-point refinement wrote one, on a resumed run too,
   so the start compares exactly the pairs the induction assumed — and
   exported as Yosys JSON. From it
   the check reads the decoder and encoder, every flip-flop's
   **asynchronous** reset net with its active level, its clock, the primary
   inputs that reach the re-encoded registers' next-state logic, and whether
   any register declares an initial value.
2. *The re-encoding is faithful.* For every value of the gate register, each
   defined bit of the re-encoded value equals the register's own
   (`sat -prove-x`); a value the map does not list re-encodes to `x`, which
   `-undef` treats as proving nothing. A map that fails this — a wildcard
   that no other row covers, such as `.map 00 00-1` beside exact rows — had
   the induction evaluate the gate's logic on a state it is not in, and the
   run is `"inconclusive"` with `fsm_map_unfaithful`. The check covers every
   register value, reachable or not, so such a map is refused even beside a
   gate that never enters the open code. The one-hot wildcards `synth
   -encfile` writes pass it.
3. *The pair has a corresponding start.* After `clk2fflogic`, with every
   register undefined unless it declares an initial value
   (`-set-init-undef -enable_undef`) and every input a defined Boolean,
   every pair compares equal for `max(2, induction_depth) + 1` steps: from
   reset when the pair has one, else from the declared
   initial values. Only the **gold design's external reset inputs** are held
   active: the primary inputs that reset a gold flip-flop, asynchronously
   or through its next-state logic. Ordinary inputs stay free. Every other
   asynchronous reset net (the gate's own, or one either side computes from
   logic) is not held; a separate `sat -prove` must first show that the
   external inputs alone make it active (from the second step on). So a
   gate-only reset such as `rst & step` is refused, while `rst | (rst &
   step)` proves. Under reset, an initial value stays in force
   on every register the reset does not drive — so one that technology
   mapping dropped from the netlist is a mismatch. Two model queries bracket
   the proof: one first shows that a start exists with the mapped registers
   defined, and one that none exists with a bit of them undefined, so the
   proof holds neither on `x === x` nor by contradiction nor on a register
   defined only for some inputs.

**A synchronous reset** (issue #10270). When no flip-flop has an
asynchronous reset and no re-encoded register declares an initial value, the
reset is a term of the next-state logic and nothing in the paired design
names it. The check searches for it among the primary inputs that reach the
re-encoded registers within four flip-flops: with every clock of the pair
ticked and that input held, it asks the solver whether any initial state
leaves a mapped gold register undefined after one, two, three and four
edges. The first input that leaves none, at the fewest edges, is the reset
the proof holds (`reset_check.resets` names it, `{"rst_n": "0"}` for an
active-low one), through a window of that many edges; `clk2fflogic` only
clocks a toggling input, so the window is two steps per edge, each clock
inactive on odd steps and active on even ones. Whatever input passes is
sound to hold: the induction covers every later input from the state it
drives both designs to, a reset of the design's own included. A clock that
is not a primary input is not ticked; a reset that depends on another input
(`rst & en`), that is itself computed by logic, or that reaches the state
machine later than four edges, is not found, and the run is
`"inconclusive"`.

A check that fails or cannot be established is **never** `"equivalent"`: the
run reports `"inconclusive"`. A mismatch at the start is
`fsm_reset_mismatch` — including, without a reset or on a register the reset
does not drive, an initial value only one side declares, or a register
defined on one side only.
`fsm_reset_inconclusive` names why no start could be established: a map that
re-encoded no register, no external reset input in the gold design although
the pair has asynchronous resets, a reset net those inputs do not imply, **no
reset and no initial value** (no asynchronous reset, no declared initial
value for the re-encoded registers, and no primary input that drives them to
defined values within four clock edges from every initial state), a start
the first query found but a later one left undefined, a reset that does not
reach the mapped registers, a flip-flop type whose reset is not read
(separate set and reset, or an asynchronous load), or a timeout or Yosys
error. The analysis accounts for every encoder Yosys reports creating. A
mismatch with the encoding map or the paired design is `inconclusive`, and so
is a map none of whose entries applies: a request that supplies a map is never
`"equivalent"` without a proven start. A resumed run repeats the check even
when it adopts a cached `all_proven` record.

### Hierarchy and `(* keep_hierarchy *)` (issue #10919)

For a proof without a named opaque cut, both engines compare each side
as **one flattened module**. For a mapped
proof, the elaboration step flattens both sides before writing the RTLIL
snapshot that the proof stages share. Yosys's `flatten` on its own keeps
a module or an instance that carries
`(* keep_hierarchy *)` — the attribute `klt synthesize` honours for
replicated drivers (`docs/cli/synthesize.md`, "Fan-out control"). With such
an instance left in place, `equiv_make` paired it as a source shared by both
sides: its inputs and its body were never compared, so two designs that
differed only inside that module reported `"equivalent"` (the `"yosys"`
engine aborted with `No SAT model available`). The proof scripts therefore
clear the attribute on modules and on cells immediately before `flatten`
(`setattr -mod -unset keep_hierarchy`, `setattr -unset keep_hierarchy */*`).

- In the examples from #10919, both engines report `"counterexample"` for
  a difference in the kept module's body or in the inputs to an instance.
  This holds with the attribute on the module or on the instance alone,
  including when the kept module is nested in another. Identical designs
  still prove `"equivalent"`. A mapped run reports a trace as
  `"inconclusive"` (see "FSM encoding map" above).
- Only the comparison flattens. `klt synthesize`'s own netlist keeps its
  hierarchy and its replicated drivers exactly as before, unless the request
  sets [`synthesis.flatten`](synthesize.md#flattening-before-mapping-synthesisflatten).
- A module declared opaque (`blackbox_verilog` / `blackbox_liberty`) has no
  body to flatten and stays an opaque instance ("Opaque instances" below).
- A named opaque cut refuses a non-blackbox child that survives flattening.
  See [Proving around one macro or several](#proving-around-one-macro-or-several-opaque_cut-issues-10869-11639).

**Verdicts from before this fix are not evidence.** An `"equivalent"` that an
earlier build reported for a design with `keep_hierarchy` says nothing about
the kept module's contents. Run `klt equiv <request>` once without
`--resume` to check the kept logic. See "Resumable runs" below for how
later runs use that checkpoint.

### Liberty flip-flops with `clear` and `preset` (issue #12114)

A flip-flop that declares `clear`, `preset` and a `clear_preset_var*` value is
imported as the Liberty file states it, under both `liberty` and
`liberty_fallback`: the clock alone while neither control asserts, each
control on its own, and the declared level of each state output while both do.

Yosys `read_liberty` (the pinned `v0.67`) gets this wrong for a condition
written as an inversion (`clear : "!RN"`), the usual standard-cell form: the
imported flop is set or cleared with both controls released. So before reading
a Liberty file, the generated script defines the affected cells from a
here-document that writes each condition `E` as `(E) & (E)`. That has the same
meaning and avoids the error. The Liberty file, its recorded hash and the
report fields are unchanged. A Verilog definition in `sources` still takes
precedence over a matching `liberty_fallback` cell.

**Verdicts from before this fix are not evidence** for a design that uses such
a cell (several sky130, gf180mcu and sg13g2 set/reset flops do): both sides and
the replay shared the wrong model. Run `klt equiv <request>` again without
`--resume`; `--check` compares input hashes and does not re-prove.

Only the values `L` and `H` are modelled. Yosys itself refuses `N` and `T`
when it reads the file. It reads `X` as "`clear` wins", so a design that uses a
cell declaring `X` is refused with an error naming the cell and the Liberty
file (`klt_unsupported_liberty_ff:cell=...`). Such a cell blocks nothing while
unused.

A sequential counterexample replay applies both controls as levels, as the proof
does. Where the flattened netlist has a flip-flop with two asynchronous
controls, the replay compiles `equiv_seq_replay_netlist.v`, a copy of
`equiv_seq_netlist.v` that also re-applies them whenever either changes, so
controls that assert or release in one time step are not ordered by the
simulator.

### Liberty latches with `clear` and `preset` (issue #12155)

The same holds for a `latch` group, again under both `liberty` and
`liberty_fallback`: enabled data transfer, disabled hold, each control on its
own, and the declared levels while both assert.

Yosys ignores `clear_preset_var*` on a latch and always lets `preset` win.
Where the declared levels say otherwise, the generated script redefines the
cell:

| `clear_preset_var1` / `var2` | How it is read |
|---|---|
| `H` / `L` | Unchanged: Yosys's own reading is already this. |
| `L` / `H` | `preset` is gated off while `clear` asserts. |
| `L` / `L`, `H` / `H` | The second state variable becomes a latch of its own, as `IQN` is then not `~IQ`. |
| anything else (`X`, `N`, `T`) | A design using the cell is refused (`klt_unsupported_liberty_latch:cell=...`). |

With only one of the two declared, the other variable takes the inverse level.
A latch that declares neither is read as before. Re-run earlier verdicts on a
design using a clear-priority latch, as above.

A latch exported to Verilog for replay cannot order its data and enable
changing in one time step (with or without these attributes), so a
counterexample that turns on a control's release may replay as
`counterexample_not_reproduced`.

## Don't-care `x` on the gold side (`request.ignore_gold_x`, issue #11742)

RTL can leave a value undefined (`assign y = s ? 1'bx : a;`), and a gate
netlist that resolves it to `0` or `1` is a legal implementation. The default
proof does not know that: it models no undefined values, so it solves an
`x` that comes out of logic as `0`, and `assign y = a;` comes back as a `counterexample`.

```json
{
  "gold": { "sources": ["gold.v"], "top": "t" },
  "gate": { "sources": ["gate.v"], "top": "t" },
  "ignore_gold_x": true
}
```

`ignore_gold_x` is a boolean, `false` by default, and only the `"yosys"`
engine takes it: `true` with `"yosys-sequential"`, or a value that is not a
boolean (`null` included), is exit `1` naming `request.ignore_gold_x`. It
runs Yosys's `miter -equiv -ignore_gold_x`, with `sat` modelling undefined
values over Boolean inputs (`-enable_undef -set-def-inputs`).

**The comparison is asymmetric and per bit, for each input assignment:**

| gold bit | gate bit | result |
| --- | --- | --- |
| `x` | anything (`0`, `1`, `x`) | match |
| `0` / `1` | the same value | match |
| `0` / `1` | the other value, or `x` | mismatch |

So a don't-care on one bit, or under one input, excuses nothing else: a wrong
defined bit beside an `x` bit of the same output is still a counterexample,
and so is a gate-only `x`. (The last is stricter than the default, which
solves a gate `x` against a gold `0` as equal.) Swapping `gold` and `gate`
changes the question.

What counts as `x` is what Yosys holds as `x` on the elaborated design:

- a literal `x`, and whatever it reaches through the logic;
- an **undriven** bit, which Yosys ties to `x` (Icarus reads it as `z`), so a
  gold output you forgot to drive is a don't-care here. It is listed in
  `gold_x_outputs`;
- **not** `z`: a gold bit assigned `1'bz` is compared, as without the option
  (so beside a signal on a bus it is solved as `0`, on either side).

Processes are read as an RTL simulation reads them (see
[`three_valued`](#three_valued-compare-x-as-a-value)): an `if` on an unknown
condition takes `else`, and a `case` on an unknown selector reaches its
`default`, so those bits are compared, not masked. A `?:` with an unknown
condition is `x` where its branches differ, as in a simulator. `full_case` and
`parallel_case` make the cases they rule out don't-cares, and a simulator
ignores both attributes, so there the mask can cover a bit a simulation shows as
a value. A `casex` is `"inconclusive"`.

**What the report says.** Both fields are present only when the option is on,
so a report without them is from a strict proof.

| Field | Type | Description |
| --- | --- | --- |
| `ignore_gold_x` | boolean | `true`: the verdict treats gold `x` bits as don't-care. |
| `gold_x_outputs` | array\<string\> \| null | Sorted gold output port names with a bit that can be `x` for at least one Boolean input: where the verdict **may** have leaned on a don't-care. `[]` means the scan finished and no output can be `x`, so nothing was masked. `null` means **not established**, never "none": the proof run did not complete or never started (an [opaque instance](#opaque-instances-issues-9652-10887-10911) stops it), the model checks rejected the lowered netlists, or a scan query timed out or failed (a `gold_x_scan_incomplete` warning). |

The scan is a second Yosys run over the proof's own miter, one `sat` query per
gold output (`equiv_gold_x.ys` / `equiv_gold_x.log` beside the other
artifacts). It has its own `timeout_s` budget, so the proof and the scan can
take up to twice that, not counting the
[opaque-instance check](#opaque-instances-issues-9652-10887-10911) of a request that
declares a blackbox; an incomplete scan leaves `status` as the proof set it.

**Counterexamples.** The replay applies the same rule: it confirms only on a
bit that neither the replayed gold value nor the solver's model holds `x`,
and `diverging_outputs` (the solver's list and `simulation`'s) names only
ports with such a bit. `gold_outputs` / `gate_outputs` still show every bit,
with `x` where it is undefined. Under `sim_backend: "verilator"`, which has no
`x`, the solver's model alone supplies the mask.

[`--check` and `--rerun`](#--check----rerun-issues-2224--2280) both report
`drifted` when the request's policy differs from the report's, even where the
verdict would be the same.

## Replay backend (`request.sim_backend` / `--sim-backend`, #2223)

An axis **orthogonal to `engine`**: `engine` selects the *proof* engine
(Yosys), `sim_backend` selects which simulator runs the independent
*replay* of a counterexample vector/trace through the flattened
`gold`/`gate` netlists. Both engines above use it; it has no effect on a
run that never produces a counterexample.

| Value | Behavior |
| --- | --- |
| `"iverilog"` | **Default, and the canonical backend for evidence.** The `iverilog`/`vvp` replay this command has always done — unchanged, byte for byte. |
| `"verilator"` | Replays the same generated testbench via `verilator --binary` instead. Icarus interprets the design event by event; Verilator compiles it to C++ — on a long vector/trace the compiled path is dramatically faster (a downstream RTL bring-up measured 8:56 vs. 1:22, ~6.4×, and the gap widens with vector length). The upfront C++ build cost is what that speedup pays back. |
| `"both"` | Runs **both**, and **requires them to agree** — see "Backend agreement policy" below. |

**`iverilog` is canonical for evidence.** When you cite a
`confirmed_by_simulation: true` in a sign-off artifact, cite the
`iverilog` run: `counterexample.simulation` is always the canonical
backend's own result, and the Verilator run is reported separately in
`counterexample.simulation_cross_check`. `"verilator"` alone is a
**speed** setting for iteration loops, not a substitute for canonical
evidence.

### Backend agreement policy

Under `"both"`, the two backends must reach the same conclusion. Agreement
requires **both** of:

1. The same confirmation verdict (did the reported divergence reproduce?).
2. No *unexplained* difference in the replayed output bits.

If either fails, the disagreement is reported as an **error-severity
`sim_backend_disagreement` diagnostic**, `confirmed_by_simulation` is reset
to `null` (neither backend's verdict is adopted — a disagreement is never
silently resolved in favour of one backend), and the top-level `status` is
downgraded to `"inconclusive"` (exit `4`). Both backends' raw replayed
values are still reported in full, so the disagreement is auditable rather
than merely announced. **A backend disagreement is never a pass.**

### The one declared backend-specific difference: 2-state vs. 4-state

Icarus models 4-state values (`0`/`1`/`x`/`z`); Verilator is 2-state, so an
undriven register reads `0` where Icarus reads `x`. Each replay declares
which it is in its own `four_state` field. A bit difference that occurs
**only** where the 4-state canonical run reported `x`/`z` is classified
`explained_by: "two_state_backend"` and reported as an `info`
`sim_backend_output_difference` diagnostic — it is *not* a disagreement.
Any other difference (a differing *defined* bit, a differing width, a
signal one backend never reported) is unexplained, and therefore a
disagreement. This is the expected outcome on a sequential replay, where
the first cycle or two legitimately differ on start-state bits.

### When `verilator` is not installed

Nothing is fabricated and nothing silently substitutes for it:

- `"verilator"` alone degrades exactly the way a missing `iverilog` already
  does — a `simulation_unavailable` warning naming `verilator`,
  `confirmed_by_simulation: null`, and the solver's own verdict left
  standing. It never quietly runs `iverilog` instead and reports the result
  as Verilator's.
- `"both"` records `simulation_cross_check.agreement: "unavailable"` plus a
  `sim_backend_cross_check_unavailable` warning, and the canonical
  `iverilog` evidence — verdict, replayed bytes, `status` — is exactly what
  the same run produces with `sim_backend: "iverilog"`.

### Replay compile budget (`request.replay_compile_timeout_s`, #11624)

Compiling the counterexample-confirmation testbench is a step of its own,
with a budget of its own — it is **not** taken from `timeout_s`, which
bounds the Yosys proof:

| `request.replay_compile_timeout_s` | `"iverilog"` compile budget | `"verilator"` compile budget |
| --- | --- | --- |
| omitted or `null` (the default) | `30` s | `300` s |
| a positive number up to `2000000`, e.g. `600` | `600` s | `600` s |

Verilator's budget is the larger default because it front-ends *and then
C++-compiles* the design; Icarus only parses. On a netlist with many
thousands of port bits, Icarus's parse can exceed 30 s on a loaded host, and
the replay was then lost to a `simulation_unavailable` diagnostic that no
request field could prevent. A value that is not a positive finite number,
or that is above `2000000` seconds (about 23 days; the operating system
wait cannot count much beyond that), is exit `1` naming the field, before any
proof runs.

A compile that exceeds the budget is stopped along with every process it
started (Verilator's `make` and C++ compiler included), and the solver's
verdict is left standing. The warning names the limit actually applied
(`iverilog did not complete within 600s while compiling the
counterexample-confirmation testbench`). What else the report says depends on
which replay timed out:

- **The only replay, or the canonical `iverilog` replay under `"both"`** —
  `confirmed_by_simulation: null` and a `simulation_unavailable` warning.
  Under `"both"` the cross-check is then not attempted.
- **The `verilator` cross-check under `"both"`** — `confirmed_by_simulation`
  keeps the canonical `iverilog` result,
  `simulation_cross_check.agreement` is `"unavailable"`, and the warning is
  `sim_backend_cross_check_unavailable`.

The run step keeps its own fixed 30 s budget under both backends.

**Generated testbench on a many-port design.** Verilator's preprocessor
rejects a line of more than 40 000 tokens, and both engines' testbenches
used to put each `gold`/`gate` instance's whole connection list on one
line — past a few thousand one-bit ports the `"verilator"` (and `"both"`)
replay could not compile at all. The connection list is now wrapped at 100
characters; a design of a few ports still gets the one-line form it always
did. The netlists Yosys `write_verilog` produces were never affected: they
already wrap their own port lists.

## Request

```json
{
  "gold": {
    "sources": ["adder4.v"],
    "top": "adder4"
  },
  "gate": {
    "sources": [".klt/synthesize/adder4-v1/adder4_synth.v"],
    "top": "adder4",
    "liberty": "/path/to/sky130_fd_sc_hd__tt_025C_1v80.lib"
  },
  "port_map": null,
  "engine": "yosys",
  "sim_backend": "iverilog",
  "timeout_s": 60
}
```

`gate.sources` here assumes the synthesize request pinned `"run_id": "adder4-v1"`; without a pinned `run_id` the directory is a generated `run-<UUID hex>`, so use the `netlist_path` from the synthesize response instead (see [`synthesize.md`](synthesize.md#artifacts-written-to-kltsynthesizerun_id)).

| Field | Type | Description |
| --- | --- | --- |
| `gold` / `gate` | object | The two sides to compare. Required. |
| `gold.sources` / `gate.sources` | array\<string\> | RTL/gate-level Verilog source file paths (`read_verilog` inputs), resolved relative to the request's own directory. `~` and `$VAR` are expanded. An unset `$VAR` is exit 1 naming the variable. Required, non-empty. Every source is read with `read_verilog -nowb`, which drops `(* whitebox *)` so that a module so marked is compared as ordinary logic (issue #10929, see "`(* whitebox *)` modules" below). `.sv`/`.svh` sources (case-insensitive) are read with `read_verilog -nowb -sv`; other extensions use `read_verilog -nowb`. SystemVerilog coverage is that of Yosys's `-sv` front end (issue #3797). Unlike the liberty fields, a symbolic link in a source path is **not** resolved: the engine is given the link as named, so an `` `include `` beside it is still found (issue #10195, see "Engine" above). |
| `gold.top` / `gate.top` | string | That side's top module name. The two sides may legally use the *same* top module name (e.g. both `"top"`) — each is elaborated in its own namespace before comparison. Required. |
| `gold.liberty` / `gate.liberty` | string \| omitted | A standard-cell liberty file, read via `read_liberty -ignore_miss_func` (no `-lib`, so each cell's liberty `function` string becomes real logic, not a blackbox) before that side's `sources`. **Required for a post-synthesis gate-level netlist** (e.g. `klt synthesize`'s own `netlist_path` output) — without it, the netlist's standard-cell instances have no logic definition and elaboration fails outright. Omit for self-contained RTL. Resolved like `sources` (relative to the request; `~` and `$VAR` are expanded), then symbolic links in the path are resolved where the target can be represented safely in a Yosys script — likewise `liberty_fallback` and `blackbox_liberty` (issue #10195, see "Engine" above). |
| `gold.liberty_fallback` / `gate.liberty_fallback` | string \| omitted | Issue #9652. A standard-cell liberty read **after** that side's `sources` (and before `hierarchy`) as `read_liberty -ignore_miss_func -ignore_redef`: each cell's `function` becomes real logic exactly as for `liberty`, but only for a module the `sources` leave undefined — a cell the RTL defines itself (a legacy stub) keeps the RTL's definition. This is what lets RTL instantiate a library cell by name with no stub. A separate field from `liberty` because `liberty` is read *first*, where a stub for the same cell fails as `Re-definition of module`. `klt synthesize --verify-equivalence` sets it on the gold side only when the RTL names a cell of the request's `pdk.cell_library`. Resolved like `sources`. |
| `gold.blackbox_verilog` / `gate.blackbox_verilog` | array\<string\> \| omitted | Issue #9652. Opaque module declarations — e.g. a hard macro's `(* blackbox *)` stub — each read after that side's `sources` as `read_verilog -lib -nowb`, so an instance of the module elaborates and the module is opaque whatever attribute its stub carries (`-lib` alone keeps the body of a stub marked `(* whitebox *)`; issue #10929, see "`(* whitebox *)` modules" below). Give the **same** declarations on both sides when both instantiate the module (the proof cannot reason through it: see "Opaque instances" below). Non-empty when given; resolved like `sources`. |
| `gold.blackbox_liberty` / `gate.blackbox_liberty` | array\<string\> \| omitted | Issue #9652. Like `blackbox_verilog`, for a liberty file whose cells are opaque (a macro's own timing liberty), each read as `read_liberty -lib`. |
| `gold.defines` / `gate.defines` | object \| omitted | Verilog preprocessor defines for that side, `name -> string \| null` (issue #4196): each is passed as `read_verilog -D NAME[=VALUE]` (`null` = bare `-D NAME`), in sorted-name order. Keys must be Verilog identifiers; values may use only letters, digits and `_ . , : / + - = @ %`. `klt synthesize --verify-equivalence` sets it on the gold side so the RTL is preprocessed as it was synthesised. |
| `gold.flatten_separator` / `gate.flatten_separator` | string \| omitted | Issue #11118. The character `flatten` joins hierarchy levels with on that side: `"/"` or `"."` (Yosys's default when omitted). `equiv_make` (stage 1) pairs wires **by name**, so for stage 1 to prove a hierarchical netlist against a flat one whose names are `inst/object` — OpenROAD's `write_verilog` form — give `"/"` on **both** sides (it also names the insides of expanded liberty cells, which must match). Without it, `engine: "yosys-sequential"` may still prove such a pair through the register-transition check, which reads `/` as `.` in its register map only (issue #11218, `transition_check.hierarchy_separator_normalised`). A wrong or missing value can cost a proof, but never makes a non-equivalent pair `equivalent`. Names that collide once joined are not detected here: Yosys renames one of them. |
| `pdk` | object \| omitted \| `null` | Issue #10194. `{"cell_library": "<library>", "corner": "<corner>"}` — the Liberty of an installed PDK, resolved exactly as `klt synthesize` resolves its own `pdk` block, used as the `liberty` of **either side that omits its own**. No other key is accepted; `null` is the same as omitted. See "Resolving a side's liberty from the PDK" below. |
| `port_map` | object\<string,string\> \| null | The **I/O mapping** between the two sides, `{"<gate_port_name>": "<gold_port_name>"}` — only needed when a port was renamed between the two representations (e.g. by a synthesis or netlist-rewriting step that does not preserve top-level port names). Ports not listed are assumed identically named on both sides. Omit (or `null`) when both sides already share the same port names — the common case. |
| `register_map` | object\<string,string\> \| omitted | Issue #12115. **`"yosys-sequential"` only:** `{"<gate flip-flop>": "<gold flip-flop>"}`, the register pairs the register-transition check cannot find by name. Each name is a cell instance holding one flip-flop, or a net on the flip-flop's Q (`name[index]`). See "Stating the register map" above for identifiers and polarity. With `fsm_encoding`, `<signal>[<bit>]` of a state machine the map lists names a bit of its **encoded** register (#12355, "A re-encoded state machine with generated names"). `null` and `{}` are the same as omitted; anything else but an object of non-empty strings is exit `1`. Ignored by the `"yosys"` engine. |
| `engine` | string | `"yosys"` (default, combinational) or `"yosys-sequential"` (register-correspondence sequential, #1313). |
| `sim_backend` | string | Which simulator replays a counterexample: `"iverilog"` (default, canonical), `"verilator"` (compiled fast path), or `"both"` (run both, require agreement). Overridden by `--sim-backend` when given. See "Replay backend" above. |
| `assume` | string \| omitted | Issue #11739. **`"yosys"` only** (`"yosys-sequential"` refuses it, exit `1`). A 1-bit Verilog expression over `gold`'s inputs, e.g. `"sel != 3"`: the two sides are compared only where it is `1`. Anything that cannot be applied, an explicit `null` included, is exit `1` naming `request.assume`; an expression no input satisfies is `"inconclusive"`, never `"equivalent"`. See "Assumptions and unknown values" above. |
| `three_valued` | boolean \| omitted | Issue #11739. **`"yosys"` only** (`"yosys-sequential"` refuses `true`, exit `1`). `true` compares an unknown (`x`) output bit as a value of its own: `x` against `0` or `1` differs, `x` against `x` is equal, and inputs are `0` or `1`. Omitted or `false`, `x` out of logic is solved as `0`. A non-boolean is exit `1`. See "Assumptions and unknown values" above. |
| `ignore_gold_x` | boolean \| omitted | Issue #11742. **`"yosys"` only.** `true` treats a gold output bit that is `x` as don't-care; default `false`. See [Don't-care `x` on the gold side](#dont-care-x-on-the-gold-side-requestignore_gold_x-issue-11742). |
| `timeout_s` | number | Wall-clock budget in seconds (default `60`, overridden by `--timeout-s`). Must be positive. Each sequential stage (stage 1, register-transition check, stage 2) has its own budget, as does the reset base case for a mapped proof (#10176). The opaque-instance check has its own budget, whether it runs for a declared blackbox or after a proof script stopped at an instance nothing declares (#10911; the stopped run is charged to its stage). With `opaque_cut`, the planning pass covers that check. A sequential run can take up to 3x the budget for the proof stages, plus the applicable checks (see "Timeout and the inconclusive verdict"). |
| `replay_compile_timeout_s` | number \| `null` \| omitted | Issue #11624. Budget in seconds for the simulator **compile** step of the counterexample replay, whichever `sim_backend` runs it; `null` is the same as omitted. Must be a positive finite number, at most `2000000` (exit `1`, named, before any proof runs). Omitted, each backend keeps its own default: `30` for `"iverilog"`, `300` for `"verilator"`. Independent of `timeout_s`, which bounds the Yosys proof only. See "Replay compile budget" above. |
| `transition_first` | boolean | For `"yosys-sequential"`, try the register-transition check before stage 1. Defaults to `false`. Ignored by the combinational engine. |
| `induction_depth` | integer | **`"yosys-sequential"` only.** `equiv_induct -seq`/stage-2 `sat -seq` depth (default `4`, matching `equiv_induct`'s own Yosys-internal default). Must be a positive integer. Ignored (no effect) for the `"yosys"` engine. |
| `opaque_cut` | string \| string[] \| omitted | Issue #10869. **`"yosys-sequential"` only** (the `"yosys"` engine refuses it, exit `1`). The *flattened* instance name of one instance of a declared blackbox: `u_sram`, or `u_a.u_sram` for a nested one (`u_a/u_sram` under `flatten_separator: "/"`) -- simple identifiers joined by `.` or `/`, no wildcards -- **or a non-empty list of such names** (issue #11639) cutting every instance it names, of one declared module or of several: `"opaque_cut": ["u_mem_a", "u_mem_b"]`. A list is read in name order, whatever order it spells them in; an empty list, a repeated name or an element that is not a valid name is refused (exit `1`), as is an explicit `null`, which is not read as omitted. Each named instance is cut out of the proof on both sides, so the logic *around* the macros is proven instead of the run stopping at them: each macro output becomes one shared, unconstrained input and each macro input is compared like a design output. Every named instance is validated against both elaborated sides before any proof is built (see "Proving around one macro or several"), and a path between two cut macros is refused unless it is a direct wire both sides draw from the same bit. It cannot be combined with `fsm_encoding` (exit `1`). Omit it for the behavior of issue #9652 (`"inconclusive"`). |
| `opaque_cut_two_state_outputs` | boolean \| omitted | Issue #12039. **Needs `opaque_cut`** (so `"yosys-sequential"`). `true` states that no output of a cut macro is ever `z` or `x`, which lifts the refusals that rest on that possibility -- see "Assuming two-state macro outputs" below. Omitted or `false`, nothing changes. A non-boolean (`null` included), or `true` without `opaque_cut`, is exit `1`. |
| `fsm_encoding` | string \| omitted | #10176. Path to an FSM **encoding map** — Yosys's `.fsm`/`.map` text that `synth -encfile` writes and `klt synthesize` reports as `fsm_encoding_path` — naming the recoding of every state machine synthesis detected. **`"yosys-sequential"` only:** `equiv_make` decodes the gate's re-encoded state registers back onto the gold's code through it (see "FSM encoding map" above), and with `register_map` the register-transition check re-encodes gold's state register through it (#12355); ignored (no effect) for the `"yosys"` engine. Resolved like `sources` (relative to the request; `~` and `$VAR` are expanded). Validated when read: a malformed line, a pattern of the wrong width or a file naming no state machine is exit `1` naming the line; so is a file that cannot be read as UTF-8 text, naming the path. Its contents are covered by `provenance.input.aux_content_hash`, the stage fingerprint and `--check`. |
| `reset` | object \| omitted | Issue #11563. `{"input": "<port name>", "active_level": 0 \| 1}` — the reset the stage-2 search starts from: an **input port of `gold`** (one bit wide; after `port_map`, so by its gold name) and the level that asserts it. The bounded search holds it active for three cycles while every clock input toggles, and proves the `induction_depth` cycles after them; the trace it reports begins with those cycles, and the replay reaches the reset state through the design's own reset logic. See "Starting stage 2 from a reset" above. **`"yosys-sequential"` only:** ignored (no effect) for the `"yosys"` engine, which has no register to reset. Validated for either engine: a value that is not such an object, or an `active_level` other than the integers `0` and `1`, is exit `1` naming `request.reset`; a name that is not a one-bit `input` port of the flattened `gold` module is exit `1` naming `request.reset.input`. A request without it is byte-identical to before the field existed. |
| `yosys_binary` / `iverilog_binary` / `vvp_binary` | string \| omitted | Issue #2423. Explicit binary name or path for the corresponding tool, overriding `$KLT_YOSYS_BINARY`/`$KLT_IVERILOG_BINARY`/`$KLT_VVP_BINARY` and the bare name on `$PATH`. A path containing a separator resolves relative to the request file's own directory. See "Engine" above. |

### Resolving a side's liberty from the PDK

A post-synthesis or post-place-and-route netlist instantiates standard
cells, so both sides need the library's Liberty to elaborate at all. Naming
it by path works (`gold.liberty`/`gate.liberty` above), but a request
committed to a repository then carries one host's install layout. The
top-level `pdk` selector names it the way `klt synthesize` and `klt sta`
do, and the same request runs wherever that PDK is installed:

```json
{
  "gold": { "sources": ["top.v"], "top": "top" },
  "gate": { "sources": [".klt/synthesize/top-v1/top_synth.v"], "top": "top" },
  "pdk": { "cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80" }
}
```

- **Resolution** is the shared installed-PDK lookup
  (`klt pdk cells`'s library list, the same one `klt synthesize` uses):
  `<PDK_ROOT>/<variant>/libs.ref/<cell_library>/lib/<cell_library>__<corner>.lib`,
  with the same install search order (`klt equiv` has no `--pdk-root`
  flag; set `$PDK_ROOT`/`$PDK`), the single-underscore IHP fallback, and a
  `klt-pdk.json` `liberty` mapping when the variant declares one.
- **Default corner.** `corner` is optional: omitted, the library's nominal
  corner is used — the typical/room-temperature view the PDK reports, the
  same default `klt synthesize` takes when its own `pdk.corner` is absent.
- **Which sides.** The selected file is the `liberty` of each side that
  omits its own. A side's explicit `liberty` takes precedence and keeps its
  existing semantics (absolute, or relative to the request), so one side
  may name a file while the other takes the PDK's.
- **Errors.** An unusable selector is a request error (exit `1`) raised
  before Yosys is launched, naming the field or the selection that failed:
  a `pdk` that is not an object, a missing `cell_library`, a non-string
  `corner`, an unknown key, or a library/corner no installed PDK ships
  (`request.pdk: liberty not found for deck: ...`, with the available
  corners listed). It is validated even when both sides name their own
  `liberty` and nothing takes the selection — never a silent no-op.
- **Provenance.** When the selection supplies a side, the report's
  `gold.liberty`/`gate.liberty` echo is the resolved absolute path, the
  file is pinned in `provenance.input.aux_content_hash` like an explicit
  one, and `provenance.pdk` is the resolved install while
  `provenance.deck` names the selected view
  (`"<cell_library>__<corner>"`, its content hash, `released: false` — a
  vendor Liberty is not a deck `klt` ships). A request whose sides both
  name an explicit `liberty` records neither, as a request with no
  selector always has.
- **`--check`, `--rerun` and `--resume`** resolve the selector the same
  way, so a committed report drifts when the selected file's bytes change
  (cheap mode, on `aux_content_hash`) and a sequential stage record is
  discarded when they do.

**State/register mapping.** The `"yosys"` engine's `port_map` only ever
covers I/O renaming (state mapping is out of scope — either side containing
a register is a scope error). Without `fsm_encoding` the `"yosys-sequential"`
engine needs no separate register-mapping field: `equiv_make` matches state
elements the same way it matches everything else, by **identical name** —
the same property this repo's own real P&R output preserves (unchanged
instance names across P&R, `docs/design/sequential-equivalence-survey.md`
§2.2). A state register that synthesis **re-encoded** has no same-named
counterpart of the same width, and `fsm_encoding` (#10176) is the one
register mapping the engine takes: it supplies the decode of the gate's
re-encoded register onto the gold's code. `port_map` still covers top-level
I/O renaming for this engine too, applied before `equiv_make` runs.

## Response

```json
{
  "schema_version": 1,
  "engine": "yosys",
  "engine_version": "0.33",
  "yosys_binary": "/usr/bin/yosys",
  "sim_backend": "iverilog",
  "status": "counterexample",
  "gold": { "top": "adder4", "sources": ["/abs/adder4.v"], "liberty": null },
  "gate": { "top": "adder4", "sources": ["/abs/adder4_synth.v"], "liberty": "/abs/lib.lib" },
  "port_map": null,
  "timeout_s": 60.0,
  "elapsed_s": 0.36,
  "counterexample": {
    "inputs": { "a": { "bin": "0000", "width": 4, "value": 0 } },
    "gold_outputs": { "sum": { "bin": "1011", "width": 4, "value": 11 } },
    "gate_outputs": { "sum": { "bin": "1010", "width": 4, "value": 10 } },
    "diverging_outputs": ["sum"],
    "confirmed_by_simulation": true,
    "simulation": {
      "engine": "icarus",
      "engine_version": "12.0",
      "four_state": true,
      "gold_outputs": { "sum": "1011" },
      "gate_outputs": { "sum": "1010" },
      "diverging_outputs": ["sum"],
      "iverilog_binary": "/usr/bin/iverilog",
      "vvp_binary": "/usr/bin/vvp"
    },
    "simulation_cross_check": null
  },
  "diagnostics": [],
  "coverage": {
    "output_bits": {"count": 4, "ports": [{"name": "sum", "width": 4}]},
    "equiv_cells": null,
    "registers": null
  },
  "artifacts": {
    "script_path": "/abs/.klt/equiv/equiv.ys",
    "netlist_path": "/abs/.klt/equiv/equiv_netlist.v",
    "log_path": "/abs/.klt/equiv/equiv.log"
  },
  "provenance": {
    "klt_version": "0.2.0",
    "klayout_version": "0.30.10",
    "pdk": null,
    "deck": null,
    "input": {
      "content_hash": "sha256:<hex>",
      "role": "source",
      "source_hashes": {
        "gold": [{"path": "/abs/adder4.v", "sha256": "<hex>"}],
        "gate": [{"path": "/abs/adder4_synth.v", "sha256": "<hex>"}]
      },
      "aux_content_hash": "sha256:<hex>",
      "aux_hashes": {
        "gold": [],
        "gate": [{"role": "liberty", "path": "/abs/cells.lib", "sha256": "<hex>"}],
        "request": []
      }
    }
  }
}
```

| Field | Type | Description |
| --- | --- | --- |
| `schema_version` | integer | Per-command version, per `docs/json-contract.md`. |
| `engine` / `engine_version` | string / string or null | The request's engine and the first token after `Yosys` in `<yosys_binary> -V` output, for example `0.67+post`. An unavailable version is `null`. |
| `yosys_binary` | string | Issue #2423. The absolute path of the `yosys` executable that produced this verdict, as resolved from `request.yosys_binary` / `$KLT_YOSYS_BINARY` / `yosys` on `$PATH` — see "Engine" above. Always present (both engines always invoke Yosys). A host-local path, so it is excluded from `klt equiv --check --rerun`'s drift diff — see "`--check` / `--rerun`" below. |
| `sim_backend` | string | Echo of the effective counterexample-replay backend (`"iverilog"`, `"verilator"`, or `"both"`) — the request field, or `--sim-backend`, or the `"iverilog"` default. Always present; which backend actually produced a replay is never left implicit. See "Replay backend" above. |
| `status` | string | `"equivalent"`, `"counterexample"` (proven non-equivalent **and** independently reproduced by simulation), or `"inconclusive"` (solver/process timeout, a solver-reported counterexample that simulation did *not* reproduce, or — under `sim_backend: "both"` — a disagreement between the two replay backends; **never** `"equivalent"`). See "Timeout and the inconclusive verdict" below, "Backend agreement policy" above, and "Counterexample shape" for the simulation-confirmation downgrade. |
| `gold` / `gate` | object | Echo of the resolved request side: `{top, sources, liberty, parameters, defines}` (absolute paths; `liberty` is `null` when not given, `parameters` and `defines` are `{}` when not given), plus `liberty_fallback` / `blackbox_verilog` / `blackbox_liberty` (issue #9652) and `flatten_separator` (issue #11118) **only when the request gave them** — a request that does not use them echoes exactly as before -- and, likewise only when the request gave it, `opaque_cut` (issue #10869): `{instance, module, ports, assumes_same_macro}`, the matched instance, the module **both** sides instantiate, its `ports` at the instance's parameter values as `{name: {direction, width}}` (the macro's own directions, as declared), and `assumes_same_macro: true`, the assumption the verdict rests on (see "Proving around one macro or several"). A list selection (issue #11639) echoes `{instances, assumes_same_macro}` instead: one `{instance, module, ports}` entry per named instance, in name order, and the same `assumes_same_macro: true`; a request that gives a string keeps the one-instance shape. Only when the request set `opaque_cut_two_state_outputs: true` (issue #12039), either shape also carries `assumes_two_state_outputs: true`. A side whose `liberty` came from the request's `pdk` selector (issue #10194) echoes that resolved absolute path, indistinguishable from an explicit one. Cheap-mode `--check` compares the echoed `parameters`/`defines` against the request — see "`--check` / `--rerun`" below. |
| `port_map` | object \| null | Echo of the request field. |
| `fsm_encoding` | string | **Present only when the request gave `fsm_encoding`** (#10176): the resolved absolute path of the FSM encoding map the proof decoded (see "FSM encoding map" above). A request without one echoes exactly as before. |
| `assume` | string | **Present only when the request gave `assume`** (#11739): the expression, as written. The verdict holds only for inputs on which it is `1`. |
| `three_valued` | boolean | **Present only when the request set `three_valued: true`** (#11739), and then `true`: `x` was compared as a value. |
| `ignore_gold_x` / `gold_x_outputs` | boolean / array\<string\> \| null | **Present only when the request set `ignore_gold_x: true`** (#11742): the verdict is relaxed, and these are the gold outputs that can be `x`. `null` is "not established", unlike `[]`. See [Don't-care `x` on the gold side](#dont-care-x-on-the-gold-side-requestignore_gold_x-issue-11742). |
| `timeout_s` | number | The effective timeout used (request field, or `--timeout-s`, or the `60` default). |
| `elapsed_s` | number | Elapsed seconds for the proof stages and the opaque-instance check (#10887), plus the `ignore_gold_x` output scan (#11742) and, under `three_valued` or `ignore_gold_x`, the source parses. With `opaque_cut`, this includes the wall-clock time of the entire planning pass, which covers both Yosys and Python validation. |
| `resume` | object \| null | **Present only when `--resume` was given** (issue #2280) — the same present-only-when-requested convention `klt sim`'s `environment.resume` block uses; omitted entirely otherwise, so a run without the flag is byte-identical to pre-#2280 output. `{"resumed_stage": 0 \| 1, "record_path": string \| null}`: `resumed_stage` is `1` when a committed stage-1 record was adopted (stage 1 did not re-run) and `0` when the run started from scratch (including when a record existed but was discarded — in which case `diagnostics` carries the `resume_stage_record_discarded` warning naming why). `record_path` is the stage record's path for the sequential engine; `null` for the combinational engine (it commits no stage records). See "Resumable runs" below. |
| `counterexample` | object \| null | Present when `status == "counterexample"`, and also (issue #1349) when a solver-reported counterexample was downgraded to `status: "inconclusive"` because `counterexample.confirmed_by_simulation` came back `false` — the object itself is unchanged either way, it is only the top-level `status` that reflects whether the divergence was actually demonstrated. `null` for every other `"inconclusive"` cause (timeout, unproven-by-induction) and for `"equivalent"`. See "Counterexample shape" below. |
| `diagnostics` | array\<object\> | `{severity, code, message}` entries — a timeout's own explanation, a degraded (but non-fatal) counterexample-confirmation outcome (e.g. `iverilog` unavailable), or a replay-backend cross-check outcome (`sim_backend_disagreement`, severity `error`; `sim_backend_cross_check_unavailable`, `warning`; `sim_backend_output_difference`, `info`), or an instance of a declared blackbox (`opaque_cell_unprovable`, severity `error`, issues #9652/#10887 — see "Opaque instances" below), or an `assume` no input satisfies (`assumption_unsatisfiable`, severity `error`, issue #11739), or a `three_valued` run over tri-state logic (`tristate_unsupported`, severity `error`, issue #11739), or a `three_valued` / `ignore_gold_x` run over a memory read whose address can be `x` or out of range (`memory_read_unsupported`, severity `error`, issue #11739), or through a bit-index write whose index can be `x` (`variable_write_unsupported`, severity `error`, issue #11739), or over a `casex`, a `casez` whose labels cannot be shown disjoint, or a `casez` beside an undriven net or a `z` in logic (`casex_unsupported` / `casez_priority_unsupported` / `casez_undriven_unsupported`, severity `error`, issue #11739), or over a two-state SystemVerilog type (`two_state_unsupported`, severity `error`, issue #11739). Empty on a clean `"equivalent"`/`"counterexample"` run, except that an `opaque_cut` whose direct macro wiring passes through a Liberty buffer cell adds `opaque_cut_liberty_buffer_assumed_wire` (severity `warning`, issue #11734) after any other entry -- see "What a macro output may be". |
| `coverage` | object | **Issue #11252.** What the verdict compared — the compared top-level output bits, and for `"yosys-sequential"` the `$equiv` cells and registers of stage 1's final refinement pass. Always present, both engines; a value the run did not establish is `null`, never `0`. See "Coverage" below. Evidence, not bookkeeping: `--check --rerun` diffs it. |
| `artifacts` | object | `{script_path, netlist_path, log_path, attempt_dir}` — the generated `.ys` script, the flattened combined `gold`/`gate` Verilog netlist, and the raw Yosys log, all absolute paths under `.klt/equiv/` next to the request file. `netlist_path`/`log_path` are `null` when the run timed out before they were written. When the opaque-instance check stops the run, `script_path` and `log_path` name the check's script and log and `netlist_path` is `null`. Never deleted — kept as debuggable artifacts, the same convention `klt synthesize`'s `.klt/synthesize/` uses. The run owns that directory while it runs (see "Concurrent runs" below). A later run replaces the files at these paths; `attempt_dir` (issue #11349) is this run's own directory, which no later run rewrites. A cut also retains the validated, content-addressed RTLIL designs. |
| `provenance` | object | The shared envelope block (`docs/json-contract.md`). `pdk`/`deck` are `null` for an explicit-only request — a liberty file named by path is a plain input file, not a "deck". **When the request's `pdk` selector supplies a side (issue #10194)** they are filled as `klt synthesize` fills them: `pdk` is the resolved install (`{name, source, version}` and whatever else `find_pdk` reports) and `deck` is the selected view — `name` `"<cell_library>__<corner>"` with the *resolved* corner, its `content_hash`, and `released: false` (a vendor Liberty is not a deck `klt` ships). A selector both sides override with their own `liberty` records neither. `input` is the content hash of every `sources` file across both sides (a combined, order-independent hash when more than one file is given), with `input.role: "source"` (issue #2027 — these are HDL sources, not a layout stream or a netlist). **Present only when a side declares a `liberty` (its own or the selector's), `liberty_fallback`, `blackbox_verilog` or `blackbox_liberty`, or the request gives `fsm_encoding` (#10176):** `input.aux_content_hash` (issue #9665) pins those files the same way — one file is its own content hash, several (gold's and gate's, every `blackbox_*` entry, and the map) a combined, order-independent one — because `content_hash` does not see them, and a verdict depends on them as much as on the sources: a liberty's `function` strings become real logic, a blackbox file decides which modules are opaque, and the encoding map decides which gate state is which RTL state. `content_hash` itself is unchanged by any of them. Additive; no `schema_version` bump. **Always present (issue #11252):** `input.source_hashes`, the per-file breakdown of `content_hash` — `{"gold": [{path, sha256}, ...], "gate": [...]}`, one entry per `sources` file of each side in request order, `sha256` the bare hex digest — so a committed report can say *which side* changed without a caller re-hashing every input. `content_hash` keeps its frozen recipe and its value; both engines derive it from the same pre-proof digests as `source_hashes`; cheap-mode `--check` reads neither `source_hashes` nor `coverage`. Additive; no `schema_version` bump. **Present exactly when `aux_content_hash` is (issue #12330):** `input.aux_hashes`, its per-file breakdown — see "Per-file auxiliary evidence" below. |

### Per-file auxiliary evidence (`provenance.input.aux_hashes`, issue #12330)

`aux_content_hash` says that *an* auxiliary input changed; `aux_hashes` says
which. Both engines record it, additively (no `schema_version` bump):

```json
"aux_hashes": {
  "gold": [{"role": "liberty", "path": "/abs/cells.lib", "sha256": "<hex>"}],
  "gate": [
    {"role": "liberty", "path": "/abs/cells.lib", "sha256": "<hex>"},
    {"role": "blackbox_verilog", "path": "/abs/sram.v", "sha256": "<hex>"}
  ],
  "request": [{"role": "fsm_encoding", "path": "/abs/map.enc", "sha256": "<hex>"}]
}
```

- **Groups.** `gold` and `gate` hold that side's files. `request` holds the
  files that belong to no side. All three keys are present whenever the field
  is; a group with no file is `[]`.
- **`role`** is the request field that named the file: `liberty`,
  `liberty_fallback`, `blackbox_verilog` or `blackbox_liberty` on a side, and
  `fsm_encoding` under `request`. A liberty the `pdk` selector supplied
  (issue #10194) has role `liberty`.
- **Order and occurrences.** A side lists its files in the role order above,
  and the files of a `blackbox_*` array in request order. There is one entry
  per occurrence: a file both sides use appears once under each.
- **`path`** is the original resolved absolute path, as the `gold`/`gate`
  echo (or the top-level `fsm_encoding`) spells it, with symlinks not
  followed. It never names the private copy Yosys read.
- **`sha256`** is the bare hex digest of the bytes captured for the run, the
  ones `aux_content_hash` is built from. A report's entries always carry one.
- **`fsm_encoding`** appears only when the engine reads the map, that is,
  under `"yosys-sequential"`. The `"yosys"` engine ignores the field.
- **No auxiliary input.** The `aux_hashes` key is absent, as
  `aux_content_hash` is; there are no entries.

The files covered are exactly those of `aux_content_hash`: Verilog includes
and memory images are not listed here. Cheap `--check` compares the aggregate
alone. Full `--rerun` diffs the entries once the committed report carries
them, so a changed file is named as, for example,
`provenance.input.aux_hashes.gate.0.sha256` (or as the whole list when the
number of files in a group changed).

**An auxiliary input that cannot be read is an error, not a `null` digest.** A
missing file is refused while the request is resolved (for example `gate
liberty file not found: cells.lib`). A liberty or blackbox file that is there
but cannot be opened stops the run while its inputs are captured (`could not
copy equivalence inputs: ...`). An FSM map that cannot be opened is refused
earlier, while the request is resolved (`could not read request.fsm_encoding
...`). Each exits `1` with the error envelope and writes no report.

A `null` aggregate belongs to cheap `--check` alone: it is the `actual` of a
`drifted` `provenance.input.aux_content_hash` entry, for a file that passed
request resolution and was gone when it was hashed. The check reads no
auxiliary file after that one. A file already missing when the check starts is
the request error above.

### Counterexample shape

| Field | Type | Description |
| --- | --- | --- |
| `inputs` | object\<string, object\> | `{name: {bin, width, value}}` for every top-level input port — the concrete vector the SAT solver found (and, on a successful confirmation, the exact vector `iverilog`/`vvp` re-ran). `bin` is the exact-width bit string; `value` is the decoded unsigned integer, or `null` if any bit is undefined. |
| `gold_outputs` / `gate_outputs` | object\<string, object\> | Same `{bin, width, value}` shape, per output port, as reported by the SAT solver for `gold`/`gate` respectively under `inputs`. |
| `diverging_outputs` | array\<string\> | Sorted output port names where the two sides differ under `inputs`: those whose `gold_outputs`/`gate_outputs` differ (a bus can legally share some bits and diverge on others), plus, when the replay confirmed the counterexample (`confirmed_by_simulation: true`), those whose **replayed** bits differ (issue #11255). By default the solver's table comes from a `sat` run without `-enable_undef`, which prints an `x` output as `0` (under `three_valued` it prints `x`, and the value's `value` is `null`), so an `x`-against-a-value difference reaches this list with **equal** `gold_outputs`/`gate_outputs` — both stay the solver's model; the replayed bits are in `simulation.gold_outputs`/`gate_outputs`. Under [`ignore_gold_x`](#dont-care-x-on-the-gold-side-requestignore_gold_x-issue-11742) the `sat` run does model undef, the table shows `x`, and the list follows the masked rule of that section. The list is therefore nonempty whenever `confirmed_by_simulation` is `true`. It is the solver's own list alone, and can be empty, when the replay could not run (`confirmed_by_simulation: null`, `simulation: null`, a `simulation_unavailable` diagnostic) or did not reproduce the divergence (`confirmed_by_simulation: false`, `status` downgraded to `"inconclusive"`). |
| `confirmed_by_simulation` | boolean \| null | `true` when a separate simulator (`iverilog`/`vvp` by default) reproduced a divergence using the Yosys-elaborated models (top-level `status` stays `"counterexample"`). The flag verifies replay of the witness under those models, not that the models match the sources or the Liberty file. `false` when the re-simulation ran but did **not** reproduce it — the top-level `status` is downgraded to `"inconclusive"` in this case (issue #1349: an unproven-`$equiv`/miter artifact is not a demonstrated functional difference), and `diagnostics` carries the `counterexample_not_reproduced` explanation; `null` when confirmation could not be attempted at all (e.g. `iverilog` not installed — see `diagnostics`), in which case `status` is left as the solver's own `"counterexample"` verdict since there is no simulation evidence either way. |
| `simulation` | object \| null | `{engine, engine_version, four_state, gold_outputs, gate_outputs, diverging_outputs, iverilog_binary, vvp_binary}` from the independent **canonical** replay run (`iverilog`/`vvp` unless `sim_backend` says otherwise) — `gold_outputs`/`gate_outputs` here are raw `{name: bin_string}`, not the richer `{bin, width, value}` shape above. `four_state` declares whether that backend models `x`/`z` at all (`true` for Icarus, `false` for Verilator). `iverilog_binary`/`vvp_binary` (issue #2423) are the resolved absolute paths of the executables that produced this replay — see "Engine" above; both keys are absent (not `null`) when the canonical backend is `verilator`, which this issue adds no override for. `null` (the whole `simulation` object) when confirmation could not be attempted. |
| `simulation_cross_check` | object \| null | **`sim_backend: "both"` only** (`null` otherwise, #2223). The second (Verilator) replay's own `{engine, engine_version, four_state, gold_outputs, gate_outputs, diverging_outputs, confirmed_by_simulation}`, plus `agreement` (`"agree"` / `"disagree"` / `"unavailable"`) and `output_mismatches` — one `{side, name, canonical, cross_check, explained_by}` entry per differing signal (`explained_by: "two_state_backend"` for a difference the declared 2-state/4-state gap accounts for, `null` for a real disagreement). On `"unavailable"` (no `verilator` installed) every result field is `null`; the canonical evidence above is unaffected. See "Backend agreement policy" above. |

### Coverage (issue #11252)

An `equivalent` report states what it compared. Before #11252 a report
proved by stage 1 alone said nothing about the compared set —
`transition_check` was `null` and the only record of the `$equiv`
obligations was the stage-1 Yosys log under `.klt/equiv/`, which is scratch
— and `provenance.input.content_hash` was one digest over every gold and
gate source, so a committed report could not say which side changed. The
envelope now carries both, additively (no `schema_version` bump); both
fields are present in every report of either engine:

```json
"coverage": {
  "output_bits": {"count": 3, "ports": [{"name": "q", "width": 2}, {"name": "y", "width": 1}]},
  "equiv_cells": {"total": 3, "proven": 3, "unproven": 0},
  "registers": {"gold": 1, "gate": 1, "compared": 1, "names": ["q"]}
}
```

| Field | Type | Description |
| --- | --- | --- |
| `output_bits` | object \| null | The pair's top-level output bits: `count`, and one `{name, width}` per port that is an `output`/`inout` of **both** flattened modules (after `port_map`), sorted by name. A name `equiv_make` pairs that is only an internal wire on one side is not listed. A port that is an output of both at different widths makes the whole value `null`. Read off the netlist both engines write *before* they compare (`artifacts.netlist_path`); when stage 1 was skipped or killed before writing a complete `gold` module and the register-transition check proved, read off that check's comparison circuit instead. `null` otherwise when the netlist is missing, either module is incomplete, or its port declarations cannot be read — nothing was compared as far as the report can say. |
| `equiv_cells` | object \| null | `"yosys-sequential"` only. The `$equiv` cells of stage 1's **final refinement pass**, as `equiv_status` counted them: `total`, and of those how many are `proven` and `unproven` — the cut-point set after every blacklisted wire was dropped, not the wider first pass. `null` when stage 1 did not complete (a process timeout, a Yosys error — whatever its partial log holds), for the combinational engine (it creates no `$equiv` cells), and when the log carries no recognizable tally: a stage that was killed establishes no count, which is `null`, never `0`. |
| `registers` | object \| null | `"yosys-sequential"` only, counted by register **name** (a multi-bit register is one entry; `transition_check.registers` counts one-bit cells instead). `gold` / `gate`: the flip-flops `clk2fflogic` replaced on each side — the `$dff`, `$adff`, `$sdff` and `$dffsr` families; a latch is not a register and is not counted here (`transition_check.registers` does count latches). With an `fsm_encoding` map, a recoded state register is paired through its decoder and listed under its RTL name. `compared`: how many of the gold ones have **every** flip-flop bit under an `$equiv` cell of that final pass — through the register's own name or through any paired wire that carries it (`assign y = r;` compares `r` even when the gate calls its register `s`). A register only partly reached that way (`assign y = r[1];` over a wider `r` the gate names differently), a bit `equiv_make` skipped as undriven on one side, or a register the refinement blacklisted with no other paired wire carrying it, is **not** compared. `names`: those names, sorted. `null` under the same rule as `equiv_cells`, and when a replacement line's Q is not a public wire of one side or the covered bits of a register cannot be placed. |

How to read it against `status`:

- **Stage 1 alone reached `"equivalent"`** (`transition_check` is `null`, or
  its `status` is not `"proven"`, as after an unsuccessful `transition_first`
  attempt): `equiv_cells.unproven` is `0`, and every output bit and every compared
  register's Q was proven by `equiv_simple`/`equiv_induct`.
- **The register-transition check proved** (`transition_check.status` is
  `"proven"`). Its proof covers `transition_check.compared` and
  `transition_check.mapping`, latches included. An FSM map also requires a
  reset base case.
  When stage 1 was skipped or timed out, `coverage.equiv_cells` and
  `coverage.registers` are `null`. When stage 1 completed, they describe
  its final refinement pass. The shared output interface gives
  `coverage.output_bits.count` and `transition_check.compared.output_bits`
  the same value.
- **The combinational engine**: `output_bits` is the whole obligation set
  (the miter asserts every output bit equal); `equiv_cells` and
  `registers` are `null`, not `0` — this engine compares neither.
- **An opaque cut**: `output_bits` includes the macro input signals exposed
  as outputs of both prepared proof designs, alongside their design outputs.

The companion to the block is `provenance.input.source_hashes` (one
`{path, sha256}` per `sources` file of each side), so an edited gate netlist
moves exactly `source_hashes.gate[<i>].sha256` and `content_hash`, nothing
else. Neither field takes part in cheap-mode `--check`; both are diffed by
`--check --rerun` — see "`--check` / `--rerun`" below. A run that adopts a stage-1 checkpoint reads its coverage from the
checkpoint's log (see "Resumable runs").

### Response additions for `"yosys-sequential"`

The sequential engine uses the same base report fields. Its
`artifacts.script_path`, `artifacts.netlist_path`, and `artifacts.log_path`
refer to stage 1 when it runs. When an early transition proof skips stage 1, these
three artifact paths and `coverage.equiv_cells` and `coverage.registers` are
`null`. The proof records its own `artifacts.transition_*` paths.

| Field | Type | Description |
| --- | --- | --- |
| `induction_depth` | integer | Echo of the effective `induction_depth` used (request field, or the `4` default). |
| `reset` | object | **Issue #11563, present only when the request names one** (absent, not `null`, otherwise). The request's `reset` echoed as `{"input": <port>, "active_level": 0 \| 1}`: the start of stage 2's search, and of the trace it reports when it finds one. `--check` compares it against the request like `gold.defines` (see "`--check` / `--rerun`" below), and the stage fingerprint covers it for `--resume`. |
| `register_map` | object | **Issue #12115, present only when the request gives a non-empty one.** The request's map echoed after `port_map`. `--check` compares it against the request. |
| `artifacts.stage2_script_path` / `artifacts.stage2_log_path` | string \| null | The stage-2 (bounded counterexample search) `.ys` script and raw Yosys log, when stage 2 ran. Both are `null` if it was skipped. |
| `artifacts.stage1_blacklist_path` | string \| null | The `equiv_make -blacklist` file stage 1's cut-point refinement loop wrote (issue #1353) — one internal wire name per line, the exact set of same-named `gold`/`gate` wires whose pairing was dropped. `null` when the run converged without refinement. Top-level ports are never listed here. |
| `transition_check` | object \| null | **Issue #8185.** The register-transition check's record (shape below). Present whenever the check ran, including a transition-first attempt or a check after a stage-1 timeout. Otherwise `null`. |
| `artifacts.transition_miter_path` / `artifacts.transition_script_path` / `artifacts.transition_log_path` | string \| null | The exact comparison circuit the check built (Yosys JSON), its `read_json` + `sat` `.ys` script and the raw Yosys log — each `null` when the check never wrote it (it did not run; or stopped at the analysis, at an unsupported map or at a comparison circuit that asserts nothing; or its budget ran out before that artifact, issue #10996). The analysis script, log and design export sit beside them as `equiv_seq_transition_analysis.*` and `equiv_seq_transition_design.json`; so does every duplicate proof's circuit, script and log, as `equiv_seq_transition_duplicate_<side>_<n>.*`, `<n>` counting that side's duplicate proofs from 1 (issue #11227), and every group query's as `equiv_seq_transition_group_<n>.*` (issue #12078). |
| `fsm_encoding` | string | **Issue #10176, present only for a map-based run** (see the main response table). |
| `reset_check` | object \| null | **Issue #10176.** The reset base case's record (shape below). Absent without `fsm_encoding` and `null` when a mapped run skips the check. A check that runs records its result even when it fails. |
| `artifacts.reset_design_path` / `artifacts.reset_script_path` / `artifacts.reset_log_path` | string \| null | **Issue #10176.** The base case's Yosys JSON export of the paired module, its `read_json` + `clk2fflogic` + `sat` runs' `.ys` script and the raw Yosys log — each `null` when the check stopped before writing it. The analysis script and log sit beside them as `equiv_seq_reset_analysis.*`, and for a synchronous reset (issue #10270) the search's as `equiv_seq_reset_search.*`. |

#### Stage 1 cut-point refinement (issue #1353)

`equiv_make` pairs `gold`/`gate` wires **by name**, and a place-and-route
tool is under no obligation to preserve internal wire names: OpenROAD's
resizing, repair-buffer insertion and gate cloning routinely leave a
same-named internal wire carrying a *different* value on the two sides.
Each such pair becomes an unprovable `$equiv` cell — and, because a
`$equiv` cell is also a **cut point** (both sides' downstream cones read
its output instead of their own driver), a wrongly-paired wire injects a
false assumption into every proof downstream of it. That is why a real
~50-flop post-route netlist used to report `"inconclusive"` even though the
two designs were genuinely equivalent.

Stage 1 therefore re-runs itself as a bounded, counterexample-guided
refinement loop: whatever `equiv_status` reports unproven is fed back into
`equiv_make -blacklist` (minus any top-level port) so no `$equiv` cell —
and so no cut point — is created for those wires at all, then the recipe
runs again. Up to three refinement passes are attempted, all sharing the
single `timeout_s` budget, before falling through to stage 2 as before.

This is **sound, and strictly stronger than not doing it**: blacklisting
only ever *removes* assumptions, so every surviving obligation is proven
from more of the two designs' real logic. Top-level ports are never
blacklisted, so "`gold` and `gate` produce the same outputs" is always
still proven, never dropped — a genuinely-broken `gate` netlist simply
fails to converge and stage 2's bounded search runs as before. When
refinement ran, `diagnostics` carries an `equiv_cutpoint_refinement` info
entry with the count and `artifacts.stage1_blacklist_path` records the
exact list, so the weakened obligation set can be audited rather than
taken on trust.

"Minus any top-level port" includes ports whose names are Verilog
**escaped identifiers** — the leading-`\` spelling a synthesis/P&R flow
uses for a name containing `.`, `[`, `]` or `/`, such as a flattened
hierarchical output `\q.x` or a bit-blasted bus bit `\q[0]`. An escaped
identifier is terminated by *whitespace* rather than by the next
non-identifier character, so Yosys writes its declaration as `output \q.x ;`
— with a space before the semicolon. Before issue #1999 the port-list parser
did not allow for that space, so such a port was invisible to it, was
mistaken for an internal wire, and was blacklisted: two netlists differing
*only* on an escaped top-level port could be reported `"equivalent"`. They
are now recognised, never blacklisted, and reported by their plain
(unescaped) name everywhere in the JSON report — in
`counterexample.diverging_outputs` and in each cycle's `inputs` /
`gold_outputs` / `gate_outputs` keys.

The confirmation testbench of **either** engine spells such a port — and a
port whose plain name is a Verilog reserved word, such as `\reg` — back as
an escaped identifier, so the replay compiles (issue #11562; before it, the
combinational engine's testbench did not compile for either kind of port
and reported `simulation_unavailable` with `confirmed_by_simulation:
null`). The report keeps the plain name, and a design whose ports are all
plain identifiers gets a byte-for-byte unchanged testbench. The `iverilog`
backend compiles with `-gno-xtypes`, so that Icarus's own extension keywords
(`bool`, `wreal`), which Yosys writes unescaped into the netlist, stay
ordinary port names.

It also includes `signed` ports, which Yosys declares as
`output signed [7:0] o;`. Before issue #10963 the port-list parser did not
read that word, with the same result: two designs differing on a `signed`
output could be reported `"equivalent"`. A port named in the module header
whose declaration the parser cannot read is now an error (exit `1`), never
silently left out.

#### Register-transition check (issue #8185)

Present on every run that reached the check (see "Engine", the
`"yosys-sequential"` section, "Register-transition check"):

```json
"transition_check": {
  "status": "proven",
  "registers": {"gold": 26, "gate": 26, "mapped": 26},
  "register_types": {"$_DFF_P_": 20, "$_DFF_PN0_": 5, "$_DFF_PN1_": 1},
  "compared": {"output_bits": 24, "register_input_bits": 58},
  "proven": {"registers": 26, "output_bits": 24, "register_input_bits": 58},
  "unproven": [],
  "mapping": [
    {"names": ["xycontroller.current_state[1]"], "type": "$_DFF_PN0_",
     "gold": [["xycontroller.current_state[1]"]], "gate": [["xycontroller.current_state[1]"]]}
  ],
  "violations": [],
  "reason": null,
  "hierarchy_separator_normalised": false,
  "complemented_registers": [],
  "elapsed_s": 11.803
}
```

| Field | Type | Description |
| --- | --- | --- |
| `status` | string | `"proven"` (the run is `"equivalent"` on this evidence), `"not_proven"` (the solver found a state and input where a compared bit differs — the bounded search can establish a mismatch when stage 2 runs), `"unsupported"` (the pair is outside the check's scope: an incomplete or ambiguous register map -- the latter including a group of same-named registers that did not prove duplicates, or whose independent initial values could be observed, issue #11227 -- a flip-flop type, port or `init` mismatch (including a latch against a flip-flop), differing primary interfaces, a latch with a set or reset, a combinational loop through a latch (issue #12095), a memory cell left after the lowering under "Scope", or a formal cell, a `check -assert` finding, or a comparison circuit with nothing to assert — no primary output bit and no register pair), or `"inconclusive"` (a process or solver timeout, the stage budget spent on the check's own post-processing, an unreadable analysis, a Yosys error). When stage 1 completed with unproven cells, these other statuses fall through to stage 2. After a stage-1 timeout or an `all_proven` cut checkpoint, they yield `"inconclusive"`. |
| `registers` | object \| null | `{"gold", "gate", "mapped"}` one-bit state counts once the map is established; `null` when the check stopped before mapping. Flip-flops and latches are both counted (latches since issue #12095), and "flip-flop" in these rows covers both. `gold` and `gate` are each side's true flip-flop count and `mapped` the number of pairs, so the three agree unless a duplicate proof joined flip-flops on a side (issue #11227): then `mapped` is below the larger count, as in `{"gold": 66, "gate": 65, "mapped": 65}`. |
| `register_types` | object \| null | Flip-flop cell types over the mapped pairs with their counts -- one per pair, the type of every flip-flop in it (`null` as above). A latch of either polarity is listed as `$_DLATCH_`. A reduced set/reset cell uses its effective single-control type. |
| `compared` | object \| null | How many primary output bits and flip-flop input bits the comparison circuit asserts equal: what was asked, **not** what was proven (see `proven`). `null` as above, and also when the check stopped before building the circuit. `register_input_bits` includes each latch pair's `D` and `E`. |
| `proven` | object \| null | **Additive (issue #12078).** `{"registers", "output_bits", "register_input_bits"}`: the register pairs with every flip-flop input assertion covered by a successful query, and the primary output bits and flip-flop input bits so covered. Equal to `registers.mapped` and `compared` on a `proven` check; partial, down to zeros, otherwise. `null` whenever `compared` is. |
| `unproven` | array \| null | **Additive (issue #12078).** The labels no successful query covered, in circuit order: `out.<port>[<i>]`, `reg.<name>[<i>].<PORT>`, and `defined.<name>[<i>].<PORT>` for the not-`x` assertion of a map on stored registers. It includes `violations`. `[]` when proven; `null` whenever `compared` is. |
| `mapping` | array \| null | One entry per register pair, the auditable correspondence the proof rests on (`null` as above): `names`, the stable RTL names (`name[index]`) identifying the pair on both sides, or gold's own for a pair no shared name identified (issue #12065; empty if gold has none); `type`, gold's effective cell type (gate's differs from it in reset value alone on a pair in `complemented_registers`); `gold` and `gate`, one list per flip-flop on that side of the pair, each the stable names of that flip-flop's Q net. Both lists hold one flip-flop for a pair mapped one-to-one; a list of several names flip-flops a duplicate proof joined (issue #11227). A gate flip-flop paired through `request.register_map` is listed under its own name, which need not be stable (issue #12115). |
| `violations` | array \| null | `not_proven` only: the labels of the compared bits that differ in the solver's model — `out.<port>[<i>]` for a primary output bit, `reg.<name>[<i>].<PORT>` for a flip-flop or latch input (a latch's `E` is its active-high open condition). `[]` when proven, `null` otherwise. A register-input label with no `out.` label is a pair whose present outputs agree but whose next state differs. |
| `reason` | string \| null | `not_proven`, `unsupported` and `inconclusive` only: the differing bits, the map's defect, or the timeout/error. An `inconclusive` proof that ran also states how many register pairs and bits were proven and names the first unproven labels (issue #12078). `null` when proven. |
| `hierarchy_separator_normalised` | boolean | **Additive (issue #11218).** `true` only when the register map was built with every `/` of a stable name read as `.` because the exact names left no usable map -- a flattened gate netlist's `u_c/q` is the flattened gold's `u_c.q`. `false` on every other block, including those that stopped before a map. When `true`, the `mapping` names and the `reg.<name>` violation labels are the read, `.`-separated form, and the `equiv_transition_proven` message says so. The reading is the register map's alone: it does not change stage 1's matching or top-level port names. |
| `inactive_controls` | array | Present when a mapped set/reset flip-flop was reduced to a single-control type (#12354). Each entry gives the `side` (`gold` or `gate`), `register`, and original Yosys `control` pin (`S` or `R`) proven inactive. The pin name refers to the stored bit, which may be the complement of the Liberty cell’s output. |
| `complemented_registers` | array \| null | **Additive (issue #12065).** `proven` only: the labels of the register bits proven to be stored inverted in gate relative to gold (`q[0]`; the gold flip-flop's cell name if it has no stable name), in `mapping` order. `[]` when the proof needed none, `null` on every other status. |
| `recoded_registers` | array | **Additive (issue #12355), present only when the check re-encoded a state register** (a request with `fsm_encoding` and `register_map`, and a map that got as far as the register pairing): the signal names. Their pairs are the encoded bits, so `registers.gold` counts those, not the RTL's flip-flops. |
| `elapsed_s` | number | **Additive (issue #8204).** Wall-clock seconds the check itself took on every path: all of its Yosys runs *and* the post-processing between them — the design JSON load, the register map, any duplicate-proof circuits and the comparison circuit, built and written — which are charged against the same `timeout_s` (issue #10996). The envelope also includes elapsed time from other stages that ran, including opaque-cut planning. Run-scoped bookkeeping: excluded from the `--rerun` diff like the envelope's `elapsed_s`. |

For a successful check of an `all_proven` cut, the evidence is in
`transition_check`. In other cases the check contributes one `diagnostics`
entry (following any stage-1 diagnostics): `info` `equiv_transition_proven` when it proved; `info`
`equiv_transition_not_proven` or `equiv_transition_unsupported` when the
check finds a violating state or cannot build the register map; `warning` `equiv_transition_inconclusive` for a
timeout or error. Stage 2's own diagnostics, when it runs, follow it.

**Limitation: synthesis can change the register set (issue #11130).** The
check needs one gate state bit for each gold state bit (registers a
duplicate proof joined, issue #11227, count as one). Yosys `synth` can turn a
large `case` table into a ROM and merge its address register into the ROM's
read port, so a correct netlist no longer corresponds register for register.
The check then reports `unsupported` with an `incomplete register map` reason,
and stage 2's bounded search cannot prove equivalence either. FSM re-encoding
has the same effect. For a netlist from `klt synthesize`, set
[`synthesis.memory_nordff`](synthesize.md#keeping-registers-out-of-memory-read-ports-synthesismemory_nordff)
to prevent the ROM case, or
[`synthesis.preserve_state`](synthesize.md#keeping-every-register-and-state-encoding-synthesispreserve_state)
to prevent both. The reason names both causes when the gate has more registers
than gold.

#### Reset base case (issue #10176)

In this mapped example, `equiv_make` pairs four names. The inputs `clk` and
`rst_n` are shared. The multi-bit register `state` and the output `done` each
contribute one assertion. SAT imports both at each of five steps, so the
ten log entries represent two distinct assertions.

```json
"reset_check": {
  "status": "proven",
  "signals": ["state"],
  "resets": {"rst_n": "0"},
  "coverage": {
    "paired_signals": 4,
    "non_input_pairs": 2,
    "asserted": 2,
    "imported_asserts": 2
  },
  "reason": null,
  "elapsed_s": 0.214
}
```

| Field | Type | Description |
| --- | --- | --- |
| `status` | string | `"proven"` (the re-encoding is faithful and every comparison holds from the start), `"failed"` (the map is unfaithful, or the start does not correspond — the run is `"inconclusive"`), or `"inconclusive"` (the map re-encoded no register, no start can be established — a synchronous reset none of the primary inputs provides included — a process or solver timeout, an unreadable analysis, a Yosys error — the run is `"inconclusive"`). |
| `signals` | array\<string\> | The state registers the pairing re-encodes; `[]` when the check stopped before planning its proof. |
| `coverage` | object \| null | **Issue #12453.** Counts for the reset base case, separate from the top-level `coverage`. This object is `null` when the check stops before planning a final proof. Within it, `null` means the evidence for that count was unavailable or unreadable. A measured zero is `0`. |
| `coverage.paired_signals` | integer \| null | Distinct signal names paired by the reset analysis's `equiv_make` after applying the proof's blacklist. Includes input ports. A bus counts once. |
| `coverage.non_input_pairs` | integer \| null | Paired names excluding input ports of the paired reset module. Includes outputs and internal signals. |
| `coverage.asserted` | integer \| null | How many of the `non_input_pairs` the check asserts. Each pair has one assertion comparing its two sides, regardless of width. Assertions in the design's own source are excluded. |
| `coverage.imported_asserts` | integer \| null | How many of the `non_input_pairs` have their assertion imported by the final `sat -prove-asserts` pass. Each assertion counts once across all time steps. Earlier queries contribute nothing. Assertions in the design's own source are excluded, although the same pass imports and proves them. |
| `resets` | object \| null | `{reset input: active level}` of every external reset input of the gold design the proof held active — asynchronously, or as the synchronous reset the search found (see "Reset base case") — (every other reset net is proven implied, never held) — `{"rst_n": "0"}` for an active-low reset, `{"rst[1]": "1"}` for one bit of a bus; `{}` when the start is the declared initial values alone; `null` when the check stopped before proving. |
| `reason` | string \| null | Every status but `proven`: what differs, the timeout, the error, or why no start could be established. `null` when proven. |
| `elapsed_s` | number | Wall-clock seconds the check itself took, all of its Yosys runs included (the analysis and the proof; a search between them for a synchronous reset). The envelope's `elapsed_s` includes it; run-scoped bookkeeping, excluded from the `--rerun` diff like every `elapsed_s`. |

To check coverage on either a proven or a failed base case, require all
four counts to be available, compare `paired_signals` with the expected
pair count, and check `non_input_pairs == asserted == imported_asserts`.
These counts describe the scope of the check and leave its verdict unchanged.

The check contributes at most one `diagnostics` entry: none when it
proved; else `error` `fsm_map_unfaithful`, `fsm_reset_mismatch` or
`fsm_reset_inconclusive` when its outcome turned the run `"inconclusive"`.

### Sequential counterexample shape (`"yosys-sequential"` only)

A map-based run (`request.fsm_encoding`) never has status
`"counterexample"`: a trace it finds is attached to an `"inconclusive"`
report, with `fsm_counterexample_start_unverified` (see "FSM encoding map"),
whatever `confirmed_by_simulation` says.

Present when `status == "counterexample"`, and also — exactly as the
combinational shape above — when a stage-2 counterexample was downgraded to
`status: "inconclusive"` because `confirmed_by_simulation` came back `false`
(issue #1349). Replaces the single-vector shape above with a **multi-cycle**
one, generalising it for a genuinely sequential trace:

```json
{
  "cycles": [
    { "time": 1, "inputs": { "clk": {"bin":"0","width":1,"value":0}, "d": {"bin":"1","width":1,"value":1} },
      "gold_outputs": { "q": {"bin":"0","width":1,"value":0} },
      "gate_outputs": { "q": {"bin":"0","width":1,"value":0} },
      "diverging_outputs": [] },
    { "time": 2, "inputs": { "clk": {"bin":"1","width":1,"value":1}, "d": {"bin":"1","width":1,"value":1} },
      "gold_outputs": { "q": {"bin":"1","width":1,"value":1} },
      "gate_outputs": { "q": {"bin":"0","width":1,"value":0} },
      "diverging_outputs": ["q"] }
  ],
  "diverging_outputs": ["q"],
  "first_diverging_cycle": 2,
  "confirmed_by_simulation": true,
  "simulation": {
    "engine": "icarus",
    "engine_version": "12.0",
    "four_state": true,
    "cycles": [
      { "time": 1, "gold_outputs": {"q": "x"}, "gate_outputs": {"q": "x"}, "diverging_outputs": [] },
      { "time": 2, "gold_outputs": {"q": "1"}, "gate_outputs": {"q": "0"}, "diverging_outputs": ["q"] }
    ],
    "diverging_outputs": ["q"]
  },
  "simulation_cross_check": null
}
```

| Field | Type | Description |
| --- | --- | --- |
| `cycles` | array\<object\> | One entry per captured cycle (`induction_depth` entries, or `induction_depth + reset_cycles` under `request.reset`), each the same `{time, inputs, gold_outputs, gate_outputs, diverging_outputs}` shape a single combinational vector has (see "Counterexample shape" above), plus `time` (the 1-indexed cycle number). |
| `diverging_outputs` | array\<string\> | The union of every cycle's own `diverging_outputs` — every output that diverged on *any* captured cycle. |
| `first_diverging_cycle` | integer \| null | The `time` of the earliest cycle with a nonempty `diverging_outputs`. |
| `reset_cycles` | integer | **Issue #11563, present only under `request.reset`:** `3`, the leading `cycles` the request's reset added — the reset held at its active level while every clock input is driven `0`, `1`, `0` — so the search covers cycles `reset_cycles + 1` on, and the replay's first cycle (`x`, before the reset's first edge) is followed by the solver's own. |
| `confirmed_by_simulation` | boolean \| null | Same meaning (and same `status`-downgrade-to-`"inconclusive"`-on-`false` behavior, issue #1349) as the combinational shape, but "confirmed" means the reported divergence reproduces on *some* replayed cycle, not necessarily the identical cycle index — see the `"yosys-sequential"` engine's own "Engine" section above for why (a real Verilog simulation's registers start at `x`, unlike the solver's own `-set-init-zero` assumption). |
| `simulation.cycles` | array\<object\> | The independent `iverilog`/`vvp` run's own per-cycle `{time, gold_outputs, gate_outputs, diverging_outputs}` (raw `{name: bin_string}` values, not the richer `{bin, width, value}` shape). |
| `simulation.diverging_outputs` | array\<string\> | The union of every simulated cycle's own divergence. |
| `simulation_cross_check` | object \| null | **`sim_backend: "both"` only** (#2223). The same shape as the combinational cross-check block, with `cycles` in place of `gold_outputs`/`gate_outputs`, and each `output_mismatches` entry carrying an extra `cycle` field. The start-state cycles are exactly where the declared 2-state/4-state difference shows up — `explained_by: "two_state_backend"` — because Verilator starts registers at `0` where Icarus starts them at `x`. |

## Resumable runs (`--resume`, issue #2280)

Long evidence runs die mid-way in autonomous-agent fleets (rate limits,
session reaping). `--resume` makes re-entry idempotent instead of
all-or-nothing, using the stage structure the `"yosys-sequential"` engine
already has. The full operations context — running the verb on a remote
host, retrieving the envelope, and the checkpoint-push convention — is in
[`guides/remote-evidence-runs.md`](../guides/remote-evidence-runs.md).

With `transition_first`, every attempt checks the transition relation before
consulting a stage-1 checkpoint. An early proof leaves `resume.resumed_stage`
at `0`. If the check falls back, stage 1 can reuse its usual verified record.

**What commits, what resumes:**

- When stage 1 (the `equiv_make`/`equiv_induct` induction proof, including
  its bounded cut-point refinement loop) reaches a classified outcome, the
  run commits `.klt/equiv/stage1.commit.json` **atomically** (temp file +
  `os.replace`, the same never-partially-written discipline `klt sim`'s
  checkpoint uses). The record carries:
  - `fingerprint` — SHA-256 over the inputs to stage 1. For a proof
    without an elaboration pin, the fingerprint uses per-side fields. It
    includes the **content hash and Verilog frontend mode** of each source
    in request order, the top, the effective liberty file (issue #10194),
    and any `parameters`, `defines`, or `flatten_separator`
    (issues #3466, #10879, and #11118). A side's declared-module files (issue
    #9652) count too. With `opaque_cut` (issue #10869), so do the selected
    instance and a digest of the prepared design each side's proof reads, so
    editing an included header also discards a cut's record. That digest
    ignores source directories. So does `opaque_cut_two_state_outputs`
    (issue #12039): a record made without it is not adopted with it, nor the
    reverse.
    The fingerprint also covers `port_map`, `engine`, `engine_version`,
    `induction_depth`, `sim_backend`, and `timeout_s`, and the request's
    `reset` when it names one (issue #11563): a record committed under
    another reset, or none, is discarded rather than adopted.
    Source order matters because a later file sees an earlier file's
    `` `define ``. The mode distinguishes SystemVerilog (`.sv` and `.svh`,
    case-insensitive) from plain Verilog even when two files have identical
    bytes. These per-side fields are independent of the checkout path.
    A change in the reported Yosys version token also invalidates the record.
    Builds with different Git revisions can report the same token, and two
    unavailable versions both hash as `null`.
    Stage 1 also fingerprints its proof recipe version. On upgrade,
    `--resume` discards a checkpoint whose fingerprint omitted that
    version or used a different one, even with identical inputs. The next
    run can reuse the checkpoint written by the current recipe. Version 2
    checks the declared input files before committing stage 1. A record from
    an earlier version could have fingerprinted different bytes than Yosys read.
    Version 3 imports Liberty set/reset flip-flops as the file states them
    (issue #12114), version 4 the latches too (issue #12155), and version 5
    stops at blackbox instances the request did not declare (issue #10911).
    The **elaborated RTLIL digest** replaces the per-side fields when a proof
    has an FSM map (issue #10176) or when its run directory needs quoting
    and it has no opaque cut. A mapped proof also fingerprints the **map bytes**.
    On resume, klt rebuilds the elaboration before consulting the record.
    An edit to an include or memory image that changes the RTLIL invalidates
    the checkpoint. Yosys embeds source paths and its version in RTLIL, so
    moving the inputs or changing Yosys builds can also invalidate it.
  - `classification` — `"all_proven"` or `"unproven_cells"`.
  - `blacklist` / `refinements` — the cut-point refinement loop's exact
    outcome (issue #1353), so a resumed run reconstructs the
    `equiv_cutpoint_refinement` diagnostic byte-identically.
  - `partial` — `false` on a commit; `true` on the marker a timed-out or
    failed stage attempt leaves (see below).
- `klt equiv <request> --resume` then re-enters from that record instead
  of restarting. An **`all_proven`** record skips stage 1. A cut then runs
  the register-transition proof again. A mapped run repeats its reset
  base case. Each must succeed for the run to report `"equivalent"`.
  An **`unproven_cells`** record re-enters at the register-transition check
  (issue #8185), which proves the actual netlist pair again, and then at
  stage 2 (the bounded counterexample search) when the check does not
  prove. The check commits no record of its own — a resumed run never
  inherits a `proven`, it re-derives it — so its block and artifacts are
  byte-identical to the uninterrupted run's. Stage 2 itself always re-runs
  when it is the re-entry point — it runs at most once per run and is
  bounded by the same `timeout_s`, and its result (including the
  counterexample's independent simulation replay) is re-derived
  deterministically.
- Anything else re-runs stage 1 from scratch. A discarded record is never
  silent: `diagnostics` carries a warning-severity
  `resume_stage_record_discarded` entry naming the reason, and `resume.
  resumed_stage` stays `0`.

**Verilog file dependencies** (issue #10903). When the checkpoint pins
the elaborated RTLIL or an opaque cut's prepared designs, `--resume` can
reuse stage 1 across an unchanged include or memory image.

For the remaining proofs, the fingerprint covers the files the request
names. An edit to a header or memory image can change the verdict while
leaving that fingerprint unchanged. On `--resume`, `klt` scans both sides'
`sources` and `blackbox_verilog` files, decompressing gzip input first and
ignoring carriage returns as Yosys does. A literal `` `include ``,
`$readmemb`, or `$readmemh`
discards the record, even when mentioned in a comment.

Conditional compilation and standalone uses of simple object-like defines
(for example, `` `define WIDTH 8 ``) can still resume. Stage 1 re-runs when
the scan encounters preprocessing it cannot interpret, including function-like
macros, token pasting, or line continuations. An unreadable source also
requires a fresh proof. In each case `resume.resumed_stage` stays `0`, and
the `resume_stage_record_discarded` warning names the side, file, and reason.

**Partial artifacts can never satisfy a verdict check** (issue #2280's
negative-control criterion, enforced structurally in `equiv.py` and pinned
by `tests/test_equiv_resume.py`):

- A stage record is adoptable only if it is `partial: false`, structurally
  intact (right stage, valid classification, well-typed blacklist and
  refinement count), fingerprint-matched to *this* request, and — the
  integrity core — **corroborated by its own committed log bytes**: an
  `all_proven` record requires Yosys's `Equivalence successfully proven!`
  line in `equiv_seq_stage1.log`; an `unproven_cells` record requires
  unproven-`$equiv` report lines and the success line's absence. A
  fabricated, truncated, or doctored record fails this and is re-run
  past, never trusted. (An `unproven_cells` record additionally requires
  the committed `equiv_seq_netlist.v` — stage 2's input — to still be on
  disk.)
- **A record whose `blacklist` names a top-level port is never adopted**
  (issue #10975). The refinement loop never drops a port, so such a record
  was committed by a build whose port parser could not read that port's
  declaration (`signed` ports, before issue #10963), and the
  `all_proven` classification beside it is the false `"equivalent"` that
  fix corrected. Even when the fingerprint matches, the loader checks the
  blacklist against the netlist committed beside it. For a nonempty list,
  it reads the `gold` ports from `equiv_seq_netlist.v` with the current
  parser and discards the record when a blacklisted name is one
  of them, or when the ports cannot be established at all: the netlist is
  missing or unreadable, the port parser fails, or no ports are found for
  `gold`. The discard reason is reported in the
  `resume_stage_record_discarded` warning like any other, stage 1 re-runs,
  and its own commit replaces the record. A `blacklist` of internal wires
  only, or an empty one, is adopted as before. Pinned by
  `tests/test_equiv_resume_blacklist.py`.
- **An envelope is never partial.** A run that dies mid-way emits no JSON
  at all; what it left behind says `partial` on itself. A committed
  `--format json` envelope exists only for a run that reached a verdict.
  The only code path from a stage record to an envelope `status` runs the
  full validation above.

**Checkpoint ownership.** A sequential run reads and validates the checkpoint
while holding the writer lock. A completed run leaves the record beside the
evidence files that authorize it. Before a later run can replace those files,
it copies them into its attempt directory and points the record there
(`evidence_dir`). A newly committed stage 1 points at its own attempt until
the run finishes. A failed or killed retry therefore leaves the last committed
checkpoint resumable, and killing a run after stage 1 commits still permits
stage-2 re-entry. For a record without `evidence_dir`, the loader checks
the evidence files beside the record and applies the same fingerprint check.

**Byte-identity and its declared exceptions.** A resumed run's envelope is
byte-identical to an uninterrupted run's except in:

- `elapsed_s` — the envelope's and the `transition_check` / `reset_check`
  blocks' alike (issues #8204, #10176): wall-clock bookkeeping, never
  evidence;
- the `resume` block itself — present only under `--resume`;
- `artifacts.attempt_dir` — a new directory for every run;
- when the resume happens on a different host: `provenance.klt_version`
  (install identity, a field `--check`/`--rerun` already excludes as
  volatile). An adopted record has the same `engine_version` value as this
  run, including when both version probes returned `null`.

Nothing else may drift. `tests/test_equiv_resume.py::
test_killed_run_resumes_from_committed_stage_artifacts` (with its
`all_proven` and refinement-reconstruction variants) pins this against an
uninterrupted control run. That includes `coverage` (issue #11252): a
resumed run reads its `$equiv` counts and paired registers off the adopted
stage-1 log and blacklist rather than a Yosys run that did not happen, so
they are the uninterrupted run's values.

**The combinational engine** is a single Yosys subprocess — there is no
earlier stage artifact to re-enter from, so `--resume` is accepted,
re-runs its one stage, and reports `resume.resumed_stage: 0` with
`record_path: null`. Kept uniform so an agent fleet can issue one retry
command regardless of engine.

## `--check` / `--rerun` (issues #2224 + #2280)

`klt equiv` joins the shared committed-evidence verification contract
(`drc`/`lvs`/`extract`/`synthesize`/`place-and-route`/`signoff` — see
[`../json-contract.md`](../json-contract.md)'s "Verifying committed
evidence" table), built on the same `src/klayout_tools/_report_verify.py`
machinery:

```
klt equiv <request> --check <report>           # cheap mode: verify proof inputs
klt equiv <request> --check <report> --rerun   # full mode: re-run and diff
```

`klt equiv`'s report echoes its resolved inputs (`gold`/`gate` sources)
and provenance hashes but not the request document itself, so — exactly
like the #2224 flow verbs — the request stays positional alongside
`--check`, and the question answered is "does this committed record still
reproduce *from this request*".

- **Cheap mode** re-resolves the request's gold/gate sources (the same
  `_resolve_side` a run uses) and re-hashes them, comparing against the
  report's `provenance.input.content_hash`. For a multi-source report from
  releases through 0.10.0, the check also accepts the digest computed in
  relative path sort order. In that case `expected` holds the recorded digest
  and `actual` holds the current one. It then compares
  each side's `defines` and `parameters` (issue #9668): four more
  `checks[]` entries — `gold.defines`, `gate.defines`, `gold.parameters`,
  `gate.parameters`, in that order after the content hash, so no earlier
  position moves — each the report's own `gold`/`gate` echo against what
  the request resolves to. They are request values, not files, so no
  content hash covers them, and without this comparison a committed
  `equivalent` report read as `match` against a request whose dropped
  define flips the verdict. A dropped, added or changed value reports
  `drifted` naming `<side>.<field>`; a recorded value that is absent (a
  report predating the echo) counts as `{}`, so such a report matches only
  a request with no override. A side whose report or request gives a
  `flatten_separator` adds a `<side>.flatten_separator` entry after the
  file checks, comparing the effective values (the default is `.`).
  For a report without an elaboration pin, the content-derived hashes support
  verification of a **retrieved remote-run envelope**. The report may carry the
  remote host's absolute paths and `--check` still verifies it against
  local copies of the same sources (see
  [`guides/remote-evidence-runs.md`](../guides/remote-evidence-runs.md)'s
  round-trip).
  - **A side's other input files are checked the same way** (issue
    #9665): its `liberty`, its `liberty_fallback` and its
    `blackbox_verilog` / `blackbox_liberty` entries, the request's
    `fsm_encoding` map (#10176) — and including the
    `liberty` a top-level `pdk` selector resolved, which cheap mode
    resolves by the same lookup the run used (issue #10194), so a
    changed or replaced selected file drifts too. A gate-level verdict
    is a function of a liberty's `function` strings (a fallback is read as
    logic too), of which modules a blackbox file makes opaque, and of
    which gate state an encoding map calls which RTL state, and
    `content_hash` covers none of them, so the report also records
    `provenance.input.aux_content_hash` and `--check` compares it, as one
    more `checks[]` entry after those four: an edited file reports `status: "drifted"` naming that field in
    `checks[]`, while `content_hash` still matches. Before #9665 that
    case read `"match"`. A report that recorded the digest is always
    compared against the request as it stands now, so a request that has
    since dropped such a file drifts too.
  - **`reset` is compared the same way as the side values** (issue
    #11563): when the report echoes one or the request names one, one
    more `checks[]` entry follows the separator entries (and any
    opaque-cut ones), `field: "reset"`, the echo against what the request resolves to. A changed
    level, a dropped reset or an added one is `drifted` naming it;
    neither having one adds no entry, and the `"yosys"` engine ignores
    the field, so its reports never drift on it.
  - **`register_map` is compared likewise** (issue #12115): when the report
    echoes one or the request names one, one more `checks[]` entry follows,
    `field: "register_map"`. A changed, dropped or added entry is `drifted`.
  - **`assume` and `three_valued` are compared too** (issue #11739): when the
    report echoes one or the request turns one on, an entry named for it
    follows any `reset`, `ignore_gold_x` and `register_map` checks. Adding,
    dropping or changing either field is `drifted`. Expressions are compared
    as text, so a respelling counts. `--rerun` diffs the same two fields.
  - **`ignore_gold_x` is compared too** (issue #11742): when the report
    or the request turns it on, one more `checks[]` entry follows any
    `reset` one, `field: "ignore_gold_x"`, the report's echo (absent reads
    as `false`) against the request's. A changed policy is `drifted` with
    identical sources. Strict on both sides adds no entry, so reports saved
    before the field existed verify as before. A full-mode re-run sees the
    same change as `ignore_gold_x` / `gold_x_outputs` in `drift[]`.
  - **A report written before #9665** records no digest of those files.
    There is nothing to compare, which is not drift: the sources still
    verify, `status` stays `"match"` and the payload carries a `skipped`
    list naming `provenance.input.aux_content_hash`. Read that `match` as
    a partial verification — the liberty, fallback and blackbox files are
    unverified — and regenerate the report to pin them. A request that
    declares none of them gets no such entry, and its payload is
    unchanged.
  - **Cheap mode reads neither `coverage` nor
    `provenance.input.source_hashes`** (issue #11252): a report committed
    before that change is accepted exactly as before, and one committed
    since is verified by `content_hash` alone — which `source_hashes` is a
    breakdown of, so there is nothing further to compare.
  - **The opaque cut is compared as a value too** (issue #10869): after the
    aux entry come `gold.opaque_cut` and `gate.opaque_cut`, the report's echo
    of the selection -- one instance name, or every name of a list in order
    (issue #11639) -- against the request's `opaque_cut`. They appear
    only when the request or the report carries a cut, so every other
    request's payload is unchanged; a dropped, added or renamed selection
    reports `drifted` naming `<side>.opaque_cut`. The cut is therefore
    verified both ways: cheap `--check` sees a changed selection without
    running Yosys, and a full-mode re-run re-plans it. When the request or
    the report carries the two-state assumption (issue #12039),
    `gold.opaque_cut.assumes_two_state_outputs` and its `gate` counterpart
    follow, and report `drifted` when only one side of the comparison has it.
  - **A map is never skipped** (#10176). Every run that read an
    `fsm_encoding` map recorded the digest, so a report without it was
    proved without the map, whenever it was written. A request that names
    one reports `status: "drifted"` against such a report, with `expected:
    null` on the `provenance.input.aux_content_hash` entry and no `skipped`
    list.
  - **Proofs that used the elaborated inputs require their digest.**
    Mapped sequential proofs require `provenance.input.elaboration_hash`.
    A mapless sequential proof also requires it when the original run
    directory needed quoting and the proof had no opaque cut. A missing
    digest reports `drifted`. After the file and request-value checks pass,
    `--check` recomputes a recorded digest by asking Yosys to elaborate the
    current request in a temporary directory. A different digest reports
    `drifted`. Use the original source paths and Yosys build to verify
    elaborated evidence.
  - **A digest that cannot be recomputed is `unverifiable`, not drift**
    (#12009): nothing was compared. That covers a missing `yosys`, a Yosys
    error, a timeout of the elaboration or of the opaque-instance check, a
    report with no positive `timeout_s`, a temporary directory that cannot be
    written, and inputs or their directories changing while they are read.
    `status` is `"unverifiable"` (exit `4`), and the
    `provenance.input.elaboration_hash` entry of `checks[]` carries `status:
    "unverifiable"`, `actual: null` and a `reason` string. A source edit that
    stops Yosys from elaborating reports this too: the entry is not a claim
    that the inputs are unchanged.
- **Full mode** (`--rerun`) re-runs the proof the request declares and
  diffs verdict-bearing fields against the committed report, excluding
  the shared volatile identity set (`provenance.klt_version`,
  `provenance.klayout_version`, `provenance.pdk.version`, and the Yosys
  `engine_version` token), this verb's own host-local binary paths
  (issue #2423 — `yosys_binary` and
  `counterexample.simulation.iverilog_binary`/`vvp_binary`: a second host
  resolving the identical tool at a different path is not a change in what
  was proved/replayed, the same reasoning `klt lvs`'s
  `environment.netgen_binary` exclusion documents), plus this verb's
  run-scoped bookkeeping: `elapsed_s`, `artifacts.attempt_dir` and the
  `resume` block. Its known
  limitation is the mirror
  image of cheap mode's strength: the echoed `gold`/`gate` paths are
  absolute, so a full-mode re-run on a different host legitimately drifts
  on those paths even when the verdict is identical. Cheap mode supports
  relocation for reports without an elaboration pin. Pass
  the same `--timeout-s`/`--sim-backend` the original run used (the
  response does not echo them). A report written before #9665 lacks
  `provenance.input.aux_content_hash`, so for a request that declares a
  liberty, fallback or blackbox file a full-mode re-run names that field
  in `drift[]` once — the fresh report grew it. Regenerate the report to
  clear it. Likewise (issue #10194) a report written before the `pdk`
  selector existed, for a request that carries one, names
  `provenance.pdk` and `provenance.deck` in `drift[]` once. The
  `coverage` block, `provenance.input.source_hashes` (issue #11252) and
  `provenance.input.aux_hashes` (issue #12330) are
  handled the other way round, as `klt lvs --check --rerun` handles a
  request-echo field it grew: a committed report that lacks one never
  carried it, so it cannot have drifted, and each of the three the committed
  report lacks is left out of the diff (the key is absent; an explicit
  `null` is a value the report states, and is diffed). A report committed before
  those fields therefore re-runs as `match` for an unchanged request instead
  of reading the richer fresh report as a changed verdict — `drift[]` is `[]`,
  and the fresh report, embedded as `fresh`, carries them. Once a committed
  report carries them they are evidence like any other: a changed source names
  `provenance.input.source_hashes.<side>.<i>.sha256` beside
  `provenance.input.content_hash`, a changed auxiliary file names
  `provenance.input.aux_hashes.<group>.<i>.sha256` beside
  `provenance.input.aux_content_hash`, and a changed `$equiv` tally names its
  `coverage` field.
- **Exit codes in verification mode** reuse the run mode's numeric
  vocabulary, the same deliberate reuse `klt drc --check` and
  `klt synthesize --check` make (issue #2224): `0` = `status: "match"`,
  `3` = `status: "drifted"` (naming which hash moved or which fields
  changed), `4` = `status: "unverifiable"` (cheap mode could not recompute
  the elaboration digest; see above), `1` = the report could not be verified
  at all (missing, unparseable, unresolvable request). A gate must treat `4`
  as not verified. A recorded hash of `null` is never
  a pass — a report predating `content_hash` renders `"drifted"`, never a
  false `"match"`; one predating `aux_content_hash` is the `skipped` case
  above.

## Timeout and the inconclusive verdict

`--timeout-s` (or the request's own `timeout_s`) bounds every
`yosys -s <script>` subprocess via Python's own `subprocess.run(...,
timeout=...)` — the same mechanism `klt sim`'s `_run_corner` already uses
for `ngspice`. A killed process supplies no proof. Its log contains the
stdout and stderr captured before termination, even if the last line is
incomplete. The timeout takes precedence over any verdict text in that log.
Yosys's own `sat -timeout` also bounds solver time and can produce a
`solver_timeout` diagnostic on a completed process.

Under `"yosys"` with `ignore_gold_x`, the output scan is a separate run after
the proof with the same budget; if it times out, `gold_x_outputs` is `null` and `status`
stays as the proof left it.

Under `"yosys-sequential"` the budget is per stage — stage 1, the
register-transition check (issue #8185), stage 2, and the reset base case
for a map-based run (issue #10176). Runs that pin the elaborated RTLIL
charge elaboration to stage 1. Both the reset and register-transition checks
cover their Yosys runs (for the latter: the analysis, any duplicate proofs
(issue #11227) and the proof, including the group queries of issue #12078,
which share this one budget) and the Python work for loading design JSON,
planning the proof (the register map included), and writing proof inputs.
Each check includes this time in its `elapsed_s`. The budget is checked as each of those phases ends — a running `json.load` cannot be
interrupted, so one phase can overshoot it by its own length — and once it
is spent the check stops `"inconclusive"`, naming the phase that spent it,
without starting the proof run. An `opaque_cut` planning pass (issue
#10869) takes the same budget before stage 1, including its Yosys runs and
Python validation. The planner checks the remaining time between instances,
before each subprocess, and before stage 1. If it times out no proof was
built to judge, so the run is an application error (exit `1`), not an
inconclusive verdict. Without a cut, the opaque-instance check has its own
budget on both engines. It runs before the proof when the request declares a
blackbox, and otherwise only after a proof script stopped at an instance
("Opaque instances" below). Either way its timeout ends the run with
`process_timeout` and an `"inconclusive"` verdict.

Which proof stage timed out decides what happens next:

- **The reset base case times out** (after stage 1 or the transition check
  proved a mapped pair): the run is `"inconclusive"`, never `"equivalent"`, with the
  `error` `fsm_reset_inconclusive` diagnostic naming the timeout.

- **Stage 2 times out** (or the `"yosys"` engine's single run does): the
  run ends `"inconclusive"` there, and the `error` `process_timeout`
  message says the proof is inconclusive. A worst-case run that gets here
  may take up to 3x this budget for the sequential proof stages, plus
  the opaque-instance check or cut planning when applicable.
- **The transition check times out.** If Yosys is killed or
  post-processing exhausts the budget, and the bits are not all proven in
  groups (see "Proving in groups"), the check emits the warning
  `equiv_transition_inconclusive`; `transition_check.proven` and `unproven`
  say how far it got. With `transition_first`, stage 1 follows
  under its own budget. An `all_proven`
  cut ends `"inconclusive"`. If stage 1 left unproven cells, stage 2 runs.
- **Stage 1 times out** (issue #8204). The report records `process_timeout`
  and stage 2 is skipped. In the default order, the transition check gets
  its full `timeout_s`. A proof can still establish equivalence, subject to
  any required reset base case. If the transition check already ran first,
  its result is reused and the verdict is `"inconclusive"`. The stage-1
  record is marked `partial: true`. A resumed run cannot adopt its log.

## `(* whitebox *)` modules (issue #10929)

Both engines compare each side as **one flattened module**. Yosys's `flatten`
keeps an instance of a module marked `(* whitebox *)`, and the passes before
it (`hierarchy`, `proc`, `memory_map`) skip that module as well. With the
instance left in place, `"yosys-sequential"` paired it as a source shared by
both sides: its inputs and its body were never compared, so two designs that
differed only inside the module reported `"equivalent"` (the `"yosys"` engine
aborted with `No SAT model available`). Every proof script now reads each
side's Verilog with `read_verilog -nowb`, which deletes the attribute as the
file is read, so the module is derived, lowered and flattened like any other.

- A difference inside a `(* whitebox *)` module — its body, or what feeds an
  instance of it — ends `"counterexample"` on both engines, with the module
  nested in another and with the attribute on the top module itself.
  Identical designs still prove `"equivalent"`.
- A flip-flop inside the module is compared on `"yosys-sequential"`, and
  reaches the `"yosys"` engine's combinational-only scope error instead of
  hiding from it.
- A module-qualified parameter override (`sub.W`, which reads the sources
  with `-defer`) is handled the same way.
- A module **declared** through `blackbox_verilog` is the exception: it is
  read `read_verilog -lib -nowb` and stays an opaque instance whatever
  attribute its stub carries. Its stub body is never used as the macro's
  logic ("Opaque instances" below).
- `klt synthesize --verify-equivalence` runs the same scripts, so its proof
  compares a `(* whitebox *)` module as logic whenever both sides define it.
  `klt synthesize` now reads its own sources the same way (#10949), so its
  netlist carries the module's mapped logic and the proof reaches a verdict
  instead of the gate side's elaboration error.

**Recheck earlier `"equivalent"` verdicts for designs with a `(* whitebox *)`
module.** Run `klt equiv <request>` once without `--resume` so Yosys
checks the logic that the earlier proof skipped. For checkpoint compatibility
across upgrades, see "Resumable runs" above.

## Opaque instances (issues #9652, #10887, #10911)

A side with an opaque module — a hard macro — elaborates, but neither engine
can *prove* anything through an instance of it: Yosys has no SAT model for a
cell with no logic. **An instance on either side outside a validated
`opaque_cut` ends the run `status: "inconclusive"` (exit `4`) with no proof**,
and a diagnostic

```json
{"severity": "error", "code": "opaque_cell_unprovable",
 "message": "cell 'gold.u_sub.u_sram' instantiates 'sram_256x32', a declared blackbox with no logic model (a hard macro): the proof cannot reason through it, so equivalence is neither proven nor refuted -- inconclusive, not 'equivalent'; gate instantiates no declared blackbox; to prove the logic around one macro, use yosys-sequential with opaque_cut"}
```

- **What is opaque.** Every module of a `blackbox_verilog` or
  `blackbox_liberty` file, and every module the `sources` themselves make a
  black box, whether or not the request declares any (issue #10911):
  - a module with `(* blackbox *)` set, written inline or in an `` `include``d
    file;
  - an **empty module**: Yosys marks a module with no body `blackbox` on its
    own. This covers a sink written only to silence a lint warning; put
    `(* blackbox = 0 *)` on such a module to have it compared as (empty) logic;
  - a port-less physical-only stub (`(* blackbox *) module tapcell();
    endmodule`) once instantiated, although it connects to nothing.

  A `(* whitebox *)` module in `sources` is logic ("`(* whitebox *)` modules"
  above).
- **When the check runs.** A request that declares a blackbox is checked
  before any proof. Any other request is proven as usual, but every proof
  script asserts, after `hierarchy` and `proc` and before the first
  `opt_clean`, that nothing instantiates a black box
  (`select -assert-none =* * %d %C * %i`). When that assertion fails, the
  script stops and the same check runs to name the instances. A design with no
  such instance launches no extra Yosys run.
- **The check.** Without a cut, both engines elaborate each side — the same
  reads, `hierarchy -check`, `proc` — and dump the design as JSON *before*
  the `opt_clean` of the regular side preparation, the pass that would
  otherwise remove an instance whose outputs nothing reads. The dump is
  walked from the top module, so an instance nested in a submodule is found
  like a top-level one and reported by its path (`gold.u_sub.u_sram`).
  The check uses the side's `flatten_separator`. With a cut it reads the
  planner's hierarchy before flattening can erase a stub. It skips only
  the selected instance paths. An unselected copy of the same submodule
  is still checked.
  Every module of a declared file counts as opaque, whatever its attributes:
  `-lib` reads a `(* blackbox=0 *)` stub empty too. Any other module counts
  only when Yosys reads its `blackbox` or `whitebox` attribute as set, so a
  zero-valued attribute on real RTL leaves that logic in the proof. A
  declared stub named as a side's `top` counts too, although it is not an
  instance: the diagnostic says "the top module of gold is ...".
- **A validated input revision.** Without a cut, the first Yosys run
  discovers the files both sides read, including transitive headers and
  memory initialization files. A second read must use those same inputs
  and elaborate the same designs. Declared inputs come from their private
  copies; live dependencies' file identities, change times and symlinks must
  stay stable during the validating read, and no directory above them may
  move. This catches a shared file replaced between the reads of gold and
  gate, even if both passes elaborate the same inconsistent pair. If only a
  directory moved, the check can retry validation within its timeout.
  An observed input change or repeated directory instability ends the run
  with exit `1` (`changed during the opaque-instance check`); if its timeout
  budget expires first, the check reports `inconclusive`.
- **What counts as a moved directory** (issues #11866, #12009). Creating or
  removing any entry changes a directory's change time. On Linux that alone
  does not repeat a read, and neither do unrelated entries created at several
  levels beside or above the inputs. A directory counts as moved when its
  device or inode differs, or when inotify reports that it was renamed.
  Change times alone cannot tell the last case from two busy levels: a rename
  away and back changes the directory's and its parent's, as do entries
  created in both. So where a directory cannot be watched, the read is
  repeated whenever both changed. That is the case on network and FUSE file
  systems, whose moves by another machine inotify does not report, when the
  directory is not readable, and when no inotify instance or watch is left.
  This relies on the file system updating a renamed directory's change time,
  as ext4, XFS, Btrfs and tmpfs do. On other platforms any directory change
  counts. The same rule covers opaque-cut planning. The private input copy does
  not compare directories: it checks the files it opened (see "Input edits").
- **One source for the proof.** For a request that declares a blackbox, the
  check also writes each side's elaborated
  design as RTLIL (`equiv_opaque_{gold,gate}.il`, or `equiv_seq_opaque_*` for
  the sequential engine), and every proof stage reads those files, not the
  sources. A file a source reads without the request declaring it (an
  `` `include `` or `$readmem` file) therefore cannot resolve to other content
  between the check and the proof. For a sequential run with an FSM map or
  a quoted run directory, `--check` repeats the elaboration used by the proof.
  If an unselected macro stops such a run before stage 1, the recorded
  `elaboration_hash` covers the two inspected designs.
- **What is named.** One diagnostic per side with an unselected instance,
  gold first, naming the shallowest such instance in sorted name order
  and its module. A one-sided diagnostic says when the other side has no
  other declared blackbox. A `(* keep *)` on the instance changes nothing.
- **Why it is not left to Yosys.** Left to itself, `opt_clean` dropped an
  instance with no used output from the proof, and `"yosys-sequential"` treats
  a surviving one as a shared free source whose inputs no proof compares — so
  a pair that differed only at the macro, or where one side lacked it, could
  be reported `"equivalent"` (issue #10887). The check does not compare the
  instances either: even identical ones on both sides leave the run
  `"inconclusive"`, since nothing has been proved about them.
- **Artifacts, time and `--resume`.** A stopped report's
  `artifacts.script_path`/`log_path` name the check's own script and log
  (`equiv_opaque.ys` / `equiv_opaque.log` or `equiv_seq_opaque.ys` /
  `equiv_seq_opaque.log` for the sequential engine). The `netlist_path` and the
  `"yosys-sequential"` stage-2 and transition artifacts are `null`, since no
  stage ran. With a cut the script and log come from planning and its
  elapsed time includes the check. Otherwise the check's two Yosys runs
  count in `elapsed_s` and share their own `timeout_s` budget, as does the
  proof run that stopped at an undeclared instance. A timeout gives the
  `process_timeout` diagnostic and a Yosys elaboration error gives exit `1`.
  `--resume` runs a declared check before it reads a stage record, and ignores
  records committed before proof scripts stopped at undeclared instances, so an
  `all_proven` record from before either check existed is never adopted into
  `"equivalent"`.

For a request that declares no blackbox, any other failure — including a
`No SAT model available for cell <name> (<type>)` abort — stays the exit-`1`
application error it always was. A proof of a request with a declaration that
stops at such an abort anyway is classified as `opaque_cell_unprovable`.

To prove the logic around one or more macros, select their instance names
with `opaque_cut` on the `"yosys-sequential"` engine.

### Proving around one macro or several: `opaque_cut` (issues #10869, #11639)

```json
{
  "gold": {"sources": ["seq.v"],      "top": "seq", "blackbox_verilog": ["sram_stub.v"]},
  "gate": {"sources": ["seq_gate.v"], "top": "seq", "blackbox_verilog": ["sram_stub.v"]},
  "engine": "yosys-sequential",
  "opaque_cut": "u_sram"
}
```

A string cuts that one instance. A list (issue #11639) cuts every instance
it names, of one declared module or of several, and is read in name order:

```json
{
  "gold": {"sources": ["seq.v"],      "top": "seq", "blackbox_verilog": ["mem_stub.v", "rom_stub.v"]},
  "gate": {"sources": ["seq_gate.v"], "top": "seq", "blackbox_verilog": ["mem_stub.v", "rom_stub.v"]},
  "engine": "yosys-sequential",
  "opaque_cut": ["u_mem_b", "u_mem_a", "u_rom"]
}
```

**What is proven.** After each side is elaborated and flattened, each named
instance is replaced by module ports: every **output** of a macro becomes a
top-level **input** that `equiv_make` shares between gold and gate — an
unconstrained value, free on every cycle — and every **input** of a macro
becomes a top-level **output**, compared bit by bit like the design's own
outputs. The proof starts with corresponding register values and covers every
sequence of macro-output values, including what the macro samples on its
first clock edge. In the report and in a `counterexample`, the new ports are
named `<instance>.<port>` (`u_sram.A`, `u_sram.Q`).

An `"equivalent"` cut requires a `"proven"` register-transition check,
including when stage 1 reports `all_proven` or `--resume` reuses that record.
It pairs every flip-flop with one of the same type and compatible declared
initial values (flip-flops a duplicate proof joined, issue #11227, count as
one). Each pair without an initializer starts at a shared arbitrary bit. The solver checks all observable outputs and every flip-flop input for
every corresponding state. A stage-1 proof whose registers cannot be paired
or whose transition check fails ends `"inconclusive"`. The
`transition_check` block records the mapping or explains why it failed.

**The assumption.** That is a claim about the two designs *with the instance
removed*, not about the two complete designs. `"equivalent"` means gold and
gate agree on everything around the instance **provided it is the same macro
on both sides** — the same module, declared the same way, with the same
parameter values. The proof cannot check that the macro behaves the same; it
assumes it, and the report says so (`gold.opaque_cut.assumes_same_macro`, and
an `opaque_cut:` line under `status:` in `--format text`). A
`"counterexample"` is relative to
the cut in the same way: the solver chooses the macro's outputs freely, so a
trace it finds need not be reachable through the real macro. Read a mismatch
as "the logic around `u_sram` differs" and a match as "equivalent under the
same-macro assumption" — never as evidence that two different macros behave
alike.

**What is checked first.** The selection is validated before any proof is
built: each side is elaborated the way the proof will elaborate it, and every
named instance is read out of the result, each with every check below. A
macro with parameters is then elaborated once more on its own, so the sides
are compared on what the macro *becomes* -- dependent parameter defaults and
parameterized port widths included -- not on its default declaration. A list
selection cuts one instance or several (issue #11639): an instance that is
missing or incompatible on either side is an error for the whole request, so
no proof is built around the instances that were fine. Each of the following
is an application error (exit `1`) whose message names `request.opaque_cut`
and the instance; no proof is constructed, so none of them can end
`"equivalent"`:

- no instance of that name on one of the sides after flattening. The message
  lists the instances of a declared blackbox that *are* there, which is also
  the list to choose the rest of a selection from. A nested instance is named
  by its flattened path (`u_a.u_sram`); an instance of a
  module that has logic has already been inlined and cannot be cut. The path
  is spelled as `flatten` spells it: a side with `flatten_separator: "/"`
  names it `u_a/u_sram`, which is also how a flat netlist with escaped names
  has it. The instance must have the same name on both sides;
- for any one named instance, the two sides instantiate different modules;
- the module is not a declared blackbox. The cut requires a set
  `blackbox` attribute. The pre-proof check still flags an unselected
  declared stub with `(* blackbox = 0 *)`;
- the two interfaces disagree: a port only one side has, or a port whose
  direction or width differs at the instances' parameter values (`[W-1:0]` on
  one side and `[3:0]` on the other, instantiated with `#(.W(2))`), or a port
  declared `signed` on one side only, which changes how a narrower port is
  extended into its connection;
- the two instances differ in an elaborated parameter value, whether it was
  set (`#(...)`, `defparam`) or follows from another (`parameter MODE =
  WIDTH`). A macro can observe a value's width and signedness, so both are
  compared: `.MODE(1'b1)` differs from `.MODE(8'b1)` on an untyped parameter,
  and `-1` from `32'hffffffff`. Writing a default out is no difference when it
  elaborates to the same value and type. The cut accepts untyped values,
  `integer`, and integral parameters with a literal `[N:0]` range. Other
  declarations, including real values, two-state types, and implicit-width
  sign qualifiers, can lose type or value information in the planning dumps;
- a non-blackbox child remains under the top after flattening (for example,
  because of `keep_hierarchy`), or a generated port would reuse an existing wire;
- the two default port widths would expose different numbers of bits;
- a port of equal width numbers its bits differently (`[3:0]` against
  `[0:3]` or `[4:1]`). Pins are paired by position, but a macro names them by
  index. A Verilog macro port must be a scalar or declare one packed
  range directly. For a multidimensional port such as `[1:0][1:0] A`, or a
  port declared through a typedef, the flattened bit count omits information
  needed to pair the physical pins. The planner rejects those layouts;
- a net in either flattened design has conflicting drivers. The planner
  checks each bit before Yosys merges wire aliases. Even a spare wire driven
  by two assignments can cause Yosys to treat their sources as the same net.
  This check also covers macro outputs on buses with complementary tristate
  enables;
- on either side, a macro input is fed by a cone containing a tristate
  buffer, an undriven net, or a `z` or `x` that can reach the pin through
  logic. This includes mux arms (`sel ? d : 4'bx`), memory contents, and
  write data. A variable bit-select, part-select, or memory read must stay
  within bounds for every possible index. For example, a two-bit index can
  select any bit of a four-bit vector, while a three-bit index can select a
  missing bit and produce an unknown value even inside a case equality.
  The planner also checks whether a divisor can be zero. Other operations
  whose outputs it cannot establish as defined are refused in the input cone. The check is conservative
  about which branches can be reached. A `case` that lists every value needs
  no `default`, but a memory without a full initial value reads as unknown;
- the same holds for every bit of the design's own outputs, which the proof
  compares beside the macro inputs;
- after applying `port_map`, the flattened designs differ in a top-level port
  name, direction or width. The proof pairs these ports by name;
- logic fed by a macro output could turn a released (`z`) or unknown value
  into a result that neither 0 nor 1 gives (see "What a macro output may be"
  below), unless the request states the outputs are two-state;
- `port_map` names something that is not a top-level port. Without a cut
  `port_map` can rename any object; with one, renaming an instance could
  supply the name that is missing;
- an input bit is open (unconnected, `z`, or on a net nothing drives) or `x`
  on one side and not the same on the other. The cut would tie it to a
  constant before the solver sees it, hiding the difference. A pin left open
  on both sides is accepted;
- an instance port is wider than the blackbox declares it, which happens
  with a parameterized width (`[W-1:0]` declared with `W = 4`, instantiated
  with `#(.W(8))`): the cut exposes the declared bits only, so the rest would
  go uncompared. Declare the width the instance uses as the parameter's
  default;
- an `inout` port on either side — it has no shared-input or
  compared-output counterpart, so such a macro is refused.

#### What a macro output may be

The proof shares each macro output as an unconstrained 0 or 1. A real macro
may also release it (`z`) or leave it unknown. So the planner follows each
macro output, through logic and registers, and, unless the request sets
[`opaque_cut_two_state_outputs`](#assuming-two-state-macro-outputs-opaque_cut_two_state_outputs-issue-12039),
refuses the cut if it reaches:

- a case equality (`===`, `!==`);
- the condition of a procedural `if` or `case`;
- the index of a variable bit-write;
- a memory write address or enable, or a memory control;
- a flip-flop or latch clock, enable, reset or set;
- an input of any selected macro through logic or registers -- the macro's
  own output fed back into it, or (issue #11639) an output of another cut
  macro. Either macro can use an unknown input to make a decision that
  changes a different, fully defined output, and the two-state proof shares
  the macros' outputs instead of computing them, so it cannot compare what
  the receiving macro would observe. Direct wiring is supported when the same
  input bit connects to the same macro output bit on both sides, including
  through wire aliases -- from the macro to itself, or from one cut macro to
  another; a macro-to-macro wire that joins another output bit on one side is
  refused. Yosys can lower a Verilog gate primitive to a wire in the planning
  snapshot -- `buf`, `and`/`or`/`xor` with one input, and `bufif0`/`bufif1`
  with a constant enable -- although each turns `z` into `x`. A side whose
  frontend sees a `buf`, `bufif0`, `bufif1` or one-input `and`/`or`/`xor`
  anywhere cannot certify direct macro wiring (a macro's own feedback or
  macro to macro), so a cut with such wiring on that side is refused. A
  Liberty buffer cell is not such a primitive: it is read by its two-state
  `function` and treated as a wire, which the report discloses (below).

**A Liberty buffer on direct macro wiring** (issue #11734). A cell from
`liberty` or `liberty_fallback` whose `function` passes its input through
(`"A"`, `"(A)"`) may sit on a macro's own feedback or on a macro-to-macro
wire, alone or in series. The wiring is accepted and the verdict is what the
same `assign` would give, because post-layout netlists carry such buffers. It
rests on an assumption the proof cannot check: a physical buffer does not pass
a released (`z`) macro output through as `z`. So `diagnostics` carries one
warning-severity `opaque_cut_liberty_buffer_assumed_wire` entry per side for
each instance input port wired that way, naming the side, the instance, the
port and the affected bits:

```json
{"severity": "warning", "code": "opaque_cut_liberty_buffer_assumed_wire",
 "message": "request.opaque_cut 'u_sram': on gate, the direct macro wiring to input 'D' bits 0, 1 passes through a Liberty buffer cell, which the cut assumed to be a plain wire. Its two-state 'function' does not say what the physical cell does with a released ('z') macro output, so the verdict does not cover that"}
```

The entry is present whatever the `status`, on fresh and `--resume` runs
alike, and `--format text` prints it with the other diagnostics. A plain
`assign` adds none, and neither does a Liberty buffer anywhere else: on logic
or a design input feeding a macro input, or on the way to a design output.

On paths to the design outputs, logic and arithmetic operators, `==`, `!=`,
`?:`, and variable reads are accepted. The proof compares defined binary
values. For a released `q`, `q | ~q` is `x` while `1'b1` is `1`, so a
two-state proof can report them `"equivalent"`.

SystemVerilog's two-state types also turn `x` and `z` into 0, and Yosys
does not keep that conversion. So the cut is refused when a source read with
`-sv` (`.sv`/`.svh`) declares or casts to `bit`, `byte`, `shortint`, `int`
or `longint`, or declares an `enum` without a `logic`, `reg` or `integer`
base type. This applies anywhere in the source, including a `for (int i ...)`
loop variable; use `integer` there. `parameter` and `localparam`
declarations are constants and are accepted.

Each name must be a non-empty instance name made of simple identifiers
joined by `.` or `/`; anything else (a wildcard, a leading or trailing dot, a
non-string, `null`) is rejected the same way, as is a list that is empty, that
names one instance twice, or that holds such a value, and `opaque_cut` on the
`"yosys"` engine.

The planner exposes the selected cell before memory mapping and checks each
generated port's direction and width after optimization. A parameter probe
uses the preprocessed Verilog from the same read that built the flattened
design, including the expanded headers. If Yosys discovers additional inputs
such as nested headers or memory images, the planner records their file,
symlink and directory identities and repeats that read within the planning
timeout. A read of a live file during which a directory above it moved (see
"What counts as a moved directory" under "Opaque instances") is
repeated, up to a fixed number of times. A changed input, or directories that
keep changing, stop the run with exit `1`. The report captures the source,
auxiliary, and selected PDK deck hashes before the solver starts. If a source
or declaration changes during the proof, cheap `--check` reports drift
against the saved report. Files that no request field names (included headers,
memory images) are listed in `provenance.input.opaque_cut_inputs` as
`{path, content_hash}`. The path preserves the lookup from the request's
directory. For example, `rtl/../macro_cfg.vh` follows the current `rtl`
symlink before looking in its parent. A manifest with these paths records
`opaque_cut_input_path_version: 2`. Cheap `--check` reports drift for older
dependency manifests because their original lookup cannot be recovered.
It re-hashes each file as
`provenance.input.opaque_cut_inputs[<path>]`.

With a cut, a relative `` `include `` or `$readmem` path resolves from the
source file's directory, **never from the directory `klt equiv` is run in**.
The planning pass starts Yosys in an empty private directory, so a file in
the invocation directory can neither supply a dependency nor shadow a
recorded one. A path that only resolved from the invocation directory is an
error (exit `1`).

 `opaque_cut_input_roots` binds
those dependencies to the ordered request files for each side, with their
request-relative paths and hashes. Moving a source to a different directory
can change which header Yosys opens even when the source bytes stay the same.
Cheap `--check` reports drift when this binding is missing or differs. A
fresh run resolves the dependencies from the current inputs. The planner
writes its scripts, logs and design dumps to a temporary directory inside
the proof attempt and removes them afterward. What stays is the checked
design of each side, `equiv_opaque_cut_ready_{gold,gate}_<digest>.il`, which
stage 1, stage 2 and the transition check all read. It is named by its
content. Beside it, `equiv_opaque_cut_ready_{gold,gate}_stored_<digest>.il`
holds the same side before `opt -noff`, which only a transition check that
joins registers reads. Proof scripts read the designs from the attempt that
prepared them.
The run also publishes copies under `.klt/equiv/` at their content-addressed names.

**Engines, and other macros.** Only `"yosys-sequential"` supports the cut. It
proves combinational logic too, so a combinational design with a macro uses
that engine rather than `"yosys"`. The cut does not change how any *other*
opaque instance is treated. An instance outside the selection, including one
with unused outputs (#10887) or of a module only the sources declare (#10911),
still ends the run with `"inconclusive"` and
an `opaque_cell_unprovable` diagnostic naming it.

To cut another instance, change the request (add it to the list): the whole
selection is part of the `--resume` fingerprint and of cheap `--check`, so
neither can carry a verdict across an instance added to or removed from it,
and `--check` reports a reordered list as `match`.

**With a netlist from `klt synthesize`.** `klt synthesize
--verify-equivalence` declares each `macros[]` hard macro to both sides of
its gate ([synthesize.md](synthesize.md#equivalence-gate)) and, because the
gate stops at that instance, ends in a `SynthesizeError` — but not before it
has written the `klt equiv` request it ran to
`.klt/synthesize/<run_id>/equiv_request_<hdl_toplevel>.json`, with the RTL as
`gold` and the produced netlist as `gate`. To prove the logic around the
macros in that netlist, copy that request next to itself, add
`"engine": "yosys-sequential"` and `"opaque_cut": "<instance>"` (or a list
of instance names, issue #11639), and run `klt equiv` on the copy. Synthesis keeps an instance's name (`seq_synth.v`
instantiates `sram_256x32 u_sram` exactly as the RTL did), so the RTL's
flattened instance name is the one to give. The option is not passed through
`--verify-equivalence` itself.

`opaque_cut` cannot be combined with `fsm_encoding`: the state map's reset
proof does not support a cut, so a request that gives both is refused (exit
`1`). The gate's request carries the map when synthesis recoded a state
machine. Remove the field from the copy; the recoded registers then have no
decode, so expect that proof to stay `"inconclusive"`.

#### Assuming two-state macro outputs: `opaque_cut_two_state_outputs` (issue #12039)

A clock-gate enable or an asynchronous control that depends on memory read data
is common, and by default the cut refuses it (above), even for a netlist that
only gained a buffer. A caller who knows the macro always drives its outputs can
say so:

```json
{
  "gold": {"sources": ["cpu.v"],      "top": "cpu", "blackbox_verilog": ["sram_stub.v"]},
  "gate": {"sources": ["cpu_gate.v"], "top": "cpu", "blackbox_verilog": ["sram_stub.v"]},
  "engine": "yosys-sequential",
  "opaque_cut": "u_sram",
  "opaque_cut_two_state_outputs": true
}
```

**The assumption:** every output bit of every cut macro is always driven 0 or 1,
never released (`z`) and never unknown (`x`). The proof cannot check it. An
`"equivalent"` says nothing about a time at which a cut macro breaks it, such as
read data before the first read of a memory that does not define it.

**What `true` lifts.** Each of these refusals exists only because an output
might be `z` or `x`:

- a macro output reaching a case equality, a procedural `if` or `case`
  condition, a variable bit-write index, a memory write or control, or a
  flip-flop or latch control;
- a macro output reaching its own input, or another cut macro's input, through
  logic or registers;
- the requirement that direct macro wiring (feedback, or macro to macro) join
  the same output bit on both sides. Each macro input is a compared output, so
  different wiring is compared like any other logic;
- the refusal of direct macro wiring on a side that uses a `buf`, `bufif0`,
  `bufif1` or one-input `and`/`or`/`xor` primitive.

**The proof itself is unchanged.** It compares every design output, every macro
input (its clock included) and every flip-flop's data, clock and control
inputs, and `"equivalent"` still requires a `"proven"` register-transition
check, the stage that sees clocks. An inverter inserted on a clock-gate enable,
or an AND replaced by an OR, is not `"equivalent"`. As for any gated clock, the
comparison is of Boolean functions: a glitch on a clock or reset is timing, and
is not compared.

**Everything else still refuses**: conflicting drivers; a macro input or design
output fed through a tristate, undriven or `z` net, or through logic that can
produce an `x` (an `x` constant, a divisor that can be zero, an out-of-range
select, a RAM with an `if`-guarded write); a pin open or `x` on one side only;
interface and parameter mismatches; `inout` ports; and SystemVerilog two-state
types.

**Latches.** The register-transition check models latches without a set or
reset ("Latches in the register-transition check" above), so a latch-based clock
gate can be proven under a cut. A macro output reaching its enable is a latch
control, which this field lifts as it does a flip-flop's. A latch with a set or
reset is still unsupported there, so a cut run that holds one is never
`"equivalent"`.

**In the report.** `gold.opaque_cut` and `gate.opaque_cut` carry
`assumes_two_state_outputs: true` beside `assumes_same_macro` (at the same
level in the list shape), and `--format text` says so on its `opaque_cut:` line:

```text
status: equivalent
opaque_cut: instance=u_sram  module=sram_256x32  (verdict assumes both sides instantiate the same macro, and that its outputs are always 0 or 1)
```

The key is absent when the field is omitted or `false`. A Liberty buffer on
direct macro wiring is still disclosed. The field is part of the `--resume`
fingerprint and of `--check` / `--rerun`, so a verdict is not carried from a
request with it to one without, or back.

## Concurrent runs and artifact locations (issue #11349)

Invocations whose requests share a directory serialize on `.klt/equiv/`.
This also applies to sibling proofs launched by one PEX measurement command.
Each engine and replay process writes only under a fresh
`.klt/equiv/runs/run-*/` directory. If a CLI is killed during a proof, a
surviving engine still has only its own output paths.

- **Report paths.** The flat names in `artifacts` and `resume.record_path`
  are regular files under `.klt/equiv/`, copied out of the attempt directory
  when the run finishes. They are not modified while engines run, so a
  previous report's netlist can be the next request's input. A later run of
  the same engine replaces them. A timeout before netlist creation leaves
  `artifacts.netlist_path` null, even when a previous netlist is still on
  disk.
- **Keeping evidence.** `artifacts.attempt_dir` names this run's own
  directory, captured under the lock. It holds the same file names as the
  flat paths, plus replay build directories, and no later run rewrites it.
  Attempt directories are retained and consume space with each run.
- **Retrieval.** The tree contains no links, so `pull_artifacts` or `scp -r`
  can copy it into a new or a used `.klt/equiv/`. Retrieved flat files and
  the record replace local ones; local attempt directories are kept.
- **Contention.** A writer waits up to ten minutes and then exits `1` with
  `error.code: "outdir_locked"` and structured owner details. A host that cannot provide locking returns
  `outdir_lock_unavailable`. The advisory lock covers cooperating writers
  on one host that share a lock registry.
- **Input edits.** Both engines copy every declared input file into a private
  directory under the run's attempt directory, then hash those copies. Yosys
  reads the copies, so a digest in the report names the bytes that were
  proved even if a directory is swapped during a read. Each file is read through
  its opened descriptor, and must be the file its path names after the copy, so
  that two files (or two links to one file) are not taken from different
  revisions of a swapped directory. A substituted read repeats the copy; an
  edited file, or a substitution on every attempt, ends the run. Entries created
  or removed in the directories above the inputs are ignored. Reports use the
  original paths. Ordinary proofs check the originals' file identity,
  modification time and change time before publishing the verdict or
  committing stage 1 for reuse. A changed or removed input ends the command
  with exit code 1. For an FSM map, a quoted sequential run directory or an
  opaque cut, the check takes place after preparing the private RTLIL that
  later stages read.
- **Relative reads and file names.** The private directory mirrors the
  inputs' own paths. Each ancestor directory links its other entries to the
  originals, so a source-relative `` `include `` or `$readmemh` path can
  reach files any number of parent directories above the source. Directory
  symlinks preserve the meaning of a following `..`. Opaque-cut reports pin
  the dependencies Yosys opened in `provenance.input.opaque_cut_inputs`.
  Every declared file name is passed to Yosys literally, so `lane[0].v`
  selects that exact file. A path
  holding a double quote, a line break or bytes that are not UTF-8 is
  refused with exit code 1.
- **Verification.** Input-only `--check` can run during a proof.
  `--check --rerun` launches a proof and acquires the writer lock.
  `--resume` validates the checkpoint under the same lock.

## Exit codes

| Code | Meaning |
| ---- | ------- |
| `0` | Proven equivalent (`status: "equivalent"`). |
| `1` | Failed to run at all — bad request (including an unusable `pdk` selector, issue #10194), unresolvable/unreadable RTL or liberty source, unsupported engine, a sequential design given to the `"yosys"` engine (out of its combinational-only scope), an `opaque_cut` that names no instance or whose two declarations disagree (issue #10869), a Yosys elaboration/miter-construction error, a missing `yosys` binary, or an output lock failure (`outdir_locked` after the bounded wait, or `outdir_lock_unavailable`, also emitted by `--check --rerun`). See [Output-directory ownership](../json-contract.md#output-directory-ownership-outdir_locked-issue-2770). |
| `2` | Usage error (missing argument, bad `--format`/`--timeout-s` value) — from argparse. |
| `3` | Ran successfully, proven non-equivalent (`status: "counterexample"`). |
| `4` | Ran, but the proof is inconclusive — solver/process timeout, an induction-bound proof with no confirming or refuting counterexample, a solver-reported counterexample that simulation did not reproduce (issue #1349), a `sim_backend: "both"` run whose two replay backends disagreed (issue #2223), or an unselected instance of an opaque module on either side (issues #9652/#10887/#10911, "Opaque instances"). `status: "inconclusive"`. Never `0`. |

This is `klt sim`'s 0/1/2/3/4 precedent: a formal equivalence proof has the
same third "ran, but the result isn't trustworthy" outcome a PVT corner sweep
has (a timeout), which a plain netlist comparison does not have from its own
compare engine. `klt lvs` has since adopted the same `4` for the one case
where it, too, cannot reach a verdict (`options.combine_devices` exhausting
its retry budget — issue #1370, see [`docs/cli/lvs.md`](lvs.md)'s "Exit
codes"); the numeric value is deliberately shared across both verbs.

**Gate on `status`, not the exit code.** These codes are additive — a
future release may add a new one above `4` — and the exit code is only a
shortcut derived from the payload's own `status` field, which is
authoritative. See [`docs/json-contract.md`](../json-contract.md#exit-codes)'s
"Exit codes" section.

On error (exit `1`), a concise message is written to **stderr** and
nothing is written to stdout. No Python traceback is ever emitted.

- `--format text` (default): a plain-text line prefixed `klt equiv:`.
- `--format json`: the documented JSON error envelope (see
  [`docs/json-contract.md`](../json-contract.md)).

## Worked example

A 4-bit ripple-carry adder (`adder4.v`, combinational — no clock),
synthesized against `gf180mcu_fd_sc_mcu9t5v0`'s typical corner via
`klt synthesize`, then proven equivalent to its own RTL:

```console
$ klt equiv request.json --format json
{
  "schema_version": 1,
  "engine": "yosys",
  "engine_version": "0.33",
  "status": "equivalent",
  ...
}
```

A deliberately seeded-broken mutant (`assign {cout, sum} = a + b;` —
dropping `cin`) synthesized the same way, compared against the same gold
RTL, produces a proven, independently-confirmed counterexample instead
(`status: "counterexample"`, `counterexample.confirmed_by_simulation:
true`) — see `tests/test_equiv.py` for the full request/response pair.

A register-preserving pipeline stage (`gold`) compared against a
buffer-inserted mutation of the same design (`gate`, a real P&R-shaped
transformation — see "Scope" above) with `"engine": "yosys-sequential"`:

```console
$ klt equiv seq_request.json --format json
{
  "schema_version": 1,
  "engine": "yosys-sequential",
  "engine_version": "0.67",
  "status": "equivalent",
  "induction_depth": 4,
  ...
}
```

A deliberately seeded-broken mutant (a D-input polarity inversion feeding
the same register) instead produces a proven, independently-confirmed
multi-cycle counterexample (`status: "counterexample"`,
`counterexample.confirmed_by_simulation: true`) — see
`tests/test_equiv.py`'s `yosys-sequential` engine tests for the full
request/response pair.

A clock gate built from an inferred latch that `klt synthesize` mapped onto
`sky130_fd_sc_hd__dlxtn_1`, driving one register from the gated clock,
reaches `"equivalent"` against its RTL with the same engine and the
request's `pdk` selector supplying the netlist's liberty, while five
gate-side edits of that netlist each prevent that verdict — see "Latches: a
clock gate built from a mapped latch" under the `"yosys-sequential"` engine
for the requests, the statuses and what the proof relies on, and
`tests/test_synthesize_latch_map.py` for the request/response pairs.

## Re-running the real pre/post-route canary

Whether `"yosys-sequential"` finds a real, live `klt place-and-route`
transformation `"equivalent"` (not just the buffer-inserted synthetic mutant
above) is exercised by two real-toolchain tests in
`tests/test_equiv.py`: `test_sequential_engine_real_pnr_register_preserving_transformation`
(GCD — `klt synthesize`'s pre-route netlist from
`examples/functional-verification/gcd.v`, the same GCD source of truth
`tests/corpus/place_and_route/regenerate.sh` uses, vs. the real, post-route
`verilog_path` `klt place-and-route` produces) and
`test_sequential_engine_real_pnr_mult8_register_preserving_transformation`
(the `mult8` corpus design, added by issue #1353 to verify its own fix
against a second design) — both via a real `openroad` binary and a real
sky130 PDK install, issue #1313's acceptance criterion. Like
`test_place_and_route.py`'s own live-`openroad` integration tests, both are
`skipif`-guarded on `yosys`/`openroad`/a real sky130 PDK all being present,
so they are silently skipped — not run — in this repo's ordinary `ci.yml`
`test` job.

> **Status (2026-08-24, issue #1353): both canaries report `"equivalent"`
> against the real toolchain, and neither carries an `xfail` marker any
> more.** Verified live on `openroad` 26Q3-1510-g6cb3f2b704
> (`openroad/orfs:latest`), a real pinned volare `sky130A` install, and this
> repo's pinned Yosys `0.67+post`:
>
> - The GCD P&R transformation *is* register-preserving (50
>   `sky130_fd_sc_hd__dfrtp_1` flops on both sides).
> - Stage 1's **first** pass leaves 93 of 1521 `$equiv` cells unproven (98
>   without the engine's `opt -noff` normalization pass — a controlled A/B on
>   one netlist pair). Every one of those 93 is a same-named *internal* wire
>   OpenROAD's resizer/repair-buffer/cloning passes repurposed, not an output
>   difference.
> - Stage 1's cut-point refinement loop (see "Stage 1 cut-point refinement"
>   above) blacklists exactly those 93 wires and re-runs: **1428 of 1428
>   `$equiv` cells proven, `"Equivalence successfully proven!"`, one
>   refinement pass, ~28 s total.** The reported verdict is `"equivalent"`,
>   with an `equiv_cutpoint_refinement` info diagnostic and the blacklist
>   itself kept at `artifacts.stage1_blacklist_path`.
>
> Historically this canary reported a false `status: "counterexample"` (fixed
> by #1349, which replays the stage-2 trace through `iverilog`/`vvp` and
> downgrades an unreproduced trace to `"inconclusive"`), then `"inconclusive"`
> until #1353 closed the proof-strength gap.
>
> **Negative control, run the same way:** mutating a single cell in that same
> real post-route netlist (`sky130_fd_sc_hd__nand2_1 _382_` →
> `..._nor2_1`) does *not* converge — refinement exhausts its three passes
> and the run reports `"inconclusive"`, never `"equivalent"`. Refinement
> drops only internal wires, so a real functional break cannot be laundered
> into a pass.
>
> `mult8` also reports `"equivalent"`, though it does not itself exercise the
> refinement loop: OpenROAD's route-stage output for that design is
> instance-for-instance identical to its pre-route netlist (same 260 cells,
> same instance names), so it already converged before #1353. It is kept as a
> second-design regression guard over the whole `synthesize` →
> `place-and-route` → `equiv` path.
>
> **Independently reconfirmed (2026-08-24, issue #1323) against `origin/main`
> post-#1360-merge** — a fresh `pytest tests/test_equiv.py -k
> register_preserving_transformation -v -rs -s` run (not a citation of #1360's
> own numbers) against `openroad 26Q3-1510-g6cb3f2b704`
> (`openroad/orfs:latest`) and a real pinned volare `sky130A` install:
> `2 passed, 79 deselected` — both the GCD and `mult8` canaries report
> `status: "equivalent"`, confirmed not `SKIPPED` and not `XPASS` (no `xfail`
> marker present). This closes epic #707's acceptance criterion 3 for the
> P&R half; see issue #1323 and epic #707 for the full evidence trail.

[`.github/workflows/equiv-canary.yml`](../../.github/workflows/equiv-canary.yml)
(issue #1324, Epic #707 Phase 3) gives that canary a repeatable, `CI`-runnable
execution path: it provisions `openroad` and a full sky130A PDK the same way
[`place-and-route-smoke.yml`](../../.github/workflows/place-and-route-smoke.yml)
already does for Epic #700 (see `docs/cli/place-and-route.md`'s "CI"
section — the provisioning steps are reused, not reinvented), then runs the
canary test and asserts it actually *ran* — a skipped canary is failed, not
passed, so a missing binary or PDK can never masquerade as a green verdict.
It is `workflow_dispatch`-only, for the identical reason
`place-and-route-smoke.yml` is: the Docker/PDK pull is multi-GB of one-time
cost on a cache miss, too heavy to gate every PR. Trigger it manually from
the Actions tab, or `gh workflow run equiv-canary.yml`, whenever `klt
equiv`'s `"yosys-sequential"` engine, `klt synthesize`, or `klt
place-and-route` change, or before a release, to check the verdict against a
real OpenROAD/sky130 pipeline — distinct from the fixture-based
`"yosys-sequential"` unit tests that already run in ordinary CI.

## Out of scope

- **Property checking (`assert`/`cover` via SymbiYosys).** Not a `klt`
  verb; see [`docs/guides/property-checking.md`](../guides/property-checking.md)
  for the supported downstream recipe.
- **General sequential equivalence.** The `"yosys-sequential"` engine
  proves *register-correspondence* equivalence only (§"Scope" above) —
  retiming, register cloning, and an FSM re-encoding whose map the
  request does not name (cases with no 1:1 register correspondence) are
  explicitly out of scope for it; a later,
  evidence-gated phase of #707 covers bounded/k-induction model checking
  for those cases (`docs/design/sequential-equivalence-survey.md` §4.4).
- **State mapping beyond identical naming.** `equiv_make` matches state
  elements the same way it matches everything else: by identical name.
  The one exception is a state machine synthesis re-encoded, which
  `fsm_encoding` maps through its recoding (#10176); there is no general
  register-remapping field analogous to `port_map` for a design whose
  register *names* differ between `gold`/`gate`, and no automatic rewrite
  of a map written for a hierarchy (`synth -encfile` names a submodule's
  bare signal; the flattened netlists carry `instance.signal`).
- **Timing-aware equivalence.** This is a purely functional (Boolean)
  proof; timing is entirely out of scope, matching `klt synthesize`'s own
  `timing: null` posture.
