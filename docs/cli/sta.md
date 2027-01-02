# `klt sta`

Standalone timing and power analysis of a DEF or structural Verilog netlist.
Either input can be annotated with a matching SPEF.

```
klt sta <request> [--pdk VARIANT] [--pdk-root ROOT] [--work-dir DIR] [--format text|json]
```

## Why this exists

`klt place-and-route` reports `worst_slack_ns`/`fmax_mhz`/
`estimated_power_mw` (and friends) as a *by-product* of its own stages — the
only way to get a timing number for an existing routed DEF was to re-run the
entire implementation flow. That makes correct corner characterization
impossible: characterizing a block means analysing **one fixed piece of
geometry** at N corners, but re-running `place-and-route` per corner
produces N *different* placements and routings (global placement and
detailed routing are seeded but not corner-invariant, and the
timing-driven stages legitimately optimise differently against a different
liberty deck) — the resulting table is a sweep of N designs, not a
characterization of one. It is also expensive: a full flow per corner
against a design with a few thousand instances, where the analysis itself
is seconds.

`klt sta` closes that gap: given a routed DEF, a resolved PDK/corner, and a
clock constraint, it runs a single, fresh OpenSTA session (`read_lef` x2,
`read_def`, `read_liberty`, `create_clock`, optionally
`set_propagated_clock` + a clock-latency evidence dump (issue #2739),
optionally `read_spef`) and reports the same timing/power fields
`place-and-route`'s response already carries. **It never places, routes, or runs CTS** — there is no
`target_stage`; the `def` handed in is the one and only geometry analysed.
This is what makes N-corner characterization correct: the same DEF,
unmodified, is loaded fresh for every corner run.

**Selected-corner iteration on a routed artifact.** After one
`klt place-and-route` run, point `def` at its routed DEF and list only the
corners you need in `pdk.corners` (optionally with `spef` and
`constraints.propagated_clock`). This is the supported way to iterate on
corner timing without repeating implementation; it times the DEF's wires
with the parasitics you supply, so its slack is not guaranteed equal to the
in-flow sweep's — compare, don't assume. Without `spef` no wire RC is
attached, so the result is optimistic relative to the in-flow sweep's
global-route estimate. With the run's own `post_route_spef` SPEF it matched
`spef_sta` exactly on the measured fixtures. The in-flow sweep is
ideal-clock. See
`docs/design/place-and-route-improvements-survey.md` section 6 (issue #2783).

(This section describes `klt sta`'s original `def`-mode request. Issue
#1825 additionally added a `verilog`-mode request that *does* run
`link_design` against a from-scratch structural netlist, with no DEF at
all — see "From-scratch netlist input" below for that mode specifically;
everything above still applies verbatim to `def`-mode requests.)

Like `klt place-and-route`/`klt synthesize`, `klt sta` takes a **request
document**, not positional file args.

- `<request>` — a path to a request JSON file. Relative paths inside the
  request (`def`, `verilog`, `spef`) resolve against the **request file's
  own directory**. Each of those three may instead be an `artifact:<key>` URI
  naming an object in the artifact store, which `klt sta` fetches and
  verifies itself — see
  [Inputs from the artifact store](#inputs-from-the-artifact-store-artifact-uris-issue-10185).
- `--pdk` — PDK variant to resolve (e.g. `sky130A`); overrides `$PDK`.
  Optional — omit to use `find_pdk()`'s own default search order.
- `--pdk-root` — explicit PDK install root; overrides `$PDK_ROOT` and the
  search order.
- `--work-dir DIR` — directory for everything the run writes (default:
  `.klt/sta/` next to the request file). See
  [Scratch directory](#scratch-directory---work-dir-issue-10184).
- `--format` — `text` (default, a human-readable summary) or `json`.

Runs `openroad` as a subprocess (`openroad -no_init -exit -metrics <file>.json
<script>.tcl`, the same invocation convention `klt place-and-route` uses) --
requires an `openroad` binary on `$PATH`. See
[`docs/cli/place-and-route.md`](place-and-route.md)'s "Installing OpenROAD"
section for one concrete, copy-pasteable path to get a plain `openroad`
binary onto `$PATH`.

## Two geometry sources: `def` vs `verilog`

`klt sta` accepts **exactly one** of two mutually exclusive top-level
geometry sources per request:

- **`def`** — an already-implemented DEF (routed, or — issue #1826 — a
  pre-route placement-/CTS-stage DEF from `klt place-and-route`'s own
  `unrouted_def_path`). This is the mode described above and throughout most
  of this document.
- **`verilog`** — a synthesized structural netlist, linked directly with no
  DEF, no floorplan, no placement, and no routing at all (issue #1825). An
  optional SPEF annotates the linked net and pin names (issue #12352). See
  "From-scratch netlist input" below.

A request naming both, or neither, is a request error.

### Parameter overrides (`#(...)`, issue #11854)

`klt synthesize` keeps the overrides on instances of a parameterised black
box (`ram #(.P(32'sd4)) u0 (...)`), and OpenSTA's Verilog reader rejects the
form (`[ERROR STA-0171] ... syntax error`). No hand edit is needed: `klt sta`
writes a copy without the `#( ... )` blocks to `<work dir>/<netlist
stem>.engine.v` and OpenSTA reads that. Declare the cell as usual, for
example as an [untimed black box](#untimed-black-boxes-a-macro-with-no-lef-issue-5707).

- **Your file is not modified.** `verilog_path` and `provenance.input` name and
  hash the netlist you supplied, so they still match `klt synthesize`'s
  `netlist_sha256`.
- **Only the `#( ... )` blocks change.** Instance, module and net names and all
  connections stay as they were, and line numbers are preserved, so an engine
  diagnostic's line number also applies to your file. `#(` inside a comment,
  string, attribute or escaped identifier is left alone. The single-value
  shorthand without parentheses (`ram #4 u0`) is not rewritten.
- **The values are recorded.** `engine_netlist.removed_parameter_overrides`
  has one `{module, instance, cell, parameters}` entry per instance.
  `parameters` is `[{name, value}]`: `value` is the Verilog source text as
  written (a string keeps its quotes), and `name` is `null` for a positional
  override.
- **Timing does not depend on the values.** The cell is timed from the model
  you declare for it (LEF and liberty, or none), whatever its parameters. If
  timing differs between configurations, supply the liberty for this one.
- A netlist without overrides is read as supplied: no copy, and no
  `engine_netlist` field.

```json
"engine_netlist": {
  "path": ".klt/sta/top_synth.engine.v",
  "scope": "repo",
  "content_hash": "sha256:...",
  "removed_parameter_overrides": [
    {
      "module": "top",
      "instance": "u0",
      "cell": "ram",
      "parameters": [{"name": "P", "value": "32'sd4"}]
    }
  ]
}
```

## What this is not

- **Not a `klt place-and-route` replacement.** It has no floorplan, no
  placement, no clock-tree synthesis, no routing — those all still require
  `klt place-and-route`. `klt sta` only ever *reads* a DEF someone else
  already produced (`klt place-and-route`'s own `def_path` output, or any
  other tool's routed DEF).
- **Not `klayout_tools.sta`** (`klt synthesize`'s integrated, *pre-layout*,
  gate-level `sta` report backed by the `klt_statime_native` Rust
  extension — see `docs/cli/synthesize.md`'s `sta` section; that extension
  is not shipped with the published package, so there `klt synthesize`
  reports `"sta": null` and this command's `verilog` mode is the
  installed-package route to a netlist timing estimate). That module
  times a structural netlist against a uniform input-transition/output-load
  boundary condition with no floorplan/placement/routing at all; this
  command instead times real, already-placed-and-routed geometry against
  real (or caller-supplied real-parasitics) delays. The two are unrelated —
  `klayout_tools/post_route_sta.py` is this command's own backing module,
  named to avoid clobbering the pre-existing `klayout_tools/sta.py`.
- **Frequency estimate.** The clock-based `fmax_mhz` estimate excludes
  rise-to-fall and fall-to-rise paths, so it can overstate achievable frequency.
  In a 50%-duty-cycle ASAP7 example, the eligible paths implied an 84.4 ps
  period (11.85 GHz). A longer rise-to-fall path needed 343.25 ps for half
  a cycle, limiting that clock to about 1.46 GHz.

## Request

Unknown top-level keys are rejected (exit 1, naming the key and listing the
known fields), matching `klt extract`; only `schema` is always allowed -- and
`_comment`, the inert annotation `klt synthesize` and `klt place-and-route`
accept too (issue #10036): any JSON value, never read, validated or echoed,
and hashed with the rest of the request like every other field.
The optional `sdc_check` field (see "SDC drift check") compares a committed
`.sdc` with the constraints below. It compares explicit setup and hold multicycle paths and lists `set_clock_transition` under
`sdc_drift.unchecked`. Set `constraints.clock_transition_ns` to apply the
primary clock’s ideal slew during analysis.

```json
{
  "schema": "klt.sta.request/1",
  "def": "gcd.def",
  "hdl_toplevel": "gcd",
  "pdk": {
    "cell_library": "sky130_fd_sc_hd",
    "corner": "tt_025C_1v80"
  },
  "constraints": { "clock_port": "clk", "clock_period_ns": 1.1 },
  "spef": "gcd_route.spef",
  "geometry_source": "routed",
  "macros": [
    { "lef": "sram_8x8.lef", "lib": { "tt_025C_1v80": "sram_8x8_tt.lib" } }
  ]
}
```

| Field | Type | Description |
| --- | --- | --- |
| `schema` | string | Request contract identifier + major version. Not validated — user-authored input, never emitted by this tool. |
| `def` | string \| omitted | The DEF path to analyse — typically `klt place-and-route`'s own `def_path` output (routed), or (issue #1826) its `unrouted_def_path` output (pre-route, see `geometry_source` below). Required unless `verilog` is given instead — see "Two geometry sources" above; the two are mutually exclusive. Resolved relative to the request file's own directory, or an `artifact:<key>` URI (issue #10185) — see [Inputs from the artifact store](#inputs-from-the-artifact-store-artifact-uris-issue-10185). |
| `verilog` | string \| omitted | (Issue #1825.) A synthesized structural Verilog netlist to link directly, with **no DEF at all** — see "From-scratch netlist input" below. Mutually exclusive with `def`; exactly one of the two is required. Resolved relative to the request file's own directory, or an `artifact:<key>` URI (issue #10185) — see [Inputs from the artifact store](#inputs-from-the-artifact-store-artifact-uris-issue-10185). |
| `hdl_toplevel` | string \| omitted | The design's top module name. For a `def`-mode request this is informational/echo purposes only — this command's Tcl script does not run `link_design` in that mode and never needs it; `null` in the response when omitted. For a `verilog`-mode request this is **required** — it is `link_design`'s own argument. |
| `pdk.cell_library` | string | Standard-cell library name. Required. |
| `pdk.io_library` | object, optional | Loads I/O LEFs and corner-specific pad Liberties from the same install as the core. See [I/O library timing](#io-library-timing). |
| `pdk.corner` | string \| omitted | Liberty corner selector; defaults to the nominal corner when omitted. This is the field a corner sweep varies across runs — the `def`/`verilog` above stays byte-identical across every run in the sweep. Mutually exclusive with `pdk.corners` below (issue #1871) — a request giving both is a request error. |
| `pdk.corners` | array of string \| omitted | Additive field (issue #1871). A **list** of corner names to characterize the *same* loaded geometry against, in one request/response round trip, instead of a caller hand-rolling an external loop of N single-corner requests (see "Multi-corner characterization" below). Mutually exclusive with the scalar `pdk.corner` above. Must be a non-empty list of non-empty, mutually-distinct strings — unlike `klt place-and-route`'s `pdk.sweep_corners` (which *narrows* an already-enumerated shipped-corner set, so `[]` meaningfully means "sweep zero of them"), `corners` here *is* the primary corner selection, so an empty list is a request error, not "characterize nothing". |
| `constraints.clock_port` / `.clock_period_ns` | string / number | Clock port name + target period (ns). The period must be a finite number > 0: a bare `NaN` / `Infinity` / `-Infinity` literal (which the JSON reader accepts) or an integer too large for a float is a request error naming the field, raised before the engine runs (issue #10237). **Both required** — unlike `klt place-and-route` (where a clock is optional until `target_stage` reaches `"place"`), a standalone STA run has no meaning without one; there is no earlier stage to fall back to. `clock_port` must name a port of the design: see [Clock port names](#clock-port-names-issue-11853). |
| `constraints.clock_duty_pct` | number \| omitted | Additive field (issue #11013). The primary clock's duty cycle for the `clock_port`/`clock_period_ns` shorthand: its high time as a percentage of the period, a finite number strictly between 0 and 100 (a boolean, a string, a bare `NaN` / `Infinity`, `0` and `100` are request errors naming the field, raised before the engine runs). Emits `create_clock -name <port> -period <P> -waveform {0 <P * duty / 100>} [get_ports <port>]`. Like `clock_period_ns`, it may be a `{"<corner>": <value>}` map with `pdk.corners`, under the same exact-key rule. Omitted or `null`, the clock keeps OpenSTA's 50 % default and the generated Tcl and response are unchanged. Giving it together with `constraints.clocks` is a request error: declare `duty_pct` on that list's entry instead. See [Clock duty cycle](#clock-duty-cycle-issue-11013). |
| `constraints.clocks` | array\<{port, period_ns, duty_pct?}\> \| omitted | Additive field (issue #4241). The multi-clock alternative to `clock_port`/`clock_period_ns` — **mutually exclusive** with them (giving both is a request error). Each entry needs a unique non-empty `port`, naming a port of the design (see [Clock port names](#clock-port-names-issue-11853)), and a positive, finite `period_ns` (the non-finite refusal of `clock_period_ns` above applies to every period below); unknown keys, an empty list or a malformed entry are errors. One `create_clock -name <port> -period <p> [get_ports <port>]` is emitted per entry. The **first entry is the primary clock** and keeps every role `clock_port` has: the `-clock` of `set_input_delay`/`set_output_delay`, the `report_ports` / `false_path_from` anchors, and the non-clock-input exclusion. The scalar `input_delay_ns` is not applied to any port declared here, primary or secondary (issue #10494); the `input_transition_ns` and `driving_cell` defaults still exclude only the primary clock's port. Per-port I/O delays can name any declared clock via the entry's `clock` key (issue #7399, see `constraints.input_delays`), and every other I/O delay uses the primary clock. See [Generated clocks](#generated-clocks) for derived domains and [Clock uncertainty](#clock-uncertainty-constraintsclock_uncertainty_ns-issue-4240), whose value derates every clock declared here as well (issue #10934). With `propagated_clock: true`, port and generated clocks are marked propagated. A single-entry list equals the shorthand. **Per-corner periods (issue #5240):** with `pdk.corners`, `period_ns` may instead be an object `{"<corner>": <positive number>, ...}` (primary or secondary clock) whose keys equal the `pdk.corners` names exactly — a missing or extra key, a map without `pdk.corners` (or with scalar `pdk.corner`), or a non-positive/non-numeric/non-finite value is a request error. Each corner's session is timed with its own period; scalar periods are unchanged. An entry may also carry `duty_pct`, its duty cycle (issue #11013) as a scalar or the same per-corner map, emitted as `-waveform` on that entry's `create_clock`; see [Clock duty cycle](#clock-duty-cycle-issue-11013). |
| `constraints.virtual_clocks` | array\<{name, period_ns, duty_pct?}\> \| omitted | Additive field (issue #10192). Port-less (virtual) clocks for a domain that never enters the block — the `create_clock -name <n> -period <p>` with no source object that an input launched by an external asynchronous domain needs (see [Timing exceptions](#timing-exceptions)). Each entry needs a unique `name` and a positive, finite `period_ns` under the port-clock rule, including the per-corner `{"<corner>": <period>}` map with `pdk.corners`; unknown keys, a non-array or a malformed entry are errors. One `create_clock -name <name> -period <p>` is emitted per entry, after every port clock and before any `clock_groups` group or I/O delay that names it; a request without the field (or with `[]`) generates the previous Tcl byte for byte. `input_delays[].clock`, `output_delays[].clock` and `clock_groups` may name a virtual clock exactly like a port clock, while the primary port clock stays the default I/O clock. A `name` repeated in the list, or already belonging to the primary clock, a `constraints.clocks` port or a generated clock (its explicit `name` or the default `klt_gen_clk_<i>`), is a request error: OpenSTA silently **redefines** a clock created again under an existing name, which would detach a port clock from its port. `name` is a literal with no whitespace, control characters, leading dash or `\ { } $ ; " * ? [ ]` (a numeric bus index such as `[0]` is allowed). A virtual clock cannot be a `generated_clocks[].source`, which traces its master through a linked pin, and `propagated_clock: true` leaves it ideal: OpenSTA refuses (`STA-0450 virtual clock <name> can not be propagated`), since there is no network to propagate. An entry may also carry `duty_pct`, its duty cycle (issue #11013) as a scalar or the same per-corner map, emitted as `-waveform` on its `create_clock` line. Echoed as `clock_targets.virtual_clocks`. |
| `constraints.generated_clocks` | array of objects | Per derived clock: a source clock port, a linked target `pin` or top-level `port` (issue #10193), either a divider of at least one or three edge indices, an optional `name` for the clock, and an optional `source_latency_ns` supplying that clock's source insertion delay (issue #10035). See [Generated clocks](#generated-clocks). |
| `constraints.clock_groups` | array\<array\<string\>\> \| omitted | Additive field (issue #4241). Each inner array names declared clocks that form one group — `clock_port`/`clocks` ports and `virtual_clocks` names (issue #10192); emits `set_clock_groups -asynchronous -group [get_clocks {a}] -group [get_clocks {b}]`. At least two groups; every name must be a declared clock (an undeclared name is an error). **Without it OpenSTA times cross-domain paths as synchronous** — this command never guesses a relationship. |
| `constraints.input_delay_ns` | number \| omitted | Additive field (issue #1865) → `set_input_delay <ns> -clock <clock_port>` on every **non-clock** input port: no port declared in `constraints.clocks` receives it. Non-negative number when given (`0` is valid and meaningful). Omitted (the default) emits no `set_input_delay` line, leaving this command's generated Tcl byte-identical to before this field existed. Validated and emitted **here**, independently of `klt place-and-route` — this command can run standalone against an externally-produced DEF/netlist with no place-and-route request anywhere upstream, so nothing is inherited. See "I/O timing constraints" below; the response's `io_constraints` echoes the applied values (issue #11279). |
| `constraints.output_delay_ns` | number \| omitted | Additive field (issue #1865) → `set_output_delay <ns> -clock <clock_port> [all_outputs]`. Same validation and omitted-default behavior as `input_delay_ns`; the two are independently optional. Echoed in the response's `io_constraints` (issue #11279). |
| `constraints.input_delays` / `.output_delays` | object \| omitted | Additive fields (issue #2740). Per-port maps `{"<port>": {"min_ns": n, "max_ns": n}}` → `set_input_delay -min/-max` / `set_output_delay -min/-max` on exactly that port. Each bound is independently optional (at least one per entry); a missing bound is left **unconstrained**, never copied from the other. Values are finite numbers and may be negative; `min_ns <= max_ns` when both are given. Keys are literal names of one scalar port or one bus bit (`data[3]`) — no wildcards, no whole buses, no Tcl. The scalar `input_delay_ns`/`output_delay_ns` above become the **default for ports absent from the map**. Missing, ambiguous and wrong-direction keys, and the clock port, are request errors. Issue #7399: each entry may also carry `"clock": "<declared clock>"` — the delay is then emitted `-clock` that clock (a secondary port clock, a virtual clock or a generated clock) instead of the primary; omitted (or naming the primary explicitly) keeps the primary-clock Tcl. `clock` must be a non-empty string naming a clock declared in the same request (the primary, a `constraints.clocks` port, a `constraints.virtual_clocks` name or a generated clock by its `name` or indexed default), and an entry with `clock` but no bound is a request error. **Per-corner bounds (issue #11280):** with `pdk.corners`, `min_ns` and `max_ns` may each be an object `{"<corner>": <number>, ...}` whose keys equal the `pdk.corners` names exactly -- the same rule as a per-corner `period_ns` -- and each corner's session is timed with its own value, on every interconnect corner of it; a scalar and a map can be mixed within one entry, `min_ns <= max_ns` is checked per corner, and the all-port `input_delay_ns`/`output_delay_ns` scalars stay numbers. Issue #11037: an entry may also carry `"reference_pin": "<literal pin>"` — a top-level port or `instance/PIN` whose propagated clock arrival is added to the delay (`-reference_pin`), under the same literal rule as a generated clock's target and only with `propagated_clock: true`; the pin must sit on the entry clock's network, checked in every session, and the applied pairs are echoed as `io_delay_reference_pins`. See "Per-port I/O delays and worst-path identity" below; the response's `io_constraints` echoes the applied maps (issue #11279). Issue #10952: an `input_delays` entry has a second form that names no bound, `{"after_port": "<out>", "delay_ns": n, "clock": "<optional>"}`, deriving the input's delay from the output port's data arrival in each corner's session; it is exclusive with `min_ns`/`max_ns` and `reference_pin`. See "Derived input delays" below. |
| `constraints.input_transition_ns` / `.input_transitions` | number / object \| omitted | Additive fields (issue #3227). `input_transition_ns` is the default input slew (ns) → `set_input_transition` on every **non-clock** input not named in `input_transitions`; `input_transitions` is a literal `{"<port>": ns}` map (one scalar port or one bus bit, e.g. `data[3]`) whose values **override** the scalar for that port. Every value is a finite, non-boolean number `>= 0` (`0` is valid). Keys follow the per-port delay rules: no wildcards, no whole buses, no Tcl; the clock port, a missing/ambiguous port or an output-only port is a request error. Omitted fields (and an empty map) emit no Tcl — the generated script stays byte-identical. See "Input transitions" below. |
| `constraints.driving_cell` / `.driving_cells` / `.output_load_pf` / `.output_loads` | object / number \| omitted | Additive fields (issue #3742). `driving_cell` is `{"cell": "<lib cell>", "pin": "<out pin>"}` (optional `"input_pin"`) → `set_driving_cell -lib_cell … -pin … [-from_pin …]` on every non-clock input not named in `driving_cells` or `input_transitions`; `driving_cells` is a literal `{"<port>": {…}}` override map. `output_load_pf` (pF, `>= 0`) → `set_load` on every output not named in `output_loads`, a literal `{"<port>": pF}` map. Same literal-port rules as `input_transitions`; a port in both `driving_cells` and `input_transitions`, or `input_transition_ns` together with a data driving-cell field, is a request error. Omitted fields emit no Tcl. See "Driving cell and output load" below; the response's `io_constraints` echoes the applied loads (issue #11279). |
| `constraints.clock_driving_cell` | object or omitted | Optional Liberty driver for the primary clock input. Uses the same `cell`, `pin` and optional `input_pin` fields as `driving_cell`. |
| `constraints.report_instances` | list of strings \| omitted | Additive field (issue #5754). Literal hierarchical **instance** names (e.g. `ff_a`, `u_macro/u_core`) whose own worst setup and hold paths are reported as `instance_paths` — per instance, the worst path **into** its input pins and **out of** its output pins. Same literal-name rules as `report_ports`: no wildcards, whole buses or Tcl; entries must be unique non-empty strings. Names are verified against the loaded design's instance enumeration in-session before any timing is reported (an unknown name is a request error, `constraints.report_instances rejected: ...`). Omitted or `[]` emits nothing. See "Per-instance path queries" below. |
| `constraints.report_ports` | list of strings \| omitted | Additive field (issue #3042). Literal port names (one scalar port or one bus bit such as `data[3]`) whose **own** worst setup and hold path is reported as `port_paths`, alongside the global `worst_*_path`. Same key rules as the per-port delay maps: no wildcards, whole buses or Tcl. Entries must be unique non-empty strings; the clock port, unknown and ambiguous names are request errors. Any direction is allowed. Omitted or `[]` emits nothing. See "Per-port path queries" below. |
| `constraints.report_paths` | array\<object\> \| omitted | Additive field (issue #10679). List of `{from, to, through?}` selections whose **own** worst setup and hold path is reported as `selected_paths`: the path between two named ends, even when other paths are worse at both. Takes the selector keys of `constraints.multicycle_paths` below — per side exactly one of `from` / `from_port` (resp. `to` / `to_port`), optional `through`, `from_edge`, `to_edge` — and no `setup` / `hold`: it is read-only, declares no exception and adds no engine session. A malformed entry, an unknown key, a selector that matches nothing and an unclocked register are request errors naming `constraints.report_paths[<i>]`; a selection with no timed path is reported as `no_paths`. Omitted or `[]` emits nothing. See "Selected path queries" below. Issue #11198: an entry may add `max_paths` (1 to 100) for its N worst paths per side, each with a stage table, and name `from_registers` / `to_registers` instead of a pattern: every clocked register that is not a hard macro (an instance of a `request.macros` cell). See "Worst-N paths of a selection" below. |
| `constraints.report_nets` | array\<object\> \| omitted | Additive field (issue #11998). **`verilog` mode only.** List of `{"pin": "<driver pin>"}` / `{"net": "<net>"}` selections, each measured as one electrical net and reported in request order as `net_electrical`. See "Selected net measurements". |
| `constraints.report_path_stages` | boolean \| omitted | Additive field (issue #5783). `true` makes each `worst_setup_path` / `worst_hold_path` record also carry a `stages` block — that one path's own per-stage `{pin, cell, incr_ns, path_ns}` table (launch-to-capture order), so a failing path can be split for retiming from the committed record instead of endpoints-and-a-total; since issue #11198 every stage also carries `fanout`, `cap_pf` and `slew_ns`. Works in both `def` and `verilog` modes, per corner on a `pdk.corners` response. Omitted or `false` emits no Tcl and leaves the response byte-identical. Any non-boolean value is a request error. See "Per-stage delay breakdown" below. |
| `constraints.report_path_group_stages` | boolean \| omitted | Additive field (issue #11855). `true` adds `path_group_stages` to the single-corner response and to every `corners[]` entry: the worst setup-side and hold-side path of **every path group**, each with its path group name and its own stage table. It is the cheap way to a per-group table: one query per group and side in the main session, no `report_paths` selection. Works in both `def` and `verilog` modes. Omitted or `false` adds no Tcl and leaves the response unchanged. A supplied value that is not a boolean, `null` included, is a request error. See "Stage tables for every path group" below. |
| `constraints.report_reg_to_reg` | boolean \| omitted | Additive field (issue #10955). `true` adds `reg_to_reg` to the single-corner response and to every `corners[]` entry: per path group, the worst setup-side and hold-side path among the paths that **start and end at a register**. A hard macro counts when its Liberty has a clocked output arc; a path into a macro with only setup/hold arcs, or into a clock gate, is not reported. This is the figure `worst_slack_ns` and `worst_paths_by_group` mix with port paths, so it is the one to read when port budgets are assumed rather than known. A path an input port launches or an output port captures is never a row of its own, but time borrowed through a transparent latch carries a port's input delay into the latch's row. Works in both `def` and `verilog` modes, per corner on a `pdk.corners` response, and is measured in the same session as every other path record: after `read_spef`, with the request's exceptions applied. Omitted or `false` adds no Tcl and leaves the timing results unchanged. The request digest includes an explicit `false`. A supplied value that is not a boolean, `null` included, is a request error. See "Register-to-register paths" below. |
| `constraints.report_path_classes` | boolean \| omitted | Additive field (issue #11747). `true` adds `path_classes` to the single-corner response and to every `corners[]` entry: per side, for each of four path classes -- register-to-register, input port to register data, input port to a recovery/removal pin, register to output port -- and for everything outside them, the endpoints structurally reachable, the endpoints timed, the violating endpoint count and the worst path. It is how a response whose input paths fail still shows that register-to-register hold was timed and passed, and how one where everything passes shows that each class was timed at all. A class with fewer timed than reachable endpoints is one a `false_path_*` cut or an unconstrained port left untimed. Works in both `def` and `verilog` modes, per corner on a `pdk.corners` response, and is measured in the same session as every other path record: after `read_spef`, with the request's exceptions applied. Omitted or `false` adds no Tcl and leaves the timing results unchanged. The request digest includes an explicit `false`. A supplied value that is not a boolean, `null` included, is a request error. The block enumerates every timed path end of the session, so it costs engine time on a large design. See "Path classes" below. |
| `constraints.max_violating_endpoints` | integer \| omitted | Additive field (issue #7418). Positive integer capping each side of the `violating_endpoints` response field — the bounded list of violating endpoints (startpoint, endpoint, slack, path group) that `setup_violation_count` / `hold_violation_count` only count, so a consumer can characterise the *rest* of the violators (shared startpoint, clock-domain class) instead of scraping the retained engine log. The engine is asked for cap+1 rows per path group so `*_truncated` needs no second query. Works in both `def` and `verilog` modes, per corner on a `pdk.corners` response. Omitted emits no Tcl and leaves the response byte-identical. A boolean, float, zero or negative value is a request error. See "Response: `violating_endpoints`" below. |
| `constraints.false_path_from` | list of strings \| omitted | Additive field (issue #2968). Literal **input** port names (one scalar port or one bus bit such as `cfg[3]`) excluded from timing with `set_false_path -from [get_ports <port>]`, emitted after the I/O-delay lines in every analysed corner. Use it for quasi-static configuration inputs whose paths are not real datapaths and would otherwise dominate WNS/TNS and the `worst_*_path` records. Same key rules as the per-port delay maps: no wildcards, whole buses or Tcl. Entries must be unique non-empty strings; the clock port, unknown, ambiguous and output-only names are request errors (`constraints.false_path_from rejected: ...`). `inout` ports are allowed. Omitted or `[]` emits nothing and the generated Tcl is byte-identical to before. The applied list is echoed as `false_path_from`. To cut only one edge of a port — the clock port included — use `false_path_edges` below. See "Timing exceptions" below. |
| `constraints.false_path_edges` | array\<{port, edge}\> \| omitted | Additive field (issue #10036). List of `{"port": "<name>", "edge": "rise" \| "fall"}` entries, each cutting only the paths that **one edge** of that top-level port launches: `set_false_path -rise_from` / `-fall_from` on the checked literal port object, in request order, after the `false_path_from` cuts in every analyzed corner. Use it for a clock-as-data sampler captured by a clock whose edge coincides with one polarity of the sampled clock: the coincident sample is a functional don't-care that violates by construction, and a plain `false_path_from` on the port would also cut the real opposite-edge check. Same literal-port rules as `false_path_from` (one scalar port or bus bit, no wildcards or Tcl; unknown, ambiguous and output-only names are request errors, `constraints.false_path_edges rejected: ...`) and **the clock port is allowed** — one cut edge leaves the other timed. `edge` must be the string `rise` or `fall`; a port may appear once per edge (both edges cut equals a plain `false_path_from` on it); a repeated port+edge pair, an unknown key or a missing key is a request error (exit 1) naming the entry index. Omitted or `[]` emits nothing and the generated Tcl is byte-identical to before. The applied list is echoed as `false_path_edges`; an older `klt` silently ignores the field (`constraints` keys are not checked), so confirm the cut through that echo. It is `from`-only: `-rise_to`/`-fall_to` exist on `multicycle_paths` (`to_edge`). |
| `constraints.multicycle_paths` | array\<object\> \| omitted | Additive field (issue #6921). List of `{from, to, setup, hold, through?}` entries declaring a setup/hold multiplier pair on a selected set of register-to-register paths, emitted as paired `set_multicycle_path <setup> -setup` / `<hold> -hold` over the identical `-from/-through/-to` selection in every analyzed corner, after the I/O delays and before every report command. `from`/`to` name register instances or pins, `through` names pins; each is one bounded selector string over letters, digits, `_ . / [ ] * ?` (`*`/`?` wildcards, literal bus brackets, never Tcl). `setup`/`hold` are positive integers. Roles are resolved with the engine against the linked design (an instance is a register when the engine's own liberty pin data says it has a clock pin); a selector matching nothing, an unclocked register, an unknown key, a boolean/non-integer/non-positive multiplier or a malformed selector is a request error (exit 1) naming the entry index, as is a selection whose objects have no timed path between them. Each entry's response record carries the with/without measurement — see "Multicycle paths" below. **Ports and edges (issue #10036, opt-in):** per side exactly one of `from` / `from_port` (resp. `to` / `to_port`) — a `*_port` selector names top-level ports, resolved through `get_ports -quiet`; a plain `from`/`to` still resolves through `get_cells`/`get_pins` only, never a fallback to ports — plus an optional `from_edge` / `to_edge` (`"rise"` \| `"fall"`) that turns the selection's `-from`/`-to` into `-rise_from`/`-fall_from`/`-rise_to`/`-fall_to` on the applied pair *and* on the measured query. Giving both keys of a side, or neither, is a request error, as is any other edge value. Omitted or `[]` emits nothing and the generated Tcl is byte-identical to before; so is any request that uses no `*_port`/`*_edge` key. Not supported: generated clocks (#6925), case analysis and wider false-path forms (#6926), hold-only or setup-only entries, list-valued selectors, edge-qualified `through`. |
| `constraints.false_paths` | array\<object\> \| omitted | Additive field (issue #11551). List of `{from, to, through?, *_edge?}` entries cutting the paths **between two named ends** with `set_false_path -from <sel> [-through <sel>] -to <sel>` in every analyzed corner, in both input modes. The selector keys and rules are those of `constraints.multicycle_paths` below (per side exactly one of `from` / `from_port`, resp. `to` / `to_port`; `from`/`to` name register instances or pins, `*_port` top-level ports, `through` pins) and nothing else. Use it where `false_path_from` cuts too much: a reset timed for recovery/removal in one clock domain and argued separately in another is cut only to the other domain's registers. A wildcard `to` names registers through their instances, never their clock pins. A selector that matches nothing, an unclocked register, a selection with **no timed path** through it, an unknown key or a malformed entry is a request error (exit 1) naming `constraints.false_paths[<i>]` and the selector. The clock port may be named as `from_port`: the cut is restricted to the selected endpoints. Omitted or `[]` emits nothing and the generated Tcl is byte-identical to before. The applied list is echoed as `false_paths`; an older `klt` silently ignores the key, so confirm the cut through that echo. See "A cut restricted to endpoints" below. |
| `constraints.path_delays` | array\<object\> \| omitted | Additive field (issue #11551). List of `{from, to, max, min?, ignore_clock_latency?, through?, *_edge?}` entries bounding the paths between two named ends **absolutely**, in ns: `set_max_delay <max>` and, when `min` is given, `set_min_delay <min>` over the selection, each with `-ignore_clock_latency` when requested, in every analyzed corner and in both input modes. The selectors are `constraints.multicycle_paths`' (see that row). `max` is a required finite non-negative number, `min` the same and optional (omitting it leaves the clock-relative hold check in force), and `ignore_clock_latency` a boolean (default `false`) that makes the bound the data-path delay alone, leaving the clock latencies out -- what a Gray-coded pointer between clocks with no fixed phase needs. A multicycle multiplier is not a substitute: it stays relative to the two clock edges. Errors as for `false_paths`, naming `constraints.path_delays[<i>]`; a non-finite or negative bound and a non-boolean flag are rejected before the engine runs. Omitted or `[]` emits nothing and the Tcl is byte-identical to before. Each corner's response carries the measured `path_delays` records -- see "A bound between two named ends" below. |
| `constraints.wire_load_model` / `.wire_load_mode` | string \| omitted | (Issue #1825.) **Only valid in `verilog` mode with `spef` omitted or null.** Drives OpenSTA's own `set_wire_load_model`/`set_wire_load_mode`, the parasitics-estimate mechanism for a from-scratch netlist session that has no placement or routing to estimate from. See "From-scratch netlist input" below. |
| `constraints.propagated_clock` | boolean \| omitted | Additive field (issue #2739). **`def` mode only.** `true` marks the request's created clock propagated (`set_propagated_clock`) in every analyzed corner, so hold/removal checks include the DEF's clock-tree insertion delay and skew (and, with a caller-supplied `spef`, its clock-net RC) — the timing a routed post-CTS design actually meets. Omitted or `false` (the default) keeps the **ideal** SDC-only clock this command has always timed — byte-for-byte the pre-#2739 behavior — so existing requests' numbers never change. Any non-boolean value is a request error; `true` together with `verilog` is a request error (a linked netlist has no placed clock tree to propagate through). Meaningful only for a **post-CTS** DEF: a pre-CTS DEF propagates through plain wires and reports ~zero insertion delay — the response's `clock_propagation` evidence block is what says what propagation actually reached (see "Propagated-clock timing" below). |
| `constraints.power_activity` | object \| omitted | Additive field (issue #3744). `{"activity": <number >= 0>, "duty": <number in [0, 1]>}`, each key optional but at least one required. Emits `set_power_activity -global -activity <a> -duty <d>` before `report_power_metric` in every analyzed corner (`def` and `verilog` mode), so `estimated_power_mw` reflects that switching activity instead of OpenSTA's built-in default. Omitted (the default) emits nothing — the generated script and every number are unchanged. A boolean, negative or non-finite value, `duty` outside `[0, 1]`, an empty object, an unknown key or a non-object is a request error (exit 1) raised before the engine runs. For a VCD or SAIF file use [`constraints.power_activity_file`](#switching-activity-from-a-vcd-or-saif-file-constraintspower_activity_file-issue-12032). The response's `power_basis` records what was applied. |
| `constraints.power_activity_pins` | list \| omitted | Additive field (issue #9590): per-pin switching activity, for a caller holding per-net toggle data (e.g. from gate-level simulation) that one global pair would collapse to a single mean. A non-empty list of `{"pins": [<pin name>, ...], "activity"?: <number >= 0>, "duty"?: <number in [0, 1]>}` entries, each with at least one of `activity`/`duty` (the same bounds as `constraints.power_activity`). Each entry emits one `set_power_activity -pins ... [-activity a] [-duty d]` before `report_power_metric` in every analyzed corner (`def` and `verilog` mode); pins no entry names keep OpenSTA's built-in default activity. Omitted (the default) emits nothing — the generated script and every number are unchanged. **Mutually exclusive with `constraints.power_activity`**: on the pinned engine (OpenROAD 26Q3-1510) OpenSTA ignores every per-pin activity once a `-global` pair is set, whichever statement comes first, so the combination would report the global-only `estimated_power_mw` under overrides that never applied; giving both is a request error. **Pins are instance pins named `instance/PIN`, matched literally against the pin's full name** (no globs: `inv_*/Y` names no pin). A **top-level port name is not accepted** — OpenSTA's `-pins` rejects ports (`STA-0332`, even as an object), so name an instance pin on the net instead. OpenSTA only *warns* (`STA-0363`) about a name it cannot resolve and then drops the override, so `klt sta` checks every pin against the loaded design inside the engine session and fails the request (`openroad sta run failed: [ERROR KLT-POWER-PINS] … no instance pin named exactly <names>`) instead of reporting a figure that silently lacks it. A non-list, an empty list, an entry that is not an object, lacks `pins` or both numbers, has an unknown key, an empty/whitespace/control-character pin name, a pin named twice (in one entry or across entries — which entry wins would be the engine's call), or a boolean/non-finite/out-of-range number is a request error (exit 1) raised before the engine runs. For a VCD or SAIF file use [`constraints.power_activity_file`](#switching-activity-from-a-vcd-or-saif-file-constraintspower_activity_file-issue-12032). `klt place-and-route` does not accept this field. |
| `constraints.power_activity_file` | object \| omitted | Additive field (issue #12032). `{"path": <VCD or SAIF file>, "scope": <DUT scope, e.g. "tb/dut">}`: switching activity from a gate-level simulation, applied net by net in every analyzed corner (`def` and `verilog` mode). Mutually exclusive with both fields above. See [`constraints.power_activity_file`](#switching-activity-from-a-vcd-or-saif-file-constraintspower_activity_file-issue-12032). |
| `constraints.clock_transition_ns` | number or null | Ideal-clock slew in ns for the primary clock in each analyzed corner. Accepts a finite value ≥ 0. Omit or use `null` for the engine default. Incompatible with `propagated_clock: true`. |
| `constraints.clock_uncertainty_ns` | number \| object \| null \| omitted | Additive field (issue #4240). A number `>= 0` applies the same uncertainty to setup and hold. An object must supply at least one of `setup_ns` and `hold_ns`. Each side accepts a number `>= 0` or `null`. A null or omitted side is unconstrained. A numeric zero applies 0 ns. Each numeric side emits `set_clock_uncertainty -setup <ns> [get_clocks <clock>]` or its `-hold` equivalent for **every** clock the session creates (issue #10934) — the primary `clock_port` (or first `constraints.clocks` entry), each secondary `clocks` port, each `virtual_clocks` name and each generated clock (its explicit `name` or the default `klt_gen_clk_<i>`) — once the clocks are declared, in every analyzed corner of both input modes. A single-clock request generates the same lines as before. **Behaviour change (issue #10934):** until then only the primary clock was derated; a multi-clock request that sets this field now reports a lower setup and hold slack on every other domain too. This works with `propagated_clock`. Omitting the field, passing `null`, or giving only null sides emits no clock uncertainty commands. A boolean, negative or non-finite value, an empty object, an unknown key or any other type is a request error (exit 1) raised before the engine runs. Values are in ns. The response’s `clock_uncertainty` records what was applied. |
| `constraints.timing_derate` | object \| omitted | Additive field (issue #7014). The `set_timing_derate -early/-late` equivalent: `{"early": <number > 0>, "late": <number > 0>}`, each key optional but at least one required; dimensionless factors, `1.0` neutral. Emits one global `set_timing_derate -early <factor>` and/or `set_timing_derate -late <factor>` (no object list, every clock) in every analyzed corner of both `def` and `verilog` mode, before any timing is reported; an omitted side emits nothing. Omitted or `null` (the default) emits nothing — the generated script is byte-for-byte unchanged. An empty object, an unknown key, a non-object value, or a factor that is zero, negative, boolean, a string, `null`, non-finite or too large for a float is a request error (exit 1) naming the offending field, raised before the engine runs. Per-object, per-corner and per-clock derates are not supported. The response's `timing_derate` records what was applied. |
| `spef` | string \| object \| omitted | A caller-supplied SPEF (e.g. from `klt extract --parasitics`, or per interconnect corner from a routed DEF with the PDK's [OpenRCX rules](extract.md#openrcx-engine-spef-from-a-routed-def-issue-12076)) to annotate real parasitics via `read_spef`, in place of OpenSTA's own default (unannotated, LEF-capacitance-only) timing. A long extraction need not run on this host: `klt extract --backend batch` with `spef` in its request document returns the SPEF from the fleet (see [`klt extract`'s "Batch backend"](extract.md#batch-backend)). Accepted with either `def` or `verilog`. Net and pin names must match the linked design, including instance paths for hierarchical names. Resolved relative to the request file's own directory, or an `artifact:<key>` URI (issue #10185; each value of the object form may be one too, mixed freely with paths) — see [Inputs from the artifact store](#inputs-from-the-artifact-store-artifact-uris-issue-10185). Omitted (the default) uses the loaded DEF or the netlist session's wire-load settings. An **object** mapping a non-empty subset of `min`/`nom`/`max` to SPEF paths (same resolution rule) requests the liberty × interconnect matrix — see "Liberty × interconnect matrix" below (issue #3228). An unknown key, an empty object, or a missing/invalid path is a request error naming the offending key. |
| `sdf` | boolean \| omitted | Additive field (issue #2886). **`def` mode only, and requires `spef`.** `true` writes one post-route IEEE-1497 SDF per analyzed corner (`write_sdf -divider . -include_typ`, immediately after `read_spef`) to `.klt/sta/<def stem>.<corner>.sdf`, reported per corner as the response's `sdf` field. Omitted or `false` (the default) writes nothing and leaves the generated Tcl byte-identical. Any non-boolean value, `true` with `verilog`, and `true` without `spef`, and `true` with the map form of `spef` (one SDF per liberty corner is ambiguous across the interconnect axis) are each a request error (exit 1). See "Post-route SDF per corner" below. |
| `sdf_time_unit` | `"1ps"` \| `"1ns"` \| `"1us"` \| omitted | Additive field (issue #8332). **Requires `sdf: true`.** Rewrites every written SDF into this time unit, exactly, before it is hashed and reported. Omitted (the default) leaves the SDF in the Liberty `time_unit`, byte for byte as before. Any other value, or the field without `sdf: true`, is a request error (exit 1). See "Explicit SDF time unit" below. |
| `sdf_preset_clear_arcs` | boolean \| omitted | Additive field (issue #12089). **Requires `sdf: true`** for `true`. `true` writes the characterised delays of asynchronous set/reset arcs (`IOPATH RESET_B Q` and the like), which are otherwise written as **`0.000`**. No response timing field changes. Omitted or `false` (the default) leaves the generated Tcl and the SDF as before. A non-boolean value, or `true` without `sdf: true`, is a request error (exit 1). See "Set/reset arcs in the SDF" below. |
| `spef_annotation_full_lists` | boolean \| omitted | Additive field (issue #11187). **Requires `spef`.** `true` adds `spef_annotation.full_lists`: every uncorrelated design net and every gating unannotated driver, where the `*_sample` fields stop at 20. Omitted or `false` (the default) adds nothing and leaves the generated Tcl and the response unchanged. Any non-boolean value, and `true` without `spef`, is a request error (exit 1). See "Complete lists" below. |
| `min_pulse_width_census` | boolean \| omitted | Defaults to `true` for the full pulse-width census and all-check minimum slack. Set to `false` to skip that table at every corner in either `def` or `verilog` mode. Pulse-width violations are still reported. Any other value, including `null`, is a request error before engine launch (exit 1). See "Electrical limit checks" below. |
| `geometry_source` | string \| omitted | In `def` mode (issue #1826): `"routed"` (the default, when omitted) declares `def` a fully-implemented, detailed-SPEF-eligible signoff geometry — this command's original and only behaviour. `"placement_estimate"` declares `def` a pre-route DEF from `klt place-and-route`'s `"place"`/`"cts"` stages (its own `unrouted_def_path` output) — nothing about this command's OpenSTA session construction actually changes (it is a plain `read_def` either way), but a placement-/CTS-stage DEF's parasitics come from `estimate_parasitics -placement` (a placement/bounding-box estimate, not routing-derived RC), so the resulting slack numbers are real but less accurate than the same fields on a routed DEF. Purely a caller-supplied label — a bare DEF file carries no stage provenance, so this command cannot infer it — echoed back verbatim as the response's own `geometry_source` field (see "Pre-route DEFs" below). Any other value is a request error in `def` mode. In `verilog` mode (issue #1825): this field is forced to `"netlist_estimate"` with or without a SPEF — omit it, or set it explicitly to `"netlist_estimate"`; any other explicit value is a request error. |
| `macros` | array\<object\> \| omitted | Hard-macro declarations (issue #2635) — the same shared shape `klt synthesize`/`klt place-and-route` accept, documented once in `klayout_tools.macros`. See "Hard macros" below. `[]`/omitted (the default) leaves every pre-#2635 request byte-identical. |

### Clock port names (issue #11853)

`constraints.clock_port` and every `constraints.clocks[].port` must name
**exactly one input or inout port** of the design, by its full name:

- The name is literal. A wildcard (`clk*`) is not expanded, and a whole bus
  name does not stand for its bits: name one bit, such as `clk[0]`.
- A colon inside brackets denotes a range. Both clock declaration forms
  reject names such as `clk[1:0]` before starting OpenROAD, even when an
  escaped identifier gives a single port that literal name.
- A name may not contain whitespace, control characters, a leading dash or any
  of `\ { } " * ?`, even if a port is literally called that (an escaped
  identifier such as `\clk* `). The engine looks the name up again as a
  pattern, so `clk*` would also clock `clk_aux`. This is rejected before the
  engine runs.
- A name that two distinct ports report (DEF `bus[0]` and `bus\[0\]`) is a
  request error. The engine must also resolve the declared spelling to that
  same port. For example, if looking up the literal input `clk[00]` returns
  the bus bit `clk[0]`, the request fails before either receives a clock.
- A name that matches no port, or names an output port, is a request error:
  exit 1 with the standard error envelope and no timing result, in both `def`
  and `verilog` mode. The message names the field and the value, for example
  `constraints.clocks[1].port 'nope': no port with exactly this name in the
  design`.
- A clock the block forwards out through an output port is declared in
  `constraints.generated_clocks`. A clock that never enters the block is
  declared in `constraints.virtual_clocks`, which names no port.

The port lookup runs in the engine session, after the design is loaded and
before the first `create_clock`. Without it OpenSTA accepts a name that matches
nothing and leaves a clock with no source, so the run succeeds with every
register unclocked.

## Response

```json
{
  "schema_version": 2,
  "engine": "openroad",
  "engine_version": "26Q3-771-g7cfb2105c9",
  "hdl_toplevel": "gcd",
  "status": "ok",
  "def_path": { "path": "flows/gcd/gcd.def", "scope": "repo" },
  "verilog_path": null,
  "geometry_source": "routed",
  "wire_load_model": null,
  "wire_load_mode": null,
  "clock_mode": "ideal",
  "spef_path": null,
  "macros": [],
  "worst_slack_ns": -0.15321,
  "total_negative_slack_ns": -1.20144,
  "worst_hold_slack_ns": 0.03812,
  "total_negative_hold_slack_ns": 0.0,
  "timing_status": "constrained",
  "constraint_completeness": {
    "status": "complete",
    "unconstrained_endpoints": { "status": "ok", "count": 0, "sample": [], "truncated": false, "reason": null },
    "unclocked_registers": { "status": "ok", "count": 0, "sample": [], "truncated": false, "reason": null },
    "sample_limit": 20
  },
  "liberty_warnings": {
    "count": 0, "by_code": { "STA-1253": 0, "STA-1311": 0 },
    "sample": [], "sample_limit": 5, "truncated": false
  },
  "macro_liberties": [],
  "fmax_mhz": 512.3456,
  "setup_violation_count": 3,
  "hold_violation_count": 0,
  "worst_setup_path": {
    "status": "ok", "check_type": "setup", "engine_check_role": "setup",
    "startpoint": "req_val", "endpoint": "_412_/D",
    "startpoint_register_net": null, "endpoint_register_net": "state[2]",
    "slack_ns": -0.15321,
    "consistent_with_aggregate": true, "reason": null
  },
  "worst_hold_path": {
    "status": "ok", "check_type": "hold", "engine_check_role": "hold",
    "startpoint": "_398_/CLK", "endpoint": "_405_/D",
    "startpoint_register_net": "count[0]", "endpoint_register_net": "count[1]",
    "slack_ns": 0.03812,
    "consistent_with_aggregate": true, "reason": null
  },
  "worst_paths_by_group": {
    "status": "ok", "reason": null,
    "setup": [
      { "check_type": "setup", "engine_check_role": "setup",
        "startpoint": "req_val", "endpoint": "_412_/D",
        "startpoint_register_net": null, "endpoint_register_net": "state[2]",
        "slack_ns": -0.15321 },
      { "check_type": "recovery", "engine_check_role": "recovery",
        "startpoint": "rst_n", "endpoint": "_377_/RESET_B",
        "startpoint_register_net": null, "endpoint_register_net": "state[0]",
        "slack_ns": 1.42108 }
    ],
    "hold": [
      { "check_type": "hold", "engine_check_role": "hold",
        "startpoint": "_398_/CLK", "endpoint": "_405_/D",
        "startpoint_register_net": "count[0]", "endpoint_register_net": "count[1]",
        "slack_ns": 0.03812 }
    ]
  },
  "clock_skew_ns": 0.0421,
  "clock_skew_basis": "propagated_not_in_slacks",
  "estimated_power_mw": 11.6,
  "power_breakdown_mw": {
    "internal": 7.12004, "switching": 4.47951, "leakage": 0.000450213, "total": 11.6,
    "by_group": {
      "sequential": { "internal": 3.61, "switching": 0.7, "leakage": 0.00012, "total": 4.31 },
      "combinational": { "internal": 2.32, "switching": 2.47, "leakage": 0.000296, "total": 4.79 },
      "clock": { "internal": 1.19, "switching": 1.31, "leakage": 0.0000342, "total": 2.5 },
      "macro": { "internal": 0.0, "switching": 0.0, "leakage": 0.0, "total": 0.0 },
      "pad": { "internal": 0.0, "switching": 0.0, "leakage": 0.0, "total": 0.0 }
    }
  },
  "spef_annotation": null,
  "provenance": {
    "klt_version": "0.2.0",
    "klayout_version": "0.30.10",
    "pdk": { "name": "sky130A", "source": "PDK_ROOT environment variable", "version": "<stamp>" },
    "deck": { "name": "sky130_fd_sc_hd__tt_025C_1v80", "content_hash": "sha256:<hex>", "path": { "path": null, "scope": "external" } },
    "input": { "content_hash": "sha256:<hex>", "role": "layout" }
  }
}
```

**Path field shape (issue #2879, schema 2).** `def_path`/`verilog_path`/
`spef_path` are the `{path, scope}` envelope `klt sim`/`klt pex` report
their inputs as (issue #1261; built by `env_provenance.repo_relative_path`),
never an absolute host path:

- `{"path": "<repo-relative POSIX path>", "scope": "repo"}` — the input lives
  inside the repository that contains the request file. `path` is relative
  to that repository's root, so committed evidence names the same file from
  every checkout.
- `{"path": null, "scope": "external"}` — the input is outside the request's
  checkout or Git ignores it there. For the geometry input,
  `provenance.input.content_hash` identifies the bytes OpenSTA analysed.
- `{"path": "artifact:<key>", "scope": "repo"}` — the request named the input
  by `artifact:` URI (issue #10185). `path` is that URI verbatim, never the
  scratch file it was fetched to — see
  [Inputs from the artifact store](#inputs-from-the-artifact-store-artifact-uris-issue-10185).
- `null` — this request does not use that input: `def_path` in `verilog`
  mode, `verilog_path` in `def` mode, `spef_path` when `request.spef` was
  not given. (Not `scope: "absent"`: `null` is the schema-1 "not
  applicable" value, and `klt signoff` relies on it to fall through from
  `def_path` to `verilog_path`.)

When Git ignores a local `def`, text mode warns before OpenROAD starts that
the saved report omits the DEF location. Keep the DEF at the path named by
the request. `klt sta request.json --check report.json` resolves it from the
request and checks its digest. With `--format json`, the warning goes to
stderr when a report is emitted. An application error produces only the JSON
error document on stderr.

Only the persisted response changes: OpenSTA is still handed the resolved
absolute local paths (`read_def`/`read_verilog`/`read_spef` in the generated
`.klt/sta/*.tcl`), and the request's `def`/`verilog`/`spef` fields are still
resolved relative to the request file's own directory. For an `artifact:`
input the local path is the fetched copy.

**Migration from schema 1.** A schema-1 response (`klt sta` before issue
#2879) carries these three fields as plain absolute-path strings. Consumers
should branch on `schema_version` (or on the value's type): a string is a
schema-1 host path; an object is the envelope above, resolved by joining a
`scope: "repo"` path to the root of the repository the evidence lives in.
`klt signoff --manifest` reads both shapes when it re-hashes an `sta`
citation's input (`input_verified`): a schema-1 absolute path verifies only
where that exact path still exists, and is never re-rooted by stripping a
guessed host prefix — regenerate the evidence with schema-2 `klt sta` to make
it verifiable from other checkouts. An input that re-hashes to something
other than the report's `provenance.input.content_hash` makes the citation
`unmet` with `stale_evidence` (issue #10460,
[`signoff.md`](signoff.md#input-freshness-of-a-digital-flow-citation-issue-10460)).
The text format renders a repo path as
the path itself, an external one as `<outside repo>`, and an unused input as
`None`.

**Liberty location (issue #3785).** `provenance.deck` (and each
`corners[].deck` in the multi-corner shape) additionally carries `path`, the
same `{path, scope}` envelope for the resolved Liberty file whose bytes
`deck.content_hash` pins. An out-of-repo Liberty (the usual PDK-under-`$PDK_ROOT`
case) is `{"path": null, "scope": "external"}`: the hash and `deck.name`
identify the file, the location is withheld. Additive; no `schema_version`
bump. Reports without the field still verify, and `--check` treats
`content_hash` as authoritative, never `path`.

| Field | Type | Description |
| --- | --- | --- |
| `schema_version` | integer | Per-command version, per `docs/json-contract.md`. Versioned independently of `klt place-and-route`'s own `schema_version` (each command owns its own). |
| `engine` / `engine_version` | string / string \| null | Always `"openroad"`, plus the OpenROAD build string that produced this report. It is read from the run's own output first: every corner session opens with the engine's `OpenROAD <version>` banner (the same token `openroad -version` prints), and only a run whose sessions printed no banner falls back to the one-shot `openroad -version` probe. `null` when neither resolves, or when a `corners[]` run's sessions name more than one build; `warnings` then says which. See [Engine version](#engine-version-engine_version-warnings-issue-12595). |
| `hdl_toplevel` | string \| null | Echo of the request; `null` when omitted. |
| `status` | string | Always `"ok"` — this command has no pass/fail concept of its own; a failed run never emits this envelope. `klt signoff` grades a cited envelope carrying any other `status` `unmet` ([`signoff.md`](signoff.md)). |
| `def_path` | object \| null | `{path, scope}` identity of the analysed DEF (issue #2879; a plain absolute string in schema 1) — see "Path field shape" above; `null` in `verilog` mode (issue #1825). |
| `verilog_path` | object \| null | Additive field (issue #1825). `{path, scope}` identity of the analysed netlist (issue #2879; a plain absolute string in schema 1); `null` unless `request.verilog` was given — the mutually-exclusive counterpart to `def_path`. |
| `geometry_source` | string | Additive field (issue #1826), extended by issue #1825. Echo of `request.geometry_source` in `def` mode — always present (never `null`); `"routed"` when the request omitted it, matching this command's pre-#1826 behaviour byte-for-byte. A linked Verilog netlist reports `"netlist_estimate"` with or without a SPEF. Its `spef_annotation` field records the annotation evidence at each analyzed corner. See "Pre-route DEFs" and "From-scratch netlist input" below. |
| `wire_load_model` / `wire_load_mode` | string \| null | Echo the corresponding request constraints. An omitted setting has a null echo. DEF reports retain null for both. |
| `wire_load` | object | Effective wire-load model and mode for a Verilog session. Each value has its own source. Multi-corner runs record this object inside each `corners[]` entry. |
| `clock_targets` | object | Additive field (issue #4241). Always present: `{clocks, clock_groups}` — `clocks` echoes every port clock applied (`[{port, period_ns}]`, primary first; one entry for the single-clock shorthand) and `clock_groups` the asynchronous groups (`[]` when none). When the request declared `constraints.virtual_clocks` (issue #10192) it also carries `virtual_clocks` (`[{name, period_ns}]`, request order; absent otherwise, so earlier responses are unchanged). When any `period_ns` is a per-corner map (issue #5240), the top-level echo keeps the map form and each `corners[]` entry gains its own `clock_targets` with the periods resolved for that corner; scalar requests emit neither change. A clock that declared a duty cycle (issue #11013) -- `clocks[]` and `virtual_clocks[]` alike, the shorthand's under its one `clocks[]` entry -- carries it as `duty_pct`, the key absent otherwise: the declared number at the top level, or the map form when per-corner, in which case each `corners[]` entry's own `clock_targets` holds that corner's resolved duty (a duty map gives the entries their `clock_targets` even when every period is scalar). |
| `clock_mode` | string | Additive field (issue #2739). Exactly `"ideal"` or `"propagated"` — which clock mode **every analyzed corner** was timed with. `"ideal"` (the default) is the pre-#2739 behavior; `"propagated"` when the request set `constraints.propagated_clock: true`. Present on both response shapes (hoisted to the top level on a `corners` response) and identical across every per-corner session. **Never infer it from `clock_skew_ns`** — that figure is propagated through the clock network under ideal timing too (see `clock_skew_basis`). See "Propagated-clock timing" below. |
| `clock_propagation` | object \| null | Additive field (issue #2739). `null` unless the request asked for propagated-clock timing. On a `corners` response the field is not hoisted — one block per `corners[]` entry instead (the latencies it reports *do* vary per corner). `clock_sinks`, `max_network_latency_ns` and `clock_sinks_sample` describe the **primary clock**, which `clock` names (issue #10480); `by_clock` carries the same three fields for every port clock of the request, keyed by the names in `clock_targets.clocks[].port` (one entry for the `clock_port` shorthand). Generated and virtual clocks are not listed. See "Propagated-clock timing" below for the field shapes. |
| `spef_path` | object \| null | `{path, scope}` identity of the caller-supplied SPEF (issue #2879; a plain absolute string in schema 1); `null` unless a string `request.spef` was given. In map form each `corners[]` entry carries its own path. |
| `spef_content_hash` | string | SHA-256 of the input SPEF bytes, prefixed with `sha256:`. A scalar SPEF has one top-level digest, including when several Liberty corners share it. A map puts the corresponding digest in each `corners[]` entry. Runs without a SPEF omit the field. STA resolves SPEF symlinks before hashing and rejects a run if the bytes of a resolved file change during analysis (the digest is re-checked at engine exit); a metadata-only change that leaves the bytes identical, such as `touch`, `chmod` or a byte-identical rewrite, does not fail the run. |
| `macros` | array\<object\> | **Always present** (issue #2635). Echo of `request.macros`, resolved to absolute paths (`cell`, `lef`, `lib` per corner, `gds`, `verilog_blackbox`) — the same shape `klt synthesize`'s own `macros` response field carries, plus (issue #11038, this command only) `lef_content_hash`: the `sha256:`-prefixed digest of the file `lef` names — the request's own LEF, also when a derived LEF was bound to the netlist cell name — or `null` when `lef` is `null` (an untimed black box). `[]` when the request declared none. On a `pdk.corners` (list) response this is hoisted to the top level like every other field that cannot vary per corner — see "Multi-corner characterization" below. |
| `macro_liberties` | array\<object\> | Additive field (issue #11038), always present on the single-corner response and on every `corners[]` entry (not hoisted — which liberty a corner reads varies per corner). One record per `macros[]` entry whose liberty this corner's session `read_liberty`'d, in request order: `{cell, lib_key, path, content_hash}`. `lib_key` is the `macros[].lib` entry the liberty came through — this corner's own name, or `default` when the map has no entry for the corner; `path` is that file's `{path, scope}` envelope; `content_hash` is the `sha256:`-prefixed digest of the bytes the session read. `[]` when the corner read none (no macros, a macro with no `lib`, or black boxes only). See "Macro input digests" below. |
| `worst_slack_ns` / `total_negative_slack_ns` | number \| null | Setup WNS/TNS from `report_worst_slack_metric -setup`/`report_tns_metric -setup`. Negative values are expected, not an error. A design with **no constrained path at all** reports OpenSTA's own unconstrained sentinel (`1e+39`/`0`) here rather than a real number — check `timing_status` below before treating this as a measurement. |
| `worst_hold_slack_ns` / `total_negative_hold_slack_ns` | number \| null | Hold WNS/TNS from `report_worst_slack_metric -hold`/`report_tns_metric -hold` — the same field name/pairing convention `klt place-and-route`'s own `worst_hold_slack_ns` uses, so a caller correlating the two commands' output does not hit a naming mismatch on the one field they share. A hold-clean design still reports a real (positive) margin here, not `null` — `null` only when OpenSTA has no hold path to measure at all (e.g. a purely combinational design with no register-to-register path). `klt signoff` accepts `null` as unmeasured by default; its opt-in `require_measured_hold_slack` evidence key grades a cited envelope `unmet` on it ([`signoff.md`](signoff.md)). |
| `timing_status` | string \| null | Additive field (issue #1865). `"constrained"` \| `"unconstrained"` \| `null` — whether the four slack fields above are measurements at all, or OpenSTA's unconstrained-design sentinel (`1e+39`) restated. `"unconstrained"` whenever either setup or hold WNS carries the sentinel; `null` when the run reported no slack metric at all. **Require `timing_status == "constrained"` before reading any slack number**: `1e+39` is a positive value, so a `worst_slack_ns >= 0` gate otherwise reports "timing closed" on a design that was never timed. The slack fields themselves are unchanged and still report exactly what OpenSTA reported — this field is additive and retypes nothing. Computed identically to `klt place-and-route`'s field of the same name, so the two commands' responses can be correlated directly. See "I/O timing constraints" below. |
| `constraint_completeness` | object | Additive field (issue #2780), present on every response and every `corners[]` entry. Whether every timing endpoint is constrained, every register is clocked and (issue #11277) every input port has an arrival in this session — **separate from `timing_status`**, which only says whether the slack numbers are measurements: a design can report a finite WNS (`timing_status: "constrained"`) and still have unconstrained endpoints, unclocked registers or undelayed inputs. `{status, unconstrained_endpoints, unclocked_registers, unconstrained_inputs, sample_limit}`; `status` is `"complete"` \| `"incomplete"` \| `"unknown"`. Each check is `{status: "ok" \| "unavailable", count, sample, truncated, reason}` — a check that could not run reports `count: null`, never `0`. `unconstrained_endpoints` also carries `clock_ports`, the generated-clock ports removed from that check, whenever there were any (issue #10193); the `unconstrained_inputs` sample is a list of `{port, bounds}` objects rather than pin names. See "Constraint completeness" below. |
| `liberty_warnings` | object | Additive field (issue #7411), present on every response and every `corners[]` entry. The OpenSTA Liberty-reader warnings that **discarded a timing model**: `STA-1253` (a timing table names a `lu_table_template` the library does not define) and `STA-1311` (the timing group left with no table models). The group is dropped, so the arc has no delay model and the reported slacks may omit the paths it would have launched — for a sequential cell's CLK-to-Q group, typically every register-launched path. `{count, by_code, sample, sample_limit, truncated}`; `by_code` always carries both keys (zeroed on a clean deck, `count: 0`), and `sample` holds up to 5 verbatim warning lines with the deck quoted by its report identity, never an absolute host path. A warning, not a refusal — `status`/`timing_status`/exit codes are unchanged. See "Liberty model warnings" below. |
| `fmax_mhz` | number \| null | OpenROAD's `timing__fmax` in Hz, converted to MHz and rounded to four decimals. For each clock, OpenSTA takes the largest `period − path slack` among eligible same-clock, same-edge, single-cycle setup-side paths, including port paths. OpenROAD reports the highest reciprocal across clocks with a usable period. If none qualify, it tries an unconstrained combinational delay estimate. An absent metric yields null. |
| `setup_violation_count` / `hold_violation_count` | integer | Number of **violating endpoints** (one `report_check_types -violators -format end` row per failing endpoint per path group — not every enumerated timing path), counted over the **same timing-check families** the WNS/TNS fields above measure: setup side = data setup (`-max_delay`, incl. output-delay checks) + asynchronous **recovery** + inferred **clock-gating setup**; hold side = data hold (`-min_delay`) + asynchronous **removal** + inferred **clock-gating hold** (issue #2741). See "Violation counts: check families" below. |
| `worst_setup_path` / `worst_hold_path` | object | Additive fields (issue #2740), present on every response and every `corners[]` entry. Identity of the worst setup-side / hold-side path end in this session: `{status, check_type, engine_check_role, startpoint, endpoint, startpoint_register_net, endpoint_register_net, slack_ns, consistent_with_aggregate, reason}`. `check_type` is one of `setup`, `hold`, `recovery`, `removal`, `clock_gating_setup`, `clock_gating_hold`, `output_setup`, `output_hold`, `latch_setup`, `latch_hold`, or `unknown`, so async recovery/removal is never reported as data setup/hold. `status` is `"ok"`, `"no_paths"`, `"unavailable"` or `"inconsistent"`. Identity fields are `null` unless a path was found. See "Per-port I/O delays and worst-path identity" below. |
| `*.startpoint_register_net` / `*.endpoint_register_net` | string \| null | Additive fields (issue #10689), present on every path record: `worst_setup_path`, `worst_hold_path`, and each record in `worst_paths_by_group`, `violating_endpoints`, `port_paths`, `instance_paths`, `selected_paths`, `path_group_stages` and each `path_classes` `worst_path`. The name of the net on the output of the register that `startpoint` / `endpoint` is a pin of. `null` for a port, a cell that is not a register, and a register where no single output net applies. It is a net name, which is not always the RTL register's name. See "Which register a path starts or ends at" below. |
| `worst_*_path.stages` | object \| omitted | Additive field (issue #5783), present inside each `worst_setup_path` / `worst_hold_path` record only when `constraints.report_path_stages` is `true` — on the single-corner response and on every `corners[]` entry. `{status, reason, stages}`: that record's own path resolved to a per-stage `{pin, cell, incr_ns, path_ns, fanout, cap_pf, slew_ns}` list (the last three since issue #11198), or `stages: null` with a stated `reason` when the breakdown is not available. Never fabricated. The same block is on every `selected_paths[].worst_paths` row. See "Per-stage delay breakdown" below. |
| `worst_paths_by_group` | object | Additive field (issue #5424), present on the single-corner response and on every `corners[]` entry. Every per-path-group worst path the session found, unreduced: `{status, reason, setup, hold}`, each side a list of `{check_type, engine_check_role, startpoint, endpoint, startpoint_register_net, endpoint_register_net, slack_ns}` sorted worst-slack-first (engine order kept on ties). `status` is `"ok"` (a side with no constrained path is an empty list) or `"unavailable"` with both lists empty and the same `reason` the `worst_*_path` records carry. This is where a **data-setup** WNS is read when an asynchronous recovery check determines `worst_slack_ns`. See "Response: `worst_paths_by_group`" below. |
| `path_group_stages` | object \| omitted | Additive field (issue #11855), present only when `constraints.report_path_group_stages` is `true` — on the single-corner response and on every `corners[]` entry. `{status, reason, setup, hold}`, each side a list of `{path_group, check_type, engine_check_role, startpoint, endpoint, startpoint_register_net, endpoint_register_net, slack_ns, stages}` rows, one per path group that has a path on that side, worst slack first. `stages` is the block of `worst_*_path.stages` above. See "Stage tables for every path group" below. |
| `violating_endpoints` | object \| omitted | Additive field (issue #7418), present only when `constraints.max_violating_endpoints` is given — on the single-corner response and on every `corners[]` entry. The bounded list of violating endpoints per side: `{status, reason, setup, hold, setup_truncated, hold_truncated}`, each side at most N rows of `{check_type, engine_check_role, startpoint, endpoint, startpoint_register_net, endpoint_register_net, slack_ns, path_group}` worst-slack-first, unique per endpoint per path group — the same population the violation counts measure, so untruncated the list length equals `setup_violation_count` / `hold_violation_count` (a disagreement is `status: "inconsistent"` with a `reason`, never a silently short list). `*_truncated` is `true` iff more violating endpoints exist than were listed. See "Response: `violating_endpoints`" below. |
| `port_paths` | object \| omitted | Additive field (issue #3042), present only when `constraints.report_ports` is given — on the single-corner response and on every `corners[]` entry. `{"<port>": {"direction", "setup", "hold"}}` in request order; `setup`/`hold` are path records of the `worst_*_path` shape, plus `arrival_ns`, `arrival_edge`, `slew_ns`, `launch_clock` and `launch_clock_edge` (issue #11786). See "Per-port path queries" below. |
| `instance_paths` | object \| omitted | Additive field (issue #5754), present only when `constraints.report_instances` is given — on the single-corner response and on every `corners[]` entry. `{"<instance>": {"into": {"setup", "hold"}, "out_of": {"setup", "hold"}}}` in request order; the four records per instance are path records of the `worst_*_path` shape (`consistent_with_aggregate` always `null`). `into` is the worst path arriving at the instance's input pins; `out_of` is the worst path launching from its output pins. Output size is bounded by `entries × 4` records, never by design size or the instance's pin count. See "Per-instance path queries" below. |
| `selected_paths` | array \| omitted | Additive field (issue #10679), present only when non-empty `constraints.report_paths` is given — on the single-corner response and on every `corners[]` entry. One record per request entry, in request order: `{index, from, through, to, setup, hold}`, the selector keys spelled as requested (`from_port`, `from_edge`, `from_registers`, ... where the entry used them) and `setup`/`hold` path records of the `worst_*_path` shape (`consistent_with_aggregate` always `null`). An entry with `max_paths` (issue #11198) also carries `max_paths` and `worst_paths`, `{status, reason, setup, hold}`, each side up to N rows worst first, every row a `worst_*_path`-shaped record with its own `stages` block. See "Selected path queries" and "Worst-N paths of a selection" below. |
| `derived_input_delays` | array \| omitted | Additive field (issue #10952), present only when an `input_delays` entry names an `after_port` — on the single-corner response and on every `corners[]` entry. One `{port, after_port, delay_ns, clock, min_ns, max_ns}` record per derived entry, in request order, with the `-min`/`-max` delays that corner's session applied (ns), so the values differ where the corners' arrivals do. See "Derived input delays" below. |
| `reg_to_reg` | object \| omitted | Additive field (issue #10955), present only when `constraints.report_reg_to_reg` is `true` — on the single-corner response and on every `corners[]` entry. The shape of `worst_paths_by_group`: `{status, reason, setup, hold}`, each side a list of the same `{check_type, engine_check_role, startpoint, endpoint, startpoint_register_net, endpoint_register_net, slack_ns}` rows sorted worst-slack-first (engine order kept on ties), over the paths that start and end at a register. A hard macro counts when its Liberty has a clocked output arc; a path into a macro with only setup/hold arcs, or into a clock gate, is not reported. `status` is `"ok"` — the query ran, and a side on which it found no path is an empty list — or `"unavailable"` with both lists empty and a `reason`. A path an input port launches or an output port captures is never a row of its own (latch time borrowing aside). See "Register-to-register paths" below. |
| `path_classes` | object \| omitted | Additive field (issue #11747), present only when `constraints.report_path_classes` is `true` -- on the single-corner response and on every `corners[]` entry. `{status, reason, reg_to_reg, input_to_reg, input_to_async, reg_to_output, outside_classes}`; each of the five is `{setup, hold}`, and each side carries `reachable_endpoints` (the four classes only), `timed_endpoints`, `violating_endpoints` and `worst_path` -- the same `{check_type, engine_check_role, startpoint, endpoint, startpoint_register_net, endpoint_register_net, slack_ns}` row as `worst_paths_by_group`, or `null` when the side timed nothing. `outside_classes` is every timed path the four classes do not describe: an input-to-output path, a clock port used as data, or a path into a macro or clock gate that `all_registers` omits. `status` is `"ok"`, `"inconsistent"` with a `reason` when the engine's own figures disagree (the counts are still reported), or `"unavailable"` with a `reason` and every count `null` -- never a zero -- when the query failed or its rows are missing or malformed. A class with no member is zeros under `"ok"`, which is how it differs from a failed query. The classes can overlap; the counts do not sum to `setup_violation_count` / `hold_violation_count`. See "Path classes" below. |
| `false_path_from` | array \| omitted | Additive field (issue #2968), present only when `constraints.false_path_from` is given: the exclusion list that was applied, in request order. On a multi-corner response it is hoisted to the top level (it is the same for every corner), not repeated in `corners[]`. |
| `false_path_edges` | array \| omitted | Additive field (issue #10036), present only when `constraints.false_path_edges` is given: the edge cuts that were applied, `[{port, edge}]` in request order, hoisted like `false_path_from`. |
| `io_delay_reference_pins` | array \| omitted | Additive field (issue #11037), present only when an `input_delays`/`output_delays` entry names a `reference_pin`: which entries used which pin, one `{side, port, clock, reference_pin, object}` per such entry — `input_delays` first, then `output_delays`, each in request order — hoisted to the top level like `false_path_from` (the reference is the same in every corner; each corner's session applies its own clock arrival). Older versions of `klt` reject `reference_pin` as an unknown I/O delay entry key. Use this echo to confirm which reference the session applied. |
| `multicycle_engine_sessions` | integer, omitted without exceptions | Number of OpenROAD timing sessions used for this corner's multicycle analysis. A single-corner report carries it beside `multicycle_paths`; multi-corner reports carry it on each `corners[]` entry. |
| `multicycle_paths` | array \| omitted | Additive field (issue #6921), present only when non-empty `constraints.multicycle_paths` was given — per `corners[]` entry on a multi-corner response (each corner's own sessions measured it), not hoisted. One record per request entry, in request order: `{index, from, through, to, setup, hold, matched_endpoints, setup_slack_ns: {with, without}, hold_slack_ns: {with, without}}`. A port- or edge-qualified entry (issue #10036) echoes its own spelling instead — `from_port` in place of `from`, `to_port` in place of `to`, and `from_edge`/`to_edge` beside the selector they qualify — and is measured on that edge-qualified selection; an unqualified entry's record is unchanged. Slacks are ns, worst of the **selected paths** only, `with` = all entries applied, `without` = one extra session with this entry omitted and every other entry kept (the unambiguous baseline); in a `def` session that reads a SPEF both are measured after `read_spef`, with its parasitics (issue #10097). `matched_endpoints` counts the distinct endpoint pins the with-run timed. An unmeasurable side is `null` plus a `reason` key — never the global WNS and never `0`. See "Multicycle paths" below. |
| `false_paths` | array \| omitted | Additive field (issue #11551), present only when `constraints.false_paths` is given: the cuts that were applied, one `{index, from, through, to}` record per entry in request order with the selector keys spelled as requested (`from_port`, `to_edge`, ... where the entry used them), hoisted to the top level like `false_path_from` (the same in every corner). |
| `path_delays` | array \| omitted | Additive field (issue #11551), present only when non-empty `constraints.path_delays` was given -- on the single-corner response and on every `corners[]` entry (each corner's own session measured it), not hoisted. One record per request entry, in request order: `{index, from, through, to, max, min, ignore_clock_latency, matched_endpoints, setup_slack_ns, hold_slack_ns}` -- the selector keys and bounds as requested (`min` is `null` when omitted), `matched_endpoints` the count of distinct endpoint pins the bound timed, and the worst setup/hold slack (ns) of the **selected paths under the bound**. An unmeasurable side is `null` plus a `reason` key -- never the global WNS and never `0`. See "A bound between two named ends" below. |
| `clock_skew_ns` | number \| null | Worst setup-side clock skew (`report_clock_skew_metric -setup`). The engine computes it from arrivals **propagated** through the clock network in **both** clock modes, so under `clock_mode: "ideal"` no reported slack includes it — read `clock_skew_basis` beside it. In `def` mode the network is the one the loaded DEF contains (its clock tree, plus clock-net RC when a `spef` is given). In `verilog` mode there is no placed tree: the figure comes from the netlist's own clock network, using Liberty cell delays and the annotated SPEF or wire-load estimate, so a gate on one branch of a clock (a clock gate with a large unbuffered fanout, say) reports its cell delay here as skew against the registers wired straight to that clock. `null` when the engine emits no skew metric. `0` is not evidence of a clock tree: a netlist with no register pair reports `0`. |
| `clock_skew_basis` | string \| null | Additive field (issue #11856). How `clock_skew_ns` relates to the slacks beside it. `"propagated_not_in_slacks"` (`clock_mode: "ideal"`, both geometry modes): the figure is a propagated one; the slacks were timed with ideal clocks (zero clock network delay) and do not describe it. `"propagated_in_slacks"` (`clock_mode: "propagated"`, `def` mode only): the slacks were timed with the same propagated arrivals. `null` exactly when `clock_skew_ns` is `null`. Carried by the single-corner response and by each `corners[]` entry; `--format text` appends a note to `clock_skew_ns` in the `"propagated_not_in_slacks"` case. Like every additive field it takes part in `--check --rerun`, so a report committed before the field existed reads `drifted` until regenerated. |
| `estimated_power_mw` | number \| null | From `report_power_metric`, against whatever parasitics (SPEF-annotated or LEF-capacitance-only) this run used. |
| `power_basis` | object | Additive field (issue #3744), present on the single-corner response and on every `corners[]` entry. What `estimated_power_mw` was computed under: `activity_source` (`"engine_default"` — no `constraints.power_activity`, OpenSTA's built-in default applied — `"global"`, `"pins"` when `constraints.power_activity_pins` was given, issue #9590, or `"vcd"` / `"saif"` when `constraints.power_activity_file` was, issue #12032), `activity` / `duty` (the requested global numbers, `null` when not given — never a guessed engine default; always `null` under `"pins"`), and `parasitics` (`"spef_annotated"` when that session read a SPEF, else `"estimate_only"`). Under `"pins"` an additive `pin_overrides` object, `{"count": <number of pins>, "pins": [<requested pin names>, ...]}` in request order, lists the overrides; the key is absent when `constraints.power_activity_pins` was not given. Under `"vcd"` / `"saif"` an additive `activity_file` object names the file and reports the annotation (see [`constraints.power_activity_file`](#switching-activity-from-a-vcd-or-saif-file-constraintspower_activity_file-issue-12032)); it is absent otherwise. |
| `power_breakdown_mw` | object | Additive field (issue #11113), present on the single-corner response and on every `corners[]` entry. What that total consists of, in mW: `{internal, switching, leakage, total, by_group}`. See "Power breakdown" below. |
| `clock_transition` | object | Reports `{"applied": true, "ns": 0.15}` when the primary clock has an explicit transition and `{"applied": false}` otherwise. Present once at the top level in both report shapes. |
| `clock_uncertainty` | object | Additive field (issue #4240), always present at the top level for single- and multi-corner responses. The report gives `{"applied": false}` when `constraints.clock_uncertainty_ns` is omitted, is `null`, or contains only null sides. Any numeric value, including zero, gives `{"applied": true, "setup_ns": <number or null>, "hold_ns": <number or null>, "clocks": [<name>, ...]}`. An omitted or null side is unconstrained and appears as `null`. `clocks` (issue #10934) names every clock the value was applied to, in the order the session creates them: the primary clock, the secondary `constraints.clocks` ports, the virtual clocks and the generated clocks. Before #10934 the block carried no `clocks` and the value reached the primary clock alone. Check it before comparing slack against a spec that assumes clock uncertainty. |
| `timing_derate` | object | Additive field (issue #7014), always present (hoisted to the top level on a `corners` response, never repeated per corner). `{"applied": false}` when `constraints.timing_derate` was omitted or `null`; otherwise `{"applied": true, "early": <number or null>, "late": <number or null>}` — a side the request did not give is `null` (not derated), never copied from the other. Check it before comparing slack against a flow whose SDC applies `set_timing_derate`. |
| `io_constraints` | object | Additive field (issue #11279), always present at the top level of both response shapes (hoisted once on a `corners` response, never repeated per corner). The I/O delays and output loads every analyzed corner applied, under their request names: `input_delay_ns`/`output_delay_ns` are the all-port default delays, `input_delays`/`output_delays` the per-port delay maps (each entry carries only the `min_ns`/`max_ns` bounds, `clock` and `reference_pin` the request gave -- an omitted bound stays absent, never filled from the scalar default; a derived `after_port` entry carries `after_port`/`delay_ns` instead of bounds), and `output_load_pf`/`output_loads` the output load and its per-port overrides. A field the request omitted or gave as an empty map is `null`; an explicit zero is `0.0`. A per-corner bound (issue #11280) is echoed in its map form. Driving cells and input transitions are not part of the block. See "Applied I/O constraints echo" below. |
| `spef_annotation` | object \| null | `null` unless `request.spef` was given. See "Annotation evidence" below for the field shapes — and read it before quoting a SPEF-annotated timing number as a real-parasitics measurement. |
| `sdf` | object \| null | Additive field (issue #2886). `null` unless `request.sdf: true`. Otherwise `{path, scope, content_hash}`: the `{path, scope}` identity of the SDF this corner's session wrote (the same envelope `spef_path` uses — never an absolute host path) plus the `sha256:`-prefixed digest of its bytes, so it can be cited as an input. The file is delivered with a fixed header `DATE` (issue #12499), so the digest does not carry the time of the run. With `request.sdf_time_unit` (issue #8332) it also carries `time_unit` (the delivered file's unit) and `converted_from` (the unit OpenSTA wrote), and `content_hash` is of the converted file; without it those two keys are absent. On a `corners` response the field is not hoisted — one per `corners[]` entry. See "Post-route SDF per corner" below. |
| `electrical_checks` | object | Additive field (issue #3005), in `def` and `verilog` mode (issue #9740; a `verilog` run answered `null` before it). Max-transition, max-capacitance, min-pulse-width and min-period checks from the same OpenSTA session as the timing numbers: using the extracted parasitics with a `spef`, or the session's DEF or netlist wire model otherwise (see `wire_load`). Per `corners[]` entry on a multi-corner response. Each class carries a `limit_census` (issue #11278): how many pins or checks had a limit, how many had none, how many the engine skipped. See "Electrical limit checks" below. |
| `blackboxed_cells` | array | Additive field (issue #5707), always present (hoisted to the top level on a `corners` response). `[{"cell": "<name>"}]` for every `macros[]` entry declared as an untimed black box (`cell` with no `lef`/`lib`, `verilog` mode only); `[]` when none. Numbers in this response exclude those cells' delay and power, and timing paths that start or end at them are absent from the report entirely. See "Untimed black boxes" below. |
| `engine_netlist` | object \| omitted | Additive field (issue #11854), present only when the `verilog` netlist carries instance parameter overrides and OpenSTA therefore read a derived copy (hoisted to the top level on a `corners` response). `{path, scope, content_hash, removed_parameter_overrides}`: the copy's identity and what it leaves out. `verilog_path` and `provenance.input` still name and hash the netlist you supplied. See "Parameter overrides" below. |
| `warnings` | array\<string\> \| omitted | Additive field (issue #12595), at the top level of both response shapes. Present **only** when `engine_version` is `null`, with one entry saying why: `engine version unresolved: …` (no corner session opened with the banner and the probe failed, timed out or printed no version) or, on a `corners[]` response, `engine version mixed: …` (the sessions name more than one build; the entry names each build and its corners). A report that names its engine omits the key; it is never `[]` or `null`. `status` stays `"ok"` and the exit code stays `0`. `--format text` prints each entry as a `warning:` line under `status:`. See [Engine version](#engine-version-engine_version-warnings-issue-12595). |
| `provenance` | object | The shared envelope block (`docs/json-contract.md`). `deck` names the resolved liberty file (`<cell_library>__<corner>`); `pdk` is `find_pdk()`'s resolved triple; `input` is the content hash of `def` (`input.role: "layout"`) — or of `verilog` in netlist mode, where the role is `"netlist"` instead (issue #2027, so a consumer never compares a netlist digest against a layout one). On a `pdk.corners` (list) response this block carries `deck: null` at the top level — see "Multi-corner characterization" below for where the per-corner `deck` block actually lives. Every report also carries `request_sha256`, the digest of the request document (issue #11143) — see [`--check` / `--rerun`](#--check----rerun-issue-5841). |

### Power breakdown (`power_breakdown_mw`, issue #11113)

```json
"power_breakdown_mw": {
  "internal": 0.00439441,
  "switching": 0.0000742122,
  "leakage": 0.0000000149463,
  "total": 0.00446864,
  "by_group": {
    "sequential": { "internal": 0.00429, "switching": 0.0000387, "leakage": 0.00000000844, "total": 0.00433 },
    "combinational": { "internal": 0.000106, "switching": 0.0000355, "leakage": 0.00000000651, "total": 0.000142 },
    "clock": { "internal": 0.0, "switching": 0.0, "leakage": 0.0, "total": 0.0 },
    "macro": { "internal": 0.0, "switching": 0.0, "leakage": 0.0, "total": 0.0 },
    "pad": { "internal": 0.0, "switching": 0.0, "leakage": 0.0, "total": 0.0 }
  }
}
```

- **Unit:** every number is in **mW**, the unit of `estimated_power_mw`.
  `power_basis` applies to all of them.
- **`internal` / `switching` / `leakage` / `total`** are the session's own
  `power__internal__total`, `power__switching__total`,
  `power__leakage__total` and `power__total` metrics, so `total` is the number
  `estimated_power_mw` is rounded from. They are **not** rounded to four
  decimals: a leakage of the order of `1e-8` mW is reported as such, never as
  `0.0`. A term the engine did not emit is `null`, never `0`.
- **`by_group`** is the split `report_power` prints: `sequential`,
  `combinational`, `clock`, `macro` and `pad`, each with the same four terms,
  as OpenSTA classifies each instance. It tells a clock-tree-dominated total
  from a datapath-dominated one. These values carry the three significant
  digits `report_power` prints, so they add up to the terms above only to
  that precision.
- **`by_group` is `null`** when the engine's `report_power -format json`
  output is absent or does not parse. That does not fail the run, and the four
  metric terms are unaffected.
- A report written before this field existed reads `drifted` under
  [`--check --rerun`](#--check----rerun-issue-5841) on `power_breakdown_mw`
  until it is regenerated. A plain `--check` is unaffected.

## Switching activity from a VCD or SAIF file (`constraints.power_activity_file`, issue #12032)

```json
"constraints": {
  "clock_port": "clk",
  "clock_period_ns": 10,
  "power_activity_file": { "path": "sim/gls.vcd", "scope": "tb/dut" }
}
```

`klt sta` reads the file, computes each signal's toggle rate and duty, and
sets them on the design's driver pins before the power report, in every
analyzed corner of `def` and `verilog` mode. Omitted (the default), the
generated script and the response are unchanged.

| Key | Meaning |
|---|---|
| `path` | A VCD or SAIF file, told apart by its content. A relative path is resolved against the request's directory. Uncompressed text only; an `artifact:` URI is not accepted here. |
| `scope` | The scope holding the design under test, `/`-separated (`tb/dut`), as the file declares it. Required. |

The file is read on the host, never by the engine, so it may lie anywhere the
`klt` process can read, including outside the directories a containerized
`openroad` wrapper mounts. Both formats are read in full, in pure Python. There
is no begin/end time window: record only the interval you want analyzed
(`$dumpoff` / `$dumpon` intervals in a VCD are left out of the duration).
VCD parameter snapshots are ignored when measuring the recorded duration
and annotating nets.

### How names are matched

A signal's name is its path below `scope`, joined with `/`, with Verilog escape
backslashes removed on both sides. A design net takes the value of:

1. the signal with the net's own name (`n1`, `u_core/n1` for a flattened
   hierarchy, a top-level port's name), else
2. the signal named after a pin on the net as `instance/PIN` (`u1/Y`), which is
   what a simulator that dumps each cell instance's ports records.

A bus is matched bit by bit (`data[3]`), whether the file declares it as a
vector (`data [7:0]`) or one bit at a time. Signals that match no net (a cell
model's internal variables, for instance) are ignored. So is a signal that is
never `0` or `1`.

### How rates are computed and normalised

For each signal: toggles are changes between `0` and `1` (a pass through
`x`/`z` and back to the same value is not one), and duty is the fraction of the
recorded time spent at `1`. A SAIF's `TC` and `T1` give the same two numbers.

Activity is **per clock cycle of the file, evaluated at the request's clock
period** (each corner's own, under a per-corner `clock_period_ns` map). The
file's period is measured from the signal named `clock_port` at `scope`: in a
VCD the median interval between rising edges, in a SAIF `2 * DURATION / TC`.

- **Periods agree** (VCD: within 0.1 %; SAIF: `TC` within one toggle of the
  expected count): rates are used as recorded.
- **Periods differ:** every rate is multiplied by
  `file period / clock_period_ns`, so a net that toggled once a cycle still
  does, at the request's frequency. `clock_period_mismatch` is `true`.
- **No clock in the file** (a virtual `clock_port`, or the clock was not
  recorded): rates are used as recorded, in toggles per nanosecond of
  simulated time, and both period fields are `null`. Check that the testbench
  ran at the period you are analyzing.

With several clocks, the one ratio measured on `clock_port` scales every net.
That is exact when the other clocks kept their ratio to it in the simulation.
There is no separate period field.

### What keeps another activity

- **Clock-network nets** (the clock port and what clock buffers and inverters
  drive) always take the activity of the clock definition; the engine ignores a
  value set on them. They are counted in `design_nets_clock`, not as annotated.
  A net behind a clock *gate* is annotated from the file.
- **Nets the file does not cover** get no value from it: the engine propagates
  activity to them from their drivers, or applies its built-in default.
  Undriven nets and nets driven only by an `inout` port cannot be annotated.

Compare `design_nets_annotated` with `design_nets_total` before quoting the
power figure.

### Response: `power_basis.activity_file`

```json
"power_basis": {
  "activity_source": "vcd",
  "activity": null,
  "duty": null,
  "parasitics": "estimate_only",
  "activity_file": {
    "path": { "path": "sim/gls.vcd", "scope": "repo" },
    "content_hash": "sha256:...",
    "format": "vcd",
    "dut_scope": "tb/dut",
    "file_clock_period_ns": 10.0,
    "clock_period_mismatch": false,
    "design_nets_annotated": 14,
    "design_nets_total": 15,
    "design_nets_clock": 1
  }
}
```

`path` is the usual `{path, scope}` envelope (`scope` there is `"repo"` or
`"external"`); the DUT scope is `dut_scope`. `design_nets_total` counts every
net of the linked design with at least one pin or port (supply nets have none).
A plain [`--check`](#--check----rerun-issue-5841) re-hashes the file against
`content_hash`.

### Errors

Each is exit 1 and never a power figure:

- the field is not `{path, scope}`, or is combined with
  `constraints.power_activity` or `constraints.power_activity_pins`;
- the file is missing, unreadable or malformed, does not declare `scope` (the
  message lists the scopes it has), or has no `0`/`1` value below it. The
  message names the file;
- a VCD ends inside a `$dumpvars`, `$dumpall`, `$dumpon` or `$dumpoff` block,
  or a SAIF entry's state times (`T0`, `T1`, `TX`, `TZ`, `TB`) add up to more
  than `DURATION`;
- two signals with different activity have the same name once scopes are
  joined with `/` (for example an escaped wire `\u/Y ` and port `Y` of
  instance `u`), or one file signal matches two design nets;
- no design net matched: `openroad sta run failed: [ERROR KLT-ACTIVITY-FILE] …`.

## Inputs from the artifact store (`artifact:` URIs, issue #10185)

A repository that keeps large derived evidence out of git commits a
[`klt artifact`](artifact.md) manifest and leaves the bytes in the store. A
request there cannot name such an input by path: the only path it could give
is wherever someone staged the file by hand. So `def`, `verilog` and `spef`
— the string form, and each `min`/`nom`/`max` value of the object form — also
accept the `uri` of a manifest entry, verbatim, and `klt sta` fetches and
verifies the object before the run:

```sh
klt artifact put build/gcd_route.spef --manifest evidence/artifacts.json
# -> the entry's "uri": "artifact:evidence/<owner>__<repo>/9f/9f86d081…"
git add evidence/artifacts.json     # the manifest is committed, the SPEF is not
```

```json
{
  "def": "gcd.def",
  "pdk": { "cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80" },
  "constraints": { "clock_port": "clk", "clock_period_ns": 1.1 },
  "spef": "artifact:evidence/<owner>__<repo>/9f/9f86d081…"
}
```

That request now runs as committed, on any host that can reach the broker.
There is no flag and no new request field; a map-form `spef` may mix URIs
and paths.

- **A value that starts with `artifact:` is a URI and nothing else.** It is
  never also tried as a file name, however it fails. A file whose own name
  starts with `artifact:` is still reachable as `./artifact:…` or by an
  absolute path.
- **Fetched through the broker, verified before the engine starts.** The
  broker is `$KLT_ARTIFACT_BROKER` ([`artifact.md`](artifact.md#configuration));
  there is no credential. The fetch is the one
  `klt artifact get "artifact:<key>"` makes: the digest comes from the URI's
  key, and the local copy is written only once its recomputed sha256 matches
  that digest and the key the broker answers. No manifest is read, so the
  object's size is not checked, and the object's repo comes from the key as
  described under [`get`](artifact.md#get). A request with no `artifact:`
  value never consults the broker and does not need the variable.
- **The copy lives in the scratch directory**, at
  `.klt/sta/artifact-inputs/<sha256>.def`, `.v` or `.spef` next to the
  request file (`.klt/` is the directory the generated Tcl and metrics
  already go to). It is kept, because the kept `.klt/sta/*.tcl` name their
  inputs by absolute path; it is fetched and verified again on every run,
  never reused from an earlier one; and the bytes reach the engine exactly as
  stored. One object named by several fields is fetched once per run.
- **A stored `def` or `verilog` names the generated files by its digest.**
  Script and SDF names derive from the geometry file's stem, which for a
  fetched copy is the sha256: `sta_<sha256>.tcl`,
  `<sha256>.<corner>.sdf`. The names are the same on every run and every
  host.
- **The report identifies the input by its URI.** `def_path`, `verilog_path`
  and `spef_path` (each `corners[].spef_path` in the object form) are
  `{"path": "artifact:<key>", "scope": "repo"}`, and `--format text` prints
  the URI. The scratch path never appears: an engine warning or error that
  quotes the copy is rewritten to the URI, as a repo path is. This is the
  shape [`klt signoff --artifact-manifest`](signoff.md#citing-stored-evidence---artifact-manifest)
  resolves in a cited envelope's input path, so a `klt sta` report produced
  this way can have its input re-hashed from the store.
- **Hashes are of the bytes the engine read**, as for a path:
  `provenance.input.content_hash` and `spef_content_hash` are `sha256:`
  followed by the digest in the URI's key.

**Failure.** If verified bytes cannot be obtained the run exits `1` with the
standard error envelope and OpenROAD is not started. `error.message` names the
request field and the artifact client's error code:

```text
request.spef.max: cannot use artifact:evidence/<owner>__<repo>/9f/9f86d081… (hash_mismatch): refusing to write 9f86d081…: fetched bytes fail hash mismatch (got sha256 …, … bytes)
```

| Code | Meaning |
| --- | --- |
| `invalid_manifest` | The value is not `artifact:<key>` with a key ending in a 64-digit lowercase hex sha256 (a bare `artifact:` included). Refused as a request error, before the broker is asked and before anything is written. |
| `broker_unconfigured` | `$KLT_ARTIFACT_BROKER` is not set. (`klt sta` has no `--broker` flag; set the variable.) |
| `broker_unreachable` / `broker_rate_limited` | The broker could not be reached, or kept answering HTTP 429 past the client's retries. |
| `broker_refused` | The broker refused the fetch; its own error and message follow, e.g. `not_found` for a key the store does not hold. |
| `hash_mismatch` / `key_mismatch` | The fetched bytes do not hash to the digest in the key, or the broker answered a different key. Nothing is written. |
| `transfer_failed` | The download from the store failed. |
| `write_failed` | The scratch copy could not be written while the object was downloading: a full disk or a file-size limit. The message names the file and the OS reason. |

**`--check`.** Both modes resolve a stored input the same way, so both need
the broker. `--check` alone fetches each object into a temporary directory,
hashes it and removes the directory again; `--check --rerun` is a run, and
keeps its copies in the scratch directory.

**Not covered.** Only these three fields take a URI: `macros[]`
(`lef`/`lib`/…) and `sdc_check` are paths. A request cannot select an entry by
manifest and name — the URI already pins the bytes by digest.

## I/O library timing

Copy the `pdk.io_library` object from the placement request when timing
the routed DEF. Its `name` selects the installed library. Its optional
`lib` maps each core corner to a list of filenames under
`libs.ref/<name>/lib/`. For a corner without an entry, STA tries the exact
`<name>__<corner>.lib` filename. Supply the mapping for pad models with
a separate I/O supply voltage. [Placement request example](place-and-route.md#def-placed-io-pads)

The single-corner response includes `io_library`. A multi-corner response
includes it in each `corners[]` entry. `liberties` lists the loaded I/O
filenames. `missing_liberty_cells` names each instantiated I/O master for
which the timing engine has no Liberty cell in that session, including
physical-only pads. Paths through a listed cell can lack timing coverage.
Text output also names these cells.

`liberty_content_hashes` maps each loaded filename to its `sha256:` digest,
including any `include_file` fragments. [`--check`](#--check----rerun-issue-5841)
reports a changed, added or removed model as
`io_library.liberty_content_hashes[<filename>]`, prefixed with
`corners[<corner>].` in a multi-corner report. If a filename listed in `lib`
is missing, the check fails and names it, as a run does.

## Hard macros (`request.macros`)

An ordinary macro requires `lef`. The synthesis-only `verilog_blackbox`
shortcut (issue #5612) does not supply STA with a physical abstract.
In Verilog mode, STA accepts a `macros[]` entry containing only `cell` to
declare an untimed black box. DEF mode requires a LEF abstract.

Issue #2635 adds an optional `macros` array — the same shared shape `klt
synthesize` and `klt place-and-route` accept, documented once in
`klayout_tools.macros`. Each entry's `lef` is `read_lef`'d alongside the
tech/cell LEF **before** `read_def`/`link_design` — without it, a
macro-bearing DEF/netlist fails to load at all with `[ERROR ORD-2013]
instance <inst> LEF master <cell> not found`, because OpenSTA resolves a
DEF's `COMPONENTS` records (or a netlist's instances) against the already-
loaded masters. This command's own error message appends a hint naming the
`request.macros` entry that would fix an `ORD-2013` failure, rather than
leaving a caller to search the OpenROAD source for what a LEF master is.

The optional `cell` names the netlist module (or DEF component master).
For example, `{"lef": "X.lef", "cell": "Y"}` binds the vendor's `MACRO X`
to `Y`. STA reads a derived LEF from the run directory with the opening
and closing master names changed to `Y`. The vendor file, `FOREIGN`, and
pin names are preserved. Omitting `cell`, giving an explicit
`"cell": null` — the same as omitting it, in all three verbs that take
`macros` — or specifying `"cell": "X"` reads the source LEF directly. A
supplied Liberty must declare the cell under its netlist name.

`macros[].lef` in the report identifies the source. For each derived LEF,
`provenance.derived_macro_lefs[]` records `lef_master`, `cell`, the `filename`
in the STA run directory, and a `sha256:`-prefixed `content_hash`. Its
`{path, scope}` locates the file relative to the request’s repository.
`macros[].lef_content_hash` pins the source LEF's own bytes — see
[Macro input digests](#macro-input-digests-issue-11038) below.

Each entry's optional `lib` (alias `liberty`) — a per-corner liberty map,
exactly as `klt synthesize` takes it — is `read_liberty`'d alongside the
standard-cell library for whichever corner is being analysed, so the
macro's real timing arcs participate in this command's slack/`fmax`/power
numbers instead of the macro being timed as an untimed blackbox (OpenSTA's
own `[WARNING STA-0198] module <cell> not found. Creating black box for
<inst>`, a legitimate choice for a geometry-only run with no macro `lib`
declared at all). A `lib` map with **no entry for the corner actually being
analysed** (and no `"default"` key) is a request error naming the macro,
the corner, and the keys that are available — never a silent fallback to
another corner's timing, which matters most in a `pdk.corners` sweep, where
one corner's macro liberty is the wrong answer for the next.

### Macro input digests (issue #11038)

`provenance.deck.content_hash` pins the standard-cell liberty and
`provenance.input.content_hash` the layout, but the paths above say nothing
about which macro bytes a run read. A flow that edits its copy of a macro
liberty before timing — to add an assumed pin capacitance, say — produced
reports that were identical in provenance for different timing models. Two
additive fields now pin the macro views by content:

```json
"macros": [
  {
    "cell": "sram_8x8",
    "lef": "/abs/pdk/sky130A/libs.ref/sky130_sram_macros/lef/sram_8x8.lef",
    "lib": { "tt_025C_1v80": "/abs/pdk/sky130A/libs.ref/sky130_sram_macros/lib/sram_8x8_tt_025C_1v80.lib" },
    "gds": null,
    "verilog_blackbox": null,
    "lef_content_hash": "sha256:<hex>"
  }
],
"macro_liberties": [
  {
    "cell": "sram_8x8",
    "lib_key": "tt_025C_1v80",
    "path": { "path": null, "scope": "external" },
    "content_hash": "sha256:<hex>"
  }
]
```

- `macros[].lef_content_hash` is the digest of the file `macros[].lef` names
  — the request's own LEF, also when a derived LEF was bound to another
  netlist cell name (whose own digest stays in
  `provenance.derived_macro_lefs[].content_hash`). It is `null` for an
  untimed black box, which declares no LEF; the stub LEF written for one is
  not an input and gets no digest.
- `macro_liberties` names, per analyzed corner, every macro liberty that
  corner's session actually read. `lib_key` is the `macros[].lib` entry the
  liberty came through: the corner's own name, or `default` where the map
  has none — so a report shows that a corner was timed against a
  corner-independent liberty rather than one characterized for it. A `lib`
  entry for a corner the request does not analyze is not read, so it is not
  listed. A macro with no `lib` adds no record; its instance is timed as an
  untimed blackbox, as before. `path` locates the file the way `def_path`
  does; `content_hash` names the bytes, and is authoritative over `path`.

Each digest is taken before the first session reads the file and re-checked
when the last session exits, so a report cannot carry a digest for bytes the
engine did not read: a macro LEF or liberty whose bytes change during the
run fails the run (`macro input 'request.macros[0].lib[...]'
changed during STA`, exit `1`) instead. As for the SPEF, a metadata-only
change that leaves the bytes identical (`touch`, `chmod`, a byte-identical
rewrite) does not fail the run. Under [`--check` / `--rerun`](#--check----rerun-issue-5841)
the two fields are compared by `--rerun` like any other; the cheap check
does not re-hash macro files.

### Untimed black boxes: a macro with no LEF (issue #5707)

In `verilog` mode an entry may carry **only `cell`** — neither `lef` nor
`lib` — to declare that master an explicit, untimed black box:

```json
"macros": [{"cell": "vendor_ip_stub"}]
```

Without it, a netlist instantiating a cell with no physical view fails at
`link_design` with `ORD-2013`. With it, this command writes a pin-less stub
`MACRO` LEF into the run directory and reads it with the other macro LEFs, so
the design links and the instance is carried as an untimed cell (OpenROAD
logs `STA-0201`/`ORD-2011` warnings for it; verified against OpenROAD 26Q3).
**Reported slack, `fmax_mhz` and `estimated_power_mw` exclude the black-boxed
cells' delay and power** — they are numbers for the rest of the design only.
Nets on the black box's pins are not connected to anything in the engine, so
a timing path that starts or ends at the black box is absent from the report
entirely — the reported worst slack is the worst over paths that never touch
the black box, not a worst slack with only the macro's own arcs omitted — and
a cell whose net's only sink was the black box loses that pin capacitance, so
its own delay is optimistic.

The declaration is opt-in on purpose: a forgotten LEF on an ordinary entry is
still a loud request error (and the `ORD-2013` hint now names this form).
Rejected with a request error naming the field: a LEF-less entry in `def` mode
(a DEF carries placed geometry), and a LEF-less entry that also gives `lib`,
`gds` or `verilog_blackbox` (supply the `lef` to use those).

The response lists every black-boxed cell in `blackboxed_cells`
(`[{"cell": "<name>"}]` in request order; always present, `[]` when none;
hoisted to the top level on a `pdk.corners` response). Such an entry echoes in
`macros[]` with `lef: null`.

`gds`/`verilog_blackbox` are accepted (for shape-compatibility with the
other two verbs) but unused by this command — it reads physical/timing
views only, never Verilog or GDS.

See `docs/cli/synthesize.md`'s and `docs/cli/place-and-route.md`'s own
"Hard macros"/"Hard-macro placement" sections for how the other two verbs
consume the same declaration.

## Electrical limit checks (`electrical_checks`, issue #3005)

```json
"electrical_checks": {
  "parasitics_source": "spef",
  "max_transition": {
    "coverage": "checked",
    "limit_source": "liberty",
    "unit": "ns",
    "violation_count": 4,
    "net_count": 2,
    "worst_excess": 0.029,
    "worst_pin": "u1/Y"
  },
  "max_capacitance": { "coverage": "checked", "limit_source": "liberty", "unit": "pF",
    "violation_count": 0, "net_count": 0, "worst_excess": null, "worst_pin": null },
  "min_pulse_width": { "coverage": "checked", "limit_source": "liberty", "unit": "ns",
    "violation_count": 2, "worst_slack_ns": -0.07557, "worst_pin": "ff1/CLK",
    "min_slack_ns": -0.07557, "min_slack_pin": "ff1/CLK" },
  "min_period": { "coverage": "checked", "limit_source": "liberty", "unit": "ns",
    "violation_count": 0, "worst_slack_ns": null, "worst_pin": null,
    "min_slack_ns": 0.375, "min_slack_pin": "ff2/CLK" }
}
```

Each class also carries a `limit_census` object (issue #11278, see "Limit
census" below). On a 22-pin sky130 design with a buffered ideal clock:

```json
"max_transition": {
  "coverage": "checked", "limit_source": "liberty", "unit": "ns",
  "violation_count": 0, "net_count": 0, "worst_excess": null, "worst_pin": null,
  "limit_census": {
    "count_unit": "pins", "population": 22,
    "limited_count": 6, "unlimited_count": 5,
    "unlimited_sample": ["d1", "d2", "q1", "q2", "rst_n"],
    "skipped_count": 11
  }
},
"min_period": {
  "coverage": "checked", "limit_source": "liberty", "unit": "ns",
  "violation_count": 0, "worst_slack_ns": null, "worst_pin": null,
  "min_slack_ns": null, "min_slack_pin": null,
  "limit_census": {
    "count_unit": "pins", "population": 2,
    "limited_count": 0, "unlimited_count": 2,
    "unlimited_sample": ["ff1/CLK", "ff2/CLK"],
    "skipped_count": 0
  }
}
```

- `parasitics_source` — `"spef"` when the request gave a `spef`, `"none"`
  otherwise: LEF/DEF-only parasitics, or a `verilog` session's wire-load
  estimate (issue #9740). Never read `"none"` numbers as extracted-route
  numbers.
- `coverage` — `"checked"` (the report ran; `violation_count: 0` is a real
  zero), `"unsupported"` (OpenSTA rejected the report command, or a marked
  violator row of that class could not be parsed — see "Unreadable rows"
  below), or
  `"not_run"` (the session never reached the check). Counts, `net_count`,
  `worst_excess` and `worst_pin` are `null` unless `coverage` is `"checked"`
  — an absent check can never be read as zero violations.
- `limit_source` — always `"liberty"` today: `klt sta` has no limit-override
  constraints, so the limits are the loaded deck's own per-pin / per-cell
  values (which differ per corner).
- For `max_transition` and `max_capacitance`, `violation_count` counts
  violating pins and `net_count` counts the distinct nets those pins
  sit on. `worst_excess` is `value - limit` (positive) of the worst violator,
  in `unit` (`ns` for transition, `pF` for capacitance); `worst_pin` is where.

- For `min_pulse_width` and `min_period`, `violation_count` counts only
  rows OpenSTA marks `(VIOLATED)`. Two violating pulse-width edges on the
  same pin count twice. The existing `worst_slack_ns` and `worst_pin` give
  the smallest slack among violators and its pin. Both are `null` for a
  passing design or when the violator report is unavailable.

- **Minimum slack across all evaluated checks (issue #12129).** For each of
  these two classes, `min_slack_ns` is the smallest slack OpenSTA reports in
  nanoseconds, and `min_slack_pin` names the corresponding pin. Positive slack
  gives the remaining margin above the Liberty limit, and negative slack
  gives the worst shortfall. A check exactly at its limit reports numeric
  zero. Slack uses the engine's five-decimal report precision.
  Both pulse-width edges participate. Both pin fields omit the edge suffix.
  Skipped checks and pins or edges without a limit contribute no slack.

  The pair comes from the all-check report used for `limit_census` in the
  same corner and request. Both fields are `null` when the engine evaluated
  no checks (`limited_count: 0`) or the margin could not be read. A failed
  or omitted census leaves its counts and the margin `null`. The separate violator
  report determines `coverage`, `violation_count`, `worst_slack_ns` and
  `worst_pin`. Each report can succeed independently. If a readable violator
  has less slack than the all-check minimum, both margin fields are `null`
  because the all-check report missed that shortfall. These two new fields
  are additive in both DEF and netlist mode.

- **Unreadable rows (issue #9589).** When a class is `"unsupported"` because
  some `(VIOLATED)` rows could not be parsed (not because OpenSTA rejected the
  command, or the session ended before the report closed), it additionally
  carries three members, on all four classes:

  | Member | Meaning |
  | --- | --- |
  | `readable_violation_count` | rows that parsed. A floor on the violators, **not** a count: the table was incomplete |
  | `unparsed_row_count` | rows that did not parse |
  | `unparsed_sample` | the first (at most 5) unparsed rows in report order, each stripped and truncated to 200 characters |

  `coverage` stays `"unsupported"` and the counts, `worst_excess` /
  `worst_slack_ns` and `worst_pin` stay `null`: a partial table never reads as
  `"checked"`, and the readable rows are never reported as the count. The
  members are absent from every other state (`checked`, `not_run`, a rejected
  command), so a reader can tell "the report failed to parse" from "no
  violators" without the retained `engine_log`. Additive; no `schema_version`
  bump.

  The engine session prints each captured table one line at a time. On
  OpenROAD `26Q3-1510-g6cb3f2b704`, a single `puts` of a multi-thousand-row
  table spliced bytes between neighbouring rows (102 of 18 000 rows on a
  3 000-violator set, with the same rows clean from `sta::redirect_string`
  itself and from line-at-a-time output), which dropped the whole class on
  large designs.

- **Damaged maximum-limit rows (issue #10054).** `max_transition` and
  `max_capacitance` read a violator row as exactly five whitespace-separated
  columns — `<pin> <limit> <value> <slack> (VIOLATED)` — with a pin that is
  one token (OpenSTA prints bus bits unescaped, as `u0/Y[3]`) and three
  decimal or scientific numbers. Any other row is unreadable: a duplicated
  column (`u_x/_09491_/DE 1.50000 2.47396 -0.97396 -0.97396 (VIOLATED)`), a
  spliced pin fragment, a number with two decimal points, a torn or repeated
  `(VIOLATED)`. Such a row used to be accepted with the surplus columns inside
  `worst_pin`, so a torn table could read as `"checked"` with a false pin.
  When one of these two classes is `"unsupported"` because of unreadable rows,
  it carries the three members above **and** three partial observations, on
  the maximum-limit classes only:

  | Member | Meaning |
  | --- | --- |
  | `observed_marked_row_count` | marked data rows seen: `readable_violation_count + unparsed_row_count`, one per line carrying `(VIOLATED)`; the `KLT_ELECTRICAL_NET` rows are excluded. **Not** a count of violating pins — a damaged line may hold duplicated or spliced fragments, so the true number can be above or below it |
  | `readable_worst_excess` | `value - limit` of the worst **readable** row, in `unit`; `null` when no row is readable |
  | `readable_worst_pin` | the pin of that row; `null` when no row is readable |

  They are observations of a damaged table, not a verdict: the readable worst
  is not necessarily the design's worst violator, which may sit in a row that
  did not parse. `coverage`, `violation_count`, `net_count`, `worst_excess`
  and `worst_pin` stay exactly as for any unreadable class, and the members
  are absent from every other state. For unreadable rows, the two minimum-limit
  classes report only `readable_violation_count`, `unparsed_row_count`, and
  `unparsed_sample` as diagnostics. These additions preserve `schema_version`.

**Limit census (issue #11278).** `coverage: "checked"` with
`violation_count: 0` means the engine found no violator -- not that there
was a limit to violate. A Liberty with no `min_period` (sky130), or one that
declares no `max_transition` at all, gives the same `checked` / `0` as a
clean design. Each class therefore also carries `limit_census`, counted from
the engine's own report of *every* check of that class (`report_check_types
<flag> -max_count <all>`, the same table without `-violators`, listing each
existing check whether it met or violated), so `klt sta` never reads the
Liberty text for this:

| Member | Meaning |
| --- | --- |
| `count_unit` | what is counted for this class: `pins` or `checks` (see below) |
| `population` | every pin or check the class is counted over, before any skip. Always `limited_count + unlimited_count + skipped_count` |
| `limited_count` | members the engine compared against a limit (passing or violating) |
| `unlimited_count` | members with no limit of that class: nothing to compare against |
| `unlimited_sample` | the first (at most 5) unlimited members in report order, each truncated to 200 characters; `[]` when there are none. **Not** `null` unless the census is unknown |
| `skipped_count` | members the engine leaves out of the check altogether (see below); never counted as compared |
| `omitted_reason` | `"disabled_by_request"` only when the request disables the pulse-width census. Absent for a complete or failed census. |

The population and unit are the engine's own, established on OpenROAD
`26Q3-1510-g6cb3f2b704`:

- `max_transition`, `max_capacitance` -- **pins**: every instance pin and
  port of the linked design, `population` equal to the session's pin count.
  `limited_count` is the number of distinct pins in the engine's table. The
  pins of nets in the fanout of an ideal clock are `skipped_count`, because
  OpenSTA leaves them out of both checks (`verilog` mode is always
  ideal-clock, so its clock-tree pins are all here); with a propagated clock
  none are.
- `max_capacitance` alone also skips every pin that is not a driver (instance
  inputs, output ports) and every constant driver (both outputs of a tie
  cell, for one): OpenSTA checks capacitance only on non-constant drivers,
  whatever limit the Liberty declares. On sky130 every instance pin carries a
  `max_transition` and every output pin a `max_capacitance`, so the unlimited
  pins are the ports for `max_transition` and the input ports for
  `max_capacitance`.
- `min_pulse_width` -- **checks**, one per pin and edge: the `low` and the
  `high` edge of every *clock end* a clock reaches, so a flop's `CLK` is two
  checks and `unlimited_sample` reads `lat/GATE (low)`. A clock end is
  OpenSTA's own notion: a pin or port with no enabled wire or combinational
  timing arc out of it. That is each register clock pin, and also any other
  pin a clock stops at -- a flop's `RESET_B` with a clock on the reset net, a
  data input fed by a clock, an output port carrying one. A register clock
  pin no clock reaches (an unclocked register) is skipped twice. A `RESET_B`
  with no clock on it is not in the population.
- `min_period` -- **pins**: the same clock ends, one each, unclocked register
  clock pins skipped.

A census table row that cannot be read in full makes that class's census
unknown (`null`), so a damaged row never turns its pin into an unlimited one.

A class with no limit anywhere reads `limited_count: 0` and
`unlimited_count == population - skipped_count`; a clean design over the
same population reads `limited_count == population - skipped_count` and
`unlimited_count: 0`. The census is read from its own marker block after the
violator table, independently of it: an `"unsupported"` violator table keeps
its census, and a census that could not run or be read (the engine rejected
the command, a count did not add up, the session never reached it) has every
member but `count_unit` `null` -- never `0` -- while `coverage`,
`violation_count`, `worst_excess` / `worst_slack_ns` and `worst_pin` are
exactly what they were. Additive; no `schema_version` bump.

**Skipping the pulse-width census (issue #12641).** On a design with many
clock sinks, listing every pulse-width check can delay the entire JSON
response. Add `"min_pulse_width_census": false` at the top level of the
request and run `klt sta request.json --format json` as usual. This skips
the exhaustive pulse-width report and its population count. Setup, hold,
power, requested SDF output and the other three electrical checks are
unchanged.

In each corner, `electrical_checks.min_pulse_width.limit_census` then has
`count_unit: "checks"`, `omitted_reason: "disabled_by_request"` and `null`
for `population`, all three counts and `unlimited_sample`. Both
`min_slack_ns` and `min_slack_pin` are `null` even if a violation is known.
The independent `-violators` report still supplies `coverage`,
`violation_count`, `worst_slack_ns` and `worst_pin`. Omit the setting or
set it to `true` to obtain the exact census and all-check margin.

**Verilog netlists (issue #9740).** A `verilog` request runs the same four
checks in the same session as its slack numbers, so a driver that exceeds
its Liberty `max_capacitance` is reported here instead of only as an
implausible slack. A SPEF supplies the wire RC. Without a SPEF, the load behind the `max_capacitance` and
`max_transition` numbers is the pin capacitance of each net plus whatever
the session's wire-load model adds. `constraints.wire_load_model` selects
that model and the `wire_load` block records which one is in effect (see
"From-scratch netlist input"); with both settings omitted the pinned build
adds no wire capacitance. `parasitics_source` is `"spef"` when a SPEF was
supplied and `"none"` otherwise. OpenSTA leaves
the pins in the fanout of an ideal clock out of the max-transition and
max-capacitance counts, and `verilog` mode is always ideal-clock, so a
driver the clock feeds directly (a gated or inverted clock net) never
appears in them; those pins are the classes' `limit_census.skipped_count`.

Report only: no pass/fail verdict is derived from these counts. This is
independent of `place-and-route`'s in-flow `max_transition_violation_count`
/ `max_capacitance_violation_count`, which are a global-route *estimate*.

## Selected net measurements: `constraints.report_nets` (issue #11998)

A timing path reports fanout, capacitance and slew only for the pins it goes
through, and `electrical_checks` keeps counts and one worst pin per limit
class. Neither says which branch of a buffered control net has the largest
load or transition. `constraints.report_nets` names the nets to measure:

```json
"constraints": {
  "clock_port": "clk",
  "clock_period_ns": 2.0,
  "report_nets": [{ "net": "ctrl_a" }, { "pin": "u_b/X" }, { "pin": "ctrl" }]
}
```

Each entry is an object with exactly one of:

- `pin`: a **driver** pin, either an instance output (`u_b/X`, `u_sub/b0/X`)
  or a top-level input or inout port.
- `net`: a net of the linked design (`ctrl_a`, `u_sub/local_n`, `y[0]`).

Names are literal, as `get_full_name` spells them: no wildcards or patterns.
One entry is one electrical net. A buffered tree is covered by listing each
branch driver; nothing is traversed through a buffer.

The key is accepted only with `request.verilog`; a `def` request that supplies
it at all, `null` and `[]` included, is a request error. A value that is not a list of such
objects, or repeats one, is a request error naming the field. Omitting it (or
`null`, or in `verilog` mode `[]`) leaves the generated script and the response
unchanged. An older `klt` ignores the key, so a missing `net_electrical` means
nothing was measured.

### Response: `net_electrical`

On the single-corner response and on every `corners[]` entry, one result per
selection, in request order:

```json
{
  "index": 0,
  "selection": { "net": "ctrl_a" },
  "status": "measured",
  "reason": null,
  "driver_pin": "u_a/X",
  "net": "ctrl_a",
  "load_count": 10,
  "capacitance_pf": 0.34999,
  "worst_rise_slew": { "status": "measured", "value_ns": 4.01425, "pin": "load_a0/A" },
  "worst_fall_slew": { "status": "measured", "value_ns": 1.77476, "pin": "load_a0/A" },
  "max_capacitance": {
    "status": "violated", "unit": "pF", "checked_pin_count": 1,
    "violation_count": 1,
    "violators": [{ "pin": "u_a/X", "value": 0.34999, "limit": 0.13002 }],
    "unlimited_pins": [], "skipped_pins": []
  },
  "max_transition": {
    "status": "violated", "unit": "ns", "checked_pin_count": 11,
    "violation_count": 11,
    "violators": [{ "pin": "load_a0/A", "value": 4.01425, "limit": 1.5 }],
    "unlimited_pins": [], "skipped_pins": []
  }
}
```

(`violators` is abbreviated to one row here; the response lists all of them.)

`status` of a result. Every member from `driver_pin` to `max_transition`
except `net` is `null` unless it is `measured`, and `reason` is then set:

| `status` | Meaning |
| --- | --- |
| `measured` | The net was measured. |
| `not_found` | No pin, port or net has exactly this name. |
| `not_a_driver` | The `pin` is an instance input or an output port. |
| `unconnected` | The `pin` is on no net. |
| `no_driver` | The `net` has no driver. |
| `multiple_drivers` | The `net` has more than one driver. Select one by `pin`; `reason` lists them. |
| `unavailable` | The engine's answer for this selection failed or could not be read. |

What the measurements include:

- `load_count`: every instance input pin and every output port on the net,
  plus any other inout pin, excluding the reported driver. `0` is a measured
  zero.
- `capacitance_pf`: the engine's own total for the net at this corner, the
  largest of rise and fall. It is the sum of the pin capacitances (including
  `output_load_pf` / `output_loads` on an output port) and the wire
  capacitance from the annotated parasitics or the session's wire-load model. `null` means it could not be read.
- `worst_rise_slew` / `worst_fall_slew`: the largest slew over every pin on
  the net, driver included, with the pin it was measured on (the first by name
  on a tie). `status` is `measured`, `ideal_clock` (every pin is in an
  ideal clock's fanout, where timing does not use computed slews), `constant`
  (the net never switches) or `unavailable`; `value_ns` and `pin` are `null`
  unless `measured`. An input port with no input transition measures `0.0`.

The two limit checks are the rows of the engine's own design-wide
`report_check_types` tables for the net's pins and ports, so their violators are
the ones a direct OpenSTA report lists.
`max_capacitance` covers the net's driver pins only (OpenSTA has no
capacitance check on a load pin); `max_transition` covers every pin and port
on the net. A pin that was not compared is in exactly one of:

- `unlimited_pins`: the Liberty and constraints give it no limit of this
  class. A sky130 top-level input port has limits only when something such as
  `constraints.driving_cells` gives it one.
- `skipped_pins`: the engine does not check it, `{pin, reason}` with `reason`
  `ideal_clock` or `constant`. OpenSTA compares a constant pin for maximum
  transition and not for maximum capacitance, so `constant` appears under
  `max_capacitance`.

| check `status` | Meaning |
| --- | --- |
| `violated` | At least one pin exceeds its limit; `violators` lists all of them. |
| `met` | Every pin of the check was compared and none exceeds its limit. |
| `partial` | No compared pin exceeds its limit, but `unlimited_pins` or `skipped_pins` is not empty. Not a pass. |
| `not_checked` | No pin was compared. `violation_count` and `violators` are `null`. |
| `unavailable` | The engine's table could not be read. Every member but `unit` is `null`. |

A net driven by the clock is skipped by both checks, because `verilog` mode is
always ideal-clock (see "Limit census"): its result still has `load_count` and
`capacitance_pf`.

## Violation counts: check families (issue #2741)

`setup_violation_count`/`hold_violation_count` are scraped from
`report_check_types ... -violators -format end` (OpenROAD has no metric proc
for a violation *count*), and that command only reports the check types it
is asked for. Before issue #2741 it was asked for `-max_delay`/`-min_delay`
only — which OpenSTA filters to **data** checks — while
`report_worst_slack_metric`/`report_tns_metric` measure every setup-side /
hold-side check. A design whose only failing hold check was an asynchronous
**removal** check (reset port → flop `RESET_B`) therefore reported a
negative `worst_hold_slack_ns` next to `hold_violation_count: 0`.

Each side is now one combined call covering the same population as its
WNS/TNS fields:

| Count | `report_check_types` flags | Path groups it covers |
| --- | --- | --- |
| `setup_violation_count` | `-max_delay -recovery -clock_gating_setup` | data setup (incl. output delays), `asynchronous` recovery, `gated clock` setup |
| `hold_violation_count` | `-min_delay -removal -clock_gating_hold` | data hold, `asynchronous` removal, `gated clock` hold |

Verified against OpenROAD `26Q3-1510-g6cb3f2b704` on a small
`sky130_fd_sc_hd__dfrtp_1` + AND-gated-clock fixture (real captured output in
`tests/fixtures/sta_check_families/`): removal-only, recovery-only,
clock-gating-only, mixed data+async, data-only, clean and unconstrained
scenarios all report a count consistent with their WNS/TNS, and a mixed
failure lists each endpoint once (data `D`, async `RESET_B` and gating-enable
pins are distinct endpoints, so the families never double-count).

**Count unit.** One row per violating *endpoint* per path group, not per
timing path: a flop `D` pin reached by 100 failing paths counts once. An
endpoint constrained by more than one clock can appear once per clock's path
group.

**What to gate on.** `hold_violation_count == 0` and `worst_hold_slack_ns >=
0` now measure the same check population, but they are not
interchangeable numbers: the count is an endpoint tally, WNS/TNS are slack
magnitudes. The report prints slack rounded to two decimals — on the
probe of the same netlist a `-0.0049` ns setup slack is printed as `0.00 (VIOLATED)` and
is counted, because the count keys on OpenSTA's own `(VIOLATED)` verdict,
never on the printed number. An unconstrained design reports the `1e+39`
sentinel WNS with a count of `0` — check `timing_status == "constrained"`
first. The same policy applies to every `corners[]` entry of a
`pdk.corners` response, and to `klt place-and-route`'s nominal-stage and
`spef_sta` counts (one shared Tcl helper).

## Constraint completeness (issue #2780)

`timing_status: "constrained"` means the slack fields are measurements, not
OpenSTA's `1e+39` sentinel. It does **not** mean every path was timed: one
constrained path is enough to make WNS finite while other endpoints have no
constraint and other registers have no clock. `constraint_completeness`
reports those gaps separately, per analyzed corner:

```json
"constraint_completeness": {
  "status": "incomplete",
  "unconstrained_endpoints": {
    "status": "ok", "count": 2, "sample": ["q2", "ff_unclk/D"],
    "truncated": false, "reason": null
  },
  "unclocked_registers": {
    "status": "ok", "count": 1, "sample": ["ff_unclk/CLK"],
    "truncated": false, "reason": null
  },
  "unconstrained_inputs": {
    "status": "ok", "count": 0, "sample": [],
    "truncated": false, "reason": null
  },
  "sample_limit": 20
}
```

That block is real output from OpenROAD `26Q3-1510-g6cb3f2b704` for a design
with one flop clocked by `clk`, one flop clocked from a plain input
(`other_clk`, not a declared clock), and one AND gate. Scalar I/O delays were
set, so every non-clock input has an arrival. The same response reports
`timing_status: "constrained"` and `worst_slack_ns: 1.63849`, so the finite
WNS covers only part of the design.

### What is counted

The two engine checks call OpenSTA's structured `sta::check_timing_cmd`, the
query behind `check_setup`. Each call enables exactly one check, and the
response uses the pin list the engine returns. Warning text is never parsed.
The engine defines what counts:

| Check | Engine flag | An entry is | Counted when |
| --- | --- | --- | --- |
| `unconstrained_endpoints` | `-unconstrained_endpoints` | a timing endpoint: a top-level output port (bare port name, e.g. `q2`) or a timing-check pin such as a register `D` (`inst/pin`, e.g. `ff_unclk/D`) | no clocked arrival meets a required time there. Examples: an output with no output delay, a flop `D` whose only fan-in is an input with no input delay, or anything launched or captured by an unclocked register |
| `unclocked_registers` | `-no_clock` | a register or latch **clock pin** (e.g. `ff_unclk/CLK`), one per sequential cell | no defined clock reaches the pin |
| `unconstrained_inputs` | none — see [below](#inputs-without-an-arrival-issue-11277) | a top-level input port, bit by bit, `inout` ports included | it has no arrival on at least one of its two bounds |

`count` is the engine's full total, less any port carrying a generated clock
(see [below](#output-ports-that-carry-a-generated-clock-issue-10193)).
`sample` holds the first `sample_limit` (20) pin names in engine order.
`truncated` is `true` when `count` is larger than the sample. In the captured
25-flop fixture, `count` is 25 and the sample has 20 pins.

**Roll-up `status`:**

- `"incomplete"`: a check that ran found at least one offending pin.
- `"complete"`: every check ran and every one reported zero.
- `"unknown"`: no gap was found, but at least one check could not run.

If one check finds a gap and another is unavailable, the status is still
`"incomplete"`.

`klt signoff`'s opt-in `require_complete_constraints` evidence key grades a
cited `sta` envelope `unmet` unless every corner's `status` is `"complete"`
([`signoff.md`](signoff.md)).

**Combinational-only designs.** A design with no registers reports
`unclocked_registers.count: 0`. This zero comes from a query that ran, so it
is not unknown. Its outputs are ordinary endpoints. With
`output_delay_ns`/`input_delay_ns` set they are constrained against the
request clock, and the block is `"complete"`. Without those delays the outputs
are unconstrained, so the block is `"incomplete"` and `timing_status` is
`"unconstrained"`.

### Output ports that carry a generated clock (issue #10193)

OpenSTA lists an output port in `unconstrained_endpoints` whenever no output
delay bounds it, and a port that is the target of a generated clock is no
exception: a forwarded `clk_out` that is a wire to its own clock input
appears beside the outputs that really lack a constraint. The only delay
that removes it from the engine's own check is a data-style output delay on
the clock port, which times the clock as data and measures nothing. So
`klt sta` treats every port named as a `generated_clocks[].port` target as a
clock port: the session removes it from `unconstrained_endpoints` before
the count and sample are taken, and names it in `clock_ports` on that
record. On the [forwarded-clock](#forwarded-clock-issue-10193) design, with
`u` an ordinary output left without a delay as the control:

```json
"unconstrained_endpoints": {
  "status": "ok", "count": 1, "sample": ["u"],
  "truncated": false, "reason": null,
  "clock_ports": ["clk_out"]
}
```

`u` stays counted and keeps the roll-up at `"incomplete"`, so the exclusion
cannot hide a missing data constraint; without the declaration the same
design reported `count: 2` with `sample: ["clk_out", "u"]`. `clock_ports`
holds only the ports the engine actually returned, in declaration order,
and is absent when there were none; a check that could not run carries none.
An explicit `output_delays` entry on the clock port is emitted as written.
The scalar `output_delay_ns` still applies to every output port, a
forwarded-clock port included: give a block that forwards its clock
per-port `output_delays` instead.

### Inputs without an arrival (issue #11277)

An input port with no input delay never becomes a timing startpoint: every
path it launches is simply untimed, `port_paths` reads `no_paths` for it, and
neither engine check notices. `-unconstrained_endpoints` fires only when *no*
clocked arrival reaches an endpoint, so a flop `D` that also takes a path
from a delayed startpoint, or a register's async reset pin, stays off that
list. `-no_input_delay` lists a port only when it has no delay on either
bound — a `min_ns`-only entry is not listed — while listing a port whose paths
a `set_false_path -from` cut just as readily as an undelayed one.

So the third record is not an engine check. The session inventories
`[all_inputs]` — bit-level ports, `inout` included — and `klt sta`, which
emitted every `set_input_delay` line of the session, judges each inventoried
port against the request:

- The scalar `input_delay_ns` is the default for every input port **absent**
  from `input_delays`; such a port has both bounds. It is never applied to a
  mapped port.
- A mapped port has exactly the bounds its entry gives — both, `min` only or
  `max` only — whatever declared clock the entry is against: the primary, a
  secondary, a virtual or a generated one. A derived `after_port` entry
  ([below](#derived-input-delays-after_port-issue-10952)) has both.
- Clock ports are never reported: the primary clock port, every
  `clocks[].port` and every `generated_clocks[].port`.
- A port in `false_path_from` has every path cut, and a port with both edges
  in `false_path_edges` has the same cut in two parts; neither is reported.
  One cut edge leaves the other timed, so such a port is still checked.

```json
"unconstrained_inputs": {
  "status": "ok", "count": 2,
  "sample": [{"port": "d_in", "bounds": ["min", "max"]},
             {"port": "rst_n", "bounds": ["min", "max"]}],
  "truncated": false, "reason": null
}
```

That is the issue's own design — `a` → `f0/D`; `f0/Q` and `d_in` through an
AND gate → `f1/D`, with `f1` reset by `rst_n` — with `a` bounded on both
sides, an `output_delay_ns`, and nothing for `d_in` or `rst_n`. Both engine
checks report zero and the slack is finite; the block reads `"incomplete"`
because two inputs have no arrival. Given only `min_ns`, `d_in`'s entry
becomes `{"port": "d_in", "bounds": ["max"]}`; given only `max_ns`,
`["min"]`.

`count` is the full number of input ports that lack an arrival on at least
one bound. `sample` holds the first `sample_limit` (20) of them in engine
order, each `{port, bounds}` with `bounds` the missing one(s) in `min, max`
order, and `truncated` is `true` when the count is larger. Bus bits are
judged one by one, so a `cfg[1]` entry constrains that bit alone while
`cfg[0]` is reported for both bounds.

**A behaviour change to expect.** The record is additive, but the roll-up
counts it: a request whose response used to read
`constraint_completeness.status: "complete"` can now read `"incomplete"` —
an undelayed asynchronous reset, a configuration input no entry names —
while the slack fields and `timing_status` keep their values. `klt signoff`'s
`require_complete_constraints` grades such an envelope `unmet` and carries
`unconstrained_inputs` in the shortfall. Give the port an `input_delays`
entry or a scalar `input_delay_ns`, or cut it with `false_path_from`, to
restore `"complete"`.

### Timing exceptions

For register-to-register setup and hold exceptions, see [Multicycle paths](#multicycle-paths-constraintsmulticycle_paths-issue-6921);
for an absolute bound between two named ends, [A bound between two named ends](#a-bound-between-two-named-ends-path_delays-issue-11551);
for a cut restricted to the paths between two named ends, [A cut restricted to endpoints](#a-cut-restricted-to-endpoints-false_paths-issue-11551).

**Diagnosing an invalid selection.** Every selector-based exception (`multicycle_paths`, `path_delays`,
`false_paths`, `report_paths`) resolves its selectors with the engine against the linked design inside
each corner's session, before any timing is reported, and a rejected one stops the run with exit 1 and
no report. The message names the field, the entry index and the selector key, so the offending entry
is the one to fix:

| Message (after `constraints.<field> rejected: `) | Meaning | Fix |
| --- | --- | --- |
| `constraints.<field>[<i>].from matches no register or pin in the linked design` (a `from_port`/`to_port`: `matches no port`) | The selector resolved to nothing: a misspelt or hierarchical name, or a plain `from`/`to` naming a top-level port | Use `from_port` for a port; check the mapped instance or pin name (`u_sub/reg_0`) |
| `constraints.<field>[<i>].to selects unclocked register 'ff_u' -- <purpose> needs a clocked launch and capture` | The selector reached a register whose clock pin carries no clock | Declare its clock (`clocks`, `generated_clocks`) or name another register |
| `constraints.<field>[<i>].through matches no pin in the linked design` | The `through` selector matched no pin | Name a pin (`u_mux/X`), not an instance |
| `constraints.<field>[<i>] rejected: the selection (...) matches existing objects but no timed path runs through it -- an exception must select at least one timed path` | The objects exist but no timed check runs between them (an unconnected pair, or a port with no input delay) | Put the same selection in `report_paths`: `no_paths` confirms it; time the port (`input_delays`) or select the connected pair |

A request that passes validation but is silently ignored is the other failure to rule out: the
`constraints` object has no unknown-key check, so a misspelt field name (`false_path_to`) is accepted
and does nothing. Confirm each applied exception through its response echo (`false_paths`) or its
records (`path_delays`, `multicycle_paths`). To see what a cut removed, put its selection in
`report_paths` and expect `no_paths`; `constraint_completeness` does not list what a `false_paths` cut
removed (see [A cut restricted to endpoints](#a-cut-restricted-to-endpoints-false_paths-issue-11551)).

The request accepts `constraints.false_path_from` for input-port exclusions. For example,
`"false_path_from": ["cfg_mode", "cfg[3]"]` excludes paths starting at the
scalar input `cfg_mode` or bit 3 of `cfg`, to **every** destination. Each name
must identify one literal input or bidirectional port. The primary clock port
and duplicate names are errors. Each corner applies `set_false_path -from`
after the I/O delays. Omitting the list or passing `[]` emits no cut. The
top-level `false_path_from` echo identifies the selected startpoints. A port
in the list is not reported in `unconstrained_inputs`
([above](#inputs-without-an-arrival-issue-11277)): its paths are cut on
purpose, so a missing arrival there is not a gap. To check whether a cut
removed a timed path, compare the same path query with and without the cut
in the same corner.

Read `constraint_completeness` separately in each corner. In the captured
engine sessions, a path query to the delayed output `y` found one path before
the cut and zero afterward. The output retained its delay and stayed off the
unconstrained list. In the control without I/O delays, both `y` and
`ff_unclk/D` remained in `unconstrained_endpoints` after a cut. Review the
counts and pin samples for both `unconstrained_endpoints` and
`unclocked_registers` to find gaps, even when the reported slack is finite.

#### An input from an external asynchronous domain (`virtual_clocks`, issue #10192)

The first flop of a synchronizer captures a signal whose launch clock never
enters the block. `false_path_from` on that input removes the timed paths but
gives the capture pin no launch clock, so the pin stays in
`unconstrained_endpoints` and `constraint_completeness.status` can never reach
`complete`; `klt signoff`'s `require_complete_constraints` can then never grade
the envelope `met`. A delay against the capturing clock instead times a setup
and a hold check the signal does not have. A virtual clock is the third form:

```json
"constraints": {
  "clock_port": "clk",
  "clock_period_ns": 10.0,
  "virtual_clocks": [{"name": "ext", "period_ns": 83.333}],
  "clock_groups": [["clk"], ["ext"]],
  "input_delay_ns": 0.5,
  "output_delay_ns": 0.1,
  "input_delays": {"d": {"clock": "ext", "min_ns": 0.5, "max_ns": 0.5}},
  "report_ports": ["d"]
}
```

The two cases were compared on OpenROAD `26Q3-1510-g6cb3f2b704`, one corner
(`sky130_fd_sc_hd`, `tt_025C_1v80`), ideal clocks, on this design:

```verilog
module top (clk, d, a, q, q2);
  input clk, d, a;
  output q, q2;
  sky130_fd_sc_hd__dfxtp_1 sync0 (.CLK(clk), .D(d), .Q(s0));
  sky130_fd_sc_hd__dfxtp_1 sync1 (.CLK(clk), .D(s0), .Q(q));
  sky130_fd_sc_hd__dfxtp_1 ff_a (.CLK(clk), .D(a), .Q(q2));
endmodule
```

`d` feeds only `sync0/D`. The scalar delays constrain every other endpoint:
`a` as an input, `q` and `q2` as outputs, `sync1/D` register to register.

| Constraint on `d` | Timed paths from `d` | `unconstrained_endpoints` | `constraint_completeness.status` |
| --- | --- | --- | --- |
| Delay against `ext`, `ext` in its own `clock_groups` group, no cut | None: `port_paths.d` is `no_paths` for setup and for hold | `count` 0 | `complete` |
| Delay against `clk`, plus `false_path_from: ["d"]` | None: `port_paths.d` is `no_paths` for setup and for hold | `count` 1, `sample` `["sync0/D"]` | `incomplete` |

With the virtual clock the launch clock exists, so the engine counts
`sync0/D` as a constrained endpoint, and because `clk` and `ext` are
asynchronous it times no setup or hold check between them, which is the
signal's real relationship to the block. With the false path the delay gives
`sync0/D` an arrival, but the cut removes every timed path to the pin and the
engine lists it again under `-unconstrained_endpoints`, exactly as it does
with no delay at all. `check_setup -verbose -unconstrained_endpoints`, run in
a session built from the generated script, prints the same list.

So a false path is not a constraint, and whether a cut endpoint stays in
`unconstrained_endpoints` depends on the endpoint. The delayed output `y`
above keeps its output delay and stays off the list. A flop data pin whose
only fan-in is a false-pathed input stays on it, even when that input carries
a delay, because nothing timed remains into the pin. That is intended engine
behaviour, not a failed cut.

Both cases report the same remaining numbers here: `worst_slack_ns` 9.39875
at `ff_a/D` and `worst_hold_slack_ns` 0.309586 at `sync1/D`. The choice
changes only what the envelope claims about `d`. The captured sessions are in
`tests/fixtures/sta_virtual_clocks/`.

#### One edge of a port (`false_path_edges`, issue #10036)

A plain cut removes **both** edges of the port. That is wrong for a
clock-as-data sampler: a port that is a clock and also drives register data
pins, captured by a second clock whose edge coincides with one polarity of
the sampled clock. The coincident sample is a functional don't-care of the
design, but its data transition lands in the capture window by construction,
so STA reports a setup or hold violation on it at every corner -- while the
opposite-edge sample is a real check that must stay timed.
`constraints.false_path_edges` cuts one edge only:

```json
"constraints": {
  "false_path_edges": [{"port": "clk_in", "edge": "fall"}]
}
```

emits `set_false_path -fall_from [dict get $klt_ports_by_name clk_in]` after the `false_path_from`
cuts, so the paths `clk_in` launches on its falling edge are excluded and
`find_timing_paths -rise_from [get_ports clk_in]` still returns the
rising-edge checks. Swap the edge for the opposite coincidence. Unlike
`false_path_from`, this form **may name the primary clock port**: cutting
one edge of the clock leaves the other edge's launch and every register
clocked by it timed. Both edges of one port may be listed (one entry each);
that equals a plain `false_path_from` on the port, which remains the shorter
spelling and still refuses the clock port. Existence and direction (input or
`inout`) are verified in-session like `false_path_from`, with
`constraints.false_path_edges rejected: ...` naming the port. The top-level
`false_path_edges` echo lists the applied cuts. The shipped regression is a
sampler whose coincident pair violates hold once the capture clock's hold
uncertainty is applied (`clock_uncertainty_ns`): the edge cut clears the
violation and the opposite-edge setup and hold records keep their uncut
slack.

To retime such a pair instead of cutting it, qualify a `multicycle_paths`
entry by edge: `{"from_port": "clk_in", "from_edge": "fall", "to": "u_samp",
"setup": 2, "hold": 1}`. Only the selected edge's paths get the multiplier;
the opposite edge keeps its single-cycle check.

#### A cut restricted to endpoints (`false_paths`, issue #11551)

`false_path_from` cuts every path a port launches. A reset that is timed for
recovery and removal in one clock domain and argued separately in another
needs only the paths into the other domain's registers cut; the port-wide cut
would also drop the checks that should stay. `constraints.false_paths` names
both ends, with the selector keys of `multicycle_paths`:

```json
"constraints": {
  "clocks": [{"port": "clk_a", "period_ns": 10.0}, {"port": "clk_b", "period_ns": 10.0}],
  "input_delay_ns": 0.2,
  "false_paths": [{"from_port": "rst_n", "to": "r_b*"}]
}
```

emits `set_false_path -from $klt_fp_from(0) -to $klt_fp_to(0)` in every
analyzed corner, over the resolved port object and the clocked registers
`r_b*` -- after the design and its parasitics (derived input delays included)
and before every report and the multicycle measurement.

- **Selectors.** The keys, grammar and in-session resolution are those of
  [Multicycle paths](#multicycle-paths-constraintsmulticycle_paths-issue-6921),
  with one difference: a selector that reaches a register resolves to the
  register's instance alone -- a wildcard such as `r_b*` never also hands the
  engine the registers' own pins. That matters for exceptions:
  `set_max_delay -to <clock pin>` is how OpenSTA bounds a clock network, which
  a register selection must not imply. The clock port may be named as
  `from_port`; the cut is restricted to the selected endpoints.
- **A cut must remove a check.** Before cutting, the session asks the engine
  for one timed path end over the selection, either side; a selection whose
  objects exist but that no timed path runs through is a request error (exit
  1, no report) naming the entry:
  `constraints.false_paths rejected: constraints.false_paths[0] rejected: the
  selection (from_port 'rst_n' to 'ff_x') matches existing objects but no
  timed path runs through it -- an exception must select at least one timed
  path`. The probe runs before the cut because `find_timing_paths` returns
  nothing for a cut path, and after the derived input delays because a port
  whose only delay is derived has no arrival until then. An unresolved
  selector, an unclocked register and a malformed entry are the same request
  errors as for `multicycle_paths`, naming `constraints.false_paths[<i>]`
  (see "Diagnosing an invalid selection" above).
- **What it does not do.** It adds no engine session and no measurement: a
  cut path has no slack. To read what a cut removed, put the same selection in
  `report_paths` (then `no_paths`) and compare with a request without the
  cut. The shipped regression is a shared reset whose recovery and removal
  checks at two destinations are both timed; cutting the input to one of them
  turns that destination's `report_paths` records into `no_paths` and leaves
  the other destination's slack unchanged.
- **`constraint_completeness` does not show this cut.** In the pinned engine,
  a `false_paths` entry leaves `unconstrained_endpoints` as it was even when
  it removes every timed path to a pin, so `status` can read `complete` with
  that pin untimed. A port-wide `false_path_from` differs: it lists the data
  pin whose only fan-in is the cut input (see the table above). A gate on
  completeness therefore does not review these cuts; check them through the
  `false_paths` echo and `report_paths`.
- **Omitted means unchanged.** Without `false_paths` the generated Tcl and
  the response are byte-identical; an older `klt` silently ignores the key,
  so confirm the cut through the top-level `false_paths` echo. `through`-only
  cuts, case analysis and list-valued selectors remain unsupported (#6926).

#### A bound between two named ends (`path_delays`, issue #11551)

A multicycle multiplier is relative to the two clock edges. Between clocks
with no fixed phase the usual requirement is an absolute bound on the path
itself -- the bit-to-bit skew of a multi-bit Gray pointer through a two-flop
synchroniser, or a handshake-qualified data path. `constraints.path_delays`
applies one:

```json
"constraints": {
  "clocks": [{"port": "clk_a", "period_ns": 10.0}, {"port": "clk_b", "period_ns": 10.0}],
  "path_delays": [
    {"from": "p*", "to": "p_s*", "max": 3.0, "min": 0.1, "ignore_clock_latency": true}
  ]
}
```

emits, in every analyzed corner and in both input modes,

```tcl
set_max_delay 3.0 -ignore_clock_latency -from <p registers> -to <p_s registers>
set_min_delay 0.1 -ignore_clock_latency -from <p registers> -to <p_s registers>
```

over the resolved register instances (or ports, with `from_port`/`to_port`),
in the same place in the session as `false_paths`.

- **What the bound means.** On the pinned engine a path end under
  `set_max_delay <d>` has required time `<d>` from the launch less the setup
  margin, so its slack is `<d> - data path - setup`. With
  `ignore_clock_latency: false` the bound runs from the launch clock's ideal
  edge to the capture clock pin: a launch clock latency counts against it and
  a capture clock latency for it. With `true` it is the data path alone
  (launch clock pin to capture data pin), which is what a crossing between
  unrelated clocks wants; under ideal clocks the two agree. `min` bounds the
  hold side the same way (`data path - <min> - hold`); omitting it leaves the
  clock-relative hold check in force. Because the bound is absolute, the
  bounded slack does not move when a clock period does -- a `max` of 3.0 on a
  10 ns crossing reads `unbounded setup slack - 7.0`.
- **The measurement.** Per entry, each corner's `path_delays[]` record
  carries the worst setup and hold slack of the **selected paths under the
  bound** and the `matched_endpoints` count: `find_timing_paths` over the
  identical selection after the bound is applied, in the corner's own session
  (no extra engine session), so the number describes the design with the same
  parasitics as every other number in that corner. A selection with **no
  timed path at all** is the same request error as for `false_paths`, naming
  `constraints.path_delays[<i>]`; an unmeasurable side is `null` and appends
  to the record's `reason` -- never the global WNS and never `0`.
- **Selectors and errors.** As for `false_paths` above (a register resolves to
  its instance alone). A malformed entry, an unknown key (`setup` and `hold`
  included), a non-finite or negative bound and a non-boolean
  `ignore_clock_latency` are rejected before the engine runs:
  `constraints.path_delays[0].max must be a finite non-negative number of
  nanoseconds (got -1.0)`.
- **Omitted means unchanged.** Without `path_delays` the generated Tcl and
  the response are byte-identical. `klt synthesize` and `klt place-and-route`
  do not carry this field; `klt place-and-route` rejects it as an unknown
  constraint.

#### Proposed destination-pin cut

The Arty A7 XDC cuts paths from `uart_rxd` to the D pin of the **first**
UART synchronizer register. It pairs three SPI inputs with their own first
stages in the same way. Other fanout of each input and the path from the
first register to the second still need timing. The XDC selects Vivado
hierarchical names with a regular expression. A mapped OpenSTA design needs
its own pin names. [Arty A7 constraints, lines 47–50](https://github.com/2AMLogic/gf180-parasynth/blob/d3341b315331b6d24a2f08d85855594aebf08ba1/fpga/boards/arty-a7-100.xdc#L47-L50)

The proposed entry pairs a literal source port with a destination pin. In
`{"from_port": "uart_rxd", "to_pin": "u_uart/rx_q[0]/D"}`, the mapped pin
name is illustrative. Issue #11551 shipped this cut as
[`constraints.false_paths`](#a-cut-restricted-to-endpoints-false_paths-issue-11551):
`{"from_port": "uart_rxd", "to": "u_uart/rx_q[0]/D"}` (the pin spelled with
the shared selector grammar, where `*` and `?` are the wildcards and `[` `]`
are literal). What the proposal asked for beyond the cut is still open:

- Match `from_port` by the existing literal input-port rules. Match `to_pin`
  against the full hierarchical name of a register data pin. Use `/` between
  nonempty components. Within a component, ASCII letters, digits, underscores,
  dots and square brackets match literally. The wildcards are `*` for zero or
  more characters and `?` for one. Reject other characters and treat the
  selector as data.
- After linking or loading the mapped design in each corner, resolve both
  selectors before applying the cut. Require exactly one object of each
  specified role. On zero matches, multiple matches or a wrong-role match,
  return a request error identifying the corner, entry index and selector.
- For each entry and corner, report its index, original selectors, match
  counts and resolved names. Probe setup and hold for that source/destination
  pair with and without the entry, keeping all other constraints fixed.
  Identify which checks lost a timed path. If neither had a path before the
  cut, report that the entry matched but excluded no timed path. A failed
  probe leaves the effect unknown. Report the corner's completeness checks
  independently, including any unconstrained endpoints and unclocked registers.

#### Deferred forms

The TorchSynth report identifies four-phase enables as a multicycle timing
requirement. It lists case analysis and wider false paths as missing forms.
[TorchSynth friction report, F5](https://github.com/2AMLogic/gf180-torchsynth/blob/53605e125810dcb6cb5a45cbbd1267dc9674e001/asic/klt-friction.md#f5-klt-sta-cannot-express-exceptions-generated-clocks-or-uncertainty)

- **Fixing a mode value (`set_case_analysis`)** is deferred until a consumer
  names a scenario, a mode pin held at 0 or 1 throughout it, and the timing
  path that stays active while the other branch is inactive.
- **Cutting through an intermediate pin (`set_false_path -through`)** is
  deferred until a consumer identifies the intermediate pin on the path to
  exclude and a path that bypasses it to the same endpoint and must still be timed.

### Unavailable, never zero

A check reports `status: "unavailable"` with `count: null`,
`truncated: null`, `sample: []` and a `reason` in any of these cases:

- The marker block is missing from engine output.
- The engine query raised an error. For example, an OpenSTA build whose
  `check_timing_cmd` has a different argument list. Each check is
  `catch`-wrapped on its own, so one failure does not hide the other result.
- The rows are malformed. This covers a missing or duplicate total, a
  non-integer total, an empty pin name, or a sample size that disagrees with
  the total and the cap.
- The input inventory (issue #11277) is unusable. The engine query failed,
  a port name could not be decoded, a name occurred twice, or the number
  of port rows differed from the inventory's `CHECK` total. The
  record needs both the engine's port list and the request's delays, so
  `unconstrained_inputs` is also `unavailable` in a stream that carries no
  inventory at all — a capture from before the record existed.

A check that did not run never reports `0`. Other lines interleaved in the
block, such as engine warnings, are ignored and never count as identities.

### Relation to the other fields

The block is additive. The slack fields, `timing_status`, the violation
counts and `worst_*_path` keep their existing meaning and values. The query
runs last in each session, after every metric and report. A gate that needs
full coverage should require all three of these:

- `timing_status == "constrained"`
- `constraint_completeness.status == "complete"`
- the slack or violation condition it already checks

On a `pdk.corners` response, each `corners[]` entry carries its own block from
its own session. Nothing is hoisted to the top level.

Fixtures with real engine output for the fully constrained, mixed,
unconstrained, combinational-only, 25-flop (truncated) and false-path cases
are in `tests/fixtures/sta_constraint_completeness/`.

## Liberty model warnings (`liberty_warnings`, issue #7411)

When a Liberty file names a `lu_table_template` the library does not define,
OpenSTA's reader warns and drops the table; the timing group it leaves
behind ends up with no table models and is discarded too:

```
[WARNING STA-1253] <liberty> line N, table_template delay_template_7x7 not found.
[WARNING STA-1311] <liberty> line N, no table models found in timing group.
```

The arc then has no delay model. For a sequential cell's CLK-to-Q group
that removes every register-launched path from the analysis:
`report_checks` returns only input-port-launched paths, `check_timing`
reports the flop-driven output pins as unconstrained endpoints, and the
response still reads `timing_status: "constrained"` with finite slacks.
Until issue #7411 the only indirect tell was
`constraint_completeness.status: "incomplete"` — which a reader had to
know to interpret as *arcs missing* rather than *constraints missing*.

Every response and every `corners[]` entry now carries a
`liberty_warnings` block, always present so the field is a stable
contract:

```json
"liberty_warnings": {
  "count": 2,
  "by_code": { "STA-1253": 1, "STA-1311": 1 },
  "sample": [
    "[WARNING STA-1253] <outside repo> line 4021, table_template delay_template_7x7 not found.",
    "[WARNING STA-1311] <outside repo> line 4021, no table models found in timing group."
  ],
  "sample_limit": 5,
  "truncated": false
}
```

- `count`/`by_code` — the two codes that mean *a model was dropped*,
  nothing else. Unrelated `[WARNING STA-*]` lines (SPEF reader codes,
  units complaints) are not counted. Identical lines are deduplicated.
- `sample` — up to `sample_limit` (5) verbatim lines; the deck is quoted
  by its report identity (`<outside repo>` above), never an absolute host
  path. `truncated` is `true` when `count` exceeds the sample.
- Both stdout and stderr are scanned — OpenROAD builds differ in which
  stream the logger writes to.

On a `pdk.corners` response each `corners[]` entry carries its own block
from its own session (every corner is a fresh session that reads its own
deck), so a warning is attributed to the corner whose Liberty produced
it. `--format text` prints one `liberty_warnings:` summary line plus the
sample next to `constraint_completeness`, and is silent on a clean deck.

This is a warning, not a refusal: a library with one dropped non-critical
group is legitimate, so `status`, `timing_status`, the exit code and the
slack values themselves are unchanged. The warning counts cannot
establish how many register-launched paths were affected — read the block
as "these slacks may omit the paths the discarded groups would have
launched". `klt place-and-route` surfaces the same codes as one
`warnings[]` entry ([`place-and-route.md`](place-and-route.md),
"Measured power delivery").

## Engine version (`engine_version`, `warnings`, issue #12595)

`engine_version` names the OpenROAD build that timed the design, so a caller
can bind a timing result to the engine that produced it. It is resolved in
this order:

1. **The corner sessions' own banners.** OpenROAD prints its splash before the
   first script command runs, so each session's retained
   `openroad-logs/<invocation_id>/stdout.log` (see
   [Retained OpenROAD logs](#retained-openroad-logs)) opens with a line such as
   `OpenROAD 26Q3-1510-g6cb3f2b704`. That line names the build that actually
   ran the session. When the sessions' banners name one build, that build is
   `engine_version` and the probe below is **not launched** — also when some
   sessions of a `corners[]` run printed no banner, and whatever the probe
   would have answered.
2. **The `openroad -version` probe**, only when no session printed a banner.
   It has a fixed 5 s budget, which is not configurable.

The banner comes first because it is evidence from the run itself, and because
the probe can fail where the run succeeds: behind a container wrapper every
invocation pays `docker run` startup, so on a loaded host the probe alone can
exceed its budget while every session, with its own larger one, completes.
A report written before issue #12595 took its version from the probe alone,
so such a run reported `engine_version: null` with nothing saying why.

Only the **first line** of a session's output counts, and it must be exactly
the banner with a real build string (a tag such as `26Q3` or `v2.0`,
optionally followed by `git describe`'s `-<commits>-g<hash>` and `-dirty`),
the rule `klt place-and-route` applies to its stage logs. An `OpenROAD <token>`
line further down a transcript is never taken for the build. Only the corner
sessions are read; the extra sessions a
[`multicycle_paths`](#multicycle-paths-constraintsmulticycle_paths-issue-6921)
request launches are not.

`engine_version` is `null` in two cases, and the top-level `warnings` field
then carries one entry naming which:

| Case | `warnings` entry |
| --- | --- |
| No corner session opened with the banner **and** the probe failed, timed out or printed no version. | `engine version unresolved: engine_version is null because no corner session's output opens with the OpenROAD banner and the openroad -version probe failed, timed out or printed no version; this report does not name the engine build that produced it` |
| `corners[]` only: the sessions' banners name more than one build (the engine changed while the run was in progress, for example a container tag that moved between sessions). No single build is true of the run, and the probe is not launched. | `engine version mixed: engine_version is null because this run's corner sessions name more than one OpenROAD build (<build>: <corner>, <corner>; <build>: <corner>); this report does not name a single engine build` |

In the second entry each build is followed by the corners it timed, in
run order; a map-form `spef` run labels a session
`<corner>,<interconnect corner>`, as `--check` labels its entry, and sessions
that printed no banner are listed under `no banner`. A single-corner response
runs one session, so it can be unresolved but never mixed.

`warnings` is **omitted** from a report that names its engine: the key is
never present as `[]`. Either case is a warning, not a refusal: the analysis
completed, so `status` stays `"ok"`, the exit code stays `0` and every timing
field is unchanged. `--format text` prints each entry as a `warning:` line
directly under `status:`. A caller that requires a named engine can refuse a
report whose `engine_version` is `null`; `warnings` gives the reason.

[`--check --rerun`](#--check----rerun-issue-5841) excludes `engine_version`
from its diff but compares `warnings`. A report committed before the field
existed has no `warnings` key, and neither has a fresh run that names its
engine, so such a report still reads `match`. A `warnings` entry that only
one side carries is reported as drift.

## Multi-corner characterization (`pdk.corners`, issue #1871)

`klt sta`'s own reason to exist ("Why this exists" above) is characterizing
**one fixed piece of geometry** at N corners. Until this field existed, the
scalar `pdk.corner` above meant that characterization required a caller to
hand-roll an *external* loop of N `klt sta` invocations — each one re-reading
the same LEF/DEF and re-parsing a liberty file from scratch, then stitching N
standalone envelopes into its own ad-hoc summary. Worse, a single-corner
response can never itself assert the one invariant the whole exercise depends
on: that all N runs actually characterized the *same* geometry (the same
`provenance.input.content_hash`) — each invocation only ever sees its own run.

`pdk.corners` (a list, mutually exclusive with the scalar `pdk.corner`)
closes that gap natively:

```json
{
  "def": "gcd.def",
  "hdl_toplevel": "gcd",
  "pdk": {
    "cell_library": "sky130_fd_sc_hd",
    "corners": ["ss_100C_1v60", "tt_025C_1v80", "ff_n40C_1v95"]
  },
  "constraints": { "clock_port": "clk", "clock_period_ns": 1.1 }
}
```

```json
{
  "schema_version": 2,
  "engine": "openroad",
  "engine_version": "26Q3-771-g7cfb2105c9",
  "hdl_toplevel": "gcd",
  "status": "ok",
  "def_path": { "path": "flows/gcd/gcd.def", "scope": "repo" },
  "verilog_path": null,
  "geometry_source": "routed",
  "wire_load_model": null,
  "wire_load_mode": null,
  "clock_mode": "ideal",
  "spef_path": null,
  "provenance": {
    "klt_version": "0.2.0",
    "klayout_version": "0.30.10",
    "pdk": { "name": "sky130A", "source": "PDK_ROOT environment variable", "version": "<stamp>" },
    "deck": null,
    "input": { "content_hash": "sha256:<hex>", "role": "layout" }
  },
  "corners": [
    {
      "corner": "ss_100C_1v60",
      "worst_slack_ns": -0.31842,
      "total_negative_slack_ns": -2.41112,
      "worst_hold_slack_ns": 0.02011,
      "total_negative_hold_slack_ns": 0.0,
      "timing_status": "constrained",
      "constraint_completeness": { "status": "complete", "...": "..." },
      "liberty_warnings": { "count": 0, "...": "..." },
      "macro_liberties": [],
      "fmax_mhz": 401.552,
      "setup_violation_count": 5,
      "hold_violation_count": 0,
      "clock_skew_ns": 0.0512,
      "clock_skew_basis": "propagated_not_in_slacks",
      "estimated_power_mw": 13.2,
      "power_breakdown_mw": { "total": 13.2, "...": "..." },
      "spef_annotation": null,
      "deck": { "name": "sky130_fd_sc_hd__ss_100C_1v60", "content_hash": "sha256:<hex>", "released": true, "path": { "path": null, "scope": "external" } }
    },
    { "corner": "tt_025C_1v80", "...": "..." },
    { "corner": "ff_n40C_1v95", "...": "..." }
  ]
}
```

**Fields that cannot vary across corners are hoisted to the top level, once**
— `def_path`/`verilog_path`/`geometry_source`/`wire_load_model`/
`wire_load_mode`/`clock_mode`/`spef_path`/`io_constraints`, plus
`provenance.pdk`/`provenance.input` (the shared-geometry `content_hash`
this whole feature exists to let a caller trust). They are never repeated
inside a `corners[]` entry. The fields that *do* vary per corner — the
resolved liberty deck, (issue #2739) the propagated-clock evidence,
(issue #2780) the constraint-completeness block, (issue #7411) the
liberty-warnings block and (issue #11038) the macro liberties the corner's
session read — move into each `corners[]` entry's own
`deck`/`clock_propagation`/`constraint_completeness`/`liberty_warnings`/
`macro_liberties` fields,
alongside that corner's own
`worst_slack_ns`/`total_negative_slack_ns`/`worst_hold_slack_ns`/
`total_negative_hold_slack_ns`/`timing_status`/`fmax_mhz`/
`setup_violation_count`/`hold_violation_count`/`clock_skew_ns`/
`clock_skew_basis`/`estimated_power_mw`/`power_breakdown_mw`/`spef_annotation`/`sdf` — the exact same per-corner fields
the scalar `pdk.corner` response already reports, one entry per requested
name, in request order. A derived input delay's applied values
(`derived_input_delays`, issue #10952) are per corner too, each following
that corner's own arrival at the output port.

**The single-corner (`pdk.corner`) response is unchanged.** `pdk.corners` is
a purely additive alternative — a request naming the scalar `pdk.corner` (or
omitting both, which still resolves the nominal corner exactly as before)
gets the flat response shape documented above, byte-for-byte; there is no
`schema_version` bump. `corners` only ever appears when the request gave
`pdk.corners`, and the flat `worst_slack_ns`/etc. top-level fields only ever
appear when it did not — a response never carries both shapes at once.

**Verifies the shared-geometry invariant.** `def`/`verilog` is hashed once
before the corner loop and re-hashed once after every corner has run; a
mismatch (the input file changed mid-characterization) is a loud
`PostRouteStaError`, never a silently-inconsistent `corners` array.

**Implementation note.** Each corner in `pdk.corners` runs its own complete,
fresh OpenSTA session (`read_lef` x2, `read_def`/`read_verilog`,
`read_liberty`, `create_clock`, ...) — the exact same per-corner mechanics
the scalar `pdk.corner` path always has, just run N times internally instead
of externally. This is deliberately the pragmatic first implementation:
`klt place-and-route`'s own post-route corner sweep (`pdk.sweep_corners`)
established, via a real OpenROAD session, that OpenSTA's
`report_worst_slack_metric` has no way to scope its result back to one
corner once more than one is loaded into the same session — so a shared,
single-session sweep still needs one engine invocation per corner to recover
distinct per-corner numbers, same as this. A deeper optimization (e.g.
checkpointing the loaded LEF/DEF once via `write_db`/`read_db`, as the
`place-and-route` sweep does over its own already-loaded design, so only the
liberty deck differs per invocation) is tracked as follow-up work, not
required for this field's initial scope — see the issue tracker for the
follow-up.

## Post-route SDF per corner (`sdf`, issue #2886)

`klt place-and-route`'s `post_route_sdf` writes an SDF only at the flow's own
`pdk.corner`; re-running the flow at another corner re-places and re-routes,
so the SDF would describe a different layout. `sdf: true` instead writes one
SDF per analyzed corner from the **same committed DEF + SPEF**, alongside the
timing numbers that corner's session reports:

```json
{
  "def": "gcd.def",
  "spef": "gcd.spef",
  "sdf": true,
  "pdk": { "cell_library": "sky130_fd_sc_hd", "corners": ["ss_100C_1v60", "tt_025C_1v80"] },
  "constraints": { "clock_port": "clk", "clock_period_ns": 1.1 }
}
```

```json
"corners": [
  {
    "corner": "ss_100C_1v60",
    "...": "...",
    "sdf": {
      "path": "flows/gcd/.klt/sta/gcd.ss_100C_1v60.sdf",
      "scope": "repo",
      "content_hash": "sha256:<hex>"
    }
  },
  { "corner": "tt_025C_1v80", "...": "...", "sdf": { "...": "..." } }
]
```

- **One file per corner**, `.klt/sta/<def stem>.<corner>.sdf` next to the
  request file (`DIR/<def stem>.<corner>.sdf` with
  [`--work-dir DIR`](#scratch-directory---work-dir-issue-10184)). A scalar
  `pdk.corner` (or neither field) writes one file and reports `sdf` at the
  top level.
- **Same command and flags as `post_route_sdf`** — one shared helper emits
  `write_sdf -divider . -include_typ <path>` in both verbs, immediately after
  `read_spef` (outside the reader-warning markers, so writer diagnostics are
  never counted as SPEF reader warnings) and before every report command
  (`sdf_preset_clear_arcs` moves it: see "Set/reset arcs in the SDF"). See
  [`place-and-route.md` "SDF export"](place-and-route.md#sdf-export-post_route_sdf-issue-1002)
  for why each flag is there, and its
  [SDF `min:typ:max` members](place-and-route.md#sdf-mintypmax-members-issue-11545)
  for what each member of a triplet is (`typ` is the mean of `min` and `max`,
  never a Liberty column) — the same writer and the same rules in both verbs.
  The file's consumer is
  [`klt functional-verification`](functional-verification.md)'s `options.sdf`.
- **Requires `spef`, `def` mode only** — for parity with `post_route_sdf`
  requiring `post_route_spef`: an SDF written without the routed parasitics
  would look like a post-route delay file while carrying none of the routed
  interconnect, and a `verilog`-mode request has no routed geometry at all.
- **A missing or empty file is an error** (exit 1), never a reported path.
  Any earlier file at the same path is removed before the session runs, so a
  re-run overwrites cleanly and a stale file can never be reported as this
  run's output.
- **The delivered header carries a fixed `DATE`, not the time of the run
  (issue #12499).** OpenSTA's `write_sdf` stamps the wall clock into the file
  it writes, for example `(DATE "Fri Jan  1 13:58:51 2027")`. When the session
  ends, klt replaces that value with `(DATE "Thu Jan 01 00:00:00 1970")`, the
  value `klt extract --spef` gives `*DATE`. It does so before any
  `sdf_time_unit` rewrite and before the file is hashed, in this verb and in
  `klt place-and-route`'s `post_route_sdf` alike.
  - **Only the quoted value changes.** Names, formatting, delays, timing
    checks and line endings keep their bytes. A file with no header `DATE`
    clause is delivered as written: none is added. A `DATE` inside a comment,
    a quoted string or a `CELL` is not the header clause and is left alone.
  - **`content_hash` is the digest of the delivered file**, the one on disk
    when the run returns, so it still identifies the exact bytes a consumer
    reads. Two runs whose engine output differs only in that timestamp now
    deliver byte-identical files with equal `content_hash`; a changed delay
    changes both. The engine's own timestamp is not kept.
  - **A file exported before this change** keeps the engine's date and the
    digest reported with it. Rewriting the date by hand afterwards makes the
    file disagree with its report; re-export it instead.
  - **`--check --rerun` still does not compare this digest** — see
    [`--check` / `--rerun`](#--check----rerun-issue-5841).
- **The file is in the Liberty `time_unit`** unless `sdf_time_unit` asks
  otherwise — see [below](#explicit-sdf-time-unit-sdf_time_unit-issue-8332).
- **Set/reset arcs are written as zero** unless `sdf_preset_clear_arcs` asks
  otherwise — see the next section.

## Set/reset arcs in the SDF (`sdf_preset_clear_arcs`, issue #12089)

OpenSTA disables a flip-flop's asynchronous preset/clear arcs by default, so
`write_sdf` writes them as zero even though the Liberty file characterises
them:

```
(IOPATH RESET_B Q () (0.000:0.000:0.000))
```

A gate-level run annotated from that file applies **no set/reset delay**, and
`klt functional-verification` still reports `annotated: true`. This covers
`RESET_B`/`SET_B` on sky130 and `RN`/`SETN` on gf180mcu.

`"sdf_preset_clear_arcs": true` here, or
`"post_route_sdf_preset_clear_arcs": true` on `klt place-and-route` (with
`post_route_sdf: true`), writes the characterised values:

```
(IOPATH RESET_B Q () (0.150:0.150:0.150))
```

- **Timing results do not change.** Enabling the arcs also adds paths through
  them (`reset port -> RESET_B -> Q -> ...`), which can become the worst setup
  path. So the arcs are enabled for the export only: the session runs every
  report first, then sets OpenSTA's `sta_preset_clear_arcs_enabled`, writes
  the SDF, and clears it again. `worst_slack_ns`, TNS, violation counts, fmax
  and the path records are those of a run without the field.
- **Other values in the SDF can move by a few ps.** With the arcs enabled, the
  set/reset arcs' output slew also takes part in the flop output's slew, which
  downstream delays and checks see.
- **Recovery and removal checks** are unaffected, in the report and the SDF.
- Conditional entries are written non-zero too. Icarus applies the
  unconditional `IOPATH`, not its `COND` variants
  ([`functional-verification.md`](functional-verification.md)).

Measured on 2026-12-29 with OpenROAD `26Q3-1510-g6cb3f2b704` and Icarus
Verilog 13.0, taking each SDF through `klt functional-verification`:

| Flow and cells | Simulated set/reset-to-`Q` delay without the field | with it |
|---|---|---|
| `klt sta`, two `sky130_fd_sc_hd__dfrtp_1` | 0.000 ns (`RESET_B`) | 0.150 ns |
| `klt place-and-route`, gf180mcu 9-track `dffrnq_1` | 0.000 ns (`RN`) | 0.264 ns |
| `klt place-and-route`, gf180mcu 9-track `dffsnq_1` | 0.000 ns (`SETN`) | 0.514 ns |

The sky130 STA half is a `live_openroad` test in
`tests/test_sdf_preset_clear_arcs.py`.

## Explicit SDF time unit (`sdf_time_unit`, issue #8332)

OpenSTA's `write_sdf` has no time-unit option: the file's `TIMESCALE` is the
Liberty `time_unit`. `set_cmd_units -time` does not change it — measured on
OpenROAD `26Q3-1510-g6cb3f2b704` over a routed ASAP7 design, command units
`ns`, `ps` and `us` wrote byte-identical `(TIMESCALE 1ps)` files apart from
`DATE`. On a PDK whose Liberty is in ps and whose Verilog cell models are
`` `timescale 1ns/... `` — the public ASAP7 library is exactly that, Liberty
`time_unit : "1ps"`, models `` `timescale 1ns/10ps `` — the default export
of both this verb (`sdf`) and `klt place-and-route` (`post_route_sdf`) is
therefore **refused** by
[`klt functional-verification`](functional-verification.md)'s `options.sdf`
(issue #7983, exit 1 before the build), because Icarus would apply every
delay 1000x too large.

Ask for the models' unit instead, `"sdf_time_unit": "1ns"` here or
`"post_route_sdf_time_unit": "1ns"` on `klt place-and-route` (with
`post_route_sdf: true`). After OpenSTA writes the file, klt rewrites it:

- **Exact.** Every time value is a decimal string whose decimal point moves
  by the power of ten between the file's own `TIMESCALE` and the requested
  unit (Python `Decimal`, never `float`): `4.418` ps becomes `0.004418` ns,
  `-8.427` becomes `-0.008427`, `0.000` becomes `0.000000`. Nothing is
  rounded, so OpenSTA's own resolution (three decimals in the Liberty unit)
  is preserved; moving every value back reproduces the original file.
- **Only time values change.** The `TIMESCALE` header and the numbers inside
  delay value lists (`IOPATH`, `INTERCONNECT`, `PORT`, `DEVICE`, plain or
  `COND`/`CONDELSE`-wrapped, under `ABSOLUTE` or `INCREMENT`, including
  `RETAIN` and pulse-limit pairs) and timing-check limits (`SETUP`, `HOLD`,
  `SETUPHOLD`, `RECOVERY`, `REMOVAL`, `RECREM`, `SKEW`, `WIDTH`, `PERIOD`,
  `NOCHANGE`, signed values included). Every member of a `(min:typ:max)`
  triplet scales; empty members and `()` stay empty. Names, bus indices,
  quoted strings, `COND` expressions and the other header clauses
  (`VOLTAGE`, `PROCESS`, `TEMPERATURE`, `DATE`, ...) keep their bytes.
- **Fails closed.** A clause the rewrite does not know to be time-free or how
  to scale — `PATHPULSE`, `PATHPULSEPERCENT`, `TIMINGENV`, `LABEL`, an
  unknown timing check or header, a bare number, a missing or unreadable
  `TIMESCALE` — is an error (exit 1) naming the construct and its line, and
  the unconverted file is removed rather than delivered.
- **Reported.** `sdf.time_unit` and `sdf.converted_from` here,
  `spef_sta.sdf_time_unit` / `sdf_converted_from` / `sdf_content_hash` on
  `klt place-and-route`; each hash is of the delivered (converted) bytes.
- **Default unchanged.** Omitted, both producers write and report exactly
  what they did before, and `klt functional-verification` keeps its
  refusal and diagnostic for a mismatched file.

**Precision in simulation is the simulator's, not the conversion's.** Icarus
rounds each applied delay to the precision of the module it lands in — 10 ps
on a `1ns/10ps` ASAP7 model. Measured on the two-inverter ASAP7 route of
`tests/test_sdf_time_unit_asap7_live.py` (OpenROAD `26Q3-2056-g41a28926b9`,
Icarus 13.0), a timed bench saw the input-to-output edge at **0.080 ns**
with a 0.02 pF output load and **0.790 ns** with 0.2 pF, using the converted
`klt sta` SDF; without an SDF it saw 0.000 ns, and with only the header
changed to `1ns` (values still in ps) 59.03 ns and 642.04 ns. A 3.7 ps
falling arc in the same path rounds to zero at that precision, so judge
timing on delays well above the model precision. Timing checks are not
applied by Icarus, so their limits are verified by exact text comparison
(`tests/test_sdf_time_unit.py`).

## Liberty × interconnect matrix (map-form `spef`, issue #3228)

To characterize several SPEFs against the Liberty corners of one DEF or linked
Verilog netlist, give `spef` as an object. For example, this request analyzes
two interconnect corners for each of two Liberty corners.

```json
{
  "def": "gcd.def",
  "pdk": { "cell_library": "sky130_fd_sc_hd", "corners": ["ss_100C_1v60", "tt_025C_1v80"] },
  "constraints": { "clock_port": "clk", "clock_period_ns": 1.1 },
  "spef": { "min": "gcd_min.spef", "max": "gcd_max.spef" }
}
```

- **Always `corners[]`.** One entry per requested liberty corner × supplied
  interconnect key, each its own fresh OpenSTA session over the same design. The
  liberty axis is `pdk.corners` in request order, or the single scalar
  `pdk.corner` (or the nominal corner when neither is given). The interconnect
  axis is always canonical `min`, `nom`, `max` order regardless of the order
  of the keys in the request. Pairs are liberty-major: for the request above,
  `(ss, min), (ss, max), (tt, min), (tt, max)`. A single key yields one entry
  per liberty corner.
- **Entry shape.** Each entry keeps its existing `corner` field (the liberty
  corner) and adds `interconnect_corner` (`"min"` \| `"nom"` \| `"max"`) and
  its own `spef_path` (`{path, scope}` envelope) and `spef_content_hash`, alongside the usual timing
  fields and its own `spef_annotation` evidence block (so a SPEF that
  annotated nothing shows up on its own entry).
- **Top level.** `spef_path` is `null` in map form — each entry carries its
  own. There is **no** top-level worst-result aggregate; reduce `corners[]`.
  `provenance.input` is shared, and the before/after input-hash invariant of
  `pdk.corners` applies to the whole matrix.
- **Artifacts.** Generated scripts are named
  `.klt/sta/sta_<input stem>__<corner>__<interconnect>.tcl` (`<corner>` is `nominal`
  when no corner was requested).
- **Provenance caveat.** `min`/`nom`/`max` are the *caller's* labels for the
  SPEFs they supplied. `klt sta` does not verify that a "max" SPEF was
  extracted at a max-RC PDK corner; it proves only which file was read for
  each entry.

The string form of `spef` (and omitting it) is unchanged.

## Annotation evidence (`spef_annotation`)

**Name-mapped SPEFs (issue #3742).** A SPEF written with a `*NAME_MAP` (e.g.
OpenROAD's `write_spef`, which declares `*D_NET *12 <cap>`) is resolved
through the map before its net names are compared with the design: `*<n>`
indices are replaced by the mapped names, backslash escapes are removed, and a
header `*DIVIDER` other than `/` is translated to the `/` OpenSTA uses. Before
this, such a file reported `design_nets_annotated: 0` because the `*12` indices
matched no design net. `design_nets_annotated` is this name correlation, not
OpenSTA's own annotation count; `annotation_complete` rules are unchanged.

A caller-supplied `spef` has the same name-mismatch risk `klt
place-and-route`'s own `post_route_spef` in-flow pass documents: a SPEF
written by a different tool (or a different net-naming convention) can
declare net names that do not exist in the linked OpenSTA design, in which
case `read_spef` silently annotates nothing for those nets while
`worst_slack_ns`/etc. still report a number that looks like a real
measurement.

**What a `klt extract --spef` SPEF models (issue #3257).** By default it is
lumped capacitance per net with no wire resistance between DEF-level pins
(zero-ohm legs), so `read_spef` adds wire load but not pin-to-pin wire delay.
Build it with `--def-net-connections`, `--def-pins` **and** `--def-net-names`
(on a FinFET deck such as `asap7`, where `klt extract` refuses `--def-pins` by
name, pass `--pins <A,B,...>` with the routed DEF `PINS` section's names in its
place; `--def-net-names` and `--def-net-connections` are accepted there as
they are, see `docs/cli/extract.md`, "ASAP7 FinFET extraction"); without
`--def-net-connections` the SPEF carries no instance `*CONN`, so `read_spef`
attaches nothing to any pin and `delay_changed` is `false`; without the
declared pins, whether OpenSTA attaches the nets at all is
layout-dependent, not a guaranteed "nothing annotates" (the #3560 `gcd` run
annotated 537 / 537 and still reported `delay_changed: true`), and without
`--def-net-names` the extracted names are `$N` so almost nothing correlates
(52 / 537 `gcd` nets annotated).
See `docs/cli/extract.md`, "SPEF export" ("Pair it with `--def-pins`" for
what a `--def-pins`-omitted negative control can stably assert).

`klt sta` answers that with **four independent pieces of evidence**, three
of which gate `annotation_complete`. One of them — the name-correlation
pair — is the two-directional check `place-and-route`'s in-flow pass also
runs; the other three (issue #1624) are measured *around and after*
`read_spef`, because name correlation alone cannot see whether `read_spef`
accepted anything:

```json
"spef_annotation": {
  "nets_annotated": 537,
  "nets_total": 1356,
  "design_nets_annotated": 537,
  "design_nets_total": 537,
  "design_nets_exempt": 0,
  "design_nets_missing_sample": [],
  "reader_warning_count": 0,
  "reader_warning_sample": [],
  "unannotated_driver_count": 0,
  "partially_unannotated_driver_count": 4,
  "floating_driver_count": 0,
  "floating_driver_sample": [],
  "loadless_input_driver_count": 0,
  "loadless_input_driver_sample": [],
  "unannotated_driver_sample": [],
  "partially_unannotated_driver_sample": ["u3/Y"],
  "delay_changed": true,
  "annotation_complete": true,
  "annotation_warning": null
}
```

### 1. Name correlation (before `read_spef`)

- `nets_annotated`/`nets_total` — SPEF-side: how many of the SPEF's own
  declared net names exist in the linked design. Flat extraction also emits
  intra-standard-cell nodes the gate-level design never has, so this ratio
  is expected to sit below 1 even on a perfectly-correlated run.
- `design_nets_annotated`/`design_nets_total` — design-side **name-match
  count**: how many eligible linked nets are named by the SPEF. A linked net
  is **exempt** — excluded from both counts and the missing-net sample, even
  if it appears in the SPEF — when it has no interconnect a SPEF could or
  should describe (issues #6970, #7367, #11618):
  - an internal net with no pins or just one instance output, and no port —
    a physical terminal count from OpenDB confirms a zero-pin net is empty;
  - a **supply net**, by the linked design's own type: OpenDB marks the net
    `POWER` or `GROUND` from the DEF `+ USE` of a `NETS` or `SPECIALNETS`
    entry. STA never times it, so an omitted one is not a coverage
    shortfall. A *signal* net that merely carries a supply-like name (`VDD`
    with `USE SIGNAL`) is ordinary and still counts;
  - a **loadless input**: a single top-level input port on a net with no
    instance terminal and no other port. The port is the net's only driver
    and there is no load for a SPEF to describe. The same input once it
    drives an instance load, or once it has a second port (an input-to-output
    feedthrough), is uncovered signal interconnect and must fail.
  Any other port or sink, and any net whose connectivity, direction or
  supply type OpenSTA cannot establish, keeps the net in the comparison.
  `place-and-route`'s in-flow `spef_sta` report applies the same exemptions.
  The pair is not evidence that parasitics were applied to the timing; the
  machine-checkable signal for that is `annotation_complete` (below).
- `design_nets_exempt` — how many linked nets those exemptions dropped from
  the pair, so the raw design-side count stays derivable as
  `design_nets_total + design_nets_exempt`. `null` when the run never
  reported it.
- `design_nets_missing_sample` — a capped sample (at most 20) of the
  design's own net names (`get_full_name`'s spelling — never SPEF's
  backslash-escaped one) that did **not** correlate against the SPEF's
  declared name set — actual coverage shortfalls only; exempt nets never
  appear here. Always `[]` when the design-side pair is equal; a
  diagnostic aid for spotting *why* annotation is incomplete (e.g. a
  systematic naming-convention mismatch) without a separate DEF/SPEF
  cross-check. Not exhaustive on a design with more than 20 uncorrelated
  nets — a non-empty list here is a symptom to investigate, not a full
  accounting. For every name, see "Complete lists" below.

**This pair alone is not proof of annotation, and is a name-match count
only.** Read `annotation_complete` (the four-check verdict below) instead; it
is what `klt signoff`'s opt-in `require_annotation_complete` evidence key
gates on ([`signoff.md`](signoff.md)). The pair is measured *before*
`read_spef`: the linked design is enumerated once per corner with
`get_nets -quiet *`, and every name — SPEF-side and design-side alike — is
matched exactly against each net's `get_full_name`. That is one OpenSTA
query per corner however many names the SPEF declares. Before issue #11351
each SPEF name was its own `get_nets` pattern search over the whole linked
design, and a caller reported a 108 MB, 80,000-net SPEF on a 660,000-instance
DEF whose first corner never reached `read_spef` within 1,700 s. The check
is still a different name resolver than the SPEF reader's own. It answers
"does the SPEF name the nets this design has", not "did `read_spef` accept
them". The three checks below answer the latter.

### 2. Reader warnings (during `read_spef`)

- `reader_warning_count` — how many records OpenSTA's SPEF reader parsed and
  then **discarded** because it could not resolve the name against the
  linked design (`STA-1650` `net <name> not found.`, `STA-1648` `instance
  <name>:<pin> not found.`). Any non-zero value forces
  `annotation_complete: false`. The warning also counts distinct net names
  reported by `STA-1650` across the entire run for this corner. Repeated
  references to one net count once. Instance warnings still contribute to
  the record count. The `design_nets_annotated` count measures pre-reader
  name matches, so it can include nets whose parasitics the reader discarded.
- `reader_warning_sample` — up to 5 of those warning lines verbatim, so the
  offending name spelling is visible without re-running by hand. The one
  exception (issue #2879): where a line quotes one of this run's three
  resolved input files (DEF, Verilog, SPEF) by its absolute path, that path
  is replaced with the input's report identity — its repo-relative path, or
  `<outside repo>` — so committed evidence does not embed the producing
  checkout's root. Nothing else in the line is rewritten; any other
  absolute-looking text stays exactly as OpenSTA printed it. The same
  bounded replacement applies to an engine error's `error.message`.

### 3. Delay fingerprint (before vs. after `read_spef`)

- `delay_changed` — the identical `report_checks -path_delay min_max -digits
  6 -unconstrained` report is taken immediately before and immediately after
  `read_spef` and compared. `true` means the parasitics reached the delay
  calculator.
  `false` means every reported path is byte-identical to the *unannotated*
  run — whatever the other counters say, these are not real-parasitics
  numbers, and `annotation_complete` is forced to `false`. `null` means
  unknown (an OpenROAD build that emitted no fingerprint, or a design
  `report_checks` finds no path in) and never gates.

### 4. Post-`read_spef` accounting

- `unannotated_driver_count` — `report_parasitic_annotation`'s own count of
  driver pins OpenSTA holds *no* parasitics for after `read_spef`. This is
  OpenSTA's raw count and includes the floating no-net drivers and the
  loadless input ports (below); the count **less** `floating_driver_count`
  and `loadless_input_driver_count` forces `annotation_complete: false`.
  `null` when the running OpenSTA build
  has no `report_parasitic_annotation` (the call is `catch`-guarded and the
  field degrades to `null` rather than failing the run).
- `partially_unannotated_driver_count` — the companion "partially
  unannotated" count. **Reported but deliberately not gating**: a complete,
  correctly-read SPEF routinely reports a non-zero partial count (load pins
  with no distinct RC node of their own), so gating on it would fail honest
  runs.
- `floating_driver_count` / `floating_driver_sample` (issue #3662) — how many
  of the unannotated drivers sit on **no net at all** or on a **driver-only
  dangling net** (no other pin, no top-level port) — e.g. the outputs of CTS
  dummy-load cells: `clkloadN/Z` (issue #3669) — with a capped sample (at most 20) of their
  pin names. They carry no load and are on no timed path, so they are
  **excluded from the completeness predicate**; a strict gate can thereby tell
  "floating, untimed" from "timed driver missing parasitics". `null` when the
  OpenSTA build cannot list the offending pins
  (`report_parasitic_annotation -report_unannotated`), in which case the raw
  `unannotated_driver_count` keeps gating.
  Format verified against real OpenSTA 26Q3-1510-g6cb3f2b704 (issue #3664): one
  pin per line after each `Found N ... drivers.` line; on a routed gf180mcu
  design the floating set was exactly its 7 `clkload` cells and
  `annotation_complete` was `true`.
- `loadless_input_driver_count` / `loadless_input_driver_sample` (issue
  #11618) — how many of the unannotated drivers are **loadless input
  ports**: a top-level input port whose net has no instance terminal and no
  other port, with a capped sample of the port names. OpenSTA counts such a
  port as a driver with no parasitics (a one-flop design with an otherwise
  unconnected input reports `Found 1 unannotated drivers.` naming the port),
  but the net has no load for a SPEF to describe, so the port is excluded
  from the completeness predicate on the same footing as a floating driver.
  The raw `unannotated_driver_count` still shows it. `null` under the same
  conditions as the floating pair.
- `unannotated_driver_sample` — capped sample (at most 20) of the unannotated
  drivers that gate, after applying the proven floating and loadless-input
  exemptions. `null` when pins cannot be listed.
- `unannotated_driver_detail` (issue #3668) — one `{pin, net_status, net}`
  entry per pin in `unannotated_driver_sample`. When OpenSTA counts one
  instance pin on the driver's net, `net_status` is `single_pin_net` and
  `net` names the net. With two or more instance pins, `net_status` is
  `net_with_other_pins` and `net` is `null`. Top-level ports and pins with
  missing measurements have `null` for both fields. Pin names are matched
  with escape backslashes ignored. If that spelling can refer to multiple
  drivers, including two top-level ports, every listed row with that name
  still gates and its connectivity is unknown.
  A `single_pin_net` driver still gates, because its net may reach a timed
  port. The whole field is `null` when pins cannot be listed.
  Measured on OpenROAD 26Q3 (issue #3668, reduced DEF): an output pin on no
  net and one on a single-pin net are both classified floating; the
  evidence query tolerates the NULL net OpenSTA returns for a no-net pin.
- `partially_unannotated_driver_sample` — capped sample (at most 20) of the
  partially unannotated driver pins, so a caller can judge whether the count
  is real missing parasitics or a counting artefact. `null` when pins cannot
  be listed. Measured on OpenROAD 26Q3 (issue #3668, reduced DEF): a flop `Q`
  whose net also reaches a top-level port with a different name (net
  `c0_r`, port `c0`) is listed as partially unannotated together with that
  port, and clock-net sinks are listed under their driver. Partial drivers
  never gate `annotation_complete`.

All the fields above are additive; none of the existing fields changed meaning
except that `unannotated_driver_count` now gates net of the floating drivers
and the loadless input ports, and the design-side pair exempts supply nets
and loadless inputs alongside empty and driver-only nets (issue #11618).

### Complete lists (`full_lists`, opt-in)

The `*_sample` fields stop at 20 entries. A caller that has to account for every
gap (say, to tell unused input ports from missing parasitics on a real net) sets
the top-level request field `"spef_annotation_full_lists": true` (issue #11187).
Each `spef_annotation` block (one per `corners[]` entry) then also carries:

```json
"full_lists": {
  "design_nets_missing": { "names": ["clk", "unused[0]"], "complete": true },
  "unannotated_drivers": {
    "names": ["clk", "unused[0]"],
    "complete": true,
    "floating_excluded": true,
    "loadless_input_excluded": true
  }
}
```

- `design_nets_missing.names` — every design net counted in
  `design_nets_total` but not in `design_nets_annotated`. Exempt nets are in
  neither count, so they are never listed: this is the actual coverage
  shortfall, distinguished from exempt connectivity by `design_nets_exempt`.
- `unannotated_drivers.names` — every unannotated driver that gates, after
  applying the proven floating and loadless-input exemptions.
- Names are in engine order, so each `*_sample` field is the first 20 of its
  full list. No bound applies to the full lists.
- `complete` is `true` only when the listing accounts for the full population
  (`design_nets_total - design_nets_annotated` for design nets, and
  `unannotated_driver_count` minus proven exemptions for drivers). Check it
  before reading an empty list as "nothing missing". When it is `false`,
  `names` is either a partial listing or `null` (e.g. an OpenSTA build without
  `report_parasitic_annotation -report_unannotated`).
- `floating_excluded` is `false` when the floating split is unknown
  (`floating_driver_count: null`); `loadless_input_excluded` is `false` when
  the loadless-input split is unknown (`loadless_input_driver_count: null`).
  `names` may then include those drivers.

The other samples (`floating_driver_sample`, `loadless_input_driver_sample`,
`partially_unannotated_driver_sample`, `unannotated_driver_detail`,
`reader_warning_sample`) have no complete form, and `annotation_complete` is
decided exactly as without the field.

### Verdict

- `annotation_complete` — `true` only when *all* of: the design-side name
  pair is equal and non-zero, `reader_warning_count` is 0,
  `delay_changed` is not `false`, and `unannotated_driver_count` minus
  `floating_driver_count` minus `loadless_input_driver_count` is not greater
  than 0. A `null` (unknown) piece of evidence never forces `false`
  on its own — but it never manufactures a `true` either, because the
  name-correlation gate still applies, and an exemption whose own evidence
  a run did not report is simply not applied: its drivers keep gating.
- `annotation_warning` — `null` when complete, otherwise a sentence naming
  every failing check and stating that `worst_slack_ns`/etc. are not a
  real-parasitics measurement to the extent annotation is missing. When the
  name-correlation check fails, the sentence also hints at re-running `klt
  extract` with `--def-net-names`, `--def-net-connections <routed.def>` and the
  declared pins (`--def-pins <routed.def>` on a planar deck, or `--pins
  <A,B,...>` listing the routed DEF `PINS` names where `--def-pins` is refused,
  i.e. a FinFET deck). The `delay_changed: false` sentence points at
  `--def-net-connections <routed.def>`, since a SPEF without instance `*CONN`
  attaches nothing to any pin.

> **Historical note (issue #1624).** Before this evidence was added,
> `annotation_complete` attested *name correlation only*. A SPEF whose
> flattened names contain the SPEF divider character (e.g. a `generate`-block
> hierarchy flattened to `g_slice[0].u_slice/_08_`) could correlate perfectly
> under `get_nets` and still be discarded wholesale by `read_spef`, producing
> `annotation_complete: true` alongside timing numbers bit-identical to the
> unannotated run. `reader_warning_count`/`delay_changed`/
> `unannotated_driver_count` each independently catch that case.

**Net names containing SPEF-reserved characters correlate correctly.**
Bus-indexed (`data[7:0]`) and hierarchical (`u_submodule/net`) net names are
backslash-escaped in the SPEF text itself (SPEF's own IEEE 1481-1999
identifier grammar) but un-escaped back to their real, design-side spelling
before this correlation check runs — a caller-supplied SPEF with ordinary
bus/hierarchy naming is not penalized for it.

## Generated clocks

Use `constraints.generated_clocks` when a cell output clocks other registers.
For a flip-flop dividing a 10 ns clock by two, declare

```json
{
  "clock_port": "clk",
  "clock_period_ns": 10,
  "generated_clocks": [
    {"source": "clk", "pin": "div_ff/Q", "divide_by": 2}
  ]
}
```

`source` names the primary port or a port in `constraints.clocks`. Exactly
one of `pin` or `port` names the target. `pin` names one literal linked
pin, including numeric bus indices such as `divider[2]/Q`. `port` names one
literal top-level port (issue #10193), for a block that forwards its clock
out of the design; see [Forwarded clock](#forwarded-clock-issue-10193).
Whitespace, wildcards, double quotes, backslashes, braces, semicolons,
dollar signs and leading dashes are rejected in either. Each target can
appear once. Supply exactly one of `divide_by` (an integer of at least one;
`1` is a same-frequency forwarded clock) or `edges` (three strictly
increasing positive integer edge numbers). For example, `"edges": [1, 3, 5]`
selects source transitions 1, 3 and 5 for the generated rising, falling and
next rising edges. A generated clock cannot be the source of another declaration.

Each entry may also carry `source_latency_ns` (issue #10035): a finite number
of nanoseconds that is the `set_clock_latency -source` equivalent for that
generated clock alone. OpenSTA finds a generated clock's source insertion by
tracing a propagated master clock through the divider, and says nothing beyond
a `[WARNING STA-1062]` line when that trace fails. An explicit value is
consulted first: it replaces the traced insertion where the trace succeeds and
supplies one where it does not. For a divider register, give the master
clock's arrival at its CLK pin plus its CLK-to-Q delay. The clock network after
the target pin is still propagated, separately. Any finite number is accepted,
including an explicit `0`; a negative value reaches the engine as written, as
`set_clock_latency -source` carries it. `null`, a boolean, a string or a
non-finite number is a request error (exit 1) naming
`constraints.generated_clocks[i].source_latency_ns`, raised before the engine
runs. Omitting the key emits no `set_clock_latency` and leaves the generated
Tcl and the response row as before. The primary clock and every entry without
the field keep their own constraints.

An entry may also carry `name` (issue #10193), the clock's own name in
place of the indexed default: `{"source": "clk", "pin": "div_ff/Q",
"divide_by": 2, "name": "div2"}` is created, reported and referenced as
`div2`. A name is one word without whitespace, wildcards, brackets, braces,
backslashes, quotes, semicolons, dollar signs or a leading dash. It must
not be a declared clock port, another entry's `name`, or another entry's
indexed default (`klt_gen_clk_1` belongs to entry 1 unless entry 1 renames
itself): a collision is a request error naming the later declaration.

After linking and declaring the source clocks, the session resolves every
source and target, a port target with `get_ports` and a pin target with
`get_pins`. A missing or ambiguous match fails the request with its entry
index, field and name, for example `constraints.generated_clocks[0].port:
nope matches 0 linked ports`. In array order, OpenSTA creates
`klt_gen_clk_0`, `klt_gen_clk_1`, and so on with `create_generated_clock`,
each under its `name` when given. These names must be available. DEF-mode
`propagated_clock: true` propagates them as well.

The flat response, or each entry of `corners[]`, echoes the definitions in
`generated_clocks` with their `index`, generated `name`, measured `period_ns`
and number of `clocked_registers` in that session. An unavailable measurement
is null with a `reason`. An entry that gave `source_latency_ns` echoes it.
Every row also carries `warnings`, the OpenSTA diagnostics that name that
generated clock in that corner, each `{code, message}` with the engine's own
sentence; `[]` when the engine said nothing. Omitting the array or supplying
`[]` emits no generated clock commands or response field.

**Missing master paths (`STA-1062`).** With `propagated_clock: true`, OpenSTA
warns `[WARNING STA-1062] generated clock <name> source pin <pin> missing paths
from master clock <clock>.` when the master clock's propagation never reaches
the generated clock's source pin, for example because no master-clocked net
drives the divider's clock pin in the linked DEF. The generated clock then has
no source insertion at all: every check into or out of its domain is displaced
by the missing master tree and divider CLK-to-Q delay, setup one way and hold
the other. An ideal master does not trigger the warning. It is still emitted
when `source_latency_ns` is given, because the trace still fails; read it as
the evidence that the explicit value stands in for a path the engine could not
find. The diagnostic reaches the matching row's `warnings` from either engine
output stream, repeated lines within a corner collapse to one, and rows for
other generated clocks or other corners are untouched.

A `source latency 0.000` line for a generated clock in the retained
`report_clock_latency` output is not by itself evidence of a missing path: on
OpenROAD 26Q3-1510 a traced insertion appears in the `report_checks` capture
path while that line still reads zero. `warnings` is the engine's own
statement.

On the Sky130 divider fixtures with OpenROAD 26Q3-1510, propagated and
annotated with a hand-written SPEF, the path from `source_ff/Q` to `sink_ff/D`
was captured with the field omitted and then set to 1.5. Omitted, the capture
clock traced `clk` through `div_ff/CLK` (0.01755 ns) and `div_ff/Q` (1.20319
ns), a 1.22073 ns insertion, then 0.56975 ns of network to `sink_ff/CLK`. At
1.5 ns the source latency row read 1.5, the path began at `div_ff/Q`, the same
0.56975 ns followed separately, and the required time moved by 1.5 − 1.22073
ns. A divider whose clock pin no master net drives emitted STA-1062 with and
without the field; at 1.5 ns its required time moved by exactly 1.5 ns and the
warning stayed on the row beside `source_latency_ns`.

On the Sky130 divider fixture with OpenROAD 26Q3-1510, omitting the declaration
left `sink_ff/CLK` unclocked and `sink_ff/D` and `slow_q` unconstrained.
Both divider forms above produced a 20 ns clock with one downstream register
and cleared those findings. The undivided domain retained its 10 ns clock and
two registers. The setup path from `source_ff` to `sink_ff` launched at 10 ns
and captured at 20 ns. An additional register on a separate, undeclared clock
still appeared in the completeness report.

### Forwarded clock (issue #10193)

A block that takes `clk` in and drives it back out on `clk_out` for its
consumer declares the generated clock on that output port and times the
interface against it:

```json
"constraints": {
  "clock_port": "clk",
  "clock_period_ns": 10.0,
  "generated_clocks": [
    {"source": "clk", "port": "clk_out", "divide_by": 1}
  ],
  "input_delays": {
    "d":  {"min_ns": 0.5, "max_ns": 1.0},
    "fb": {"clock": "klt_gen_clk_0", "min_ns": 0.5, "max_ns": 1.0}
  },
  "output_delays": {
    "q":  {"clock": "klt_gen_clk_0", "min_ns": 0.2, "max_ns": 2.0}
  }
}
```

The session emits `create_generated_clock -name klt_gen_clk_0 -source
$klt_gen_source_0 -divide_by 1 $klt_gen_port_0` through the same resolved
lookups as a pin target, then `set_output_delay -min 0.2 -clock klt_gen_clk_0`
and `-max 2.0` on `q`, and the `fb` delays against the same clock. A delay
entry's `clock` names a generated clock by its `name` or, as here, by the
indexed default `klt_gen_clk_<index>`; an entry without `clock` keeps the
primary (`d` above). Naming a generated clock that the request did not
declare -- `klt_gen_clk_0` after entry 0 renamed itself, or any unknown
name -- is a request error that lists the declared clocks.

On `tests/fixtures/sta_generated_clocks/forwarded.v` (OpenROAD
`26Q3-1510-g6cb3f2b704`, sky130_fd_sc_hd `tt_025C_1v80`, ideal clocks:
`clk_out` wired to `clk`, `ff` launching `q`, `fb_ff` capturing `fb`, and
`u` an ordinary output), `generated_clocks[0]` reported `name:
"klt_gen_clk_0"`, `port: "clk_out"`, `period_ns: 10.0` -- the source period
-- and `clocked_registers: 0`. `worst_setup_path` was `ff/Q → q`
(`output_setup`, 7.73848 ns) and `worst_hold_path` the same endpoint
(`output_hold`, 0.45846 ns). The engine's own path report names `q (output
port clocked by klt_gen_clk_0)` and `fb (input port clocked by
klt_gen_clk_0)`, while `d` stays `clocked by clk`. With the same delays
written against `clk` the numbers were identical: under ideal clocks a
forwarded capture clock sits on the source edge. The difference is the
insertion delay, which only propagation carries.

**Propagated.** `forwarded.def` is the same design with `fwd_buf`
(`sky130_fd_sc_hd__dlygate4sd3_1`) between `clk` and `clk_out` and `ff_buf`
(`sky130_fd_sc_hd__buf_1`) on the register clock pins. With
`propagated_clock: true` the forwarded clock arrived 0.49050 ns after the
source edge and the launching clock 0.07274 ns after it. Against the
forwarded clock, the `q` setup path required 10.0 + 0.49050 − 2.0 = 8.49050
ns for an arrival of 0.35484 ns (slack 8.13565 ns), and its hold path
required 0.49050 − 0.2 = 0.29050 ns for 0.35180 ns (slack 0.06130 ns).
Written against `clk`, the same path captured at the source edge: required
8.0 ns (slack 7.64516 ns) and −0.2 ns (slack 0.55180 ns on that path). The
source-clock reference is therefore 0.49050 ns pessimistic on setup and
0.49050 ns optimistic on hold -- the forward path's insertion delay, which
belongs inside the check.

**Constraint completeness.** A port that carries a generated clock is a
clock port, not a data endpoint: it needs no output delay to count as
constrained, and `klt sta` removes it from `unconstrained_endpoints` and
names it in that record's `clock_ports`. See [Output ports that carry a
generated clock](#output-ports-that-carry-a-generated-clock-issue-10193).
Give a block that forwards its clock per-port `output_delays`: the scalar
`output_delay_ns` applies to every output port, the clock port included,
and times the clock as data.

## Propagated-clock timing (`constraints.propagated_clock`, issue #2739)

By default every corner is timed with an **ideal** clock: `create_clock`
alone. The clock source's arrival is zero at every clocked pin, so a real
clock tree's insertion delay and skew — present in the DEF the moment CTS
has run, and amplified by a caller-supplied SPEF's clock-net RC — never
reach the timing numbers. `clock_skew_ns` is **not** evidence to the
contrary: the engine propagates the clock network for that metric in either
mode, so a DEF with a real tree reports non-zero skew under ideal timing too.
The response labels that case `clock_skew_basis:
"propagated_not_in_slacks"` (issue #11856).

`constraints.propagated_clock: true` opts a `def`-mode request into
**propagated** clock timing. The generated script emits, immediately after
`create_clock` and before every I/O delay, SPEF, and metric command:

```tcl
create_clock -name clk -period 2.0 [get_ports clk]
set_propagated_clock [get_clocks clk]
```

— naming exactly the clock the request's `clock_port` created. OpenSTA then
computes clock arrivals by propagating through the loaded clock network, so
every reported number (slack, TNS, violation counts, `clock_skew_ns`,
power) is the propagated analysis. A caller-supplied SPEF participates even
though `read_spef` is issued *after* `set_propagated_clock`: arrivals are
computed at report time from whatever parasitics are loaded by then
(verified against openroad `26Q3-1510`).

### Why this matters: the boundary hold check

At a block boundary, an input driven by another block's flop on the same
clock edge sees the capture flop's clock arrive *late* by the CTS insertion
delay — the hold requirement on that input grows by the same amount. Ideal
timing misses that entirely and can call the check **MET** that the
propagated analysis calls **VIOLATED**. On this doc's own two-flop
buffered-tree fixture (real engine output, recorded in
`tests/fixtures/sta_clock_propagation/captures.json`), the worst hold-side
check (async-reset removal at `set_input_delay 0`) moves:

| scenario | worst hold slack (ns) |
| --- | --- |
| ideal (default) | -0.296 |
| propagated | -0.615 |
| propagated + SPEF (60 kΩ on ff1's clock net) | -1.320 |

### Boundary paths: `reference_pin` (issue #11037)

Propagation reaches the registers, not the ports. A port's
`set_input_delay` / `set_output_delay` keeps counting from the clock's ideal
edge, so under `propagated_clock: true` an input's hold check is pessimistic
by the capture register's insertion delay and a register-to-output setup
check is skewed by the launching register's. OpenSTA's `-reference_pin` adds
the propagated clock arrival at one pin of the clock network to the delay,
and an `input_delays`/`output_delays` entry selects that pin with
`reference_pin`:

```json
"constraints": {
  "clock_port": "clk",
  "clock_period_ns": 2.0,
  "propagated_clock": true,
  "input_delays":  { "d1": { "min_ns": 0.5, "max_ns": 0.5, "reference_pin": "ff1/CLK" } },
  "output_delays": { "q1": { "min_ns": 0.5, "max_ns": 0.5, "reference_pin": "ff1/CLK" } }
}
```

emits `set_input_delay -min 0.5 -clock clk -reference_pin [dict get
$klt_ref_pins ff1/CLK] [dict get $klt_ports_by_name d1]` (and the `-max`,
`set_output_delay` twins), so `d1` is launched as the clock arrives at `ff1`
and `q1` is captured by the same arrival. On the buffered-tree fixture above
(sky130 `tt_025C_1v80`, 0.5 ns on both ports):

| `reference_pin` | `d1` hold slack (ns) | `q1` setup slack (ns) |
| --- | --- | --- |
| omitted | 0.2157 | 0.8667 |
| `ff1/CLK` (0.3124 ns latency) | 0.5281 | 1.1791 |
| `b1/X` (0.1014 ns latency) | 0.3171 | 0.9681 |
| `clk` (the clock source port) | 0.2157 | 0.8667 |
| `ff2/D` (not on the clock network) | request error | request error |

- **Literal name.** A top-level port or an `instance/PIN` hierarchical
  name, under the rule a generated clock's target follows: no whitespace,
  wildcards, braces, backslashes, quotes, semicolons, dollar signs or leading
  dash; a numeric bus index such as `u/a[0]` is allowed. Anything else is a
  request error (exit 1) naming the entry.
- **One object.** A port name may contain `/` (`fwd/test`), and is accepted
  like any other port. A name that spells both a top-level port and a
  different instance pin is ambiguous and is a request error naming the
  entry. The object the name resolves to is the one the delay uses and the
  one checked, and the echo reports it as `object`: `port` or `pin`.
- **Needs the propagated clock.** With an ideal clock the arrival at the
  reference pin is zero and the option does nothing, so `reference_pin`
  without `constraints.propagated_clock: true` is a request error naming the
  entry; `verilog` mode, which never propagates, cannot use one. An entry
  whose `clock` is a virtual clock is refused too: a virtual clock has no
  network for the pin to sit on.
- **Must be on the entry's clock network.** The engine takes any pin there
  and, when the pin carries no arrival of the entry's clock, reports no path
  from the port and no warning (verified live for a data pin such as
  `ff2/D`, a non-clock input port, another clock's register pin, and a
  generated clock's target under its master clock). So every session checks
  each reference pin and stops before any timing is reported; a rejected one
  is a request error:
  ```text
  I/O delay reference_pin constraint(s) rejected: request.constraints.input_delays['d1'].reference_pin 'ff2/D' is not on the network of clock 'clk' -- OpenSTA would leave the port untimed without a warning; name a register clock pin, a clock-tree pin, a forwarded-clock output port or the clock's own source port
  ```
  A register clock pin, any pin of the tree (a clock buffer's input or
  output), an output port the tree drives (a forwarded clock) and the entry
  clock's own source port qualify. The test is whether the engine carries the
  entry clock to that object, never the object's name. The network is the
  **entry's** clock's — its `clock` key, else the primary: with several
  clocks, a pin on another clock's tree is refused until the entry names
  that clock. A generated clock's target (an instance pin or a forwarded
  output port) qualifies for the generated clock, whatever that clock is
  called, and not for its master.
- **The clock source port adds no latency.** Naming the entry clock's own
  port is accepted and leaves the port's slack exactly where it was without
  the key; a top-level port the clock does not reach is refused.
- **Per corner.** One multi-corner request is enough: each `corners[]`
  session applies its own clock arrival at the pin, so the port slack moves
  by a different latency in each corner.
- **Unchanged without the key.** A request with no `reference_pin` anywhere
  generates byte-identical Tcl and response; the key combines with
  `min_ns`/`max_ns` and the optional `clock`, and an entry with
  `reference_pin` but no bound is a request error.

### Mode provenance in every response

`clock_mode` is always present — `"ideal"` or `"propagated"` — on both
response shapes (hoisted on a `corners` response), identical across every
per-corner session. A consumer never has to guess which analysis produced
a number.

### Evidence: what propagation actually reached (`clock_propagation`)

There is no engine query for the propagated flag on the pinned build, and a
`def` request does not reliably declare itself post-CTS — so when
propagation is requested, the response carries explicit machine-readable
evidence instead of an assumption. The script dumps
`report_clock_latency -digits 6` after any `read_spef` and before the
timing metrics, then runs a dedicated sink-count query for each port clock
(issue #7417: OpenSTA's own `all_registers -clock [get_clocks <clock>]
-clock_pins` enumeration, live-verified on the pinned build to follow the
clock through the CTS buffers), and the parser turns the two into:

```json
"clock_propagation": {
  "clock": "clk",
  "clock_sinks": 2,
  "max_network_latency_ns": 0.34271,
  "clock_sinks_sample": ["ff2/CLK", "ff1/CLK"],
  "by_clock": {
    "clk": {
      "clock_sinks": 2,
      "max_network_latency_ns": 0.34271,
      "clock_sinks_sample": ["ff2/CLK", "ff1/CLK"]
    }
  }
}
```

- `clock` — the clock the next three fields describe: the primary clock,
  `clock_targets.clocks[0].port` (`clock_port`, or the first
  `constraints.clocks` entry).

- `clock_sinks` — the number of clock sink pins the engine query
  returned: the true count of register clock pins the clock network
  drives. It is *not* derived from the latency dump —
  `report_clock_latency`'s per-transition tables name only the **min- and
  max-latency** sink of each table, so counting its pins under-reports
  every real tree (issue #7417: a hundreds-of-flops design reported `5`).
- `max_network_latency_ns` — the worst `network latency` the section
  reports, i.e. the insertion delay actually in this analysis. `null` when
  there are no sinks.
- `clock_sinks_sample` — the pin names the latency report names (the
  per-transition min/max extremes), in report order, capped at 20 (a
  diagnostic sample, like `spef_annotation`'s missing-nets sample; a real
  CTS tree reaches thousands of clock pins and only the count is
  exhaustive).
- `by_clock` — the same three fields for every port clock of the request,
  keyed by clock name: the names in `clock_targets.clocks[].port`, so one
  entry for the `clock_port` shorthand. Each entry comes from that clock's
  own sink-count query and its own `Clock <name>` section of the latency
  dump, and `by_clock[clock]` always equals the three top-level fields.

`null` on the response = propagation not requested (the ideal default); no
evidence block is emitted and the Tcl is byte-identical to the pre-#2739
session.

### More than one clock (`by_clock`)

A request that declares several port clocks (`constraints.clocks`) marks
every one of them propagated, and the block evidences every one of them
(issue #10480). On a design where `clk_a` drives one flop through one
buffer and `clk_b` drives two flops through two buffers, the pinned build
reports:

```json
"clock_propagation": {
  "clock": "clk_a",
  "clock_sinks": 1,
  "max_network_latency_ns": 0.102638,
  "clock_sinks_sample": ["ffa/CLK"],
  "by_clock": {
    "clk_a": {
      "clock_sinks": 1,
      "max_network_latency_ns": 0.102638,
      "clock_sinks_sample": ["ffa/CLK"]
    },
    "clk_b": {
      "clock_sinks": 2,
      "max_network_latency_ns": 0.224572,
      "clock_sinks_sample": ["ffb1/CLK"]
    }
  }
}
```

- **The top-level three fields describe the primary clock only.** They are
  not totals across clocks: read `by_clock` to check each domain. A clock
  that reaches no register clock pin reports `clock_sinks: 0` and
  `max_network_latency_ns: null` under its own key while the other clocks
  keep their figures, and a clock whose count query failed or did not run
  reports `clock_sinks: null` for that clock alone.
- **Listing the clocks in another order changes only the primary.** `clock`
  and the three top-level fields follow the first entry; every `by_clock`
  entry stays as it was. Both orders of the design above are captured in
  `tests/fixtures/sta_clock_propagation/two_clock_captures.json`.
- **Generated and virtual clocks are not listed.** A generated clock
  reports its period and `clocked_registers` in the `generated_clocks`
  response block. A virtual clock has no tree and is never marked
  propagated.
- **Text output** prints one `clock_propagation[<clock>]` line per clock
  when the request has more than one port clock. A single-clock response
  keeps its `clock_propagation:` line.

The scalar `input_delay_ns` leaves this evidence alone, because it is not
applied to any declared clock port (issue #10494). One measured limit
remains on the pinned build: an explicit `input_delays` entry on a secondary
clock port, relative to the primary clock, launches primary-clock arrivals
into the secondary clock's tree, and `report_clock_latency` then lists that
tree's sink pins under the primary clock as well. With `"input_delays":
{"clk_b": {"min_ns": 0.0, "max_ns": 0.0}}` on the two-flop design of the same
fixture, `clk_a` as primary reports `max_network_latency_ns: 0.221649` and
`clock_sinks_sample: ["ffa/CLK", "ffb/CLK"]` where its own tree is `0.102638`
and `["ffa/CLK"]`, and `estimated_power_mw` is `0.0402` instead of `0.0191`.
Every `clock_sinks` count and the secondary clock's entry are unaffected, and
the same entry with `"clock": "clk_b"` changes none of these fields.

### Tree-less DEFs: explicit, never silent

A DEF whose clock reaches **no clock pin** (pre-CTS netlist with the clock
unconnected, a malformed DEF, ...) does not fail the run: OpenSTA accepts
`set_propagated_clock` regardless. What the response does instead is make
the absence visible. When the sink-count query succeeds and returns zero,
the parsed evidence is:

```json
"clock_propagation": {
  "clock_sinks": 0,
  "max_network_latency_ns": null,
  "clock_sinks_sample": []
}
```

`clock_sinks: 0` is the machine-readable "propagation could not be
established" signal: whatever slack numbers sit next to it carry **no**
real insertion delay, and a consumer gating on propagation must treat the
run as untimed-in-propagated-mode rather than trust them. A failed,
malformed or incomplete sink-count query produces `clock_sinks: null`
(unknown), including when the latency report shows only a clock header.
Older captures with neither sink-count marker retain their original
behavior. A header for the primary clock with no latency rows yields
zero. Other legacy captures yield an unknown count, and so does every
later clock under `by_clock`: such a capture never counted it, and the
latency report can print a bare header for a clock that reaches registers.

Note the honest middle case: a **pre-CTS** DEF whose clock port connects
straight to the flops through plain wires *does* propagate (sinks ≥ 1) —
with near-zero network latency and, therefore, numbers ≈ the ideal run.
That is the true answer for that geometry: there is no insertion delay in
it. This command cannot infer tree presence from `geometry_source` or from
a non-null `clock_skew_ns`; the option is documented as meaningful only for
a post-CTS design, and `clock_propagation` is how a consumer checks that
the analysis found one.

### Restrictions and compatibility

- **`def` mode only.** `true` + `verilog` is a request error — a linked
  netlist has no placed clock tree. `false`/omitted is accepted in both
  modes.
- **Opt-in, default unchanged.** Omitted or `false` reproduces the ideal
  analysis byte-for-byte; there is no `schema_version` bump.
- **Non-boolean values are request errors** — `"true"`, `1`, `0.0`, `[]`.
- Per-corner plumbing is identical to every other request-level field: one
  clock mode for the whole characterization, each `corners[]` entry
  carrying its own evidence.

### Post-CTS boundary example

```json
{
  "schema": "klt.sta.request/1",
  "def": "gcd_cts.def",
  "pdk": { "cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80" },
  "constraints": {
    "clock_port": "clk",
    "clock_period_ns": 2.0,
    "input_delay_ns": 0.0,
    "propagated_clock": true
  },
  "spef": "gcd_cts.spef",
  "geometry_source": "routed"
}
```

…timed against `klt place-and-route`'s routed post-CTS DEF plus `klt
extract --parasitics`'s SPEF, this answers the boundary question ideal
timing cannot: *does the input hold check still hold once the capture
flop's clock arrives late by the tree's insertion delay?* Read
`clock_mode` first, `clock_propagation.clock_sinks` second (≥ 1 means a
tree was actually reached), and only then the slack numbers.

## I/O timing constraints (`input_delay_ns`, `output_delay_ns`) and `timing_status` (issue #1865)

`constraints.clock_port` + `.clock_period_ns` produce exactly one
`create_clock` line. For a design whose timing paths are all
**register-to-register** that is enough. For a design whose paths are
**input port → register** and **register → output port** — a pipeline stage, a
registered interface adapter, a boundary/IO block, the first slice of any
design built bottom-up — it is not: OpenSTA has no constrained startpoint or
endpoint, and every timing field in this response degrades to its
unconstrained-design sentinel (`worst_slack_ns` and `worst_hold_slack_ns`
`1e+39`, both TNS fields `0`, both violation counts `0`).

`1e+39` is a **positive** number. This command has no pass/fail concept of its
own, so a caller composing it into a gate that reads `worst_slack_ns >= 0 &&
total_negative_slack_ns == 0` gets "timing closed with maximum confidence" on a
design that was never timed at all.

**Constrain the boundary.** `constraints.input_delay_ns` /
`.output_delay_ns` are optional non-negative scalars applied to all ports on
their side of the design, emitted immediately after `create_clock` in both
`def` and `verilog` mode:

```tcl
set klt_clock_port [get_ports clk]
set klt_non_clock_inputs [lsearch -inline -all -not -exact [all_inputs] $klt_clock_port]
set_input_delay 2.0 -clock clk $klt_non_clock_inputs
set_output_delay 2.0 -clock clk [all_outputs]
```

The clock port is excluded from the input set on purpose — `all_inputs`
includes it, and an *arrival time* on the clock port is not what "input delay"
means. With several `constraints.clocks`, each further clock port is removed
by one more line of the same form (issue #10494); an `input_delays` entry that
names such a port is still emitted as written. The filtering uses the same
plain-Tcl `lsearch` idiom OpenROAD-flow-scripts' own `constraint.sdc`
templates use. Both fields are independently optional; omitting both emits
neither line. See
`docs/cli/place-and-route.md`'s section of the same name for the full
derivation — this command emits byte-identical Tcl for the same field values,
so a design constrained through `klt place-and-route` and re-analysed here
gets the same constraints both times.

Per-port delay maps are covered in the next section (issue #2740). Static
input exclusions are `constraints.false_path_from` (issue #2968) and, per
edge, `constraints.false_path_edges` (issue #10036; see "Timing
exceptions"). Clock uncertainty is `constraints.clock_uncertainty_ns` (issue
#4240, see "Clock uncertainty"). Ideal-clock slew is
`constraints.clock_transition_ns` (see "Ideal-clock transition"). Register
multicycle exceptions use `constraints.multicycle_paths` (see issue #6921); an
absolute bound between two named ends is `constraints.path_delays` and a cut
restricted to endpoints is `constraints.false_paths` (issue #11551; see "Timing
exceptions"). A `through`-only false path still needs full `read_sdc` support.
To detect drift between a committed
`.sdc` and the request, see "SDC drift check".

**Detect the sentinel mechanically.** Independent of any constraint the caller
sets, `timing_status` reports `"constrained"` when every slack value in the
response is a real measurement, `"unconstrained"` when any is the sentinel, and
`null` when no slack metric was reported at all. Key a timing gate on that
field rather than special-casing `1e+39` by value.

## Derived input delays (`after_port`, issue #10952)

An external combinational loop — a bus whose read data returns in the same
cycle its address leaves — has an input arrival equal to the output port's
arrival plus an external delay. A literal `input_delays` entry cannot express
that: the arrival depends on the corner, so it took one request per corner
and a first pass to read each arrival. An entry may instead name the output
port it follows:

```json
"constraints": {
  "clock_port": "clk",
  "clock_period_ns": 10.0,
  "input_delays": {
    "rd_data": { "after_port": "addr", "delay_ns": 0.25 },
    "strobe": { "after_port": "addr", "delay_ns": 0.1, "clock": "dqs" }
  }
}
```

`delay_ns` is any finite number and `clock` is optional and names a declared
clock, as for a literal entry. The form is exclusive with `min_ns`/`max_ns`
and with `reference_pin` (the measured arrival already contains the clock's
latency);
`delay_ns` without `after_port`, a missing or non-finite `delay_ns`, or an
`after_port` that is not a port name is a request error naming the entry,
raised before the engine runs.

In each corner's session, after the parasitics are read (`read_spef`, or the
wire-load model in `verilog` mode) and before every report, OpenSTA takes the
latest and the earliest data arrival at `after_port` — over rise and fall —
and applies `latest + delay_ns` and `earliest + delay_ns` as that input's
`-max` and `-min` `set_input_delay` against the entry's `clock`. Both
commands carry `-source_latency_included -network_latency_included`: the
measured arrival already contains the clock's latency, and without those
flags OpenSTA adds it a second time. The input's arrival is therefore the
output's arrival plus `delay_ns` exactly — under an ideal clock with a source
latency as under a propagated one, with or without a SPEF.

- **Clock edge.** `set_input_delay` counts from the rising edge of the entry's
  `clock`, and an arrival already contains the time of its launch edge. That
  rising edge is therefore subtracted from the applied values. It is at 0
  except for a clock that first rises later, such as a generated clock
  declared by `edges`: with `"edges": [2, 4, 6]` on a 10 ns clock it is at
  5 ns, and `min_ns`/`max_ns` are the output's arrival plus `delay_ns` minus
  5. The input still arrives at the output's arrival plus `delay_ns`.
- **Output constraints.** The arrivals do not depend on how `after_port` is
  constrained. Its output delays (`output_delay_ns` or an `output_delays`
  entry) are lifted while the arrivals are taken and applied again, unchanged
  -- a `reference_pin` included -- before the first report, so they are timed
  as requested.

```json
"derived_input_delays": [
  {
    "port": "rd_data",
    "after_port": "addr",
    "delay_ns": 0.25,
    "clock": "clk",
    "min_ns": 1.27213,
    "max_ns": 1.31211
  }
]
```

- **Response.** `derived_input_delays` is present on the single-corner
  response and on every `corners[]` entry, one record per derived entry in
  request order. `min_ns`/`max_ns` are the values that session applied
  (relative to the entry clock's rising edge, as every `set_input_delay` is),
  so they differ where the corners' arrivals do. A request without an
  `after_port` entry has no such key and its generated Tcl is unchanged.
- **Text output** prints one line per entry inside its corner block:

  ```text
  derived_input_delays[rd_data]: after addr + 0.25 ns (clock clk) min_ns=1.27213 max_ns=1.31211
  ```

- **Refusals.** What the session cannot time stops it before any timing is
  reported and is raised as a request error naming the entry
  (`derived input delay constraint(s) rejected: ...`). A delay is never
  silently reported as zero.
  - `after_port` names no port of the design, or one whose direction is not
    an output.
  - A combinational path runs from any derived input to the referenced
    output: the loop itself, or a chain through another entry, whose arrival
    would then depend on a delay not applied yet. This is read from the
    netlist, so `false_path_from` / `false_path_edges` on the input do not
    allow it: a false path removes the loop from timing, not from the circuit.
    A register or latch ends the path.
  - No timed path reaches the output, on either side (an undriven output).
  - A path to the output is launched by any clock other than the entry's,
    whether or not it sets the latest or earliest arrival and whether the two
    clocks are synchronous or not: one input delay names one clock. Or the
    path that sets an arrival is launched by none — an input port with no
    input delay.
  - The output is still a constrained endpoint with its output delays lifted,
    so its arrival cannot be measured.
- **`sdc_check`.** A derived entry has no literal value to compare, so
  `sdc_drift` lists it under `not_compared` and reads `drift`; see "SDC drift
  check".
- **Scope.** `klt sta`'s `input_delays` only. `output_delays` refuses
  `after_port` and `delay_ns` as unknown keys.

## Per-port I/O delays and worst-path identity (issue #2740)

The scalar `input_delay_ns`/`output_delay_ns` above put one delay on every
port. That cannot express a **block-to-block boundary**: block A's flops drive
block B's inputs on the same clock, and the check needs A's measured
clock-to-q range on just those ports. Setting the small hold-side value
globally also forces it onto unrelated ports, such as a bus driven from
elsewhere or an async reset. The aggregate `worst_hold_slack_ns` then
reports whichever unrelated check is worst.

### Request: `constraints.input_delays` / `constraints.output_delays`

```json
"constraints": {
  "clock_port": "clk",
  "clock_period_ns": 2.0,
  "input_delay_ns": 0.0,
  "output_delay_ns": 0.1,
  "input_delays": {
    "a_in":   { "min_ns": 0.3,  "max_ns": 0.6 },
    "b_in":   { "min_ns": 0.05, "max_ns": 1.2 },
    "bus[1]": { "min_ns": -0.2 }
  },
  "output_delays": { "q_a": { "max_ns": 0.5 } }
}
```

- **Bounds.** `min_ns` emits `set_input_delay -min` (or `set_output_delay
  -min`), and `max_ns` emits the matching `-max` command. Each bound is
  optional, but every entry needs at least one. **A missing bound is not
  filled in.** An entry with only `min_ns` constrains that port's hold-side
  arrival, and its setup-side arrival stays **unconstrained**: there is no
  setup path from that port at all. Neither the other bound nor the scalar
  default is copied into it. To constrain both sides, give both bounds.
- **Clock reference (issue #7399).** An entry may carry
  `"clock": "<declared clock port>"` to time that port against a clock
  other than the primary -- the one constraint a source-synchronous
  (DDR-style) capture path needs:
  ```json
  "constraints": {
    "clocks": [
      { "port": "clk", "period_ns": 2.0 },
      { "port": "dqs", "period_ns": 2.0 }
    ],
    "input_delays": {
      "d[0]": { "clock": "dqs", "min_ns": -0.1, "max_ns": 0.1 }
    }
  }
  ```
  emits `set_input_delay -min/-max <v> -clock dqs [dict get
  $klt_ports_by_name d[0]]`, so the capture endpoints of `d[0]` are
  constrained against the strobe, not the system clock. Omitted, the
  primary clock is used (a request with no `clock` anywhere generates
  byte-identical Tcl); naming the primary explicitly is accepted and emits
  the same Tcl as omitting it. `clock` must be a non-empty string naming a
  clock declared in the same request (`clock_port`/`clocks[0]`, any
  `constraints.clocks` port, a `constraints.virtual_clocks` name, or a
  `constraints.generated_clocks` entry by its `name` or indexed default).
  An unknown clock is a request error naming the field and the declared
  clocks. An entry with `clock` must supply at least one delay bound. The scalar
  `input_delay_ns`/`output_delay_ns` defaults keep the primary clock, and a
  mapped port never receives the scalar anyway (existing precedence), so a
  strobe-relative port gets no primary-clock default.
- **Reference pin (issue #11037).** An entry may carry
  `"reference_pin": "<pin>"` to add the propagated clock arrival at that
  pin to its delay (`set_input_delay -min <v> -clock <c> -reference_pin
  [dict get $klt_ref_pins <pin>] ...`). It needs
  `constraints.propagated_clock: true` and a pin on the entry clock's
  network; every session verifies the pin and refuses one the engine would
  leave untimed. The response's `io_delay_reference_pins` lists the entries
  that used one. See "Boundary paths: `reference_pin`" under
  "Propagated-clock timing".
- **Values.** Values must be finite numbers. Booleans, `null`, strings, NaN
  and infinity are rejected. Negative values are allowed, because a boundary
  reference point can sit after the launching edge. When both bounds are
  given, `min_ns <= max_ns`. The legacy scalars keep their existing
  non-negative contract.
- **Per-corner bounds (issue #11280).** A port whose arrival window differs
  by corner -- an async reset released later on the slow corner, say -- takes
  one value per corner instead of one request per window. Under `pdk.corners`
  either bound may be an object `{"<corner>": <number>, ...}`, under the same
  rule as a per-corner `clock_period_ns` (issue #5240):
  ```json
  "constraints": {
    "clock_port": "clk",
    "clock_period_ns": 2.0,
    "input_delays": {
      "rst_n": { "min_ns": { "tt_025C_1v80": 0.05, "ss_100C_1v60": 0.2 },
                 "max_ns": 0.5 }
    }
  }
  ```
  Each corner's session is timed with that corner's value, on every
  interconnect corner of it: the `tt_025C_1v80` scripts emit
  `set_input_delay -min 0.05 ...` and the `ss_100C_1v60` ones
  `set_input_delay -min 0.2 ...`, while the scalar `max_ns` is the same line
  in all of them. The key set must equal `pdk.corners` exactly -- a missing
  or extra key, an empty map, or a map without `pdk.corners` is a request
  error naming the port and the bound (`request.constraints.input_delays
  ['rst_n'].min_ns ...`). Map values follow the scalar rules above, and
  `min_ns <= max_ns` is enforced for every corner, with a scalar bound
  standing for the other side at each corner; the error names the corner. A
  request with scalar bounds only generates the Tcl and the response it
  always did. The all-port `input_delay_ns`/`output_delay_ns` stay numbers,
  and `klt place-and-route`, which has no `pdk.corners`, refuses the map.
- **Precedence.** A scalar is the default for every port **absent** from the
  corresponding map. The default is applied to that filtered set only, so a
  mapped port never receives the scalar, even on the side its entry omits.
  Ports absent from the map with no scalar remain unconstrained, as before.
  Clock inputs never receive an input delay, and naming
  `constraints.clock_port` in `input_delays` is a request error.
- **Literal names.** Keys are exact port names, never Tcl and never
  patterns. Each key is backslash-quoted into the generated script, so
  `[`, `$`, `{`, `"`, `;` and spaces are inert. Inside the engine session,
  each key must match **exactly one** port whose full name equals the key.
  A scalar port or a single bus bit (`data[3]`) qualifies, while a whole bus
  (`data`, which matches every bit) or a wildcard (`d*`) is rejected. The
  port's direction must suit the map: `input`/`inout` for `input_delays`,
  `output`/`inout` for `output_delays`. A failing key stops the session
  before any timing is reported, with an error such as:

  ```text
  per-port I/O delay constraint(s) rejected: constraints.input_delays['nope']: no port with exactly this name in the design; constraints.input_delays['bus']: matches 2 ports -- name a single port or an individual bus bit ...; constraints.output_delays['a_in']: port direction is 'input', not an output ...
  ```

- **Both modes, every corner.** `def` and `verilog` mode emit the same
  Tcl, and every `pdk.corners` session repeats it unchanged -- except that a
  per-corner bound is resolved to that corner's own value.
- **Scalar-only requests are unchanged.** If both maps are omitted or `{}`,
  the generated Tcl is byte-identical to the scalar-only Tcl above.

### Response: `worst_setup_path` / `worst_hold_path`

Every response gains two additive objects. On a `pdk.corners` response, each
`corners[]` entry carries its own pair from its own session:

```json
"worst_hold_path": {
  "status": "ok",
  "check_type": "removal",
  "engine_check_role": "removal",
  "startpoint": "rst_n",
  "endpoint": "ff_a/RESET_B",
  "startpoint_register_net": null,
  "endpoint_register_net": "q_a",
  "slack_ns": -0.29559,
  "consistent_with_aggregate": true,
  "reason": null
}
```

**How the path is found.** In the same session, `find_timing_paths
-path_delay max|min -group_path_count 1 -endpoint_path_count 1` returns the
worst path end of every path group: the clock groups, `asynchronous` and
`gated clock`. The record is the minimum-slack path end among them. Every
constrained path end belongs to exactly one group, so this is the population
`report_worst_slack_metric` reduces over. Each run re-checks that claim:
`consistent_with_aggregate` is `true` only when `slack_ns` equals the
aggregate `worst_slack_ns` / `worst_hold_slack_ns` within 1e-4 ns.

| Field | Meaning |
| --- | --- |
| `status` | `"ok"`: a path was found, and it agrees with the aggregate (or no aggregate was reported, in which case `consistent_with_aggregate` is `null`). `"no_paths"`: no constrained path on this side, matching an unconstrained (`1e+39`) or absent aggregate. `"unavailable"`: the engine's path introspection failed or its output was missing or malformed, so every identity field is `null` and `reason` says why. `"inconsistent"`: the path population and the aggregate disagree. The record is still the engine's real worst *found* path, but do **not** read it as the path that sets the aggregate WNS. |
| `check_type` | The normalized check at the endpoint: `setup`, `hold`, `recovery`, `removal`, `clock_gating_setup`, `clock_gating_hold`, `output_setup`, `output_hold`, `latch_setup` or `latch_hold`. Any other engine role is reported as `unknown`, never guessed. Recovery and removal are async-reset checks, not data setup/hold. |
| `engine_check_role` | OpenSTA's own `check_role` spelling, kept verbatim. |
| `startpoint` / `endpoint` | The engine's full names for the path's start pin or port and its end pin or port. Output-delay checks end at the port, for example `q_a`. |
| `startpoint_register_net` / `endpoint_register_net` | The net on the output of the register at that end of the path, or `null`. See "Which register a path starts or ends at" below. |
| `slack_ns` | Slack of that path in ns, rounded to 5 decimals like the aggregate fields. |
| `consistent_with_aggregate` | `true` / `false` / `null`, as described above. |
| `reason` | A human-readable reason when `status` is not `"ok"`. Otherwise `null`. |

The aggregate fields (`worst_slack_ns`, `worst_hold_slack_ns`, the TNS
fields, both violation counts and `timing_status`) are unchanged.
Violation-count semantics are covered in "Violation counts: check families"
above.

### Which register a path starts or ends at (issue #10689)

After `klt synthesize`, flip-flop instances have generated names, so
`_16_/Q` does not say which register the path leaves. Every path record
therefore also names the net on that register's output:

```json
"startpoint": "_16_/Q", "endpoint": "u_sub/_25_/D",
"startpoint_register_net": "stage_a[0]", "endpoint_register_net": "sum[3]"
```

The net belongs to the register, not to the pin, so a path that ends at `D`,
`RESET_B` or `SET_B` names the same net as a path that starts at `Q`. No
request field is needed, and `def` and `verilog` mode follow the same rule:

1. A top-level port is `null`, even when its net also touches a register.
2. A pin of a cell that is not a register is `null`. Registers are what
   OpenSTA's `all_registers -cells` lists: flip-flops and latches, but not
   clock gates.
3. If exactly one output pin has a net, the field is that net's full name.
4. If several do, nets with no other pin and no port are ignored, such as a
   dangling `Q_N`. If exactly one net is left, the field is that net's name.
   Otherwise it is `null`, for example for a flip-flop that uses both `Q` and
   `Q_N`.

**It is a net name, not always the RTL name.** `klt sta` reads the netlist it
is given and does not recover RTL names. The two differ in these cases:

| Case | RTL register | Field |
| --- | --- | --- |
| Used inside its own module | `stage_a[0]` | `stage_a[0]` |
| Leaves its module through a port | `acc[3]` in `u_sub` | `sum[3]`, the parent module's net |
| Drives an output port of a flattened module | `acc[3]` | `dout[3]`, the port |
| Drives an output buffer added by `buffer_ports -outputs` | `flag` | `net1`, the net between the register and the buffer |

A `null` never means that the path is in doubt. A lookup the engine could not
answer gives `null` for that field only and leaves `status`, `slack_ns` and
every other record as they are. Records with `status` `"no_paths"` or
`"unavailable"` carry both fields as `null`. The pins inside a `stages` block
have no net field.

### Per-stage delay breakdown: `constraints.report_path_stages` (issue #5783)

Endpoints and a total answer *which* path fails; retiming it needs *where
along it* the delay sits. With `report_path_stages: true`, each
`worst_setup_path` / `worst_hold_path` record gains a `stages` block
resolving that record's own path into per-stage increments:

```json
"constraints": { "...": "...", "report_path_stages": true }
```

```json
"worst_setup_path": {
  "status": "ok",
  "check_type": "setup",
  "engine_check_role": "setup",
  "startpoint": "ff_in/Q",
  "endpoint": "ff_out/D",
  "slack_ns": 0.22174,
  "consistent_with_aggregate": true,
  "reason": null,
  "stages": {
    "status": "ok",
    "reason": null,
    "stages": [
      { "pin": "ff_in/Q", "cell": "sky130_fd_sc_hd__dfxtp_1",
        "incr_ns": 0.268646, "path_ns": 0.268646,
        "fanout": 1, "cap_pf": 0.002074, "slew_ns": 0.08959 },
      { "pin": "b1/X", "cell": "sky130_fd_sc_hd__buf_2",
        "incr_ns": 0.099703, "path_ns": 0.368349,
        "fanout": 1, "cap_pf": 0.001949, "slew_ns": 0.0351 },
      { "pin": "b2/X", "cell": "sky130_fd_sc_hd__buf_2",
        "incr_ns": 0.099311, "path_ns": 0.46766,
        "fanout": 1, "cap_pf": 0.001949, "slew_ns": 0.0351 },
      { "pin": "ff_out/D", "cell": "sky130_fd_sc_hd__dfxtp_1",
        "incr_ns": 0.0, "path_ns": 0.46766,
        "fanout": null, "cap_pf": null, "slew_ns": 0.0351 }
    ]
  }
}
```

| Field | Meaning |
| --- | --- |
| `stages[].pin` / `.cell` | One data row of the path's own `report_checks` table, in launch-to-capture order, cut at the record's own `startpoint` / `endpoint` pins: a launch flop's `Q`, combinational pins, the capture flop's `D`. `cell` is the engine's parenthesised description — the liberty cell name, or `in` / `out` for a top-level port pin. |
| `stages[].incr_ns` / `.path_ns` | The table's `Delay` (incremental) and `Time` (cumulative) columns in ns, rounded to 6 decimals. The first stage's `path_ns` already includes the launch clock network and I/O delay, so the window's increments never re-sum to it. |
| `stages[].fanout` / `.cap_pf` / `.slew_ns` | The table's `Fanout`, `Cap` and `Slew` columns (issue #11198): how many pins the stage's driver output drives, the total capacitance it sees, and the slew at the pin, rounded to 6 decimals. The engine fills fanout and capacitance on driver output rows only and leaves them blank on an endpoint input row and on a clock pin row; a blank column is `null`, never `0` (an engine `0.000000`, such as the slew of an un-annotated input port, is reported as `0.0`). `cap_pf` is in pF whatever the Liberty capacitance unit is: the session reads the engine's own scale (`::sta::unit_scale`) and reports `null` when an engine does not expose it. `slew_ns` is scaled the same way. |
| `stages.status` | `"ok"` or `"unavailable"`. Never fabricated: the table is bound to the record it is attached to by two gates (each stage's `path_ns` equals the previous stage's plus its own `incr_ns`; and the table's `data arrival time` minus `data required time` must reproduce the record's `slack_ns` — `arrival − required == −slack_ns` on the setup side, `== slack_ns` on the hold/removal side — the same 1e-4 ns tolerance the worst-path records use). Any failed gate, a missing pin row, an engine error, a record whose `status` is not `"ok"`, or a side the engine found no path for reports `"unavailable"` with that fact in `reason`, `stages: null`. |

**Same path, not another.** The stage query re-runs the worst-path query
(`find_timing_paths -path_delay <side> -group_path_count 1
-endpoint_path_count 1`, same session, same constraints), reduces it to the
one minimum-slack path end — the row `worst_setup_path` / `worst_hold_path`
reports — and pins `report_checks -to <that endpoint>` to it, so the table
cannot drift to a different path; the slack gate above re-checks the bind
rather than assuming it. An endpoint that two capture clocks reach is in two
path groups, and the engine prints one table per group, so the query passes
`-sort_by_slack` to put the reported path's table first (the
[`max_paths`](#worst-n-paths-of-a-selection-constraintsreport_pathsmax_paths-issue-11198)
rows' tables are queried the same way).

**Opt-in, and only what was asked.** Without the field the generated Tcl
emits no stage query at all and the response is byte-identical. The full
per-stage table scales with corners × paths, which is why it is not always
on; this field is only the resolution of the one path already reported.
Stage tables for more than that one path come from
[`max_paths`](#worst-n-paths-of-a-selection-constraintsreport_pathsmax_paths-issue-11198);
a table for every path group's worst path comes from
[`report_path_group_stages`](#stage-tables-for-every-path-group-constraintsreport_path_group_stages-issue-11855).

### Response: `worst_paths_by_group` (issue #5424)

`worst_setup_path` / `worst_hold_path` are the **minimum-slack** row of the
per-path-group query above. `worst_paths_by_group` is that query's *whole*
result — the same rows, unreduced — on the single-corner response and on
every `corners[]` entry:

```json
"worst_paths_by_group": {
  "status": "ok",
  "reason": null,
  "setup": [
    { "check_type": "recovery", "engine_check_role": "recovery",
      "startpoint": "rst_n", "endpoint": "ff_a/RESET_B",
      "startpoint_register_net": null, "endpoint_register_net": "q_a", "slack_ns": -0.41 },
    { "check_type": "setup", "engine_check_role": "setup",
      "startpoint": "b_in", "endpoint": "ff_b/D",
      "startpoint_register_net": null, "endpoint_register_net": "q_b", "slack_ns": 0.69875 }
  ],
  "hold": [
    { "check_type": "removal", "engine_check_role": "removal",
      "startpoint": "rst_n", "endpoint": "ff_a/RESET_B",
      "startpoint_register_net": null, "endpoint_register_net": "q_a", "slack_ns": -0.29559 },
    { "check_type": "hold", "engine_check_role": "hold",
      "startpoint": "bus[1]", "endpoint": "ff_bus1/D",
      "startpoint_register_net": null, "endpoint_register_net": "q_bus[1]", "slack_ns": -0.17228 }
  ]
}
```

Each side is sorted ascending by `slack_ns` — worst first, so `setup[0]`
names the same path `worst_setup_path` does and `hold[0]` the same path
`worst_hold_path` does. Rows of equal slack keep the engine's own order.
Entry fields are the identity fields of a `worst_*_path` record
(`check_type` through `slack_ns`, same `_CHECK_ROLE_TYPES` mapping, same
5-decimal rounding); the cross-check fields (`status`,
`consistent_with_aggregate`, `reason`) are not repeated per entry, because
only the head row can bind the session aggregate.

| Field | Meaning |
| --- | --- |
| `status` | `"ok"`: the rows parsed. A side the engine found no constrained path on is an **empty list** with `status: "ok"` — not a failure. `"unavailable"`: the engine's path introspection failed or its output was missing or malformed, so both lists are empty and `reason` says why (the same reason the `worst_*_path` records report). Rows are never partially reported. |
| `reason` | A human-readable reason when `status` is `"unavailable"`. Otherwise `null`. |
| `setup` / `hold` | The setup-side (`-path_delay max`) and hold-side (`-path_delay min`) rows, worst first. |

**Reading a data-only setup WNS.** The setup side spans three check families
(data setup, asynchronous recovery, clock-gating setup — see "Violation
counts: check families" above), and `worst_slack_ns` is the aggregate over
all three. When the worst recovery check is worse than every data path, that
aggregate describes the **reset network**. The worst path can fall outside
the paths eligible for the clock-frequency estimate, so `worst_slack_ns`
alone cannot reconstruct `fmax_mhz`. Filter the setup rows by `check_type`
to read the data-path slack.

```python
setup_rows = response["worst_paths_by_group"]["setup"]
data_setup_wns = next(
    (row["slack_ns"] for row in setup_rows if row["check_type"] == "setup"), None
)  # None => no data setup path in this session, not "0 slack"
```

The field is additive: `worst_slack_ns`, `total_negative_slack_ns`, both
violation counts and `worst_*_path` are **unchanged** by it — it adds no
engine query; it is the rows the session already parsed.

Use the data setup row to identify the path: `startpoint` and `endpoint`
are its two ends. The response carries no launch/capture clock-edge data —
neither a group row nor a `worst_*_path.stages` block reports the edges —
and that edge pair is what decides whether the data gets a full clock
period to propagate in or half of one. To read it, run the full path report
in a separate OpenSTA/OpenROAD session on the same inputs (same netlist,
corner Liberty and constraints, written as plain SDC), selecting the path
by the row's own fields:
`report_checks -path_delay max -from <startpoint> -to <endpoint> -digits 6`.
That report's clock lines — `clock clk (rise edge)` at the launch time,
and again at the capture time — are the edge pair (verified on the boundary
netlist below, where the report's slack matches the row's `0.69875`).

### Stage tables for every path group: `constraints.report_path_group_stages` (issue #11855)

`report_path_stages` stages one path per side: the session's worst. A path
group that is not the worst has a row in `worst_paths_by_group` with neither a
group name nor a table. With `report_path_group_stages: true`, every path
group's worst path gets both:

```json
"constraints": { "...": "...", "report_path_group_stages": true }
```

```json
"path_group_stages": {
  "status": "ok",
  "reason": null,
  "setup": [
    { "path_group": "clk_b",
      "check_type": "setup", "engine_check_role": "setup",
      "startpoint": "ff0/Q", "endpoint": "fb0/D",
      "startpoint_register_net": "n0", "endpoint_register_net": "m0",
      "slack_ns": 0.51047,
      "stages": { "status": "ok", "reason": null, "stages": [ "..." ] } },
    { "path_group": "gated clock",
      "check_type": "clock_gating_setup", "engine_check_role": "clock gating setup",
      "startpoint": "ff_en/Q", "endpoint": "u_gate/B",
      "startpoint_register_net": "en", "endpoint_register_net": null,
      "slack_ns": 3.72589,
      "stages": { "status": "ok", "reason": null, "stages": [ "..." ] } }
  ],
  "hold": [ "..." ]
}
```

- **Path groups** are the engine's own: one per clock that captures a path,
  plus `asynchronous` (recovery and removal), `gated clock`, `path delay` and
  any other group the engine lists. A group with no constrained path on a side
  has no row on that side. A clock named like a built-in group (a port called
  `asynchronous`) gives two rows with the same `path_group`, one for each
  group; `check_type` and `endpoint` tell them apart.
- **Rows** are sorted worst slack first (engine order on ties). Entry fields
  are those of a `worst_paths_by_group` row, plus `path_group` and `stages`.
- **`stages`** is the block of
  ["Per-stage delay breakdown"](#per-stage-delay-breakdown-constraintsreport_path_stages-issue-5783):
  the same columns and the same two consistency gates. A failed gate, a failed
  report or a missing table is `"unavailable"` with a `reason` and
  `stages: null`, never another path's table.
- **`status`** is `"ok"` when the path queries ran and their output is
  complete (both lists can be empty), or `"unavailable"` with both lists empty
  and a `reason`. The rows are never partially reported.
- **Cost** is one `find_timing_paths` per path group and side, without a
  `-from`, in the main session. Each table is printed from a path end that
  query returned, with no second search, so two checks ending on one pin keep
  their own tables. The number of queries does not depend on the design size;
  what one query costs depends on the design.
- **Text output** is one line per row:

  ```text
  path_group_stages.setup[0]: path_group=clk_b setup ff0/Q -> fb0/D slack_ns=0.51047
  ```

  The stage tables stay JSON-only; a row without one says so on its line.

### Response: `violating_endpoints` (issue #7418)

`setup_violation_count` / `hold_violation_count` say **how many** endpoints
violate; `worst_paths_by_group` names only the single worst path per group.
With tens of violating endpoints, a consumer cannot tell whether the rest
share a startpoint or a clock-domain class without scraping the retained
engine log. `max_violating_endpoints` closes that gap with a bounded,
opt-in list — the same population the counts measure, one row per endpoint
per path group, worst slack first:

```json
"constraints": { "...": "...", "max_violating_endpoints": 10 }
```

```json
"violating_endpoints": {
  "status": "ok",
  "reason": null,
  "setup": [
    { "check_type": "output_setup", "engine_check_role": "output setup",
      "startpoint": "b", "endpoint": "y2",
      "startpoint_register_net": null, "endpoint_register_net": null, "slack_ns": -0.17954,
      "path_group": "oclk1" }
  ],
  "setup_truncated": false,
  "hold": [
    { "check_type": "removal", "engine_check_role": "removal",
      "startpoint": "rst_n", "endpoint": "ff_a/RESET_B",
      "startpoint_register_net": null, "endpoint_register_net": "q_a", "slack_ns": -0.29559,
      "path_group": "asynchronous" },
    { "check_type": "hold", "engine_check_role": "hold",
      "startpoint": "bus[1]", "endpoint": "ff_bus1/D",
      "startpoint_register_net": null, "endpoint_register_net": "q_bus[1]", "slack_ns": -0.17228,
      "path_group": "clk" }
  ],
  "hold_truncated": false
}
```

| Field | Meaning |
| --- | --- |
| `status` | `"ok"`: the rows parsed and each side agrees with its violation count. For a truncated side, the count must cover every row the engine returned before trimming. For a complete side, the count must equal the list length. `"inconsistent"`: a side disagrees with its count — the lists are still reported, and `reason` names the side (mirroring the `worst_*_path` aggregate cross-check), never a silently short list. `"unavailable"`: the engine query failed or its output was missing or malformed — both lists empty, `reason` says why, rows are never partially reported. |
| `reason` | A human-readable reason when `status` is not `"ok"`. Otherwise `null`. |
| `setup` / `hold` | At most N violating endpoints on that side, worst slack first (engine order kept on ties), each row unique per endpoint per path group — only negative-slack rows appear, including async recovery/removal and clock-gating checks labelled by their own `check_type` (same `_CHECK_ROLE_TYPES` mapping and 5-decimal rounding as `worst_paths_by_group`). Entries carry the `path_group` the row was found in. |
| `setup_truncated` / `hold_truncated` | `true` iff more violating endpoints exist on that side than were listed — "first N", not "all of them". Untruncated, the list length equals that side's violation count; that equality is what the `status` cross-check enforces. |

**Bounded, and opt-in because of it.** The list scales with the number of
violating endpoints, so it is never emitted without the knob — an omitted
request generates no Tcl for it and its response is byte-identical. The
engine is queried for cap+1 rows **per path group**
(`find_timing_paths -path_group <group> -group_path_count <N+1>
-endpoint_path_count 1 -slack_max 0 -sort_by_slack`, iterated over
`sta::path_group_names` because path ends expose no group-name property),
then the Python side re-sorts globally — the engine only orders within a
group — and trims to N; the surplus row is what makes `*_truncated`
derivable without a second query.

### Boundary example

Here is the request above on a small netlist, `tests/fixtures/sta_worst_paths/`:
`a_in`/`b_in` drive data flops, `rst_n` drives the `RESET_B` of `ff_a`, and
`bus[0..1]` drive two flops. `rst_n` and `bus[0]` take the `0.0` scalar
default. At `tt_025C_1v80` the response reports:

- `worst_hold_path`: `removal`, `rst_n → ff_a/RESET_B`, `-0.29559` ns. The
  worst hold-side check is the async-reset removal check, not a boundary
  data port.
- `worst_setup_path`: `setup`, `b_in → ff_b/D`, `0.69875` ns. This is the
  boundary port with the large `max_ns`.
- `hold_violation_count: 2`, meaning the removal check plus the `bus[1]`
  data hold driven by its `-0.2` min-only delay.

These values were compared against direct engine queries
(`find_timing_paths -from [get_ports X]`) with the same constraints written
as plain SDC. Those queries show `a_in` hold `+0.33` ns and `b_in` hold
`+0.08` ns, which are the boundary ports' own margins. They also show no
setup path at all from `bus[1]` (min-only) and no hold check on `q_a`
(max-only).

### Per-port path queries: `constraints.report_ports` (issue #3042)

`worst_*_path` is the *global* worst path end, so when an unrelated check is
worse (the `rst_n` removal check above) a boundary port's own margin is not in
the response. Name the ports to ask about:

```json
"constraints": { "...": "...", "report_ports": ["a_in", "b_in"] }
```

Each corner then carries `port_paths`, in request order. For the boundary
example at `tt_025C_1v80` (`a_in` values as measured by the direct engine
query; `engine_check_role` and the two `*_register_net` fields are also
present in each record, omitted here):

```json
"port_paths": {
  "a_in": {
    "direction": "input",
    "setup": { "status": "ok", "check_type": "setup", "startpoint": "a_in", "endpoint": "ff_a/D", "slack_ns": 1.29511, "consistent_with_aggregate": null, "reason": null,
               "arrival_ns": 0.6, "arrival_edge": "fall", "slew_ns": 0.0, "launch_clock": "clk", "launch_clock_edge": "rise" },
    "hold":  { "status": "ok", "check_type": "hold",  "startpoint": "a_in", "endpoint": "ff_a/D", "slack_ns": 0.33143, "consistent_with_aggregate": null, "reason": null,
               "arrival_ns": 0.3, "arrival_edge": "rise", "slew_ns": 0.0, "launch_clock": "clk", "launch_clock_edge": "rise" }
  }
}
```

The global `worst_hold_path` is still `rst_n → ff_a/RESET_B`.

- **What is queried.** For each port, `find_timing_paths -from [get_ports X]`
  for an `input` port and `-to [get_ports X]` for an `output` port. An `inout`
  port is queried both ways and the minimum slack wins. Each query uses
  `-path_delay max|min -group_path_count 1 -endpoint_path_count 1`, so the
  output grows with the number of requested ports and path groups, never with
  design size. For an output port the record's `endpoint` is the port.
  `direction` is `input`, `output` or `inout`.
- **Records.** Each `setup`/`hold` record has the shape documented above, plus
  the five arrival fields below.
  There is no per-port aggregate to compare with, so
  `consistent_with_aggregate` is always `null` and `status` is never
  `"inconsistent"`. A side with no constrained path (for example the setup side
  of a `min_ns`-only input) is `"no_paths"` with null identity fields, never
  omitted. If the engine query fails, both records are `"unavailable"` with a
  `reason`; no path is fabricated.
- **Arrival fields** (issue #11786; `port_paths` records only). All five
  describe the one path end that supplies the record's `slack_ns`, also for an
  `inout` port and for a port with several path groups.

  | Field | Meaning |
  |---|---|
  | `arrival_ns` | Data arrival time at the endpoint: the path report's `data arrival time`. |
  | `arrival_edge` | Data transition at the endpoint, `rise` or `fall`. |
  | `slew_ns` | Slew of that transition at the endpoint. With no input transition or driving cell, the engine can report `0.0` at the input port itself. The endpoint after a buffer can still have nonzero slew. |
  | `launch_clock` | Name of the clock that launches the path. |
  | `launch_clock_edge` | `rise` or `fall`, the edge of that clock's own waveform. A register behind a clock inverter launches on `fall` (the engine's path report writes this `clock clk' (rise edge)`). |

- **Time reference.** `arrival_ns` uses the same reference as the engine's
  path report for that check. It includes the data path delay and any input
  delay.
  - For a **clock-relative check**, the time is on the clock waveforms' axis.
    It includes the launch edge time, even for a falling edge or a later
    cycle, plus source latency and, under a propagated clock, network latency.
  - For an **absolute `path_delays` bound** (`max` or `min`), the time is
    measured from the launch edge. With `ignore_clock_latency: true` the
    engine also excludes launch clock latency. For example, a path launched
    at 2 ns with 0.26151 ns of clock-to-output delay under an ideal clock
    reports 2.26151 ns for ordinary setup and 0.26151 ns under a `max` bound.
    A `max`-only bound leaves the hold check clock-relative.
- **It is the worst-slack path's arrival**, which is not necessarily the latest
  (`setup`) or earliest (`hold`) arrival over both transitions. For one
  transition's path, use [`report_paths`](#selected-path-queries-constraintsreport_paths-issue-10679)
  with `to_edge`.
- **`null`, never `0`.** A value the engine cannot give is `null`: an
  unclocked launch (a `path_delays` bound from an input with no input delay)
  has `launch_clock` and `launch_clock_edge` `null`. `no_paths` and
  `unavailable` records have `null` in all five.
- **Older reports.** Like every additive field these take part in
  `--check --rerun`, so a report with `port_paths` committed before they
  existed reads `drifted` until regenerated.
- **Errors.** Names are verified in the engine session exactly like the delay
  maps, before any timing is reported. A missing or ambiguous name (wildcard,
  whole bus) stops the run with `constraints.report_ports rejected: ...`.
- **Omitted means unchanged.** Without `report_ports` the generated Tcl and the
  response are byte-identical to before; there is no `port_paths` key.

### Per-instance path queries: `constraints.report_instances` (issue #5754)

`report_ports` reaches top-level design ports only; a hard macro's pins are
interior to the hierarchy, so the question that motivates timing it — *what
is the worst path through this macro instance?* — needs instance selection.
Name the instances to ask about:

```json
"constraints": { "...": "...", "report_instances": ["ff_a", "u_macro/u_core"] }
```

Each corner then carries `instance_paths`, in request order. For each
instance there are exactly four records — `into` (worst path **arriving at**
the instance's capture pins, `find_timing_paths -to` over those pins) and
`out_of` (worst path **launching from** its launch pins, `-from`), each with
`setup` and `hold`. For the boundary example at `tt_025C_1v80` (`ff_a`
values as measured by the direct engine query; `engine_check_role` and the
two `*_register_net` fields omitted here as above):

```json
"instance_paths": {
  "ff_a": {
    "into": {
      "setup": { "status": "ok", "check_type": "setup", "startpoint": "a_in", "endpoint": "ff_a/D", "slack_ns": 1.29511, "consistent_with_aggregate": null, "reason": null },
      "hold":  { "status": "ok", "check_type": "removal", "startpoint": "rst_n", "endpoint": "ff_a/RESET_B", "slack_ns": -0.29559, "consistent_with_aggregate": null, "reason": null }
    },
    "out_of": {
      "setup": { "status": "ok", "check_type": "output_setup", "startpoint": "ff_a/Q", "endpoint": "q_a", "slack_ns": 1.18789, "consistent_with_aggregate": null, "reason": null },
      "hold":  { "status": "no_paths", "check_type": null, "startpoint": null, "endpoint": null, "slack_ns": null, "consistent_with_aggregate": null, "reason": null }
    }
  }
}
```

The `into` query spans **every** pin that can capture a path: `ff_a` is a
`dfrtp`, so on the hold side its reset pin's async **removal** check — the
same check that is the global `worst_hold_path` — is worse than the `a_in`
data hold path and is what `into.hold` reports, under its own
`check_type` as always, never relabeled as data hold.

- **What is queried.** Per instance, one `-to` query over every pin that
  can capture a path (its `direction` is not `output`) and one `-from`
  query over every pin that can launch one (`direction` is not `input`) —
  the same rule `report_ports` applies to ports, so an `inout`/`bidirect`
  pin is queried on both sides. Each query uses
  `-path_delay max|min -group_path_count 1 -endpoint_path_count 1`. Output
  is bounded by `entries × 4` records — never by design size or the
  instance's pin count — while each record's `startpoint`/`endpoint` still
  names the specific pin. An instance with no pins of a direction simply
  reports `no_paths` on that side; nothing is guessed.
- **Records.** The same shape `worst_*_path` uses. There is no
  per-instance aggregate to compare with, so `consistent_with_aggregate` is
  always `null` and `status` is never `"inconsistent"`. A side with no
  constrained path is `"no_paths"` with null identity fields, never omitted.
  If the engine query fails for one instance, that instance's records are
  `"unavailable"` with a `reason` — and its siblings still report; no path
  is fabricated.
- **Errors.** Names are literal, never globs: they are checked against the
  design's instance enumeration in-session before any timing is reported,
  and an unknown name stops the run with
  `constraints.report_instances rejected: ...`.
- **Omitted means unchanged.** Without `report_instances` the generated Tcl
  and the response are byte-identical to before; there is no
  `instance_paths` key. The field composes with `report_ports` — an
  instance that is also reachable through a requested port keeps both
  records, independently.

### Selected path queries: `constraints.report_paths` (issue #10679)

The queries above each keep the worst path per port, per instance side or per
endpoint. A path that is not the worst at either of its ends is in none of
them, so a report cannot say whether it passes. Name both ends to ask about it:

```json
"constraints": { "...": "...", "report_instances": ["ff_fb"],
                 "report_paths": [
                   {"from": "ff_fb", "to": "ff_fb"},
                   {"from_port": "d_in", "to": "ff_fb"},
                   {"from": "ff_adj", "to": "ff_fb"}
                 ] }
```

Here `ff_fb` recaptures its own output through a long feedback loop, `d_in` is
muxed into the same `D` pin, and `ff_fb/Q` also drives `ff_adj/D`. On the hold
side `d_in` (0.62476 ns) is worse into `ff_fb` and `ff_adj` (0.34489 ns) is
worse out of it, so `instance_paths` does not contain the loop's hold path.
Each corner carries it in `selected_paths`, in request order (measured on
OpenROAD `26Q3-1510-g6cb3f2b704` at `tt_025C_1v80`; `engine_check_role` and
the two `*_register_net` fields are also present in each record, omitted here):

```json
"selected_paths": [
  {
    "index": 0, "from": "ff_fb", "through": null, "to": "ff_fb",
    "setup": { "status": "ok", "check_type": "setup", "startpoint": "ff_fb/Q", "endpoint": "ff_fb/D", "slack_ns": -0.54487, "consistent_with_aggregate": null, "reason": null },
    "hold":  { "status": "ok", "check_type": "hold",  "startpoint": "ff_fb/Q", "endpoint": "ff_fb/D", "slack_ns": 2.30726, "consistent_with_aggregate": null, "reason": null }
  },
  {
    "index": 1, "from_port": "d_in", "through": null, "to": "ff_fb",
    "setup": { "status": "ok", "check_type": "setup", "startpoint": "d_in", "endpoint": "ff_fb/D", "slack_ns": 1.12268, "consistent_with_aggregate": null, "reason": null },
    "hold":  { "status": "ok", "check_type": "hold",  "startpoint": "d_in", "endpoint": "ff_fb/D", "slack_ns": 0.62476, "consistent_with_aggregate": null, "reason": null }
  },
  {
    "index": 2, "from": "ff_adj", "through": null, "to": "ff_fb",
    "setup": { "status": "no_paths", "check_type": null, "startpoint": null, "endpoint": null, "slack_ns": null, "consistent_with_aggregate": null, "reason": null },
    "hold":  { "status": "no_paths", "check_type": null, "startpoint": null, "endpoint": null, "slack_ns": null, "consistent_with_aggregate": null, "reason": null }
  }
]
```

- **Selectors.** The keys, grammar and in-session resolution are those of
  [Multicycle paths](#multicycle-paths-constraintsmulticycle_paths-issue-6921):
  `from`/`to` name registers or pins, `from_port`/`to_port` top-level ports,
  `through` pins, and `from_edge`/`to_edge` restrict an end to one edge. A
  selector may match several objects; the record is the worst path of the whole
  selection. The record echoes the keys as requested.
- **What is queried.** Per entry, `find_timing_paths -from <sel> [-through
  <sel>] -to <sel> -path_delay max|min -group_path_count 1
  -endpoint_path_count 1`, so the output grows with the number of entries and
  path groups, never with design size. It runs in the corner's main session
  with every other report: after `read_spef`, with the requested
  `multicycle_paths` and false paths applied.
- **Read-only.** The query emits no timing exception and runs no extra engine
  session, and every other response field, `sdc_drift` included, is what the
  same request gives without it. The one exception is
  `provenance.request_sha256`, the digest of the request itself.
- **Records.** The same shape `worst_*_path` uses. There is no
  per-selection aggregate to compare with, so `consistent_with_aggregate` is
  always `null` and `status` is never `"inconsistent"`. A side with no timed
  path is `"no_paths"` with null identity fields, never the global worst path
  and never a request error, unlike a `multicycle_paths` entry, which must
  select a timed path. That includes a pin that exists but starts or ends no
  path (a combinational output as `from`) and a path a false path removed. If
  the engine query fails for one entry, both its records are `"unavailable"`
  with a `reason`, and the other entries still report.
- **Errors.** A malformed entry or an unknown key (`setup` and `hold`
  included) is rejected before the engine runs. A selector that matches nothing
  and an unclocked register stop the session before any timing is reported,
  with `constraints.report_paths rejected: constraints.report_paths[<i>]...`.
- **Omitted means unchanged.** Without `report_paths` the generated Tcl and the
  response are byte-identical to before; there is no `selected_paths` key.
- **More than one path per side.** `max_paths` (issue #11198) turns an entry
  into a ranked list with stage tables over data pins; see
  [Worst-N paths of a selection](#worst-n-paths-of-a-selection-constraintsreport_pathsmax_paths-issue-11198).

### Worst-N paths of a selection: `constraints.report_paths[].max_paths` (issue #11198)

`setup` / `hold` name one path per selection. To rank a netlist's critical
paths, add `max_paths` to the entry and, where the ends are "every register",
say so with `from_registers` / `to_registers` instead of a pattern:

```json
"constraints": { "...": "...",
                 "report_paths": [
                   {"from_registers": true, "to_registers": true, "max_paths": 5},
                   {"from_port": "d_in", "to_registers": true, "max_paths": 3},
                   {"from": "ff0", "to": "ff_r", "max_paths": 2}
                 ] }
```

Each corner carries, per such entry, its `setup`/`hold` records and a
`worst_paths` block (measured on OpenROAD `26Q3-1510-g6cb3f2b704` at
`tt_025C_1v80`, netlist estimate; `engine_check_role`, the two
`*_register_net` fields and the hold rows omitted here):

```json
{
  "index": 0, "from_registers": true, "through": null, "to_registers": true,
  "max_paths": 5,
  "setup": { "status": "ok", "check_type": "setup", "startpoint": "ff0/Q",
             "endpoint": "ff3/D", "slack_ns": 3.47506,
             "consistent_with_aggregate": null, "reason": null },
  "hold":  { "status": "ok", "check_type": "hold", "startpoint": "ff0/Q",
             "endpoint": "ff1/D", "slack_ns": 0.41627,
             "consistent_with_aggregate": null, "reason": null },
  "worst_paths": {
    "status": "ok",
    "reason": null,
    "setup": [
      { "status": "ok", "check_type": "setup", "startpoint": "ff0/Q",
        "endpoint": "ff3/D", "slack_ns": 3.47506,
        "consistent_with_aggregate": null, "reason": null,
        "stages": { "status": "ok", "reason": null, "stages": [
          { "pin": "ff0/Q", "cell": "sky130_fd_sc_hd__dfrtp_1",
            "incr_ns": 0.35952, "path_ns": 0.35952,
            "fanout": 5, "cap_pf": 0.01204, "slew_ns": 0.120131 },
          { "pin": "u_inv/Y", "cell": "sky130_fd_sc_hd__inv_1",
            "incr_ns": 0.046152, "path_ns": 0.405672,
            "fanout": 1, "cap_pf": 0.001949, "slew_ns": 0.032883 },
          { "pin": "ff3/D", "cell": "sky130_fd_sc_hd__dfrtp_1",
            "incr_ns": 0.0, "path_ns": 0.405672,
            "fanout": null, "cap_pf": null, "slew_ns": 0.032883 } ] } },
      { "status": "ok", "check_type": "setup", "startpoint": "ff0/Q",
        "endpoint": "ff1/D", "slack_ns": 3.47828, "...": "..." }
    ],
    "hold": [ { "status": "ok", "check_type": "hold", "startpoint": "ff0/Q",
                "endpoint": "ff1/D", "slack_ns": 0.41627, "...": "..." } ]
  }
}
```

Above, `ff0/Q` drives `ff1/D`, `ff2/D`, `ff_r/D`, `ff_r/RESET_B` and an
inverter into `ff3/D`. The second-worst endpoint is a row of its own, and the
unbuffered net shows as `fanout: 5` on the launch stage.

- **The bound.** `max_paths` is an integer from 1 to 100; anything else,
  `true` and `null` included, is a request error naming the entry (omit the
  key for the one-record query). Per side the engine
  is asked for up to N paths per path group and one per endpoint; the rows
  are then merged over the path groups, sorted worst first (engine order kept
  on ties), cut to one per endpoint and to N, so N bounds the whole
  selection, not each group. The row at rank 0 is what `setup` / `hold`
  report. A side with fewer than N endpoints lists what it has; one with no
  timed path is an empty list under `status: "ok"`.
- **Register ends are data pins.** A register selected by `to_registers` or
  by a `to` pattern contributes only its data inputs. Clock and asynchronous
  set/reset pins on that instance stay out of the ranking, even when the same
  wildcard matches those pins. A pin matched independently of its owning
  register retains its own timing checks. For example, `"to": "*"` ranks data
  paths into the matched registers, while `"to": "ff_r/RESET_B"` includes
  recovery and removal checks on that pin. An entry with neither `max_paths`
  nor a `*_registers` end keeps its one-record behavior and can report the
  worst asynchronous check on a matched register.
- **`from_registers` / `to_registers`.** Every clocked register of the linked
  design that is not a **hard macro**: an instance of a cell supplied through
  `request.macros` (its `cell`). A register is what the engine's own
  `all_registers` lists -- flip-flops and latches, a hard macro included when
  its Liberty has a clocked output arc -- and *clocked* means its clock pin
  carries an applied clock; an unclocked register is skipped, not a request
  error, and a design with no such register is `no_paths`. The keys are
  alternatives to `from` / `from_port` and `to` / `to_port` (exactly one per
  side), `true` only, and compose with `through` and `from_edge` / `to_edge`.
  Only `report_paths` takes them.
- **Stage tables.** Every row carries the `stages` block of
  ["Per-stage delay breakdown"](#per-stage-delay-breakdown-constraintsreport_path_stages-issue-5783)
  -- the same two consistency gates, `unavailable` with a `reason` when one
  fails or the engine printed no table for that path. The stage query keeps
  the selection's launch objects, edge qualifiers and `through` constraint,
  and narrows the capture end to the ranked row's endpoint. On a launch
  register, `from_edge` selects the clock edge, which can launch either data
  transition at Q. The table must contain the row's startpoint and endpoint
  and reproduce its slack. These tables are included with `max_paths`;
  `report_path_stages` controls the two global `worst_*_path` records.
- **Status.** `worst_paths.status` is `"ok"` when the entry's query ran, or
  `"unavailable"` with both lists empty and a `reason` when the engine query
  failed or its rows were missing or malformed; rows are never partially
  reported. An engine without `all_registers -async_pins` cannot resolve a
  register end and reports `unavailable`, never a list that might hold a
  reset check.
- **Same session, read-only.** The query runs beside every other path record
  (after `read_spef`, with the request's exceptions applied), emits no
  exception, adds no engine session, and leaves every other response field as
  the same request gives without it. It scales with entries × path groups × N
  stage tables per side, never with design size.
- **Omitted means unchanged.** An entry without `max_paths` and without a
  `*_registers` end is the [one-record query](#selected-path-queries-constraintsreport_paths-issue-10679)
  as before; the block is not emitted and there is no `max_paths` or
  `worst_paths` key. A `*_registers` end without a bound gets the data-pin
  records only.
- **Text output.** The selection line shows `max_paths` and the register
  ends; then one line per row, worst first. The stage tables stay JSON-only:

  ```
  selected_paths[0]: from_registers=True to_registers=True max_paths=5
  selected_paths[0].setup: setup ff0/Q -> ff3/D slack_ns=3.47506 (ok)
  selected_paths[0].hold: hold ff0/Q -> ff1/D slack_ns=0.41627 (ok)
  selected_paths[0].worst_paths.setup[0]: setup ff0/Q -> ff3/D slack_ns=3.47506
  selected_paths[0].worst_paths.setup[1]: setup ff0/Q -> ff1/D slack_ns=3.47828
  ```

### Register-to-register paths: `constraints.report_reg_to_reg` (issue #10955)

`worst_slack_ns`, `worst_setup_path` and `worst_paths_by_group` reduce over
every constrained path, port paths included. When a block's input and output
budgets are assumed rather than known, the figure that does not depend on
the assumptions is the slack between its registers alone — what a
hand-written OpenSTA session reads with `report_checks -from [all_registers]
-to [all_registers]`. Ask for it:

```json
"constraints": { "...": "...", "report_reg_to_reg": true }
```

Each corner then carries `reg_to_reg`, in the shape of
`worst_paths_by_group`. Measured at `tt_025C_1v80` on
`tests/fixtures/sta_reg_to_reg/reg_to_reg.v`, a 2 ns clock with a 1.6 ns
arrival on `slow_in`:

```json
"reg_to_reg": {
  "status": "ok",
  "reason": null,
  "setup": [
    { "check_type": "setup", "engine_check_role": "setup",
      "startpoint": "ff2/Q", "endpoint": "u_mac/D",
      "startpoint_register_net": "n2", "endpoint_register_net": "mac_q",
      "slack_ns": 1.52265 },
    { "check_type": "recovery", "engine_check_role": "recovery",
      "startpoint": "ff5/Q", "endpoint": "ff_rst/RESET_B",
      "startpoint_register_net": "rst_q", "endpoint_register_net": "q_rst",
      "slack_ns": 1.92641 }
  ],
  "hold": [
    { "check_type": "removal", "engine_check_role": "removal",
      "startpoint": "ff5/Q", "endpoint": "ff_rst/RESET_B",
      "startpoint_register_net": "rst_q", "endpoint_register_net": "q_rst",
      "slack_ns": -0.02014 },
    { "check_type": "hold", "engine_check_role": "hold",
      "startpoint": "ff2/Q", "endpoint": "u_mac/D",
      "startpoint_register_net": "n2", "endpoint_register_net": "mac_q",
      "slack_ns": 0.2202 }
  ]
}
```

The same session's `worst_setup_path` is `slow_in → ff3/D` at `0.29875` ns,
a port path. Between registers the worst data setup path has `1.52265` ns of
slack, and it ends at `u_mac`, a hard macro whose Liberty has a clocked
output arc and a setup arc on its input.

- **What is queried.** Per side, one
  `find_timing_paths -from [all_registers] -to [all_registers] -path_delay
  max|min -group_path_count 1 -endpoint_path_count 1`. It returns the worst
  path end of every path group among the paths that launch from a listed
  register and capture at one, so output grows with the number of path
  groups, never with design size. `all_registers` lists flip-flops and
  latches. A hard macro is listed when its Liberty has a clocked output arc
  (`rising_edge` / `falling_edge`), with or without an `ff` group. A macro
  with only setup/hold arcs is not listed, and neither is an integrated
  clock gate nor a gating AND.
- **What is left out.** A path that a register launches into an instance
  outside that list is not a row, however small its slack: into a macro
  with only setup/hold arcs (a DAC with registered digital inputs, say),
  into the enable of an integrated clock gate, or into the enable of a
  plain gating cell (the `clock_gating_setup` / `clock_gating_hold` checks).
  Name those instances in
  [`constraints.report_instances`](#per-instance-path-queries-constraintsreport_instances-issue-5754)
  to read the worst path into each. That record can be a port path, so check
  its `startpoint`.
- **Rows.** The same fields and ordering as `worst_paths_by_group`, each
  labelled by its own `check_type`. An asynchronous reset that a register
  launches (`ff5/Q` above) is a `recovery` / `removal` row of its own path
  group, so it cannot hide the data setup figure. Filter by `check_type` to
  read one family:

  ```python
  rows = response["reg_to_reg"]["setup"]
  data_setup = next(
      (row["slack_ns"] for row in rows if row["check_type"] == "setup"), None
  )  # None => no register-to-register data path in this session, not "0 slack"
  ```

- **No port rows.** `-from` and `-to` both select registers, so a path an
  input port launches or an output port captures is never a row. Above,
  `slow_in → ff3/D` and the port-driven reset `rst_n → ff_prst/RESET_B` are
  in `worst_paths_by_group` and not here.
- **Latch time borrowing.** A transparent latch can still carry a port
  budget into a row. When data that a port launches borrows time through a
  latch, the setup-side row that starts at the latch (`lat/Q`) includes the
  borrowed time, so its slack depends on that port's input delay. Measured
  on a port, latch, flip-flop chain: 0.4 ns more input delay, 0.4 ns less
  slack on the `lat/Q` row.
- **Status.** `"ok"` means the query ran. It does not mean that every
  register-to-register path was covered: an empty side says the engine found
  no path between the instances it lists, and the paths under "What is left
  out" can still exist. A design with no listed register reports two empty
  lists: the engine refuses an empty `-from`/`-to`, so
  nothing is queried, and that is an empty result, not a failure.
  `"unavailable"` with both lists empty and a `reason` means the query
  failed or its rows were missing or malformed; rows are never partially
  reported. No aggregate is measured over these paths, so the rows carry no
  `consistent_with_aggregate`.
- **Same session.** The query runs beside every other path record, after
  `read_spef` and after the request's `multicycle_paths` and
  `false_path_*` exceptions, so a row is the slack that session measured. A
  path that is also its group's global worst carries the same `slack_ns` in
  `worst_paths_by_group`, and a 2× setup multicycle on a
  register-to-register path adds exactly one clock period to its row
  (measured live).
- **Omitted or false.** Both generate the same Tcl and timing results.
  The response omits `reg_to_reg` because the query did not run. An explicit
  `false` changes `provenance.request_sha256` because the digest covers the
  entire request (issue #11143).
- **Text output.** One line per row, worst first, or the status and reason
  when no row was read. A side with no path prints no line:

  ```
  reg_to_reg.setup[0]: setup ff2/Q -> u_mac/D slack_ns=1.52265
  reg_to_reg.setup[1]: recovery ff5/Q -> ff_rst/RESET_B slack_ns=1.92641
  reg_to_reg.hold[0]: removal ff5/Q -> ff_rst/RESET_B slack_ns=-0.02014
  reg_to_reg.hold[1]: hold ff2/Q -> u_mac/D slack_ns=0.2202
  ```

### Path classes: `constraints.report_path_classes` (issue #11747)

`setup_violation_count`, `hold_violation_count` and the two `worst_*_path`
records reduce over every constrained path. When the input paths fail -- or
are only budgeted conditionally -- the response cannot say how the paths
between registers did, and when everything passes it cannot say that each
kind of path was timed at all. Ask for the split:

```json
"constraints": { "...": "...", "report_path_classes": true }
```

Each corner then carries `path_classes`. Measured at `tt_025C_1v80` on
`tests/fixtures/sta_path_classes/classes.v`, a 2 ns clock with 0.1 ns of
input and output delay and a 0.5 ns arrival on the reset:

```json
"path_classes": {
  "status": "ok",
  "reason": null,
  "reg_to_reg": {
    "setup": { "reachable_endpoints": 1, "timed_endpoints": 1,
      "violating_endpoints": 0,
      "worst_path": { "check_type": "setup", "engine_check_role": "setup",
        "startpoint": "ff_a/Q", "endpoint": "ff_b/D",
        "startpoint_register_net": "n1", "endpoint_register_net": "q",
        "slack_ns": 1.54098 } },
    "hold": { "reachable_endpoints": 1, "timed_endpoints": 1,
      "violating_endpoints": 0,
      "worst_path": { "check_type": "hold", "engine_check_role": "hold",
        "startpoint": "ff_a/Q", "endpoint": "ff_b/D",
        "startpoint_register_net": "n1", "endpoint_register_net": "q",
        "slack_ns": 0.38927 } }
  },
  "input_to_reg": {
    "setup": { "reachable_endpoints": 1, "timed_endpoints": 1,
      "violating_endpoints": 0,
      "worst_path": { "check_type": "setup", "engine_check_role": "setup",
        "startpoint": "d_in", "endpoint": "ff_a/D",
        "startpoint_register_net": null, "endpoint_register_net": "n1",
        "slack_ns": 1.79875 } },
    "hold": { "...": "..." }
  },
  "input_to_async": {
    "setup": { "...": "worst_path is recovery rst_n -> ff_b/RESET_B at 1.72827" },
    "hold": { "...": "..." }
  },
  "reg_to_output": {
    "setup": { "...": "worst_path is output_setup ff_b/Q -> q at 1.58789" },
    "hold": { "...": "..." }
  },
  "outside_classes": {
    "setup": { "timed_endpoints": 0, "violating_endpoints": 0, "worst_path": null },
    "hold": { "timed_endpoints": 0, "violating_endpoints": 0, "worst_path": null }
  }
}
```

With a 1.9 ns arrival on `d_in` instead, `input_to_reg.setup` reads
`violating_endpoints: 1` with a worst path at `-0.00125` ns, the session's
`worst_setup_path`, while `reg_to_reg.hold` still reads `1` timed, `0`
violating and a worst path at `0.38927` ns: the input class failed and
register-to-register hold was timed and passed.

- **The classes.** Membership is by *launch kind x capture kind*, in the
  engine's own objects:

  | Class | Launches from (`-from`) | Captures at |
  |---|---|---|
  | `reg_to_reg` | `[all_registers -output]` | `[all_registers -data]` |
  | `input_to_reg` | `[all_inputs -no_clocks]` | the data pins minus the async ones |
  | `input_to_async` | `[all_inputs -no_clocks]` | `[all_registers -async]` |
  | `reg_to_output` | `[all_registers -output]` | `[all_outputs]` |

  Each launch kind is queried on its own, and every path end goes to the
  class of its launch kind and endpoint. Every other clock source -- a clock
  port, or a generated clock's source pin that is not a register output --
  is a third launch kind, for paths that use the clock as data.

  `reg_to_reg` is the population of the `reg_to_reg` block (#10955), so
  the same rules hold: a hard macro counts as a register when its Liberty
  has a clocked output arc, and a latch is a register (its data pin is an
  `input_to_reg` capture under `latch_setup`, its output a `reg_to_reg`
  launch). Where the edge cases land:

  - An asynchronous reset that a **register** launches is a `reg_to_reg`
    row with `check_type: "recovery"` / `"removal"`. One that an **input
    port** launches is `input_to_async`. A port-launched data path is
    `input_to_reg`; the two input classes never share an endpoint.
  - An `inout` port is in `all_inputs` and `all_outputs`, so it launches
    the two input classes and captures `reg_to_output`.
  - An input-to-output path (a port launching and an output port
    capturing) is in no class: it is `outside_classes`.
  - A clock used as data (a clock sampled by a register, or driving logic
    to an output), from a clock port or from a generated clock's source pin,
    is in neither input class, which start from `all_inputs -no_clocks`: it
    is `outside_classes`. The registers that clock drives stay in the
    register classes. A generated clock declared on a register output stays
    a register launch.
  - A path into a macro with only setup/hold arcs, into the enable of an
    integrated clock gate, or into the data input of a gating cell (the
    inferred `clock_gating_setup` / `clock_gating_hold` checks) is in no
    class: it is `outside_classes`. Name those instances in
    [`constraints.report_instances`](#per-instance-path-queries-constraintsreport_instances-issue-5754)
    to read the worst path into each.

- **What is counted.** Per side (`setup` is `-path_delay max`, `hold` is
  `min`):

  - `reachable_endpoints` -- the endpoints of the class that combinational
    logic can reach from its startpoints, before any timing: the engine's
    structural `get_fanout` walk intersected with the class's endpoint
    set. The walk would end at a pin with an inferred clock-gating check
    (any gate the clock feeds, an OR into a register's data pin included),
    so those checks are switched off for the walk alone and restored before
    any timing. The same figure on both sides. A cut path, an undelayed input, an
    unclocked register and an output port with no `output_delay` all leave
    an endpoint reachable.
  - `timed_endpoints` -- the endpoints of the class the session produced a
    path end for on that side, distinct endpoints. `timed < reachable` is
    the signal of a cut: with `false_path_from: ["d_in"]` on the fixture
    above, `input_to_reg` reads `reachable_endpoints: 1`,
    `timed_endpoints: 0` and `worst_path: null` on both sides, and nothing
    else moves. [`constraint_completeness`](#constraint-completeness-issue-2780)
    says which unconstrained pin is responsible.
  - `violating_endpoints` -- the timed endpoints whose slack is negative
    on that side.
  - `worst_path` -- the minimum-slack path end of the class on that side,
    the `worst_paths_by_group` row, or `null` when the side timed nothing.
    It is labelled by its own `check_type`, so a `removal` row cannot hide
    a `hold` figure: filter by `check_type` to read one family.

  A class with no member in the design -- no asynchronous control port,
  say -- is four zeros and a `null` worst path under `status: "ok"`. That
  is an empty result, not a failed query: the engine refuses an empty
  `-from`/`-to`, and a design with no register or no input port asks
  nothing and reports zero.
- **`outside_classes`.** Every path the session timed that the four
  classes do not describe, as `timed_endpoints`, `violating_endpoints` and
  `worst_path` per side -- the same row shape, no `reachable_endpoints`
  (it has no endpoint set of its own to count against). It is what
  keeps a failure the classes cannot see from being dropped silently: on
  a design whose only failing paths are a register output into a macro
  with only a setup arc, and the inferred clock-gating checks on a gating
  AND, the four classes read zero and `outside_classes` reads `3` timed
  with `1` violating per side, its `worst_path` the session's own
  `worst_setup_path` (measured live). It is measured per launch kind,
  before a worse class-shaped path to the same endpoint can hide it: an
  output launched by both an input port and a register counts in
  `reg_to_output` for the register path and in `outside_classes` for the
  input path, each with its own slack and violation.
- **Overlap and the corner totals.** The classes are complete for their
  launch kind, so an endpoint launched from both a port and a register
  (a register's data pin fed by a mux of an input and a register output)
  counts in both `input_to_reg` and `reg_to_reg`, and an endpoint can be in
  a class and in `outside_classes` at once. **The class counts therefore do
  not sum to `setup_violation_count` / `hold_violation_count`.** The
  endpoints in at least one class or in `outside_classes` are every timed
  endpoint of the session, the population the two corner totals count. The
  corner totals count one row per endpoint per path group and the class
  counts are distinct endpoints, so an endpoint captured by two clocks is
  one here. The engine's own figures are cross-checked against each other --
  a class timing more endpoints than the walk finds reachable, the
  per-launch queries and an unqualified query not timing the same endpoints,
  or the unqualified query finding a violation at an endpoint where none of
  them does (a path no query follows, such as data passing through a
  transparent latch) -- and a disagreement is `status: "inconsistent"` with a `reason` naming
  the figure; the counts are still the engine's and still reported.
  On a latch design a class `worst_path` can read better than the session's
  worst path to the same endpoint, since time borrowed through a
  transparent latch is not in it; this is flagged only when it hides a
  violation.
- **Unavailable, never zero.** `status: "unavailable"` with a `reason`
  means the query failed (an engine error inside the block) or its rows
  are missing, malformed or incomplete (a slack that is not finite in
  nanoseconds, or a violating count its worst path's slack contradicts,
  included); every count is then `null`, never
  `0`, and nothing is partially reported. That is the one way a class
  reads `null`; a class with no member reads `0`.
- **Same session.** The queries run beside every other path record, after
  `read_spef` and after the request's `multicycle_paths` and
  `false_path_*` exceptions, so every figure is the one that session
  measured: a routed DEF's `reg_to_reg` worst path moves with its SPEF, a
  2x setup multicycle on a register-to-register path adds exactly one
  clock period to that class's `worst_path` and leaves its `hold` side
  where it was, and a `false_path_from` port shows as reachable but not
  timed (all measured live).
- **Omitted or false.** Both generate the same Tcl and timing results.
  The response omits `path_classes` because the query did not run. An
  explicit `false` changes `provenance.request_sha256` because the digest
  covers the entire request (issue #11143).
- **Cost.** Output is bounded (ten count rows and at most ten path rows
  per session) but the block enumerates every timed path end of the
  session, per side once per launch kind (input ports, registers, clock
  sources) and once unqualified, so a large design pays for it in engine
  time. Leave it off unless the split
  is wanted.
- **Text output.** One line per class and side -- the counts, then the
  worst path when there is one -- or the status and reason:

  ```
  path_classes.reg_to_reg.setup: reachable=1 timed=1 violating=0 worst=setup ff_a/Q -> ff_b/D slack_ns=1.54098
  path_classes.reg_to_reg.hold: reachable=1 timed=1 violating=0 worst=hold ff_a/Q -> ff_b/D slack_ns=0.38927
  path_classes.input_to_reg.setup: reachable=1 timed=1 violating=0 worst=setup d_in -> ff_a/D slack_ns=1.79875
  path_classes.input_to_reg.hold: reachable=1 timed=1 violating=0 worst=hold d_in -> ff_a/D slack_ns=0.12772
  path_classes.input_to_async.setup: reachable=1 timed=1 violating=0 worst=recovery rst_n -> ff_b/RESET_B slack_ns=1.72827
  path_classes.input_to_async.hold: reachable=1 timed=1 violating=0 worst=removal rst_n -> ff_b/RESET_B slack_ns=0.20441
  path_classes.reg_to_output.setup: reachable=1 timed=1 violating=0 worst=output_setup ff_b/Q -> q slack_ns=1.58789
  path_classes.reg_to_output.hold: reachable=1 timed=1 violating=0 worst=output_hold ff_b/Q -> q slack_ns=0.37213
  path_classes.outside_classes.setup: timed=0 violating=0
  path_classes.outside_classes.hold: timed=0 violating=0
  ```

### What this is not

- **Not a general path query.** `report_ports` returns one worst setup and one
  worst hold record per top-level port, `report_instances` (issue #5754) four
  records per named instance (into/out_of × setup/hold), and `report_paths`
  (issue #10679) one worst setup and one worst hold record per selection
  between two named ends, or -- with `max_paths` (issue #11198) -- its N
  worst paths per side, each with a stage table. Only `report_paths` takes
  wildcards, pins and the `*_registers` ends. Top-N paths per port or per
  instance, selections by net, list-valued selectors and full path reports
  (edges, fanout per stage beyond the three columns) are not supported.
- **Not every register-to-register path.** `reg_to_reg` (issue #10955)
  returns the worst setup-side and the worst hold-side path end of each
  path group among the paths that start and end at a register: one row
  per group per side, never a top-N list, and a row names neither its
  path group nor its clock edges. Paths into a macro with only setup/hold
  arcs, or into a clock gate, are not among them.
- **Not a top-N list per class.** `path_classes` (issue #11747) gives each
  of its four classes and the complement a count of reachable, timed and
  violating endpoints and its one worst path per side, never a top-N list
  per class; `report_paths` with `max_paths` is the top-N of a selection.
- **Not a completeness proof.** A port left out of a map with no scalar
  default stays unconstrained, and a `min_ns`-only entry leaves the setup
  side unconstrained. Neither produces a path record, so a clean
  `worst_*_path` does not mean every port was constrained.
- **Exception limits.** The request supports literal input-port exclusions,
  per edge since issue #10036. Mode values, destination pins, through pins
  and pin patterns are outside that contract. Register multicycle exceptions
  have their own selectors — register, pin or top-level port, optionally
  edge-qualified — in `constraints.multicycle_paths`. When `sdc_check`
  compares multicycle exceptions, it checks each setup and hold multiplier. When it
  reads `set_case_analysis`, `set_false_path -to` or `set_false_path -through`,
  it lists each command and its source line in `sdc_drift.unchecked`. The
  supplied SDC is comparison data only. The JSON request supplies the timing
  constraints. See [Timing exceptions](#timing-exceptions).

## Ideal-clock transition (`constraints.clock_transition_ns`)

Set `constraints.clock_transition_ns` to reproduce the slew that an SDC
assigns to the primary ideal clock. For example, `0.15` emits
`set_clock_transition 0.15 [get_clocks clk]` immediately after creating
`clk`. OpenSTA uses the slew at sequential clock pins when computing
clock-to-Q delay. The same value applies in every analyzed corner in DEF
and Verilog mode. With `constraints.clocks[]`, the first clock is primary.

Zero applies an explicit zero transition. Omitting the field or giving
`null` leaves the engine default in effect. OpenSTA ignores this command on
a propagated clock, so combining it with `propagated_clock: true` raises a
request error before analysis. The response records the applied value in
`clock_transition.ns` when `clock_transition.applied` is true.

## Clock duty cycle (issue #11013)

By default every declared clock is timed at 50 % duty: `create_clock` names
only a period, so the opposite-edge checks of a clock specified as, say,
45–55 % high time never see its extremes. Declare the duty per clock to
time it as specified. For the single-clock shorthand,
`constraints.clock_duty_pct` is the primary clock's high time as a
percentage of its period:

```json
"constraints": {"clock_port": "clk", "clock_period_ns": 10.0, "clock_duty_pct": 45}
```

emits, in every analyzed corner:

```tcl
create_clock -name clk -period 10.0 -waveform {0 4.5} [get_ports clk]
```

The high time is `period * duty_pct / 100`; the falling edge sits there and
the next rising edge at the period. With `constraints.clocks[]` or
`constraints.virtual_clocks[]`, the same number goes on the entry as
`duty_pct`, and only clocks that declare one get a `-waveform`:

```json
"clocks": [{"port": "clk", "period_ns": 10.0, "duty_pct": 45},
           {"port": "clk_b", "period_ns": 4.0}],
"virtual_clocks": [{"name": "ext", "period_ns": 83.333, "duty_pct": 60}]
```

- **Value.** A finite number strictly between 0 and 100. A boolean, a
  string, a bare `NaN` / `Infinity` literal, an integer too large for a
  float, `0` and `100` are request errors (exit 1) naming the field and its
  request path, raised before the engine runs. `null` or omitted means the
  engine default.
- **Per corner.** Like `period_ns`, the value may be a `{"<corner>": <value>}`
  map instead of a scalar, valid only with `pdk.corners` and with keys equal
  to those corner names exactly (a missing or extra key, a map without
  `pdk.corners`, or a bad value under a corner is a request error naming
  the map). Each corner's session is timed with its own duty. A duty map
  gives each `corners[]` entry its own `clock_targets` even when every
  period is scalar, holding that corner's resolved duty.
- **Echo.** `clock_targets` states the declared duty as `duty_pct` on each
  `clocks[]` / `virtual_clocks[]` entry that declared one -- the number, or
  the map form at the top level when per corner -- and omits the key for
  every other clock.
- **Shorthand only.** `clock_duty_pct` qualifies the `clock_port` /
  `clock_period_ns` clock; together with `constraints.clocks` it is a
  request error, as `clock_port` is. A `generated_clocks[]` entry takes no
  `duty_pct`: a generated clock's edges derive from its source clock.
- **Unchanged when omitted.** A request without the field emits the same Tcl
  and returns the same response as before the field existed.

What a duty moves is everything keyed to the falling edge: a path launched
on one edge and captured on the other (a rise-to-fall or fall-to-rise
register path), and the min-pulse-width check in `electrical_checks`, which
measures the high and the low time against the library's minimums. `fmax_mhz`
does **not** follow the declared edges: that estimate uses only
same-clock, same-edge, single-cycle paths ("What this is not" above), so a
duty that closes an opposite-edge setup check leaves it unchanged.

Live on OpenROAD 26Q3-1510 with sky130A (`tests/test_sta_clock_duty.py`):
one rising-edge flop feeds one falling-edge flop on a 1 ns clock. At the
default 50 % the rise-to-fall setup slack is −0.089 ns and no min-pulse-width
check is violated; at `clock_duty_pct: 20` the falling edge moves from 0.5 ns
to 0.2 ns, the same path reports −0.389 ns, and the 0.2 ns high pulse violates
the 0.212 ns minimum at `ff_b/CLK_N`. `fmax_mhz` was identical in both runs.

## Clock uncertainty (`constraints.clock_uncertainty_ns`, issue #4240)

A block whose spec fixes a clock-quality assumption (for example 5 % of the
period for setup and 2 % for hold) states it as nanoseconds; the caller does
the fraction-of-period math. `constraints.clock_uncertainty_ns` takes a number
(setup and hold) or `{"setup_ns": ..., "hold_ns": ...}` (either key optional):

```json
"constraints": {"clock_port": "clk", "clock_period_ns": 2.0,
                "clock_uncertainty_ns": {"setup_ns": 0.1, "hold_ns": 0.04}}
```

emits, in every analyzed corner and in both input modes:

```tcl
set_clock_uncertainty -setup 0.1 [get_clocks clk]
set_clock_uncertainty -hold 0.04 [get_clocks clk]
```

The same two lines are emitted for **every** clock the request declares
(issue #10934): each secondary `constraints.clocks` port, each
`constraints.virtual_clocks` name and each generated clock (its explicit
`name` or the default `klt_gen_clk_<i>`), once all of the clocks are
declared. A request with a primary clock `clk`, a secondary clock `aux`, a
virtual clock `ext` and a generated clock `div` gets the lines for `clk`,
`aux`, `ext` and `div`, in that order. Before issue #10934 only the primary
clock was derated, so a path captured by any other clock was timed with no
uncertainty while the response still said `applied: true`; such a request now
reports a lower setup and hold slack on those domains.

On an ideal clock, setup slack drops by the setup value and hold slack by the
hold value, on every clock. The response's `clock_uncertainty` block says
whether any uncertainty was applied and, when it was, names the derated
clocks in `clocks`, so a slack computed with the assumption is
distinguishable from one computed without it. Not supported: inter-clock
uncertainty (`-from`/`-to`), a per-clock value, per-corner values.

## Multicycle paths (`constraints.multicycle_paths`, issue #6921)

A design whose registers advance on sequenced enables has same-enable
feedback paths that close in N cycles, not one. Without this field `klt
sta` can only express the single-cycle interpretation of every
register-to-register path, which is pessimistic for exactly those paths.
`constraints.multicycle_paths` declares a setup/hold multiplier pair on a
selected path set, applies it in every analyzed corner, and reports what it
bought on exactly those paths — with and without the entry:

```json
"constraints": {"clock_port": "clk", "clock_period_ns": 2.0,
                "multicycle_paths": [
                  {"from": "ff_fb", "to": "ff_fb", "setup": 4, "hold": 3}
                ]}
```

emits, in every analyzed corner and in both input modes, the pair

```tcl
set_multicycle_path 4 -setup -from <selection> -to <selection> ;# klt mcp 0
set_multicycle_path 3 -hold  -from <selection> -to <selection> ;# klt mcp 0
```

over the **identical** resolved selection (the trailing comment is the
marker the per-entry baseline session is derived from, not caller input).

**Selectors.** `from`/`to` name register instances or pins (`ff_fb`,
`ff_fb/Q`, `ff_?/D`); `through` names pins. Each is one non-empty string
over `letters digits _ . / [ ] * ?` — `*` and `?` are the only wildcards,
`[` and `]` are literal (a bus bit is written `q[0]`, never a character
class), and anything else (whitespace, `{ } ; $ \ "`, a leading `-`) is a
malformed-selector request error. Selectors are quoted as data; they are
never Tcl. Roles are resolved **with the engine** against the linked
design: an instance is a register when the engine's own liberty pin data
says it has a clock pin, an unclocked register is one whose clock pins
carry no clock, and a selector that matches no register or pin (`through`:
no pin) is a request error — each naming the entry index, before any
timing is reported. A selection whose objects exist but have **no timed
path between them** is likewise a request error: an exception must select
at least one timed path, never a silent no-op. To read a selection's slack
without declaring an exception, use
[`constraints.report_paths`](#selected-path-queries-constraintsreport_paths-issue-10679) and its [`max_paths`](#worst-n-paths-of-a-selection-constraintsreport_pathsmax_paths-issue-11198),
which takes the same selectors.

**Ports and edges (issue #10036).** Either side may name top-level ports
instead: `from_port` / `to_port` resolve through `get_ports -quiet` over the
same selector grammar (a selector matching no port is the same request error,
naming `from_port` / `to_port`), and a plain `from` / `to` never falls back
to ports — per side, exactly one of `from` / `from_port` (resp. `to` /
`to_port`) is required. An optional `from_edge` / `to_edge` (`"rise"` |
`"fall"`) restricts the entry to the paths that edge launches or captures:
the pair is emitted with `-rise_from` / `-fall_from` / `-rise_to` /
`-fall_to` in place of `-from` / `-to`, and the per-entry measurement below
queries the same edge-qualified selection, so the recorded gain is the
selected edge's alone and the opposite edge keeps its single-cycle check:

```json
"constraints": {"clock_port": "clk", "clock_period_ns": 2.0,
                "multicycle_paths": [
                  {"from": "ff_fb", "to": "ff_fb", "setup": 4, "hold": 3},
                  {"from_port": "clk_in", "from_edge": "fall", "to": "ff_cap",
                   "setup": 2, "hold": 1}
                ]}
```

emits the #6921 pair for the first entry and, for the second,

```tcl
set_multicycle_path 2 -setup -fall_from <clk_in ports> -to <ff_cap> ;# klt mcp 1
set_multicycle_path 1 -hold  -fall_from <clk_in ports> -to <ff_cap> ;# klt mcp 1
```

A request using none of the four keys generates the #6921 block byte for
byte. `klt synthesize` and `klt place-and-route` accept the same entry keys
(they share this validator and emitter); `false_path_edges` is `klt sta`
only.

**The hold convention.** `hold` is the SDC `-hold` multiplier, counted back
from the setup capture edge. The standard pairing keeps the hold check at
the single-cycle edge: `setup: 4, hold: 3` gives the capture flop four
periods for setup while hold is still checked at the launch edge, so the
recorded hold slacks with and without the entry are equal (that is what the
pinned engine reports, and what the shipped test asserts).

`multicycle_engine_sessions` reports the engine cost for a corner. A request
with N exceptions uses one session with all exceptions and one comparison
session per entry, for a total of 1 + N. Two exceptions use three sessions
at each corner. An omitted or empty list leaves this field absent.

**The measurement.** For each entry, in every corner, the response's
`multicycle_paths[]` record carries:

- `matched_endpoints` — the count of distinct endpoint pins the session
  actually timed through the selection (a defined count, never `null`);
- `setup_slack_ns` / `hold_slack_ns` — each `{"with": ..., "without":
  ...}`, the worst slack (ns) of the **selected paths only**: `with` from
  the session that applied every entry, `without` from one extra session
  with this entry's two `set_multicycle_path` lines removed and **every
  other entry kept in place** (the unambiguous baseline — with multiple
  entries, a `without` number is never a re-run with all exceptions
  dropped, and never the global WNS). An unmeasurable side is `null` and
  adds a `reason` key to the record — never `0`.

A port- or edge-qualified entry's record spells its selection as requested
(issue #10036): `from_port` stands in for `from`, `to_port` for `to`, and
`from_edge` / `to_edge` sit beside the selector they qualify — for the
entry above, `{index: 1, from_port: "clk_in", from_edge: "fall", through:
null, to: "ff_cap", setup: 2, hold: 1, ...}`. An unqualified record keeps
the #6921 keys exactly.

The same corner, clocks and every other constraint apply to both runs; the
cost is one extra engine session per entry per corner. In a session
that reads a SPEF, both runs measure **after `read_spef`**, so each slack
describes the design with the same parasitics as every other number in that
corner (issue #10097); the applied `set_multicycle_path` pairs still precede
`read_spef`. A session that reads no SPEF — `def` without one, or a
`verilog` wire-load session — measures with the design as loaded.

**Completeness is untouched.** `constraint_completeness` keeps counting
unconstrained endpoints and unclocked registers exactly as without the
field: an exception never converts an unconstrained endpoint to constrained
or an unclocked register to clocked, and an omitted or empty list leaves
both the generated Tcl and the response byte-identical to a request without
the field.

Not supported: generated clocks (#6925), case analysis, `through`-only
false-path forms and list-valued selectors (#6926; a `-from`/`-through`/`-to`
false path is `constraints.false_paths`, issue #11551), hold-only or
setup-only entries, per-corner multiplier values, an edge-qualified
`through`.

## Timing derate (`constraints.timing_derate`, issue #7014)

A flow whose constraints of record apply `set_timing_derate -early/-late`
(on-chip-variation margin) mirrors those two factors into the request, so
`klt sta` is not silently less pessimistic than the SDC it reproduces:

```json
"constraints": {"clock_port": "clk", "clock_period_ns": 2.0,
                "timing_derate": {"early": 0.95, "late": 1.05}}
```

emits, in every analyzed corner and in both input modes, before any timing is
reported:

```tcl
set_timing_derate -early 0.95
set_timing_derate -late 1.05
```

Each factor is a dimensionless JSON number `> 0` (`1.0` is neutral and
reproduces the un-derated numbers); either key may be omitted, and an omitted
side emits no command. The derate is global: OpenSTA applies it to cell and
net delays on every clock and data path. Late scales the latest arrivals
(setup data, hold capture clock), early the earliest. On the sky130A
`tt_025C_1v80` corner, the propagated-clock buffered fixture under
`tests/fixtures/sta_clock_propagation/` moved worst setup slack from
`2.1076` to `2.09728` ns and worst hold slack from `-0.61469` to `-0.63031`
ns with the factors above (OpenROAD `26Q3-1510-g6cb3f2b704`). A path with no
cell or net delay to scale (a port wired straight to a flop under an ideal
clock) does not move. The response echo is:

```json
"timing_derate": {"applied": true, "early": 0.95, "late": 1.05}
```

with `null` on a side the request did not give, and `{"applied": false}` when
no derate was requested. Not supported: per-object, per-corner or per-clock
derates, `-cell_delay`/`-net_delay`/`-cell_check` splits, and SDC passthrough.
`sdc_check` does not compare `set_timing_derate`.

## SDC drift check (`sdc_check`, issue #5236)

A flow that keeps its constraints in a committed `.sdc` must duplicate them
into this request, so the two can drift silently. The optional top-level
`sdc_check` field names the file (resolved relative to the request, like `def`):

```json
{ "sdc_check": { "path": "constraints.sdc" } }
```

`klt sta` reads it with a small pure-Python reader and compares it with the
request. **The SDC is never executed, never passed to OpenSTA and never a
constraint source** -- the request stays the only one (no `read_sdc`), so
constraint-completeness accounting is unchanged. Omitted: no `sdc_drift` key,
and the response and generated Tcl are unchanged.

Checked subset: `create_clock` (`-name`, `-period`, `[get_ports X]`),
`set_input_delay` / `set_output_delay` (`-clock`, `-reference_pin`,
`-min`/`-max`, `[all_inputs]` / `[all_outputs]` or `[get_ports X]` or a bare
port) and
`set_clock_uncertainty` (`-setup`/`-hold`, optional `[get_clocks X]`), compared
with `constraints` clocks/periods, `input_delay_ns`/`output_delay_ns`,
`input_delays`/`output_delays` and `clock_uncertainty_ns` (tolerance 1e-9 ns).
The `-clock` of an I/O-delay command is compared too (issue #7399): it must
equal the request's reference for that subject -- the entry's `clock` for a
mapped port, else the primary clock -- so a clock disagreement is a mismatch,
never a false `match`. A per-corner period map matches when the SDC period
equals any corner's value, and a per-corner `input_delays`/`output_delays` bound (issue #11280) follows the same rule: an SDC value equal to any corner's value is `match`, one equal to none is a mismatch whose `request_value` is the whole map.

The reader accepts an I/O delay's `-reference_pin` as a bare name,
`[get_pins instance/PIN]` or `[get_ports port]` (issue #11037). It compares
that pin with the entry's `reference_pin`, using `null` for an omitted pin. A
mismatch carries `sdc_reference_pin` and `request_reference_pin`. A getter is
held to the kind of object the session resolved that name to (the echo's
`object`), not to its spelling: `get_ports` must name a port and `get_pins`
an instance pin, and a port name may contain `/`. If the reader cannot
resolve the form (a variable, several pins, a braced name, or a getter of the
other kind), the line appears under `not_compared` and the status reads
`drift`. A bound of an entry with a `reference_pin` that no
readable line sets is a mismatch with `sdc_value: null`, even when an
`unchecked` line of the same command might have set it.

`set_clock_uncertainty` is compared per clock (issue #10934), since the
session derates every clock it creates with `clock_uncertainty_ns`: a line
naming the primary clock, a secondary `constraints.clocks` port, a
`virtual_clocks` name or a generated clock is compared with the request's
value for that side, and a derated clock that no line covers gives one
mismatch per requested side, with `sdc_value: null`. A line naming no clock
is read as the primary clock's, and a line naming any other clock has no
request value (`request_value: null`).

A `set_input_delay` on a declared clock port follows the session, which puts
the scalar `input_delay_ns` on no such port (issue #10494). A declared clock
port is the `clock_port` shorthand or a port of `constraints.clocks`; virtual
and generated clocks do not count (issue #10687):

- A line that names a declared clock port, primary or secondary, is compared
  with that port's `input_delays` entry. Without an entry the request's value
  is `null`: one mismatch per bound the line sets, each with
  `request_value: null`, even when the line's value equals `input_delay_ns`.
  This includes the primary clock port, on a request with one clock or
  several.
- An `[all_inputs]` line delays the secondary clock ports as well, while the
  session leaves out each one without an `input_delays` entry. On a request
  with several port clocks the line gives one mismatch per bound it sets for
  each such port: `subject` is the port, `sdc_value` the line's value,
  `request_value` is `null` and `line` is the `[all_inputs]` line. When the
  SDC also names the port explicitly for the same bound, only the explicit
  line is reported.
- The primary clock port stays out of the `[all_inputs]` comparison, so a
  single-clock request still reads `match`. So does a request whose
  secondary clock ports each have an `input_delays` entry that agrees with
  the line.

`set_output_delay` is not affected by the clock-port rule: an output delay
applies to every output port, clock ports included.

An entry with one bound leaves the other bound of its port unconstrained in
the session, while an all-ports line delays it. That bound is drift as well
(issue #10863): for each `[all_inputs]` line that sets the omitted bound the
port gets one mismatch, in the same record shape -- `subject` is the port,
`sdc_value` the line's value, `request_value` is `null`, `bound` the
omitted bound and `line` the `[all_inputs]` line. An entry on a secondary
clock port is reported the same way. `output_delays` entries behave the same
against `[all_outputs]`. When the SDC names the port for that bound, only
that line is reported; a line that sets only the bound the entry gives adds
no record. To constrain both bounds of a port, give the entry both bounds.

For `set_multicycle_path`, the reader compares each positive integer
multiplier exactly. Specify one of `-setup` or `-hold`, both `-from` and
`-to`, and optionally `-through`. Each selector can be a bare name,
`[get_cells S]` or `[get_pins S]` using the same selector alphabet as the
request. Explicit `[get_ports S]` is also supported for `-from` and `-to`.
The reader accepts numeric bus indices such as `data[0]`. Other bracket
forms, including command substitutions inside a getter argument, are
reported as `unchecked`.
Matching preserves the port versus cell/pin selector kind and name.
Each missing, extra or changed
side gets a mismatch with its selection, bound and both multiplier values.
An absent value is `null`. An SDC-sourced difference includes its line
number. Changing a selector removes one selection and adds another. Forms
with implicit sides, edge flags, repeated selectors or Tcl lists appear in
`unchecked`. An edge qualifier (`from_edge`/`to_edge`, issue #10036) is
part of the selection, so a parsed SDC line with plain `-from` or `-to`
differs from a request with an edge qualifier on that side.

A port or clock name can contain decimal bus indices. For example,
`[get_ports data[3]]`, `[get_ports mem[1][0]]` and `[get_clocks clk[0]]`
preserve the indices, as does the multicycle selector `[get_pins bank/a[0]]`.
For `get_ports` and `get_clocks`, the closing bracket must be followed by
whitespace or the end of the line. An attached option, a nested Tcl command
such as `[get_ports [all_inputs]]`, a braced name, multiple names or an
unbalanced bracket puts the line in `unchecked`.

The report's `provenance.request_sha256` identifies the request these results
were computed from (see [`--check` / `--rerun`](#--check----rerun-issue-5841)
for its canonical form). The separate `provenance.input.content_hash`
identifies the geometry input bytes.

Comments, blank lines and `\` continuations are handled; anything else --
other commands, or a checked command using an option/form the reader does not
understand (`-add_delay`, `-waveform`, braces, `$variables`) -- goes to
`unchecked`. Each command reads only its own flag pair: `-setup` or `-hold` on
an I/O-delay command, and `-min` or `-max` on `set_clock_uncertainty`, are
unsupported options and put the line in `unchecked`. An I/O-delay command
takes at most one of `-min` and `-max`: a line with both, in either order,
constrains both bounds with one value, and the reader leaves it in
`unchecked` rather than read it as `-min` alone (issue #10044).
`unchecked_supported_count` is the number of those lines whose
command is in the checked subset -- an unsupported option or a malformed
argument counts one, a command outside the subset counts none. It is present
even when zero. An I/O-delay line carrying `-reference_pin` that the reader
could not read is reported there with the reason
`-reference_pin form not understood (not compared)`.

A derived input delay (issue #10952, `after_port`) has no literal value to
compare in either direction: an SDC line naming the derived port is not read
as a `request_value: null` mismatch, and a derived entry the SDC does not
name is not a missing value. Each one is listed once under `not_compared` --
`{command, subject, after_port, reason}` -- a key present only when the
request has a derived entry, and `status` is then `drift`: the reader reports
`match` only for constraints it compared. The applied values are per corner,
in `derived_input_delays`.

An unchecked line may supply a requested constraint, so the reader suppresses
missing-SDC mismatches for that command alone. For example, an unchecked
`set_input_delay` line still allows a missing requested clock to appear in
`mismatches` with `sdc_value: null`. After this filtering, `status` is
`match` if `mismatches` is empty and nothing is `not_compared`, and `drift`
otherwise. A complete match of
the supported subset requires both `status == "match"` and
`unchecked_supported_count == 0` (issue #10037).

```json
"sdc_drift": {
  "path": {"path": "constraints.sdc", "scope": "repo", "content_hash": "sha256:..."},
  "mismatches": [
    {"command": "set_input_delay", "subject": "a", "bound": "max",
     "sdc_value": 0.9, "request_value": 0.8, "line": 4}
  ],
  "unchecked": [
    {"command": "set_input_delay", "line": 5,
     "reason": "unsupported option or argument form"},
    {"command": "set_case_analysis", "line": 7,
     "reason": "command not in the checked subset"}
  ],
  "unchecked_supported_count": 1,
  "status": "drift"
}
```

`sdc_value`/`request_value` are `null` when one side has no counterpart (a
request constraint the SDC lacks, or the reverse). A clock-only disagreement
adds `sdc_clock`/`request_clock` keys to the mismatch record (issue #7399);
a reference-pin-only disagreement, and a referenced bound no readable line
sets, add `sdc_reference_pin`/`request_reference_pin` (issue #11037). `not_compared`, present only when an
SDC line could not be read for a constraint the request may rely on, is a
list of `{command, line, reason}`.
`status` is `"match"` or `"drift"`. The hash of the file is recorded in
`path.content_hash`. Drift is data, not a gate: the exit code stays 0. A
missing/unreadable file or a malformed `sdc_check` is a request error
(exit 1). The block is hoisted once on both the single- and multi-corner
response shapes.

## Input transitions (issue #3227)

`constraints.input_transition_ns` and `constraints.input_transitions` give
the input edge rate (slew, in **ns**) that an equivalent OpenSTA session would
set with `set_input_transition`:

```json
"constraints": {
  "clock_port": "clk",
  "clock_period_ns": 2.0,
  "input_transition_ns": 0.05,
  "input_transitions": {"din[0]": 0.3, "rst_n": 0}
}
```

- **Scope is transition-only.** Nothing else about input drive changes: there
  is no max-transition/max-capacitance limit check (for a driving-cell model see
  "Driving cell and output load" below).
- **Override semantics.** The scalar is the default for every non-clock input
  that is not a key of `input_transitions`; a mapped port gets exactly its own
  value. Bus bits are matched individually, so mapping `din[0]` leaves
  `din[1]` on the scalar default.
- **Validation.** Values must be finite, non-boolean numbers `>= 0`. The clock
  port is rejected (clock inputs are excluded from the default too). Keys are
  checked against the loaded design in the same engine-session port check as
  the per-port delay maps, before any timing is reported; a failure is a
  request error naming `constraints.input_transitions[...]`.
- **Placement.** The commands are emitted before the timing reports in both
  `def` and `verilog` modes, and in every liberty-corner session of a
  `pdk.corners` request.
- **Contract.** The response schema is unchanged (additive request fields only).
  Omitting both fields, or giving an empty map, leaves the generated Tcl
  byte-for-byte as before.


## Driving cell and output load (issue #3742)

`constraints.driving_cell` / `.driving_cells` and `constraints.output_load_pf`
/ `.output_loads` express the boundary conditions an SDC flow writes with
`set_driving_cell` and `set_load`:

```json
"constraints": {
  "clock_port": "clk",
  "clock_period_ns": 2.0,
  "driving_cell": {"cell": "sky130_fd_sc_hd__buf_2", "pin": "X"},
  "driving_cells": {"rst_n": {"cell": "sky130_fd_sc_hd__inv_1", "pin": "Y", "input_pin": "A"}},
  "output_load_pf": 0.02,
  "output_loads": {"tmds[0]": 0.05}
}
```

Use `constraints.clock_driving_cell` to model the primary clock input. For
example, `{"cell": "sky130_fd_sc_hd__buf_2", "pin": "X", "input_pin": "A"}`
selects that Liberty driver and its input-to-output arc. Each corner applies
the driver to `clock_port` or the first port in `constraints.clocks`.
Both ideal and propagated clocks support it. A data driver or a data-input
transition can be supplied alongside it.

Single- and multi-corner responses echo the validated object once in the
top-level `clock_driving_cell` field. Omitting the constraint or setting it
to `null` omits the command and the response field.

- **Override semantics** are the same as `input_transitions`: the scalar-style
  default (`driving_cell`, `output_load_pf`) covers every non-clock input /
  every output not named in the map; a mapped port gets exactly its own entry.
- **Driving cell vs. input transition.** A driving cell sets the input slew
  itself, so a port may carry one or the other. A port named in both
  `driving_cells` and `input_transitions`, or `input_transition_ns` combined
  with a data driving-cell field, is a request error naming the keys; the default
  `driving_cell` skips ports named in `input_transitions`.
- **Validation.** `cell` / `pin` / `input_pin` are literal liberty names
  (`[A-Za-z0-9_$.]+`, never Tcl or a pattern); loads are finite, non-boolean
  numbers `>= 0`. Port existence and direction (inputs for driving cells,
  outputs for loads) are checked in the engine-session port check, naming
  `constraints.driving_cells[...]` / `constraints.output_loads[...]`.
- **Propagated clock is not new.** `constraints.propagated_clock` already
  exists (issue #2739); there is no `sdc` file passthrough (arbitrary Tcl
  would defeat the JSON contract and the constraint-completeness accounting).
- **Contract.** Additive request fields only; omitting them leaves the
  generated Tcl byte-for-byte as before.


## Applied I/O constraints echo (`io_constraints`, issue #11279)

`clock_targets`, `clock_uncertainty`, `clock_transition` and `timing_derate`
state the clock constraints behind the timing numbers. `io_constraints`
states the boundary conditions on the ports, so a committed report reads
without the request beside it. It is always present at the top level of the
single-corner response and of a `corners` response -- hoisted once, never
repeated inside a `corners[]` entry, because every corner session applies
the same values:

```json
"io_constraints": {
  "input_delay_ns": 0.0,
  "output_delay_ns": 0.1,
  "input_delays": {
    "a_in":   { "min_ns": 0.3, "max_ns": 0.6 },
    "bus[1]": { "min_ns": -0.2 },
    "d[0]":   { "min_ns": -0.1, "max_ns": 0.1, "clock": "dqs" }
  },
  "output_delays": { "q_a": { "max_ns": 0.5 } },
  "output_load_pf": 0.02,
  "output_loads": { "tmds[0]": 0.05 }
}
```

The block echoes the validated request fields under their request names:

- `input_delay_ns` / `output_delay_ns` -- the all-port default delay (ns)
  of ["I/O timing constraints"](#io-timing-constraints-input_delay_ns-output_delay_ns-and-timing_status-issue-1865),
  which every non-clock input / every output with no entry of its own
  received. `null` when the request gave none: those ports were left
  unconstrained.
- `input_delays` / `output_delays` -- the per-port maps of
  ["Per-port I/O delays"](#per-port-io-delays-and-worst-path-identity-issue-2740),
  in request order. Each entry carries exactly what the request gave:
  `min_ns`, `max_ns` and, when the entry named them, `clock` and
  `reference_pin`. **A bound the
  entry omitted is absent**, which means that side of the port is
  unconstrained: the scalar default is never copied into a mapped port, so
  `bus[1]` above has no setup-side constraint although `input_delay_ns` is
  `0.0`. `null` when the request omitted the map or gave `{}`. A per-corner
  bound (issue #11280) is echoed in its map form, exactly as requested --
  the block is hoisted once, and which value a corner applied is read from
  that corner's own generated script. A derived
  entry instead carries `after_port`, `delay_ns` and any `clock`; it is
  constrained, and each corner's applied bounds are in
  [`derived_input_delays`](#derived-input-delays-after_port-issue-10952).
- `output_load_pf` / `output_loads` -- the output load (pF) that every
  output not named in the map received, and the per-port overrides of
  ["Driving cell and output load"](#driving-cell-and-output-load-issue-3742).
  `null` when omitted or empty.

An explicit zero is echoed as `0.0`; only an omitted or empty value is
`null`. Nothing is inferred: the block does not list `input_transition_ns`,
`input_transitions`, `driving_cell` or `driving_cells`, which have no echo
(`clock_driving_cell` has its own top-level field). `--format text` does not
render the block; read it from the JSON report. Like every additive field it
takes part in `--check --rerun`, so a report committed before the field
existed reads `drifted` until regenerated.

## Pre-route DEFs (`geometry_source`, issue #1826)

`klt sta`'s "Why this exists" section above frames this command around
characterizing one fixed geometry at N corners *before* committing to a full
route — but until issue #1826, there was no way to reach `klt sta` at all
without first running `klt place-and-route` all the way to `"route"`:
`klt sta` only ever accepted a routed DEF, and `klt place-and-route` never
surfaced a pre-route one.

Both halves are now closed: `klt place-and-route` surfaces its own
`"place"`/`"cts"`-stage DEF as `unrouted_def_path` (see
`docs/cli/place-and-route.md`), and this command accepts it like any other
`def` — nothing about `klt sta`'s own OpenSTA session construction (`read_lef`
x2, `read_def` with no `-floorplan_initialize`, `read_liberty`,
`create_clock`) actually requires the DEF to be routed. The only change this
command needed was a way to *say* the DEF is pre-route, since a bare DEF file
carries no stage-provenance metadata of its own:

```bash
# pnr_request.json's own "target_stage": "place" (a request-body field, not
# a CLI flag) is what stops this run short of a full route.
klt place-and-route pnr_request.json --format json
# -> unrouted_def_path (def_path stays null; target_stage never reached "route")

cat > sta_request.json <<'JSON'
{
  "def": "/abs/path/.klt/place-and-route/gcd.place.def",
  "hdl_toplevel": "gcd",
  "pdk": { "cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80" },
  "constraints": { "clock_port": "clk", "clock_period_ns": 1.1 },
  "geometry_source": "placement_estimate"
}
JSON

klt sta sta_request.json --format json
```

`geometry_source: "placement_estimate"` is the caller's own declaration that
the timing numbers this run reports rest on `estimate_parasitics
-placement`'s bounding-box RC estimate (whatever `klt place-and-route`'s own
`"place"`/`"cts"` stage last computed it from), not routing-derived
parasitics — a real number, but a less accurate one than the same fields on
a routed DEF (`geometry_source: "routed"`, the default). This is
deliberately a *label*, not a behavior switch: the Tcl this command runs is
identical either way, so getting the value wrong does not corrupt the
result, only its self-description — always set it to match the DEF's actual
provenance.

`klt signoff` shows this label on a cited `sta` envelope but does not grade
it by default; its opt-in `require_routed_geometry` evidence key grades the
item `unmet` unless it is `"routed"` ([`signoff.md`](signoff.md)).

See also "From-scratch netlist input" below, which resolves a stricter
version of the same underlying "no pre-route path into `klt sta`" gap: no
`klt place-and-route` invocation of any kind, not even as far as
`"place"`/`"cts"`. And a pre-route DEF interacts with
`constraints.propagated_clock` (issue #2739): a placement-/CTS-stage DEF
has no usable clock tree yet, so a propagated run on one reports ~zero
insertion delay — see "Propagated-clock timing" for how
`clock_propagation` makes that explicit instead of silent.

## From-scratch netlist input (`verilog`, issue #1825)

"Pre-route DEFs" above still requires invoking `klt place-and-route` — even
a `target_stage: "place"` run does real floorplanning and global placement.
This mode closes the stricter gap: SDC-constrained setup **and** hold slack
reachable from a synthesized structural netlist alone, with **no
place-and-route invocation of any kind** — no floorplan, no macro placement,
no PDN, no placement, no routing.

```json
{
  "verilog": "gcd_netlist.v",
  "hdl_toplevel": "gcd",
  "pdk": { "cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80" },
  "constraints": {
    "clock_port": "clk",
    "clock_period_ns": 2.0,
    "wire_load_model": "Medium",
    "wire_load_mode": "top"
  }
}
```

```bash
klt sta netlist_sta_request.json --format json
# -> geometry_source: "netlist_estimate", def_path: null,
#    verilog_path: {"path": "flows/gcd/gcd_netlist.v", "scope": "repo"}
```

With no DEF at all, this command runs `read_liberty` -> `read_lef` x2 ->
`read_verilog` -> `link_design` -> `create_clock` instead of `read_def` —
the same order `klt place-and-route`'s own `"floorplan"`-stage load already
runs, minus that stage's floorplan-init/macro-placement/PDN steps (none of
which have meaning with no placement geometry at all).

**There is no placed clock tree in this mode, so `propagated_clock` is
rejected** (issue #2739): `constraints.propagated_clock: true` together
with `verilog` is a request error, and the response is always
`clock_mode: "ideal"`. A non-zero `clock_skew_ns` here is still a propagated
figure that no reported slack includes (`clock_skew_basis`). See
"Propagated-clock timing" above.

**With a SPEF**, set `"spef": "gcd.spef"` and omit the wire-load settings.
OpenSTA attaches parasitics to the linked design by net and pin name. For
example, `*D_NET b/mid` can name a net inside instance `b`. A string SPEF
applies to every Liberty corner. A map supplies one SPEF per interconnect
corner. The ideal clock excludes clock-net parasitics from the clock latency
used for slack. SDF export requires a DEF.

Every Verilog run reports `geometry_source: "netlist_estimate"`. Read
`spef_annotation` in the flat report or each `corners[]` entry. It is null
for a wire-load-only run. When present, check `annotation_complete` before
using the timing as a parasitics measurement. A partial name match can change
delay and still leave design nets unannotated. The scalar SPEF's path and
digest are shared at the top level, or recorded per entry for a map.

**Without a SPEF**, OpenSTA can use a Liberty wire-load estimate. A request
combining either explicit wire-load setting with a SPEF is an error.

- `constraints.wire_load_model` — the name of a `wire_load { ... }` group
  declared in the resolved cell library's own liberty file (e.g.
  `sky130_fd_sc_hd` ships `"Small"`/`"Medium"`/`"Large"`/`"Huge"`), passed to
  OpenSTA's `set_wire_load_model -name`.
- `constraints.wire_load_mode` — one of `"top"`/`"enclosed"`/`"segmented"`
  (OpenSTA's `set_wire_load_mode`); requires `wire_load_model` to also be
  given (rejected on its own as a request error).
- With both settings omitted, the pinned OpenROAD build
  (`26Q3-1510-g6cb3f2b704`) leaves both the model and mode unset, including
  when the Liberty file declares `default_wire_load : "Small"` and
  `default_wire_load_mode : top`. In a two-sink SKY130 test, this build
  reported zero wire capacitance with or without the declarations. Selecting
  `Small` activated its fanout-dependent capacitance.

For the request above, the Verilog report includes the following object.

```json
{
  "wire_load": {
    "model": "Medium",
    "model_source": "request",
    "mode": "top",
    "mode_source": "request"
  }
}
```

A source of `request` means the timing session executed the corresponding
setter successfully. On the pinned build, an omitted setting has a null value
and source `none`. On other builds, an omitted setting has source `unknown`.
A missing session marker gives both settings source `unknown`. The report records model and mode
independently.

This is deliberately a **different, and less accurate, mechanism** from
both `place_and_route.py`'s `estimate_parasitics -placement`/
`-global_routing` (which require an actual placement to measure a bounding
box or global route from) and `synthesize.py`'s ABC-derived `WireLoad`
estimate (drives ABC's own `stime`, an entirely different tool from the
OpenSTA session this command runs) — none of the three are interchangeable,
which is exactly why `geometry_source: "netlist_estimate"` is a third,
distinct value from `"routed"`/`"placement_estimate"`: a consumer must never
conflate a wire-load-model-only estimate with either a real placement's
bounding-box RC or a routed design's actual RC.

**Electrical limit checks (issue #9740).** This mode runs the same
`electrical_checks` block a DEF session does, so a driver that exceeds its
Liberty `max_capacitance` is reported as a pin and a count instead of
leaving an unbuffered net's only symptom an implausible slack. Without a SPEF the numbers
are read against the wire-load estimate above: the pin capacitance of each
net's loads plus the selected model's wire capacitance. `parasitics_source`
is `"none"` — the estimate's basis is the `wire_load` object beside it.
For a hierarchical `sky130_fd_sc_hd` netlist at `tt_025C_1v80` with no
wire-load model, whose top-level `inv_1` output and a sub-module's `inv_1`
output each drive far more input pins than the cell's Liberty limit, the
report includes:

```json
"electrical_checks": {
  "parasitics_source": "none",
  "max_transition": { "coverage": "checked", "limit_source": "liberty", "unit": "ns",
    "violation_count": 354, "net_count": 2, "worst_excess": 3.44109, "worst_pin": "u_ctrl/u_drv/Y" },
  "max_capacitance": { "coverage": "checked", "limit_source": "liberty", "unit": "pF",
    "violation_count": 2, "net_count": 2, "worst_excess": 0.4335, "worst_pin": "u_ctrl/u_drv/Y" },
  "min_pulse_width": { "coverage": "checked", "limit_source": "liberty", "unit": "ns",
    "violation_count": 0, "worst_slack_ns": null, "worst_pin": null,
    "min_slack_ns": null, "min_slack_pin": null },
  "min_period": { "coverage": "checked", "limit_source": "liberty", "unit": "ns",
    "violation_count": 0, "worst_slack_ns": null, "worst_pin": null,
    "min_slack_ns": null, "min_slack_pin": null }
}
```

Each class has the shape, units and `checked` / `unsupported` / `not_run`
coverage states of "Electrical limit checks" above, and on a `pdk.corners`
request every `corners[]` entry carries its own. `max_capacitance` lists the
two overloaded drivers; `max_transition` lists every pin whose slew exceeds
its own Liberty limit, so each overloaded net contributes its driver and the
input pins it drives. On OpenROAD `26Q3-1510-g6cb3f2b704` each count and
pin here equals a direct `report_check_types -max_slew -max_capacitance
-violators` run over the same netlist, Liberty and constraints.
Selecting `wire_load_model` adds the model's wire estimate to the load
(`"Huge"` moves the worst `max_capacitance` excess above from 0.4335 to
0.4644 pF). A driver the clock feeds directly is not listed: see "Verilog
netlists" under "Electrical limit checks" above.

**Not `klayout_tools.sta`.** This mode still runs a full, SDC-constrained
OpenSTA session (`create_clock`, real setup *and* hold slack, real
corner/liberty resolution) — unlike `klt synthesize`'s integrated,
*unconstrained* `sta` field (`klayout_tools.sta`'s `klt_statime_native`
engine, which has no SDC/`create_clock` and reports only a whole-netlist
critical-path delay, never slack, and no hold analysis at all). See "What
this is not" above for that distinction in full.

## Worked example

```bash
klt place-and-route pnr_request.json --format json   # -> def_path

cat > sta_request.json <<'JSON'
{
  "def": "/abs/path/.klt/place-and-route/gcd.def",
  "hdl_toplevel": "gcd",
  "pdk": { "cell_library": "sky130_fd_sc_hd", "corner": "ss_100C_1v60" },
  "constraints": { "clock_port": "clk", "clock_period_ns": 1.1 }
}
JSON

klt sta sta_request.json --format json
```

Sweeping corners: prefer `pdk.corners` (a list, issue #1871) over N external
`klt sta` invocations — see "Multi-corner characterization" above. It is
both cheaper (one request/response round trip, `def`/`verilog` resolved
once) and structurally stronger (the response itself asserts every corner
characterized identical geometry, via `provenance.input.content_hash`, a
guarantee no per-invocation response can make on its own):

```json
{
  "def": "/abs/path/.klt/place-and-route/gcd.def",
  "hdl_toplevel": "gcd",
  "pdk": {
    "cell_library": "sky130_fd_sc_hd",
    "corners": ["ss_100C_1v60", "tt_025C_1v80", "ff_n40C_1v95"]
  },
  "constraints": { "clock_port": "clk", "clock_period_ns": 1.1 }
}
```

The scalar `pdk.corner` form above still works unchanged — change only
`pdk.corner` between runs to reproduce the original external-loop pattern.
Because `def` never changes either way, every corner analyses the identical
placed-and-routed geometry — a real characterization of one design, not of N
different place-and-route outcomes.

## Scratch directory (`--work-dir`, issue #10184)

By default a run writes into `.klt/sta/` **next to the request file**: one
generated `sta_*.tcl` and one OpenROAD `*_metrics.json` per session, the
per-invocation logs under `openroad-logs/` (next section), any stub or bound
macro LEF, and any [`sdf`](#post-route-sdf-per-corner-sdf-issue-2886). That
is wrong for a request kept in a directory that must not change, such as
committed, append-only evidence that is being re-run as a control.

```sh
klt sta evidence/sta.json --work-dir /tmp/sta-scratch --format json
```

- **`DIR` itself is used**, with the same file names and no `.klt/sta/`
  beneath it, and is created if missing. A relative `DIR` resolves from the
  **current directory**, not the request's. An empty `DIR` is a usage error
  (exit 2), so an unset shell variable never falls back to either directory.
- **The request directory is not written to.** Its `def`/`verilog`/`spef`
  (and every other request-relative path) still resolve from the request
  file's own directory, exactly as without the flag.
- **Paths in the report keep the existing contract.** The `engine_log`
  record (`corners[].engine_log` per corner) and `sdf` name the relocated
  files with the same `{path, scope}` envelope, still relative to the
  repository that contains the **request**:
  - `DIR` inside that repository: `scope: "repo"` paths that resolve to the
    files on disk, e.g.
    `{"path": "build/sta/openroad-logs/<invocation_id>/stdout.log", "scope": "repo"}`.
  - `DIR` anywhere else (outside every repository, or inside a different
    one, the caller's included): `{"path": null, "scope": "external"}`. The
    location is withheld as for any out-of-repo path; the caller already
    knows `DIR`, and `engine_log.invocation_id` names the log directory
    `DIR/openroad-logs/<invocation_id>/`, `engine_log.script_name` the
    script in `DIR`, and `<def stem>.<corner>.sdf` the SDF.
- **Files are kept**, as in `.klt/sta/`: nothing is deleted afterwards, and a
  later run in the same `DIR` overwrites same-named scripts and metrics while
  every invocation keeps its own log directory. Concurrent runs need
  separate scratch directories. See
  [Output-directory ownership](#output-directory-ownership).
- **Containerized `openroad`.** `openroad` reads its script from `DIR` and
  writes its metrics there. The documented wrapper
  (`scripts/install-openroad-docker.sh`) bind-mounts the invocation directory
  and the system temp directory read-write, so keep `DIR` under one of them;
  a `DIR` outside every mount is not visible inside the container (see the
  mount-gap note under [Retained OpenROAD logs](#retained-openroad-logs)).
- **No whitespace or Tcl metacharacter in the path** (issue #11679). OpenROAD
  splices its script argument into Tcl source instead of opening it as a
  file, so a script under a path holding a space, tab, newline, `;`, `$`,
  `[` or `\` never reaches the engine: before `klt sta` the same run failed
  inside OpenROAD with `wrong # args: should be "sta::include_file filename
  echo verbose"`. Such a path is now refused before anything is launched,
  exit 1, with `could not launch openroad: the script path '<DIR>/sta_<top>.tcl'
  contains ' ', which OpenROAD re-evaluates as Tcl in its script argument;
  keep the run's files in a directory whose path has no whitespace or Tcl
  metacharacters ...`. The default `.klt/sta/` beside a request in `checkout
  a b/` needs this flag; the request's own files may stay there, since the
  script quotes the paths it reads and the wrapper mounts them. `"`, `{`,
  `}`, `]` and `#` are not refused: Tcl gives them a meaning only at the
  start of a word or command, never where OpenROAD puts the path. Nor is a
  script `klt sta` names itself: a `def`/`verilog` stem holding a
  metacharacter or `%` is percent-encoded in the *script* names only
  (`top$x.v` runs `sta_top%24x.tcl`; `chip%20a.def` runs
  `sta_chip%2520a.tcl`, apart from `chip a.def`'s `sta_chip%20a.tcl`), while
  the metrics and SDF files keep the stem as written
  (`<def stem>.<corner>.sdf`).
- **`--check`.** `--check REPORT --rerun --work-dir DIR` runs the analysis in
  `DIR`; a plain `--check REPORT` runs nothing, so it accepts the flag and
  creates no directory. See [`--check` / `--rerun`](#--check----rerun-issue-5841).

Omitting the flag keeps the `<request directory>/.klt/sta/` layout unchanged.

## Retained OpenROAD logs

Each STA script invocation retains `stdout.log`, `stderr.log`, and
`invocation.json` under `.klt/sta/openroad-logs/<invocation_id>/`
(`DIR/openroad-logs/<invocation_id>/` with
[`--work-dir DIR`](#scratch-directory---work-dir-issue-10184)), beside its
generated script. A retry creates a new invocation ID and preserves previous
logs. Single-corner JSON responses add `engine_log`; multi-corner responses
add `corners[].engine_log` for each actual session.

The entry has the same [fields and retention semantics as P&R](place-and-route.md#retained-openroad-logs):
invocation ID, script filename/hash, normalized script/metrics/log paths,
the launched `argv` and the `env_overrides` `klt` set (#9763), process
outcome/return code, the wrapper's `container_id` (`null` if no ID
was recorded), and `retention_errors`. New paths use
`{path, scope}` envelopes (as, since schema 2 / issue #2879, are
`def_path`, `verilog_path`, and `spef_path`). Log `repo` paths resolve from
the repository containing the request file (#6764) — the same root the
input-path fields use, never the invoking directory, so one request yields
one committed report from any cwd. For withheld `external` paths, find
`openroad-logs/<invocation_id>/` beside the generated script in the request's
`.klt/sta/` directory, or in `DIR` when the run was given `--work-dir DIR`.

Engine and missing-metrics errors retain their original diagnosis and append
` -- openroad invocation: <JSON entry>` to `error.message`. Retention
failures are secondary diagnostics and do not mask the engine failure.

When the captured output shows that `openroad` never really ran because its
container runtime was unreachable — the `docker` daemon is not running, or the
invoking user cannot open its socket, both of which the documented wrapper
(`scripts/install-openroad-docker.sh`) surfaces as a plain exit code `1`, the
same code a genuine timing failure uses — `error.message` additionally appends
a ` -- the openroad wrapper could not reach its container runtime ...` clause
naming that script and the remedy. This is a wording addition only (no
`schema_version` change, no new response field): the engine's own captured text
stays the primary diagnosis, and a genuine OpenROAD/Tcl analysis failure gets
no such clause. Seeing it in a CI log means the request was never analyzed, so
starting the runtime and retrying the *same* request is the right response
rather than changing the design.

A related mount gap gets its own appended clause (issue #5753, shared with
place-and-route): when OpenROAD reports it cannot open or read an absolute
path that this process can itself still read — e.g. a request directory
outside the invocation directory, which the documented wrapper does not
bind-mount — `error.message` appends a
` -- 'openroad' could not read '<path>', but this process can read it ...`
clause naming the path and the wrapper mounts, including the klt cache
root and `/tmp` when it differs from `$TMPDIR`. For inputs elsewhere, run
from a common ancestor of the request and its inputs. For a cached Liberty
file, regenerate the wrapper or set `KLT_CACHE_DIR` under a mounted
directory. See place-and-route’s “Installing OpenROAD” section. This is
likewise a wording addition only: a genuinely missing or unreadable file
gets no such clause, and no response field or `schema_version` changes.
Both captured streams remain separate and unabridged; the raw transcripts
may contain engine-emitted absolute paths. Log retention does not make a
partial output into successful timing evidence or isolate other STA artifacts.

```sh
klt sta request.json --format json >sta.json 2>sta.error.json
status=$?
# Inspect status and sta.error.json before consuming sta.json.
```

The JSON error is on stderr with exit status `1`; stdout is empty on an
application failure. An empty redirected `sta.json` is created by the shell,
not evidence of a completed analysis. No timeout is added, and logs are
written after capture: timeout/interrupt data is retained when available,
but an abrupt termination cannot guarantee a complete transcript.

## `--check` / `--rerun` (issue #5841)

A committed `klt sta --format json` report can be re-verified against the
request that produced it, the same affordance `klt place-and-route` and
`klt synthesize` have (issue #2224). The request stays **positional** — a `sta`
report does not echo it.

```bash
klt sta flows/gcd/sta.json --check flows/gcd/sta.report.json           # cheap
klt sta flows/gcd/sta.json --check flows/gcd/sta.report.json --rerun   # full
```

- **`--check REPORT` (cheap mode).** Re-resolves the request's geometry source
  (`def` or `verilog`), standard-cell liberty,
  [`pdk.io_library` Liberties](#io-library-timing) and caller-supplied `spef`, and
  re-hashes them and the request itself, comparing against the digests the
  report recorded: `provenance.input.content_hash`,
  `provenance.deck.content_hash`, for a request with a `spef` the SPEF
  digest(s) below, and `provenance.request_sha256`. No OpenROAD run. A
  `pdk.corners` (or map-form `spef`) report hoists `provenance.input` and
  carries one `corners[].deck.content_hash` per corner, so each corner is
  checked on its own and the moved one is named, e.g.
  `corners[ss_100C_1v60].deck.content_hash`. A map-form `spef` names the
  Liberty and interconnect corner together, e.g.
  `corners[ss_100C_1v60,min].deck.content_hash`. Each entry is checked against
  its resolved Liberty digest. A missing entry, a recorded hash of `null`, or
  a corner added to or removed from the request counts as drift.
  - **SPEF digest(s) (issue #9588).** The request's `spef` is resolved exactly
    as a run resolves it (symlinks followed) and re-hashed against the
    `spef_content_hash` the report recorded, so an edited SPEF reads `drifted`
    (exit 3) naming only that field. A scalar `spef` adds one top-level
    `spef_content_hash` entry, even when several Liberty corners share it. A
    map-form `spef` adds one
    `corners[<corner>,<axis>].spef_content_hash` entry per cell, labelled like
    the deck entries and compared with that cell's own recorded digest: with
    several Liberty corners, editing one interconnect file names each cell that
    reads it. These entries follow the existing ones, so earlier entries keep
    their positions. A request with no `spef` adds none.
  - **A report with no recorded SPEF digest never matches.** A `null` or absent
    `spef_content_hash` against a request that has a `spef` is drift, per the
    same "nothing recorded is not a pass" rule as every other digest. In
    particular a report written before the field existed now reads `drifted`
    until it is regenerated; this is deliberate. A request that *drops* its
    `spef` adds no SPEF entry; the request digest below reports that change.
  - **Activity file digest (issue #12032).** A request with
    `constraints.power_activity_file` adds a
    `power_basis.activity_file.content_hash` entry
    (`corners[<corner>].power_basis.activity_file.content_hash` for each corner
    of a `corners` report), so a re-simulated VCD or SAIF reads `drifted`.
    These entries follow the SPEF ones. A request without the field adds none.
  - **Request digest (issue #11143).** The file digests do not cover the
    request's own fields, so every report, flat or multi-corner, records
    `provenance.request_sha256` and `--check` compares it with the request it
    is given. Its entry is the last one in `checks[]`, so earlier entries keep
    their positions. An edited `input_delays`, `output_delays`,
    `output_load_pf`, clock period or any other value reads `drifted` (exit 3).
    To reproduce the digest from the loaded JSON object, compute
    `hashlib.sha256(json.dumps(request, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")).hexdigest()`.
    Whitespace and object key order in the file have no effect. The hash covers
    every request field as written, relative `def`, `verilog`, `spef` and SDC
    path strings included, so an edit with no effect on timing (`sdc_check`, a
    respelled path, `10` rewritten as `10.0`) is drift too.
  - **A report with no recorded request digest never matches.** A `null` or
    absent `provenance.request_sha256` is drift. A report written before every
    run recorded it (any whose request has no `multicycle_paths`) therefore
    reads `drifted` until it is regenerated; this is deliberate.
  - **Stored inputs (issue #10185).** A `def`, `verilog` or `spef` named by
    `artifact:` URI is fetched through the broker, verified and hashed like
    any other file, from a temporary directory that is removed afterwards.
    An object that cannot be fetched and verified is an error (exit 1), not
    drift. See [Inputs from the artifact store](#inputs-from-the-artifact-store-artifact-uris-issue-10185).
  - **Macro files are not re-hashed (issue #11038).** `macros[].lef_content_hash`
    and `macro_liberties[].content_hash` are compared by `--rerun`. Editing
    only the contents of a macro file leaves cheap `--check` at `match`.
    Editing a macro path in the request produces `drifted` on
    `provenance.request_sha256`, even if both paths refer to the same file.
- **`--rerun` (full mode, requires `--check`).** Re-runs the analysis and diffs
  the fresh report against the committed one, reporting every changed field
  under `drift`. The macro digests (issue #11038) are compared like any
  other field: an edited macro liberty is drift at
  `macro_liberties[<i>].content_hash` — at `corners[<n>].macro_liberties[<i>].content_hash`
  in every corner entry that read it — and an edited macro LEF at
  `macros[<i>].lef_content_hash`. A report committed before those fields
  existed reads `drifted` until it is regenerated, since the fresh report
  carries keys the committed one lacks. Excluded from the diff: `provenance.klt_version` /
  `klt_git_commit` / `klt_reinstall_spec` / `klayout_version` /
  `pdk.version` / `pdk.commit` and `engine_version` (tool churn, not evidence
  drift), the run-scoped `engine_log` object (a fresh `invocation_id` and the
  log paths named after it, at the top level and in every `corners[]` entry),
  and `sdf.content_hash`, at the top level and in every `corners[]` entry.
  That digest was excluded because OpenSTA's `(DATE ...)` timestamp made it
  differ on every run. The delivered `DATE` is fixed since issue #12499, so
  two runs now agree on it, but the exclusion stands: a report committed
  before that change carries the digest of a dated file and would read
  `drifted` until regenerated, and comparing it is a separate decision. So
  `--rerun` does not report a changed SDF delay through this digest; compare
  the `content_hash` of two reports, or the files, directly. Only the digest
  is left out of the `sdf` record. `warnings` (issue #12595) **is** compared,
  although `engine_version` is not: the key is present only when the report
  does not name its engine, so a report committed before the field existed
  still reads `match` against a fresh run that names its engine, and a fresh
  run that cannot name its engine where the committed one could (or the
  reverse) reads `drifted` at `warnings` — see
  [Engine version](#engine-version-engine_version-warnings-issue-12595).
  Everything else, including every `{path, scope}`
  envelope and `provenance.request_sha256`, is compared as-is: both sides are
  produced by the same code, so a committed report needs no extra
  normalization. The fresh report is embedded as `fresh`.
- `--rerun` without `--check` is an error (exit 1).
- **`--rerun` rewrites `.klt/sta/`** next to the request, exactly as a normal
  `klt sta` run does, and owns that directory for the rerun the same way, so
  a run already writing there refuses it with `outdir_locked` (exit `1`,
  never the `drifted` verdict's `3`). `--check` alone touches nothing.
- **`--rerun --work-dir DIR` (issue #10184)** runs in `DIR` instead and leaves
  the request's directory untouched (see
  [Scratch directory](#scratch-directory---work-dir-issue-10184)). `DIR` is
  the caller's choice for this run, so the diff then also excludes where the
  files the run wrote ended up: `sdf.path` / `sdf.scope` (top level and per
  `corners[]` entry) and `provenance.derived_macro_lefs[].path` / `.scope`.
  A report committed from the default layout, or from any other `DIR`,
  therefore still reads `match`. Whether an `sdf` exists, its `time_unit`,
  and a derived LEF's `filename` / `content_hash` are still compared, as is
  every input path. Without `--work-dir` those locations are compared as
  before. A plain `--check` accepts the flag and creates nothing.

Both modes emit the shared `--check` / `--rerun` payloads
(`schema_version`, `mode`, `report`, `status: "match" | "drifted"`, plus
`checks[]` or `drift[]`). Additive only: the `sta` report itself, its
`schema_version` and its verdict fields are unchanged.

## Output-directory ownership

**Output-directory ownership (issue #10330).** `klt sta` owns its scratch
directory — `.klt/sta/` next to the request, or `DIR` with
[`--work-dir`](#scratch-directory---work-dir-issue-10184) — for the whole
run: every session of a `corners[]` request, and `--check <report> --rerun`.
Ownership is taken before the directory is created. A second run on the same
directory (including relative and symlink aliases) or on an ancestor or
descendant fails immediately with error code `outdir_locked`. It exits `1`
with empty stdout, reports the error on stderr (in the standard error envelope
with `--format json`), and leaves the scratch directory untouched.
This also affects requests for different DEFs that previously ran safely in
parallel in one directory. To run in parallel, give each invocation a separate,
non-overlapping `--work-dir DIR` (for example, sibling directories). To reuse
one directory, wait for the first run to finish.

Without that ownership each session executed whichever bytes were on disk
when it started — the other request's script, or a splice of both — and a
run could report another request's constraints under `status: "ok"`.
`outdir_lock_unavailable` (same exit/streams) means locking itself is not
possible here. A killed or crashed run releases ownership automatically, and
a leftover owner record never blocks the next run. If `klt sta` is killed with
`SIGKILL`, its OpenROAD process or container can keep writing to the scratch
directory after ownership is released. Wait for the engine to exit before
reusing the directory.

Runs made one after another keep the file names and report paths documented
above, so `--check --rerun` of a report committed from the default layout
still reads `match`. A later
run still overwrites same-named scripts and metrics, so the `sta_*.tcl` on
disk is the latest run's; a report's `engine_log.script_sha256` records the
script that run executed. Full policy, library exceptions and platform
scope: [json-contract.md](../json-contract.md) "Output-directory ownership".

## Exit codes

| Code | Meaning |
| --- | --- |
| `0` | The analysis completed (or, with `--check`, the committed report still reproduces). |
| `1` | Failed to run — bad request, unresolvable `def`/`verilog`/PDK/LEF/`spef` (an `artifact:` input that cannot be fetched and verified included), a missing clock constraint, an OpenROAD engine error, another run owning the scratch directory (`error.code` `outdir_locked` or `outdir_lock_unavailable`), or (with `--check`) a missing/unparseable committed report; `--rerun` without `--check`. |
| `2` | Usage error (missing argument, bad `--format` value) — from argparse. |
| `3` | `--check` only: the committed report no longer reproduces (`status: "drifted"`). |

**A fresh run never exits `3`.** Like `klt place-and-route`, timing slack and violation
counts are data, not a built-in pass/fail gate — a negative `worst_slack_ns`
is an expected, correctly-reported number, not a contract-level failure. A
caller wanting "did timing close" as a pass/fail gate composes this contract
into `klt eval`'s descriptor with an explicit threshold, the same mechanism
`docs/cli/eval.md`'s own example already uses for `layout-metrics`'s
`cell_count`.

Per [`docs/json-contract.md`](../json-contract.md#exit-codes)'s additive
contract, a future release may still add a code above `2`; a consumer
should gate on the payload's own fields rather than assume the codes above
are exhaustive forever.
