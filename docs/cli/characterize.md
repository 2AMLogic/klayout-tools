# `klt characterize`

SPICE-driven NLDM timing **and power** characterization of one standard cell
-- or a batch of them -- at **one** PVT corner, emitting a single Liberty
(`.lib`) model (issues #2502, #2503).

```
klt characterize <request> [-o OUTDIR] [--lib PATH] [--backend BACKEND]
                          [--wait-for-capacity SECONDS]
                          [--keep-artifacts] [--cell NAME ...]
                          [--resume] [--timeout-s SECONDS] [--split-grid N]
                          [--keep-going]
                          [--compare-to LIB] [--format text|json]
```

## Why this exists

`klt` could already *consume* Liberty from three verbs — `klt synthesize`,
`klt place-and-route`, and `klt sta` all resolve a `.lib` through
`pdk_cells.resolve_liberty_for_cell_library` — and `native/statime` could
*parse* one (`liberty.rs` + `nldm.rs`'s bilinear interpolation). Nothing in
the tree **produced** one. Every other stage of the cell flow had an open
answer (layout, DRC, LVS, extraction, simulation, abstraction, timing,
power); characterization did not, so a cell you drew yourself could be
DRC/LVS-clean and simulation-verified and still be invisible to the timing
tools that consume libraries.

`klt characterize` closes that gap for the case that matters first: a
combinational cell, one corner, delay and transition time. Hand-rolling it
is a day of scripting and a large surface for silent error — the side-input
state a NAND's `A -> Y` arc must be measured under, the ramp duration that
yields a requested *threshold-to-threshold* input slew, the mapping from
input edge to `cell_rise` vs. `cell_fall`, whether the transient window was
long enough for the output to settle before the next edge. Each of those is
a way to produce a plausible table that is wrong.

Like `klt sim`/`klt sta`, this command takes a **request document**, not
positional file args. Relative paths inside it (`cell.netlist`,
`models.lib`, `options.osdi_preload[]`, `output.*`) resolve against the
**request file's own directory**.

- `<request>` — path to a request JSON file.
- `-o`/`--outdir` — where the generated testbench, generated `klt sim`
  request, raw sim report, round-trip probe, and (by default) the emitted
  `.lib` are written. Default: a `.klt/characterize/` directory next to the
  request file, or the request's own `output.outdir`.
- `--lib` — override the emitted Liberty path (default: the request's own
  `output.lib`, else `<outdir>/<library name>.lib`).
- `--backend` — `klt sim` execution backend for the sweep. The grid is a
  **single corner**, so the default `local` is normally correct. For
  `batch`/`remote` with `options.osdi_preload`, see
  [OSDI (Verilog-A) model preload](#osdi-verilog-a-model-preload) for the
  `$PDK_ROOT/<rel>` spelling. Those backends read `models.lib` from the
  runner image unless the request sets
  [`options.stage_model_inputs`](#staging-model-inputs-optionsstage_model_inputs).
- `--wait-for-capacity SECONDS` — with `--backend batch`, wait up to SECONDS
  (>= 0) for fleet capacity when a launch is refused (`batch_no_capacity` /
  `batch_concurrency_cap`), as in `klt sim`. Forwarded to **every** `klt sim`
  the run makes: each cell's main sweep and each constraint deck. `0` means
  one attempt; negative values and a non-`batch` `--backend` are refused
  before any I/O. Omitted, nothing is passed.
- `--keep-artifacts` — keep the per-corner ngspice log/deck under
  `<outdir>/sim/`.
- `--cell` — characterize only the named cell out of a batch request's
  `cells` array. Repeatable; default every declared cell. A name the request
  does not declare is an error (never a silent no-op), and `--cell` on a
  single-cell (`cell`) request is an error too.
- `--resume` — recover an interrupted run (issue #5350). Every cell and
  constraint deck runs under a deterministic directory
  (`<outdir>/cells/<cell>/`, `.../constraints/<label>/`). With `--resume`, a
  leg whose generated testbench and sim request are unchanged and whose
  `sim-report.json` is already on disk is reloaded, not re-simulated; the
  remaining legs run through `klt sim --resume`, so with `--backend batch` a
  leg whose job was already submitted (recorded in that leg's
  `sim/batch-receipt.json`) re-attaches to it instead of paying for the fleet
  again. Changed inputs never reuse a stale report or job: they resubmit.
  Overrides the request's `options.resume`; on a non-batch backend it reuses
  collected legs and otherwise behaves as `klt sim --resume` does.
- `--timeout-s SECONDS` — per-sim wall-clock timeout (issue #5380). Overrides
  the request's `options.timeout_s` (default 900) for every sim the run
  generates — cell sims and constraint decks — with the same precedence as
  `klt sim --timeout-s`. A non-positive value is an error (exit `1`). The
  `timeout_preflight_warning` in a sim report predicts when the default is too
  small. The timeout is not part of `--resume`'s reuse key (issue #5410):
  changing only `--timeout-s` on a resumed run reuses collected legs and
  re-runs only failed ones.
- `--split-grid N` — split each cell's input-slew rows into at most `N`
  contiguous chunks (`min(N, rows)`), each its own sim leg (its own fleet job
  with `--backend batch`) under `<cell dir>/grid-<k>/` (issue #5410). For a
  cell whose whole grid outruns the fleet job ceiling. The chunks are merged
  into the same tables, power tables, leakage and pin capacitance an unsplit
  run produces; leakage and pin capacitance come from chunk 1. Overrides
  `options.split_grid`; default 1 (one leg, decks byte-identical to before).
  A non-integer or `< 1` value is an error (exit `1`) before any simulation.
  A failing chunk is named in the error (`grid chunk k/N`); `--keep-going`
  still isolates the cell and `--resume` re-runs only the failed chunk. In
  the response, `simulation.testbench/request/report` name chunk 1 and
  `runtime_s` sums the chunks.
- `--keep-going` — batch requests only (issue #5380; refused on a single-cell
  `cell` request, like `--cell`). A cell whose characterization fails
  (including a failure inside one of its constraint decks) is recorded in the
  response's `failed_cells` and skipped; the other cells still run and one
  `.lib` covers the successful cells. If *every* cell fails, no `.lib` is
  written and the run errors (exit `1`) listing the failures. Without
  `--keep-going` the run is fail-fast, as before. A characterization is data,
  not a verdict, so a partial result exits `0` and the text output warns
  loudly; re-run with `--resume` to retry only the failed cells — the finished
  ones are reused. Composes with `--cell`.
- `--compare-to` — a reference Liberty file (typically the vendor library for
  the same corner) to compare the emitted `.lib` against arc by arc. The
  result lands in the response's `comparison` block; see "Accuracy against a
  vendor library".
- `--format` — `text` (default) or `json`.

Requires `ngspice` on `$PATH` (it is `klt sim` that runs it — see
[`sim.md`](sim.md)). Needs no KLayout, no Docker, and no PDK unless the
request's `models` block names one.

## Scope of this command

**In scope**: one cell or a batch of cells (one combined `.lib`); one PVT
corner; every *combinational* timing arc of each cell; `cell_rise`,
`cell_fall`, `rise_transition`, `fall_transition`, `related_pin`,
`timing_sense`, `timing_type : combinational`; per-arc `internal_power()`
with `rise_power`/`fall_power`; per-cell `cell_leakage_power` and one
`leakage_power()` group per input state; per-input-pin **measured**
`capacitance` with its `rise_capacitance`/`fall_capacitance` split. For a
cell that declares `cell.clock_pin` (edge-triggered) or `cell.enable_pin`
(level-sensitive latch), also its **clock-to-output** / **enable-to-output**
arcs (`timing_type : rising_edge`/`falling_edge`), a latch's **transparent**
data-to-output arcs (`timing_type : combinational`) and, for each pin listed
in `cell.constrained_pins`, its **setup/hold** constraint arcs
(`setup_rising`/`hold_rising` or the `*_falling` pair) — see ["Sequential
cells"](#sequential-cells-clock-to-output-latches-and-setuphold) — and, for
either kind of sequential cell, its **state group** (`ff`/`latch`) with an
`IQ`/`IQN` `function` on every output — see ["State
groups"](#state-groups-ff-and-latch-issue-11269).

**Out of scope**, deliberately — read the absence of a group as "this
command did not measure it", never as an assertion about the cell:

| Not emitted | Where it belongs |
|---|---|
| more than one corner per invocation / per file | invoke once per corner; see "Multiple corners" below |
| `min_pulse_width`/`min_period`, set-vs-reset priority characterization | not filed (clock-to-output, transparent latch, setup/hold, async `preset`/`clear`, `recovery_*`/`removal_*` and the `ff`/`latch` state groups are emitted; see "Sequential cells") |
| `when`-qualified arc/power splitting, `bus`/`bundle` pins, input-pin (hidden) `internal_power` | not yet filed |

## How it works

1. **Arcs are derived, not declared.** Each output pin's Liberty `function`
   is parsed and evaluated over the input cube. An arc exists for every
   (output, input) pair where toggling the input can toggle the output, and
   each arc gets a **sensitizing vector**: the constant values the *other*
   inputs are held at so the related input actually propagates. For
   `function : "!(A*B)"` that yields two arcs, `A -> Y` measured with `B`
   high and `B -> Y` measured with `A` high — not the all-low state where a
   NAND output never moves. Enumeration is exhaustive over `2**n` (standard
   cells have a handful of inputs) and deterministic (first sensitizing
   vector in a fixed order wins), so the same metadata always produces the
   same arcs and the same stimulus. See
   `src/klayout_tools/characterize_arcs.py`.
2. **One deck, one simulator run.** The generated testbench instantiates the
   cell once per (arc, input transition, output load) triple — each instance
   with a private `PWL` ramp source, a private output node, and a private
   load capacitor, all sharing one supply — and a single `tran` analysis
   drives every instance's related input low → high → low. One instance
   therefore yields **both** output edges, hence all four tables for its grid
   point. A 7x7 grid of a 2-input cell is 98 instances in one deck, which is
   one `klt sim` corner, not 98 simulator invocations. (That is also why this
   verb is safe on a shared host: there is no hand-rolled `ngspice` grid to
   fan out.)
3. **Four timing `.meas` cards per grid point.** Delay is measured
   input-threshold → output-threshold; transition is measured between the
   library's own slew thresholds on the output edge. Which *input* edge
   produces the rising output edge follows the arc's measured polarity, so a
   `negative_unate` arc's `cell_rise` is correctly triggered by the input's
   *falling* edge.
4. **Four power `INTEG` cards per grid point, on the same instances.** Each
   instance reaches the shared rails through its own 0 V ammeter pair, so
   the charge each rail delivers to *that* instance over *that* edge is one
   `.meas tran ... INTEG` card away -- additive instrumentation on the same
   run, not a second simulation campaign. See "Power and leakage".
5. **Leakage on `2**n` static instances, same deck.** One never-switching
   instance per input state, its supply through its own ammeter; the average
   supply current over the run is that state's static current.
6. **Pin capacitance on one probe instance per input pin, same deck.** The
   pin is driven through its own 0 V ammeter with the cell's other inputs at
   that pin's timing-arc side-input state, and the charge it draws while it
   crosses the library's own slew thresholds is two more `INTEG` cards. See
   "Pin capacitance".
7. **Emit and verify.** Tables are reshaped into a Liberty NLDM library
   (`src/klayout_tools/liberty_writer.py`) and written, then the emitted file
   is parsed back through `native/statime`'s own Liberty reader before the
   run reports success.

In batch mode steps 1-6 run once **per cell** (one `klt sim` corner per
cell, artifacts under `<outdir>/cells/<cell>/`), and step 7 runs once over
the combined library. See "Batch mode".

When the simulation backend resolves to `batch`, the request has more than
one cell, and it sets `batch.capacity_wait_s` > 0, up to 4 cells are
characterized concurrently (each submits its own fleet job and waits out a
capacity refusal). Without `capacity_wait_s` cells stay serial, since a burst
of concurrent submits would hit `batch_no_capacity`. Results, Liberty cell order and
the report's `cells` order are unchanged; the first failing cell cancels cells
not yet started. Other backends stay serial.

### Global substrate nodes in an extracted netlist

All instances in a characterization deck share each `.GLOBAL` node.
Switching in one instance can couple into the others through a floating
substrate, distorting leakage, energy and timing. When `klt extract --parasitics`
omits the substrate from the cell's port list (for example, with an explicit
`--pins` list), it writes `.GLOBAL vsubs` with a default 1 TΩ DC anchor.
The same rule covers isolated regions named `vsubs_iso<n>`. See the
[extraction scope rules](extract.md#substrate-dc-reference-issue-1263-node-scope-issue-1503).

To find which declared globals a cell uses, `characterize` follows instance
port bindings, `.include`/`.inc` files and the sections selected by
`.lib <file> <section>`. It also reads the request's
`models.param_file` and the section of `models.lib` selected by
`corner.process`, where an instance may get its bias source. Relative
`models.lib` and `models.param_file` paths resolve from the characterization
request's directory, or from the PDK variant when the request names a PDK.
The generated simulation request lives in the output directory, so
`characterize` resolves these paths before writing it. For `.lib` cards
inside the netlist, use an absolute file path with ngspice-42.
The testbench already drives `0`, `gnd` and `vdd`.
A `.global` card counts wherever the active circuit declares it: the cell
netlist, `models.param_file` or the selected `models.lib` section.

| The netlist has on the node | What happens |
|---|---|
| a voltage source (`V`, `E`, `H`, or `B` with `v=`), or a resistor of at most 1 ohm, leading (directly or through more of the same) to ground or a supply rail | nothing: left as written, nothing reported |
| only resistors of 1e12 ohm or more to ground (a DC anchor), with nothing but 0 V `V` sources and resistors of at most 1 ohm between the nodes so joined | every generated deck (main sweep, `--split-grid` legs, constraint and async decks) adds `Vklt_gtie<i> <node> 0 DC 0`; the node is listed in `simulation.tied_global_nodes` |
| a resistor between those thresholds, a resistance that cannot be told, a source other than a 0 V `V` source joining an anchored node, a branch to another net, an uncertain drive, or no DC bias connection | the deck preserves the node's connections and reports the reason in a `floating_global_node` warning in JSON and on stderr |

Resistance thresholds apply to the effective value, the card's value times
`scale` over `m`. It cannot be told for a model-based or expression-valued
resistor, a nonzero temperature coefficient, or a resistor inside an `X`
instance with an `m=` other than 1.

A source whose other end floats, such as a 0 V probe to a sense node, holds
nothing. The sense node is judged together with the global one. A source with
an offset or a waveform there (or a controlled source) blocks the tie, because
grounding one of its sides moves the other. If a switch
can connect the substrate to a bias rail, its operating state matters.
`characterize` preserves the switch and reports a `floating_global_node`
warning. Other devices with uncertain DC drive, conditional sources, ambiguous
instance bindings and shorts to signal terminals also leave the circuit intact.

On a four-terminal MOSFET, the gate is a load. An NMOS bulk can also load a
ground substrate. Its presence permits the automatic tie when the only bias
connections are high-resistance anchors to ground. The selected model cards,
including geometry bins, identify NMOS devices. A channel terminal on the
node, a PMOS or unknown bulk, and a discrete diode can each conduct a bias
current and therefore trigger a warning when no stiff path holds the node.
An NMOS body junction can also conduct if its channel goes below ground.
When the cell contains a source that could produce that bias, the classifier
preserves the substrate connection and names the source in its warning.

Tying gives the same circuit as appending `Vtie vsubs 0 0` to the netlist, so
a netlist that already does that is unchanged. A node is also left untied, with
a warning, when an `.include` or `.lib` section could not be read, because the
unread text may already drive it. An unresolved `X` instance can drive a
global internally, even if that node does not appear in its port list. Such
an instance blocks ties on globals observed elsewhere in the active circuit.

For a deliberate resistive tie, such as `klt extract --substrate-tie-ohms 1e4`,
check that the chosen bias holds across the shared instances before using the
measured leakage, energy or timing. The warning suggests adding a source
only when the netlist has no DC bias connection.

With `--keep-going`, warnings include affected cells whose simulation failed.

A substrate net that is a `.SUBCKT` port has no `.GLOBAL` card and is not
touched by any of this. Name it in `power_pins` under a key with no `v` in it
(for example `"sub"`), which binds it to ground; an extra `power_pins` key that
contains `v` binds its terminal to the supply.

### Input slew: what `index_1` means and what is applied

`index_1` values are Liberty input *transition times*: the time between the
library's slew thresholds (`slew_lower_threshold_pct_rise` …
`slew_upper_threshold_pct_rise`, default 20% → 80%), scaled by
`slew_derate_from_library`. The applied stimulus is a **linear rail-to-rail
ramp** whose duration is chosen so its threshold-to-threshold time equals the
requested index value:

```
ramp_duration = index_1_value / slew_derate_from_library / ((upper_pct - lower_pct) / 100)
```

With the defaults that is `index / 0.6`. A linear ramp is not the same
stimulus a commercial characterizer applies (those drive the pin from a
*driving cell* of a declared size, which gives a realistically curved edge),
so expect a small, systematic difference from a vendor table — measured
against IHP's own `sg13g2_inv_1` typ corner it was within a few percent
across the 7x7 grid. "Accuracy against a vendor library" below quantifies
it arc by arc for a handful of cells.

### Transient window and the settle check

The window is `settle → rise edge → settle → fall edge → settle`, with
`settle` defaulting to `max(2 ns, 3 x the longest ramp)`. If the window is
too short, a `.meas` card still *finds* a crossing — it just measures against
a starting level that never reached the rail — so an under-sized window
produces a table that is **wrong rather than absent**. The run therefore
checks each grid point's own measured `delay + transition` against 90% of the
settle window and fails with a named error, naming the offending point, if
any exceeds it. Raise `options.settle_ns` and re-run.

`options.tran_step_ns` (default `min(1 ps, shortest ramp / 10)`) is pinned as
ngspice's `tmax` too, not just its suggested step: the smallest grid
transition is tens of picoseconds, and ngspice's default max step would
resolve it with a handful of timepoints, making the `.meas` interpolation
error comparable to the quantity being measured.

### Negative delays are legitimate

A strong cell driven by a slow input edge into a light load can finish
switching *before* the input crosses its 50% threshold, so `cell_rise`/
`cell_fall` can legitimately be slightly negative at the slow-slew /
light-load corner of the grid. That is a real property of a 50%-threshold
delay definition, not a measurement failure; real libraries bound it with
`default_max_transition` rather than by clamping. This command emits what it
measured and never clamps.

### Sequential cells: clock-to-output, latches and setup/hold

A cell that declares `cell.clock_pin` (edge-triggered, issue #4755) or
`cell.enable_pin` (level-sensitive latch, issue #5521) is characterized as a
sequential cell. Without either, a sequential cell is still **refused**:
its output `function` references an internal state node (`IQ`, `IQN`) that is
not a declared input pin, and that stays a hard error (`... which is not a
declared input pin of this cell`) rather than a mis-characterized
combinational arc.

| Field | Meaning |
|---|---|
| `cell.clock_pin` | Declared input pin that clocks the cell. Makes the cell **edge-triggered** sequential. Mutually exclusive with `enable_pin`. |
| `cell.clock_edge` | `"rising"` (default) or `"falling"` — the active edge. Requires `clock_pin`; refused on a latch. |
| `cell.enable_pin` | Declared input pin that enables a **level-sensitive latch**. Mutually exclusive with `clock_pin`. |
| `cell.enable_level` | `"high"` (default) or `"low"` — the enable's active level. Requires `enable_pin`. |
| `cell.static_inputs` | Optional `{pin: bool}` held constant for every non-clock/non-enable input the output `function` does not reference (e.g. `{"RESET_B": true}`); all other unreferenced inputs are held low. |
| `cell.async_pins` | Optional array of `{"pin", "kind", "active"}` asynchronous set/reset pins; requires `clock_pin`. See "Asynchronous set/reset arcs" below. |

For a sequential cell each output pin's `function` is its **next-state
expression over the data pins** (`D` for a `Q`, `!D` for a `QN`) — not an
`IQ`-style state reference. The clock pin may not appear in it. One arc per
output pin is emitted: `related_pin` = the clock, `timing_type :
rising_edge` (or `falling_edge`), `timing_sense : non_unate`, with all six
NLDM tables measured on the same slew × load grid (slew = clock slew). The
response arc carries `timing_type`. The cell also gets an `ff` state group
and each output a `function` of `"IQ"`/`"IQN"` — see ["State
groups"](#state-groups-ff-and-latch-issue-11269) below.

The testbench drives three clock pulses: a priming pulse that captures the
output-low state, a pulse after the data moved to the output-high state
(→ `cell_rise`/`rise_transition`), and a pulse after it returned
(→ `cell_fall`/`fall_transition`). Setup/hold constraint arcs **are**
supported — see ["Setup/hold constraint arcs"](#setuphold-constraint-arcs-issue-4756)
below; they, and the asynchronous set/reset arcs below, are opt-in through
their own request fields. Still **not supported**: latch time borrowing,
min-pulse-width and `when`-qualified arcs. Worked example:
`examples/characterize/request-dff.json`. Internal-power tables for these
arcs cover the active clock edge's window only and are first-order.

**`clock_pin` asserts edge-triggered semantics.** It is not a generic "this
pin sequences the cell" field: it yields exactly one clock-to-output arc per
output and references setup/hold to that same edge, which is wrong for a
transparent cell on both counts. A latch must be declared with
`cell.enable_pin` (next section) — the request carries nothing else that
would tell a latch from a flop, so a latch declared through `clock_pin` is
characterized as the flop it claims to be rather than refused.

#### State groups: `ff` and `latch` (issue #11269)

Timing arcs say how fast a sequential cell's outputs move, not what the cell
*is*. Without a state group, and an output `function` that names the state,
Yosys' `dfflibmap` maps no flip-flop from the file and a synthesis against
the library cannot use the cell. So a flop emits one `ff (IQ, IQN)` group, a
latch one `latch (IQ, IQN)` group, and every output pin a `function` of
`"IQ"` or `"IQN"`:

```
    ff (IQ, IQN) {
      clocked_on : "CLK";
      next_state : "D";
      clear : "!R";
      preset : "!S";
    }
    ...
    pin (Q) {
      direction : "output";
      function : "IQ";
```

| Attribute | Value |
|---|---|
| `clocked_on` | the `clock_pin` — `"!CLK"` for `clock_edge: "falling"`. |
| `next_state` | the first output pin's `function`: its next-state expression over the data pins, verbatim, however many pins it names (a scan or mux input). |
| `enable` | the `enable_pin` — `"!G"` for `enable_level: "low"`. |
| `data_in` | as `next_state`. |
| `clear` / `preset` | the `async_pins` entries of a flop (below). A latch is declared without them. |

`IQ` is the stored state and `IQN` its complement. The first output pin is
`IQ`, unless its `function` is a top-level negation (`"!D"`, `"D'"`): the
negation then moves into the role, so that output is `IQN` and `next_state`
is the expression without it (`"D"`). Every other output is compared with
the first **by value** over the whole data-pin cube — not by spelling — and
is `IQ` where equivalent (`"!A + !B"` against `"!(A*B)"`) and `IQN` where
complementary.

For a flop with `async_pins` the group also carries `clear` and `preset`;
without them it would describe a flop with no set or reset. Which attribute
a pin appears under follows its **measured** forced level, read through the
`IQ`/`IQN` roles — a pin that drives `IQ` low (`QN` high) is `clear` — and
must agree with its declared `kind`, and it must force **every** output the
same way: an output a reset spares is not that reset's state. Each condition
is a boolean expression that is true while the pin is asserted, so an
active-low pin is negated (`clear : "!R"`), exactly as Yosys reads it, and
two pins of one kind are OR-ed (`clear : "!R1 + !R2"`).
`clear_preset_var1`/`var2` are never written, because set-vs-reset priority
is not measured.

**All or nothing.** When one `(IQ, IQN)` pair cannot describe the cell
truthfully, no state group and no sequential output `function` is emitted and
the timing arcs are unchanged:

- outputs that are neither equivalent nor complementary (two outputs with
  independent next states);
- an input pin that is not the clock/enable, not named by the `next_state`
  expression and not a declared async pin — for example one tied by
  `static_inputs`, which no output `function` may reference;
- an async pin that forces only some of the outputs (a reset that clears `Q`
  but spares a second state output), whose forced levels disagree across
  outputs, or whose measured level contradicts its declared `kind`.

The response is the same either way: `cells[].cell.pins[].function` always
echoes the request's next-state expression, and the `.lib` is where the
group is read back.

#### Level-sensitive latches (issue #5521)

`cell.enable_pin` (plus optional `cell.enable_level`, `"high"` by default)
declares the cell a latch. The enable's **opening** edge is the edge onto its
active level and its **closing** edge is the edge away from it, so an
active-high enable opens rising and closes falling. Declaring `enable_pin`
together with `clock_pin` — or with `clock_edge`, whose job `enable_level`
takes over — is a named error, as is an `enable_pin` that is not a declared
input pin.

Each output pin's `function` is read the same way as a flop's: its next-state
expression over the data pins, which for a latch is also what the output
tracks while the enable is open. Three kinds of group come out of one run,
per output pin:

| Group | `timing_type` | Measured with |
|---|---|---|
| transparent data → output, one per data pin the `function` references | `combinational` | the enable held at its **active** level |
| enable → output | `rising_edge` (active-high) / `falling_edge` (active-low) — the **opening** edge | the three-pulse enable stimulus every sequential cell uses |
| setup/hold on each `constrained_pins` entry | `setup_falling`/`hold_falling` (active-high) / `setup_rising`/`hold_rising` (active-low) — the **closing** edge | bisection, below |

All of them carry the six NLDM tables on the same `input_transition_ns` ×
`output_load_pf` grid as any other arc (the constraint tables use the slew
axis twice, as for a flop). The transparent arcs get `timing_sense` derived
from the `function` exactly as a combinational cell's do, and they share the
enable arc's deck: the sequential schedule's two measured-edge slots are each
as wide as the whole combinational schedule, so one ramp on the data pin
measures the same quantity there as it would in a combinational run.

The cell gets a `latch (IQ, IQN)` state group and each output a `function`
of `"IQ"`/`"IQN"`, by the same rules as a flop's `ff` group — see ["State
groups"](#state-groups-ff-and-latch-issue-11269) above. Latch time borrowing
in `klt sta`, async set/reset arcs and `min_pulse_width` stay out of scope.
Worked example: `examples/characterize/request-dlat.json`.

##### The latch probe's pass criterion

Bisection needs a per-probe pass/fail test, and a latch has no
clock-to-output delay to degrade: the output already moved when the data
moved, well before the closing edge. A latch probe therefore **passes when
both** of these hold, and the reported constraint is the smallest passing
separation either way:

1. its **transparent data-to-output delay** — the capturing data edge to the
   output edge it produces — is within `(1 + constraint_degradation)` of the
   same delay measured at the window's wide end (that wide-end value is what
   `reference_delay_ns` reports for a latch), **and**
2. the output still **holds the captured level** at the end of the run, after
   the enable has closed and the data has moved on.

(2) is what discriminates in practice. A setup probe whose data arrives too
late closes the latch before the new value propagates, so the output falls
back to the value it held; a hold probe whose data leaves too early is
followed transparently back to the old value. (1) keeps the criterion from
accepting a point that only captured because the transparent path itself had
degraded. The probe deck opens the enable once, early, and places the data
waveform relative to the close — same waveform as a flop probe's, referenced
to the other edge.

#### Setup/hold constraint arcs (issue #4756)

`cell.constrained_pins` (an array of data input pins; requires
`cell.clock_pin`, or `cell.enable_pin` for a latch) adds setup and hold
constraints of each listed pin against the clock — or, for a latch, against
the enable's closing edge. Each pin yields four response entries in the cell's
`constraints[]` — setup and hold for a rising and a falling data edge — and,
in the `.lib`, a `timing_type : setup_rising` and a `hold_rising` group (or
`*_falling` for a falling-edge clock; for a latch the suffix names the
enable's **closing** edge, so an active-high enable yields `*_falling`) on
the data pin with
`rise_constraint`/`fall_constraint` tables over
`constrained_pin_transition` × `related_pin_transition` (both axes are
`grid.input_transition_ns`; `output_load_pf` does not apply — the minimum grid
load is used).

Each constraint is found by **bisection** over the data-edge-to-clock-edge
separation (50% to 50%). A probe passes when the output still makes the
expected transition **and** its clock-to-output delay is within
`(1 + constraint_degradation)` of the delay with the data edge far from the
clock (the reference). Setup is the smallest passing separation with the data
edge *before* the clock edge; hold is the smallest passing separation with
the data edge *after* the clock edge, so hold is negative when the cell
tolerates the data moving before the clock edge. The reported value is the
passing side of the final bracket, so it is within `constraint_tolerance_ns`
of the true boundary and never optimistic. All grid points of an iteration
share one `klt sim` run (`2 + ceil(log2(window/tolerance))` runs per cell).

| Option (`options.*`) | Default | Meaning |
|---|---|---|
| `constraint_degradation` | `0.1` | Allowed clock-to-output delay push-out, as a fraction of the reference, in `(0, 1]`. |
| `constraint_window_ns` | `[-1.0, 2.0]` | `[low, high]` separation search window; `low < 0 < high`. |
| `constraint_tolerance_ns` | `0.002` | Bisection stops when the bracket is narrower than this. |

Each `constraints[]` entry carries `pin`, `related_pin`, `output_pin`, `kind`
(`setup`/`hold`), `data_edge` (`rise`/`fall`), `timing_type`, `constraint`
(`index_1` = data transition, `index_2` = clock transition, `values`, ns),
`reference_delay_ns`, `degradation`, `tolerance_ns` and `iterations`. The
field is additive: it is `[]` for a cell with no `constrained_pins`.

**Failure to converge is a named error, never a fabricated value.** If, at any
grid point, the output does not make the expected transition even at the
window's wide end, or the cell still captures at its narrow end, the run fails
with a message naming the pin, kind, edge and slews (widen
`constraint_window_ns`, or check `function`/`static_inputs`). For a latch the
same applies to the held-level half of its criterion: a wide end at which the
output does not hold the captured value is an unbracketable point, not a
value. A constrained pin must be a data pin some output's next-state
`function` toggles with alone. Worked examples:
`examples/characterize/request-dff-constraints.json` (flop) and
`examples/characterize/request-dlat.json` (latch).

#### Asynchronous set/reset arcs (issue #5520)

`cell.async_pins` declares the cell's asynchronous set/reset pins — an array
of `{"pin", "kind", "active"}` objects, requiring `cell.clock_pin`:

| Field | Meaning |
|---|---|
| `pin` | A declared non-clock input pin. |
| `kind` | `"clear"` (the pin drives the cell's stored state to 0) or `"preset"` (to 1). |
| `active` | `"low"` or `"high"` — the level at which the pin asserts. |

```json
"async_pins": [
  {"pin": "R", "kind": "clear",  "active": "low"},
  {"pin": "S", "kind": "preset", "active": "low"}
]
```

A declared async pin is **held at its inactive level** for the whole
clock-to-output and setup/hold measurement, without the request also listing
it in `static_inputs` — in fact doing so is an error, as is naming the clock,
an undeclared pin, the same pin twice, a pin `constrained_pins` also lists,
or one an output's next-state `function` references. A request that declares
no `async_pins` emits a byte-identical `.lib` and response.

**Propagation arcs: `timing_type` follows the output, not the pin.** Each
declared pin gets one `timing()` group per output it forces, on the usual
slew × load grid (slew = the async pin's own transition): `preset` where the
output is driven **high** (`cell_rise`/`rise_transition` only) and `clear`
where it is driven **low** (`cell_fall`/`fall_transition` only). So an
active-low clear pin reads `clear` on `Q` and `preset` on an inverted `QN`.
The opposite pair of tables is **absent**, not zero: a pin that drives an
output to a level has no edge in the other direction to measure.
`timing_sense` follows the pin's own active level — an active-low pin forcing
an output low moves the same way the pin does, so `positive_unate`.

Which way each output is forced is **measured, not inferred from `kind`**:
the deck probes both primings of every (output, pin) pair — the clock sets
the output high in one and low in the other — and asserts the pin in each.
For a forced output, exactly one priming produces an edge at every grid point.
An unaffected output has no crossing in either priming and receives no arc
from that pin. A declared pin must force at least one output. Conflicting
directions or incomplete measurements across the grid produce a named error.

**Recovery and removal** ride the same bisection as setup/hold, with the
pin's *release* edge as the constrained edge and the other async pins held
inactive. Only the release edge is constrained, so each group carries a
single table — `rise_constraint` for an active-low pin, `fall_constraint` for
an active-high one — under `timing_type : recovery_rising` / `removal_rising`
(or `*_falling` for a falling-edge clock), and the cell's `constraints[]`
gains matching entries with `kind` `recovery`/`removal`. The same
`constraint_degradation` / `constraint_window_ns` / `constraint_tolerance_ns`
options apply, and the cases share the setup/hold run, so an async pin adds
no simulation rounds beyond the propagation deck.

- **Recovery** keeps setup/hold's criterion: the pin is released `r` before
  the clock edge and the probe passes when the output still makes the
  captured transition within `(1 + constraint_degradation)` of the reference.
- **Removal inverts it.** The pin is still asserted at the clock edge and
  released `h` after it, and the passing outcome is that the clock edge is
  *ignored* — so a pass is the output making **no** transition at all, the
  bracket checks invert with it (the window's wide end must not capture, its
  narrow end must), and `degradation` does not apply. Removal entries
  therefore report `reference_delay_ns : null` and `degradation : null`.
  Failure to bracket is the same named error setup/hold raises.

The `async_arcs[]` field carries the measured propagation arcs: `pin`,
`output_pin`, `related_pin`, `timing_type`, `timing_sense`, `forced_level`
(`high`/`low`), `active`, `side_inputs`, and the one measured
delay/transition table pair. It is **present only for a cell that declares
`async_pins`**, which is what keeps a request without them byte-identical.
Internal-power tables are not emitted for forced arcs.

**Out of scope here**: set-vs-reset priority when both pins are asserted (the
vendor `dffsr_1` expresses this with `when`-qualified arcs; every arc here is
measured with the other async pin inactive and emitted unqualified, and it is
why the `ff` group carries no `clear_preset_var1`/`var2`),
`min_pulse_width`/`min_period`, `non_seq_setup`/`non_seq_hold` between the
two async pins, and making `klt sta` *use* the new groups
(`native/statime` keeps reading them as an untyped arc). Worked
example: `examples/characterize/request-dffsr.json`.

### Multiple corners

One invocation, one corner, one file. Run the command once per corner, each
with its own `corner` block and `output.lib`, and let the consumer pick the
file — exactly how a vendor library ships (`sg13g2_stdcell_typ_1p20V_25C.lib`
and friends are separate files). Multi-corner Liberty is not a shape this
command emits.

## Power and leakage

### Internal energy: `rise_power` / `fall_power`

Every arc carries an `internal_power()` group on its output pin, with
`related_pin` equal to the arc's and `rise_power`/`fall_power` tables over the
**same** `index_1` x `index_2` axes as the timing tables (emitted against a
`power_lut_template`, `input_transition_time` x
`total_output_net_capacitance`). Values are in Liberty's internal-energy unit,
`voltage_unit**2 * capacitive_load_unit` -- **pJ** for this command's fixed
1 V / 1 pF units.

The tables hold **internal** energy, not total energy: a Liberty power
consumer (`klt power`, OpenSTA) adds the load's own `C_load * V**2 / 2` per
output transition on top of the table, so the table must exclude it or the
load would be counted twice. Per output edge:

```
E_edge = V * (Q_vdd + Q_gnd) / 2  -  C_load * V**2 / 2
```

`Q_vdd` is the charge drawn from the vdd rail and `Q_gnd` the charge returned
to the gnd rail over the window of the *input* edge that produces that output
edge (the same trigger choice the delay cards use, so a table never pairs one
edge's delay with the other edge's energy). Averaging the two rails is what
makes the rise/fall split symmetric: on an output rise `Q_vdd` carries the
load *and* internal-node charge while `Q_gnd` carries only short-circuit
current, and on a fall the reverse -- so each edge owns half the
internal-node energy plus its own short-circuit energy, and the two edges sum
to the whole-cycle internal energy exactly. (The alternative -- "vdd rail
only, subtract `C_load * V**2` on the rise" -- sums to the same cycle total
but piles all internal-node energy onto the rise edge. Measured against
IHP's `sg13g2_stdcell` it is the worse fit: mean per-point error ~2-5 fJ
against ~0.2-1.3 fJ for the symmetric split. The vendor split does differ on
arcs through a series stack, but not because it picks a different rail --
see "Accuracy against a vendor library" for why neither convention fixes
that, and issue #2527 for the node-voltage evidence.)

Consequences worth knowing:

- At heavy loads an entry is a small difference of two large numbers (a
  ~2 fJ internal energy out of ~220 fJ of rail energy at 0.3 pF / 1.2 V), so
  it carries the integration's noise; nothing is clamped, and a slightly
  negative entry would be emitted as measured (none occurred on the
  `sg13g2_stdcell` comparison below).
- Supply leakage integrated over the (settle-dominated) window is left in:
  tens to ~100 pW over a 7x7 grid's ~17 ns window is a few attojoules, three
  orders of magnitude below the femtojoule internal energy.

### Leakage: `cell_leakage_power` / `leakage_power`

For each of the cell's `2**n` input states a never-switching instance is
added to the same deck, its vdd terminal -- and every input held **high** --
fed through one ammeter; low inputs are tied to ground. The state's static
power is `V * I_avg` (in pW, the library's `leakage_power_unit`). Routing the
high inputs through the ammeter matters: their gate leakage is drawn from the
supply too, and measured on `sg13g2_inv_1` with `A` high, leaving it out
under-reports the state by roughly a third.

Each state becomes a `leakage_power()` group whose `when` is the conjunction
of its input literals (`"A&!B"`), and `cell_leakage_power` is the unweighted
mean over all states -- the convention IHP's own library uses (its
`sg13g2_inv_1` reports 63.0032 = the mean of 82.469 and 43.5374).

## Pin capacitance

Every **input** pin gets a measured `capacitance`, plus the
`rise_capacitance`/`fall_capacitance` split beside it. Output pins get
neither (they get `max_capacitance`, the grid's largest load).

### How it is measured

One extra instance per input pin joins the same deck (`cp<i>`), so this costs
no second simulator run:

- The pin is fed from its own `PWL` ramp through a **0 V ammeter**, so
  `i(Vcm<tag>)` is the current flowing into the pin.
- The cell's other inputs are held at **that pin's timing-arc side-input
  state** — the same state its `cell_rise`/`cell_fall` tables were measured
  at. This matters: a NAND input held at the *controlling* value would see no
  output movement at all, and report a capacitance with none of the Miller
  contribution the pin actually presents when it is doing something.
- Outputs carry the grid's lightest load (`index_2[0]`); the ramp is the one
  for the grid's fastest transition (`index_1[0]`).
- Two `INTEG` cards integrate the pin current over the **library's own
  slew-threshold region** of each edge (20% → 80% of the supply by default).
  The stimulus is a known linear ramp, so both crossing times are exact
  arithmetic — no `WHEN` trigger, and the same numbers on any simulator.

```
rise_capacitance = +Q_rise / (V * (upper_pct - lower_pct) / 100)
fall_capacitance = -Q_fall / (V * (upper_pct - lower_pct) / 100)
capacitance      = (rise_capacitance + fall_capacitance) / 2
```

The mean is the vendor convention: IHP's `sg13g2_inv_1` pin `A` reports
`capacitance : 0.00286745`, exactly the mean of its `rise_capacitance`
0.0029192 and `fall_capacitance` 0.00281571.

### Why the threshold region, not the whole edge

A pin's charge over a *full* rail-to-rail swing includes the entire Miller
contribution — the gate-drain charge changes by `C_gd * (dV_gate - dV_out)`,
i.e. `2 * C_gd * V` once the output has swung the other way — so it measures
"total charge moved", not the effective load a driver sees while it is
switching. Measured against IHP's `sg13g2_stdcell`, the full-swing convention
runs **1.15–1.31x** the vendor's `capacitance` across eight pins of five
cells; the threshold-region convention lands at **0.84–0.98x**. The threshold
region is also the self-consistent choice for this writer: the emitted `.lib`
already declares those thresholds in its header, so the pin capacitance means
what the file says its measurements mean.

The **output load** barely matters (the output swings rail to rail whatever
the load, so the Miller charge is the same — only the timing changes; across
the same eight pins, swapping the lightest grid load for the heaviest moved
each value by under 3%). The **input slew** matters a lot: at the slowest
point of the vendor 3x3 grid (1.263 ns) the same pins come out at 1.35–1.56x
the vendor value, because the output has fully switched inside the threshold
window. That is why the probe's operating point is pinned to `index_1[0]` /
`index_2[0]` and stated here rather than left implicit.

### Where a run states the point

Because the value depends on the grid's **first** input transition and first
output load, every run says which two it used:

- the response's `pin_capacitance_probe` holds `input_transition_ns` (a Liberty
  index value, in the same terms as `grid.input_transition_ns`, not the applied
  ramp) and `output_load_pf`;
- the `.lib` header comment (both the C-style banner and the library's
  `comment` attribute) ends with `Input pin capacitance measured at input
  transition <t> ns, output load <c> pF.`, followed, if any pin declares
  `capacitance_pf`, by `Declared by the request, not measured: <cell>/<pin>, ...`.
  The sentence is left out when every input pin is declared.

Two runs' measured capacitances are comparable only when these two values
match. To check a reduced grid against a full-grid library, keep the full
grid's first transition and first load as the reduced grid's first entries.

### Declared values still win

A caller-declared `cell.pins[].capacitance_pf` **overrides** the measurement —
copying a known-good number out of a signed-off library is legitimate. When
it does:

- the `.lib` carries that value as `capacitance` **alone**, with no
  `rise_capacitance`/`fall_capacitance`. `native/statime`'s reader resolves
  `(Some(rise), Some(fall), _) => (rise + fall) / 2` *before* it looks at the
  bare attribute, so emitting the measured split beside a declared scalar
  would silently discard the override;
- the response keeps both numbers visible. Each `pins[]` entry carries
  `capacitance_source` (`"measured"` / `"declared"` / `null` for an output),
  `declared_capacitance_pf`, and `measured_capacitance_pf` — so a reader can
  always tell which one the `.lib` got, and what the other one would have
  been.

### What is not emitted

Nothing here is `when`-qualified: a pin whose capacitance genuinely differs
between side-input states (an input deep in a series stack) gets one value,
measured at its arc's state. That is the same single-state limitation the
`non_unate` arcs carry, for the same reason, and the response's
`arcs[].side_inputs` shows the state.

## Batch mode

A request carries either `cell` (one object) **or** `cells` (a non-empty
array of the same objects) -- both, or neither, is an error. Every cell in a
batch shares the request's one `corner`, `grid`, `thresholds`, `models`, and
`options`, which is what lets their tables live in one library:

```json
{
  "cells": [
    { "name": "sg13g2_inv_1",   "netlist": "sg13g2_stdcell.spice", "pins": [...], "power_pins": {...} },
    { "name": "sg13g2_nand2_1", "netlist": "sg13g2_stdcell.spice", "pins": [...], "power_pins": {...} }
  ],
  "corner": { ... },
  "grid": { ... }
}
```

- The mechanism is #2502's single-cell run **in a loop**: one `klt sim` corner
  per cell, each cell's testbench/sim request/sim report under
  `<outdir>/cells/<cell>/`, then one combined `.lib` and one round-trip check
  over it.
- **Every cell is validated before any is simulated** -- a typo in the fifth
  cell's pin list does not cost the first four cells' simulation time.
- **All or nothing** (unless `--keep-going`, which skips failed cells and
  lists them in `failed_cells`). If any cell fails, nothing is emitted and the
  error names the cell (`cell 'sg13g2_nor2_1': ...`). Validation errors name the
  entry (`request.cells[3].pins ...`).
- Cell names must be unique (a library holds one `cell()` group per name).
- The single-cell `request.arcs` override is refused in batch mode; put an
  `arcs` array on the `cells[]` entry it applies to instead.
- `library.name` defaults to `klt_characterize_<corner name>` (the
  single-cell default names the cell).
- `--cell NAME` (repeatable) characterizes a subset of the declared cells, in
  request order.

To add cells to a library that is already published, characterize only the new
cells at the same corner and grid, then combine the two files with
[`klt liberty merge`](liberty.md#klt-liberty-merge). Neither input is
re-simulated or modified.

## OSDI (Verilog-A) model preload

ngspice can only instantiate a Verilog-A compact model through an OSDI shared
library, and several open PDKs ship their core devices that way — IHP's
`sg13g2` MOSFETs are PSP103 Verilog-A, compiled to
`libs.tech/ngspice/osdi/*.osdi` by `scripts/fetch-sg13g2-sim-toolchain.sh`
(see [`pdks/README.md`](../../pdks/README.md)). Without the preload, every
device in the cell's netlist fails with `Unable to find definition of model
…` and the whole grid errors.

`options.osdi_preload` accepts `.osdi` paths and `{"pdk_relative": "..."}`
objects. Relative strings use the request's directory. Objects use the
variant selected by `models.pdk`. Before writing any testbench,
`klt characterize` checks that each file it needs on this host exists.
It forwards the entries in order to each generated `klt sim` request's
[`options.osdi_preload`](sim.md#osdi-verilog-a-model-preload) (issue #2513).
`klt sim` emits them as `pre_osdi` commands inside the `.control` block it
generates for each corner. The generated testbench itself carries **no**
`.control` block — it is a plain circuit body, per [`sim.md`](sim.md)'s "a
circuit body, not a full deck" convention — and `klt sim`'s report records
each preloaded library and its SHA-256 under `environment.osdi_preload`. The
same `klt sim` rules apply: host-local paths work on the `local`/`local-parallel`
backends (the default here) and are refused by name for `remote`/`batch`,
unless the request sets
[`options.stage_model_inputs`](#staging-model-inputs-optionsstage_model_inputs),
which uploads them with each job.

To use a library on the `batch` or `remote` runner (issue #3819), write
a literal `$PDK_ROOT/<rel>.osdi` or a string path under
`models.pdk_root`. Such an entry is image-baked on the runner, so
`klt characterize` does not expand or existence-check it on the submitting
host and forwards it **unexpanded** to the generated `klt sim` request.
On the `local` backend the same `$PDK_ROOT/...` entry is
still existence-checked (`osdi_preload file not found` when `PDK_ROOT` is unset).
This is also the fix for `osdi_abi_mismatch` on a host with ngspice < 44.

## Solver aids: `options.ngspice_options`, `options.ngspice_init`, `options.nodeset`

A cell whose testbench only finds its operating point with help -- more DC
iterations, gmin or source stepping, a `.spiceinit` line its models expect, a
hinted node voltage -- takes the same aid `klt sim` already accepts (issue
[#11270](https://github.com/2AMLogic/klayout-tools/issues/11270)). The three
live under `options`, are validated **up front the way `klt sim` validates
them**, and are forwarded to **every** `klt sim` request the run generates:
the timing/power/leakage deck, each `--split-grid` leg, and every constraint
probe deck.

```json
"options": {
  "ngspice_options": { "itl1": 400, "gminsteps": 100 },
  "ngspice_init": ["set ngbehavior=hsa"],
  "nodeset": [{ "match": {}, "values": { "vdd": 1.8 }}]
}
```

| Option | What it is |
|---|---|
| `options.ngspice_options` | An object of ngspice solver names mapped to numbers, booleans or bare-token strings, from the same allowlist as `klt sim` ([solver options](sim.md#solver-options-optionsngspice_options-issue-3111)): `itl1`/`itl2`/`itl4`, `gmin`/`gminsteps`/`srcsteps`, the tolerance set, `method`, ... A name outside it, or a bad value, is an application error (exit `1`) naming `request.options.ngspice_options`. `klt sim` renders the map as one `.options` card in each generated deck and echoes it in that report's `environment.ngspice_options`. |
| `options.ngspice_init` | An array of `.spiceinit` lines, each written verbatim into the init file of every run, with [`klt sim`'s contract for it](sim.md#numeric-reproducibility-across-hosts): the file *replaces* the executing host's `~/.spiceinit`, so the lines must be complete. `.options` names belong in `ngspice_options`, not here. |
| `options.nodeset` | `klt sim`'s `[{match, values}]` rule array unchanged ([initial-guess hints](sim.md#initial-guess-hints-optionsnodeset-issue-3036)); a hint is an initial guess, never an answer. A characterize request has exactly one corner, so `"match": {}` is the selector to reach for. `temperature_c`, `process` and `supply_v` (`vdd`) may name that corner; a rule that matches it nowhere, or a `params` entry (the generated corners sweep no parameter), fails the run's first `klt sim` (`matches no retained corner`). |

**Naming a node.** A `nodeset` names a node of the **generated testbench**,
not of the cell netlist alone. ngspice names a node inside a subcircuit
instance `<instance>.<node>`, and the testbenches instantiate the cell many
times: the timing deck once per grid point as `Xa<arc>s<slew>l<load>` (so
`xa0s0l0.m` is node `m` of the first arc at the first slew and first load),
plus one `Xlk<i>` leakage instance per input state and one `Xcp<i>` instance
per input pin; each constraint deck instantiates it once per probe as
`Xc<k>`. Every deck receives the same rules, and `klt sim` fails a deck whose
hinted node does not exist (`options.nodeset could not be applied`), so a
rule has to name nodes that exist in **every** deck the run generates:

- For a combinational cell (no constraint decks), an instance-internal node
  such as `xa0s0l0.net1` is accepted by the timing deck; every other
  instance (`xa0s0l1.net1`, `xlk0.net1`, ...) is a separate name to list.
- For a cell with setup/hold or recovery/removal arcs, the constraint decks
  share only the `vdd` rail and ground with the timing deck, so a rule can
  name `vdd` (measured on ngspice-47: `{"vdd": 1.8}` passes every deck,
  while `xa0s0l0.s` passes the timing deck and fails the first constraint
  deck). For an operating point that will not converge there, start with
  `options.ngspice_options`.

**`abstol` on constraint decks.** A constraint probe deck writes its own
`.options abstol=1e-10` (a bisection walks its probes onto the metastable
boundary, where ngspice's stock `abstol` can abort the whole transient).
ngspice runs the circuit with the **last** `.options` card that sets a name,
and `klt sim` writes its card after the deck body, so
`options.ngspice_options.abstol` **replaces** that default on every constraint
deck, as it sets `abstol` on the timing/power/leakage deck. Your tolerance can
therefore change the setup/hold and recovery/removal measurements, and a
tighter one can bring the transient aborts back; leave `abstol` out to keep
`1e-10` on the constraint decks. (Measured on ngspice-47, from the `option`
listing: `echo $abstol` reports the first card, not the one in force.)

**How an uncaptured probe is graded.** Most probes of a bracket deck never
capture, by construction, and ngspice answers each with `out of interval`.
Every constraint probe deck declares `on_unreached: "null"` on its delay
cards (issue #11627), so a miss grades `not_reached` -- an `info`
`measurement_not_reached` note, value `null` -- rather than `error`, and
`klt characterize` reads it as "no capture". That keeps a deck whose
operating point needs a DC homotopy readable: ngspice narrates `Warning:
singular matrix` / `... stepping failed` on its way to a completed run, and
`klt sim` forgives that narration only beside measurements that are not
`error`. The recovered homotopy note itself (`info` `dc_homotopy_recovery`)
never fails a deck, whichever deck carries it. A genuine failure still does:
an aborted analysis, a timeout, a netlist error or unrecovered stepping is
reported with the diagnostics that blocked the deck.

A request that sets none of the three generates byte-identical `klt sim`
requests. The values are part of `--resume`'s reuse key (change one and the
leg is re-simulated), and `klt sim`'s own backend rules apply unchanged: on
`batch`/`remote` they ride the forwarded request document, and under the
default `runner_version_check` a fleet image that predates one of them is
refused before launch (see [`klt sim`'s request-feature
check](sim.md#request-feature-capability-check-3249)).

## Staging model inputs: `options.stage_model_inputs`

On `batch`/`remote`, `klt sim` reads `models.lib` and `.osdi` binaries from
the runner image unless the request opts in to shipping its own
([staging the request's model inputs](sim.md#staging-the-requests-model-inputs-optionsstage_model_inputs)).
`klt characterize` forwards that switch
([#12538](https://github.com/2AMLogic/klayout-tools/issues/12538)). Before
that it accepted the option and dropped it, so a run that asked for its own
model files used the runner's.

```json
"options": { "stage_model_inputs": true }
```

- **`true`** is written to `options.stage_model_inputs` of every generated
  `klt sim` request: each cell's timing/power/leakage deck, each
  `--split-grid` leg and every constraint probe deck. `klt sim` then uploads
  this request's `models.lib`, and its host-local `options.osdi_preload`
  files, with each job.
- **`false`, or absent,** leaves staging off. No key is added, so the
  generated requests are byte-identical to the ones generated without the
  option.
- **Any other value** (`"true"`, `1`, `null`) is an application error (exit
  `1`) naming `request.options.stage_model_inputs`, raised before any
  testbench is written or simulated, on every backend.
- On `local`/`local-parallel` (the default here) the option is accepted and
  has no effect, as in `klt sim`: those backends read the files where they
  are.

To upload your copy of a PDK binary, set `models.pdk` and use an entry
such as `{"pdk_relative": "libs.tech/ngspice/osdi/psp103.osdi"}` in
`options.osdi_preload`. With staging on, the submitter resolves the file
inside the selected variant, honoring `models.pdk_root`. With staging off,
the runner resolves it. The runner always resolves `$PDK_ROOT/<rel>`,
`${PDK_ROOT}/<rel>` and string paths under `models.pdk_root` on `batch` and
`remote`. Those strings never trigger an upload, even with staging on.

What is staged, the size caps and the refusals are `klt sim`'s and are
described on its page. To confirm what a run was given, read `options` in a
generated `sim-request.json` under the output directory. The value is part
of `--resume`'s reuse key: change it and each leg is re-simulated.

`klt characterize` reads only the `options` keys this page documents. Any
other key is ignored without a diagnostic, including a misspelling such as
`stage_model_inptus` and every `klt sim` option not listed here (for example
`options.pdk_revision`), so check the generated request when in doubt.

## Request

```json
{
  "cell": {
    "name": "sg13g2_nand2_1",
    "subckt": "sg13g2_nand2_1",
    "netlist": "sg13g2_stdcell.spice",
    "pins": [
      { "name": "A", "direction": "input" },
      { "name": "B", "direction": "input" },
      { "name": "Y", "direction": "output", "function": "!(A*B)" }
    ],
    "power_pins": { "vdd": "VDD", "gnd": "VSS" },
    "area": 6.6
  },
  "corner": {
    "name": "typ_1p20V_25C",
    "process": "mos_tt",
    "supply_v": 1.2,
    "temperature_c": 25,
    "nom_process": 1
  },
  "grid": {
    "input_transition_ns": [0.0186, 0.0966, 0.174, 0.3294, 0.6408, 1.263, 2.5074],
    "output_load_pf": [0.001, 0.0234, 0.039, 0.0648, 0.108, 0.18, 0.3]
  },
  "models": {
    "pdk": "ihp-sg13g2",
    "lib": "libs.tech/ngspice/models/cornerMOSlv.lib"
  },
  "library": { "name": "sg13g2_nand2_1_typ_1p20V_25C" },
  "output": { "lib": "out/sg13g2_nand2_1_typ_1p20V_25C.lib" },
  "options": {
    "osdi_preload": ["$PDK_ROOT/ihp-sg13g2/libs.tech/ngspice/osdi/psp103.osdi"],
    "timeout_s": 900
  }
}
```

### `cell` / `cells` (exactly one required)

`cell` is one cell object; `cells` is a non-empty array of them (see "Batch
mode"). In batch mode each entry may also carry its own `arcs` override (same
shape as the request-level one below). The object's fields:

| Field | Type | Description |
|---|---|---|
| `name` | string, **required** | The cell's name. Used as the `cell()` group name in the emitted `.lib` and, unless `subckt` overrides it, as the SPICE subcircuit to instantiate. |
| `netlist` | string, **required** | SPICE file defining the cell's `.subckt` — post-`klt pex` where available, a schematic/`spice/`-view netlist otherwise. May be a whole library file containing many `.subckt`s; only the named one is instantiated. |
| `subckt` | string | Subcircuit name, when it differs from `name`. |
| `pins` | array, **required** | One entry per **signal** terminal. See below. |
| `power_pins` | object, **required** | `{"vdd": "<terminal>", "gnd": "<terminal>"}` naming which subcircuit terminals are supply rails. Extra keys are allowed for a multi-rail cell and are bound to `vdd`/`0` by whether the key name contains a `v`. |
| `area` | number | Emitted as the cell's `area` attribute; omitted from the `.lib` when absent. Must be a finite, non-negative number — a string, a boolean, NaN/Infinity or a negative value is refused before any simulation runs, naming `cell.area` (or `cells[i].area`). Give it in **µm²** when it is to match the LEF: that is what [`klt liberty check --check-area`](liberty.md#lef-area-comparison---lef---check-area) compares a `MACRO`'s `SIZE` (width × height) against. No area unit is written to the library header. |
| `footprint` | string | Emitted as the cell's `cell_footprint` attribute when supplied. Use a printable, non-blank string. Quotes and backslashes are escaped in the emitted Liberty. Invalid values fail before simulation and name `cell.footprint` (or `cells[i].footprint`). |

Omit `area` or `footprint` to leave the corresponding Liberty attribute out.
An explicit JSON `null` for either field fails validation before simulation.

`pins[]` entries:

| Field | Type | Description |
|---|---|---|
| `name` | string, **required** | Must be a terminal of the subcircuit. |
| `direction` | `"input"` \| `"output"`, **required** | `inout` is out of scope. |
| `function` | string, **required for outputs** | The pin's Liberty boolean expression over the declared input pins. Accepted syntax: `( )`, prefix `!`, postfix `'`, AND (`&`, `*`, or juxtaposition), `^`, OR (`+`, `\|`), and the constants `0`/`1`. For a sequential cell it is the output's **next-state expression** over the data pins (the clock and async pins may not appear in it), which becomes the cell's `ff`/`latch` state group and the output's `function` of `"IQ"`/`"IQN"`. |
| `capacitance_pf` | number | **Optional override.** Input pin capacitance is *measured* (see "Pin capacitance"); give this only to override the measurement with a known-good value. A declared value is emitted as the pin's `capacitance` **alone** — the measured `rise_capacitance`/`fall_capacitance` split is dropped, because a reader that prefers the pair would otherwise discard the override. Ignored on an output pin. |

Every subcircuit terminal must be accounted for by `pins` + `power_pins`:
an unaccounted terminal is an error, because the generated testbench would
otherwise leave it floating, and a floating input on a CMOS gate is not a
valid operating point. An input pin the output's `function` does not
reference (an unused pin, or a second output's input on a multi-output cell)
is tied **low**.

### `corner` (required)

| Field | Type | Description |
|---|---|---|
| `name` | string, **required** | Corner label; becomes the `.lib`'s `operating_conditions` group name and `default_operating_conditions`. |
| `supply_v` | number, **required** | Supply voltage. Drives both the testbench supply and the `.lib`'s `nom_voltage`. |
| `temperature_c` | number, **required** | Simulated temperature; the `.lib`'s `nom_temperature`. |
| `process` | string | Model-library `.lib` section to select (e.g. `"mos_tt"`, `"tt"`). Requires `models`. Omit for a model library with no sections. |
| `nom_process` | number | The `.lib`'s `nom_process`/`operating_conditions.process`. Default `1`. |

### `grid` (required)

| Field | Type | Description |
|---|---|---|
| `input_transition_ns` | array of number, **required** | The `index_1` axis, in nanoseconds. Must be non-empty, positive, and strictly ascending — an NLDM index axis is interpolated over, so a repeated or out-of-order entry silently corrupts every lookup against it. |
| `output_load_pf` | array of number, **required** | The `index_2` axis, in picofarads. Same constraints. |

A good default is the grid the vendor library for the same process uses — for
`sg13g2_stdcell` that is the 7x7 `index_1`/`index_2` pair shown above, copied
from its own `TIMING_DELAY_7x7ds1` template.

### `models` (optional, same shape as `klt sim`'s)

Forwarded to `klt sim` unchanged except that a relative `lib` is re-anchored
onto *this* request's directory (the generated sim request lives in the output
directory). See [`sim.md`](sim.md)'s "Model library resolution" for the two
accepted shapes. Required when `corner.process` is given.

### `thresholds` (optional)

Liberty measurement thresholds, defaulting to the common open-PDK convention
(and IHP `sg13g2_stdcell`'s own): 50% delay thresholds, 20/80% slew
thresholds, no slew derate. Every field is emitted into the `.lib` header, so
a reader interpolating the tables uses the same definitions they were
measured with.

`input_threshold_pct_rise`, `input_threshold_pct_fall`,
`output_threshold_pct_rise`, `output_threshold_pct_fall`,
`slew_lower_threshold_pct_rise`, `slew_lower_threshold_pct_fall`,
`slew_upper_threshold_pct_rise`, `slew_upper_threshold_pct_fall`,
`slew_derate_from_library`. Each `slew_lower`/`slew_upper` pair must satisfy
`0 < lower < upper < 100`; an unknown field name is an error rather than a
silent no-op.

### `arcs` (optional override)

Single-cell form only (in batch mode, put `arcs` on the `cells[]` entry).
Normally omitted — arcs are derived from `function`. Given, it replaces
derivation entirely, for a cell whose function this command cannot derive
from or a caller who wants a specific side-input state measured:

```json
"arcs": [
  {
    "output_pin": "Y",
    "related_pin": "A",
    "timing_sense": "negative_unate",
    "measured_sense": "negative_unate",
    "side_inputs": { "B": true }
  }
]
```

`timing_sense` is what the `.lib` declares (`positive_unate` /
`negative_unate` / `non_unate`); `measured_sense` (default: `timing_sense`)
says which input edge produces the *rising* output edge under this arc's own
`side_inputs`, so it must itself be unate.

### `library` / `output` / `options` (optional)

| Field | Type | Description |
|---|---|---|
| `library.name` | string | The `library()` group name. Default `<cell name>_<corner name>` (single cell) or `klt_characterize_<corner name>` (batch). |
| `output.outdir` | string | Where generated artifacts go. Default `.klt/characterize/` next to the request. `-o` overrides. |
| `output.lib` | string | The emitted `.lib` path. Default `<outdir>/<library name>.lib`. `--lib` overrides. |
| `options.settle_ns` | number | Settle window per edge. Default `max(2, 3 x longest ramp)`. See "Transient window". |
| `options.tran_step_ns` | number | Transient step, also used as `tmax`. Default `min(0.001, shortest ramp / 10)`. |
| `options.timeout_s` | number | Per-corner ngspice timeout. Default `900`. |
| `options.split_grid` | integer | Same as `--split-grid`. Default `1`. |
| `options.keep_artifacts` | boolean | Keep the ngspice log/deck. Default `false`; `--keep-artifacts` overrides. |
| `options.resume` | boolean | Same as `--resume`. Default `false`. |
| `options.osdi_preload` | array of strings or `{pdk_relative}` objects | `.osdi` shared libraries to `pre_osdi`, forwarded to `klt sim`'s `options.osdi_preload`. See "OSDI (Verilog-A) model preload". |
| `options.ngspice_options` | object | Allowlisted ngspice solver `.options`, forwarded to `klt sim`'s `options.ngspice_options` on every generated deck. See "Solver aids". |
| `options.ngspice_init` | array of string | `.spiceinit` lines, forwarded to `klt sim`'s `options.ngspice_init` on every generated deck. See "Solver aids". |
| `options.nodeset` | array of `{match, values}` | Initial-guess hints, forwarded to `klt sim`'s `options.nodeset` on every generated deck. See "Solver aids". |
| `options.stage_model_inputs` | boolean | Forwarded to `klt sim`'s `options.stage_model_inputs` on every generated deck when `true`: `batch`/`remote` upload this request's model files instead of using the runner image's. Default `false`; a non-boolean is an error. See "Staging model inputs". |
| `netlist_source` | string | Forwarded to `klt sim` (`"schematic"` / `"extracted"` / `"gate-level"`), for provenance on a post-extraction or gate-level run. |
| `batch` | object | Forwarded verbatim to every generated `klt sim` request (each cell's main sweep and constraint decks), e.g. `{"capacity_wait_s": 600}`; `--wait-for-capacity` overrides it. |

### Non-unate arcs

An XOR's `A -> Y` arc is `non_unate`: whether a rising `A` raises or lowers
`Y` depends on `B`. The emitted `timing_sense` reflects that (it is derived
from *every* sensitizing vector), but the tables are measured at **one**
side-input state — the first sensitizing vector, reported in the response's
`arcs[].side_inputs`. A commercial characterizer would split such an arc into
`when`-qualified groups; this command does not, and the response says which
state it measured so the limitation is visible rather than implied.

## Response

```json
{
  "schema_version": 1,
  "cell": {
    "name": "nand2_demo",
    "subckt": "nand2_demo",
    "netlist": { "path": "examples/characterize/cells.spice", "scope": "repo" },
    "pins": [
      {
        "name": "A",
        "direction": "input",
        "function": null,
        "capacitance_pf": 0.0121175,
        "capacitance_source": "measured",
        "declared_capacitance_pf": null,
        "measured_capacitance_pf": 0.0121175,
        "measured_rise_capacitance_pf": 0.0120437,
        "measured_fall_capacitance_pf": 0.0121913
      },
      {
        "name": "B",
        "direction": "input",
        "function": null,
        "capacitance_pf": 0.0131404,
        "capacitance_source": "measured",
        "declared_capacitance_pf": null,
        "measured_capacitance_pf": 0.0131404,
        "measured_rise_capacitance_pf": 0.0142643,
        "measured_fall_capacitance_pf": 0.0120166
      },
      {
        "name": "Y",
        "direction": "output",
        "function": "!(A*B)",
        "capacitance_pf": null,
        "capacitance_source": null,
        "declared_capacitance_pf": null,
        "measured_capacitance_pf": null,
        "measured_rise_capacitance_pf": null,
        "measured_fall_capacitance_pf": null
      }
    ]
  },
  "corner": {
    "name": "tt_1p80V_25C",
    "process": "tt",
    "supply_v": 1.8,
    "temperature_c": 25.0
  },
  "grid": {
    "input_transition_ns": [0.02, 0.08, 0.24, 0.72],
    "output_load_pf": [0.005, 0.03, 0.1, 0.3],
    "points": 16,
    "arc_count": 2,
    "measurement_count": 128,
    "power_measurement_count": 128,
    "leakage_measurement_count": 4,
    "capacitance_measurement_count": 4,
    "total_measurement_count": 264
  },
  "thresholds": {
    "input_threshold_pct_rise": 50.0,
    "output_threshold_pct_rise": 50.0,
    "slew_lower_threshold_pct_rise": 20.0,
    "slew_upper_threshold_pct_rise": 80.0,
    "slew_derate_from_library": 1.0
  },
  "units": { "time": "ns", "capacitance": "pF", "internal_energy": "pJ", "leakage_power": "pW" },
  "pin_capacitance_probe": { "input_transition_ns": 0.02, "output_load_pf": 0.005 },
  "arcs": [
    {
      "output_pin": "Y",
      "related_pin": "A",
      "timing_sense": "negative_unate",
      "measured_sense": "negative_unate",
      "side_inputs": { "B": true },
      "cell_rise": {
        "index_1": [0.02, 0.08, 0.24, 0.72],
        "index_2": [0.005, 0.03, 0.1, 0.3],
        "values": [[0.0261, 0.0704, 0.175, 0.483]]
      },
      "cell_fall": { "index_1": [], "index_2": [], "values": [] },
      "rise_transition": { "index_1": [], "index_2": [], "values": [] },
      "fall_transition": { "index_1": [], "index_2": [], "values": [] },
      "rise_power": {
        "index_1": [0.02, 0.08, 0.24, 0.72],
        "index_2": [0.005, 0.03, 0.1, 0.3],
        "values": [[0.0185, 0.0223, 0.0248, 0.0259]]
      },
      "fall_power": { "index_1": [], "index_2": [], "values": [] }
    }
  ],
  "leakage": {
    "cell_leakage_power_pw": 104.3,
    "states": [
      { "when": "!A&!B", "inputs": { "A": false, "B": false }, "value_pw": 3.25 },
      { "when": "!A&B", "inputs": { "A": false, "B": true }, "value_pw": 3.25 },
      { "when": "A&!B", "inputs": { "A": true, "B": false }, "value_pw": 404.2 },
      { "when": "A&B", "inputs": { "A": true, "B": true }, "value_pw": 6.51 }
    ]
  },
  "cells": [
    { "cell": { "name": "nand2_demo", "...": "..." }, "arcs": [], "leakage": {}, "simulation": {} }
  ],
  "liberty": {
    "path": "/abs/path/.klt/characterize/characterize_demo_tt_1p80V_25C.lib",
    "sha256": "9f2b…64 hex chars…e1",
    "library_name": "characterize_demo_tt_1p80V_25C",
    "cell_count": 1,
    "time_unit": "1ns",
    "capacitive_load_unit": [1.0, "pf"],
    "roundtrip": {
      "engine": "klt_statime_native",
      "status": "pass",
      "message": "parsed and interpolated: worst probe-path delay 0.0789 ns through 1 cell(s)",
      "probe_netlist": "/abs/path/.klt/characterize/roundtrip-probe.v"
    }
  },
  "simulation": {
    "testbench": "/abs/path/.klt/characterize/testbench.spice",
    "request": "/abs/path/.klt/characterize/sim-request.json",
    "report": "/abs/path/.klt/characterize/sim-report.json",
    "corner_id": "tt/1.800V/25C",
    "status": "pass",
    "runtime_s": 2.374,
    "engine": "ngspice",
    "engine_version": "46",
    "engine_build": {
      "version_banner": "ngspice-46 : Circuit level simulation program",
      "binary_sha256": "<hex>",
      "probe": "ok",
      "reason": null
    },
    "netlist_closure": [
      { "path": ".klt/characterize/testbench.spice", "scope": "repo", "sha256": "<hex>" },
      { "path": "cells.spice", "scope": "repo", "sha256": "<hex>" },
      { "target": "$PDK_ROOT/sky130A/libs.tech/ngspice/sky130.lib.spice", "sha256": null, "unhashed_reason": "pdk_root" }
    ],
    "window": { "settle_ns": 3.6, "tran_step_ns": 0.001 }
  },
  "comparison": null,
  "failed_cells": [],
  "provenance": {
    "klt_version": "0.6.0",
    "klayout_version": "0.30.10",
    "pdk": null,
    "deck": null,
    "input": { "content_hash": "sha256:<hex>", "role": "netlist" }
  }
}
```

(The `arcs[]` block above is trimmed — every entry carries all six tables,
each a full `len(index_1) x len(index_2)` `values` matrix — and so is
`cells[]`, whose single entry here is the same `cell`/`arcs`/`leakage`/
`simulation` shown at top level.)

| Field | Type | Description |
|---|---|---|
| `schema_version` | integer | Version of this command's JSON shape (`1`), per-command per [`../json-contract.md`](../json-contract.md). |
| `corner` | object | Echo of the characterized corner. |
| `grid` | object | The two index axes plus derived counts, summed over every cell: `points` (`len(index_1) * len(index_2)`), `arc_count`, `measurement_count` (timing cards, `points * arc_count * 4` -- unchanged from #2502), `power_measurement_count` (`INTEG` rail-charge cards, `points * arc_count * 4`), `leakage_measurement_count` (one per input state per cell), `capacitance_measurement_count` (two per input pin per cell, one per edge), and `total_measurement_count` (their sum). |
| `thresholds` | object | Every resolved Liberty threshold, defaults included — the definitions the tables mean. |
| `units` | object | The units of every value in this response and the `.lib`: `time` `ns`, `capacitance` `pF`, `internal_energy` `pJ`, `leakage_power` `pW`. |
| `pin_capacitance_probe` | object | `{input_transition_ns, output_load_pf}`: the grid's first values, where every `measured_*capacitance_pf` in the response was measured, in every cell. It does not describe a declared `capacitance_pf` (`capacitance_source: "declared"`). See "Where a run states the point". |
| `cells` | array | One entry per characterized cell, in request order: `{cell, arcs, leakage, constraints, simulation}` — plus `async_arcs` for a cell that declares `cell.async_pins` (see "Asynchronous set/reset arcs"). `cell`/`arcs`/`leakage`/`simulation` are shaped exactly like the single-cell top-level fields below. **This is the batch-mode data.** |
| `cell` | object \| null | Single-cell form: `cells[0].cell`. `null` in batch mode (there is no one cell to describe). |
| `arcs` | array \| null | Single-cell form: `cells[0].arcs`; `null` in batch mode. One entry per characterized arc: `output_pin`, `related_pin`, `timing_sense`, `measured_sense`, `side_inputs` (the full held state, including inputs the function does not reference), and the six tables `cell_rise`/`cell_fall`/`rise_transition`/`fall_transition`/`rise_power`/`fall_power` as `{index_1, index_2, values}` in the library's own units. Same numbers as the `.lib`, so a consumer need not re-parse Liberty to read them. |
| `leakage` | object \| null | Single-cell form: `cells[0].leakage`; `null` in batch mode. `cell_leakage_power_pw` (the mean over states) and `states[]` of `{when, inputs, value_pw}`, one per input state. |
| `liberty` | object | `path` (the emitted file — a **plain absolute string**, see below), `sha256` (bare-hex SHA-256 of that file's bytes, via the shared `sha256_file`; re-hash the file to detect an in-place edit after the run — additive, no `schema_version` bump), `library_name`, `cell_count`, `time_unit`, `capacitive_load_unit`, and `roundtrip`. |
| `liberty.roundtrip` | object | `{engine, status, message, probe_netlist}`. See "Round-trip verification". |
| `simulation` | object \| null | Single-cell form: `cells[0].simulation`; `null` in batch mode. The generated artifacts (plain absolute strings) plus the `klt sim` corner's own `corner_id`/`status`/`runtime_s`, the engine, its major version, `engine_build` (the full build identity -- version banner and binary sha256 -- copied verbatim from the sim report's `environment.engine_build`, shaped as in [`sim.md`](sim.md); `null` when the report has none, e.g. xyce), the netlist closure (below), the resolved transient `window`, and `tied_global_nodes` (the node names tied to ground by the testbench; **absent** when none was; see "Global substrate nodes in an extracted netlist"). |
| `warnings` | array | **Absent** when there is nothing to warn about. Entries have the [shared warning shape](../json-contract.md#shared-warning-entry) `{category, count, text}`. The one category is `floating_global_node`: a `.GLOBAL` node was not tied and is not known to be held, so the tables and leakage of the cells that reference it are not verified. `count` is the number of cells; one entry per node and reason. |
| `comparison` | object \| null | The `--compare-to` report (see "Accuracy against a vendor library"); `null` when not asked for. |
| `provenance` | object | The shared reproducibility block from [`../json-contract.md`](../json-contract.md). `pdk` is best-effort from `models.pdk`/`pdk_root` (else `null`); `input` pins the **first successful cell's** netlist (`role: "netlist"`) -- the whole batch in the common case of one library-wide SPICE file, but blind to an edit of any later cell's own file. A batch consumer pins each cell through its own `cells[].simulation.netlist_closure` (below) instead. |

`cells[].simulation.netlist_closure` (issue #8612) is that cell's own `klt
sim` report's `environment.netlist_closure`, copied verbatim -- entry order,
`path`/`scope`, the raw `sha256` digests and any `unhashed_reason` are all
preserved, shaped as in [`sim.md`](sim.md#environmentnetlist_closure-issue-2799).
It starts with the generated testbench and then lists the resolved cell netlist
and its transitive `.include`/`.inc` closure, so it pins exactly the bytes this
cell's tables were characterized from -- which `provenance.input.content_hash`
does only for the first cell. The closure belongs to the report
`simulation.report` names (for a split grid, its first leg). When that report
could not resolve the closure, `simulation.netlist_closure_error` carries the
message instead; a report that predates #2799 has neither key, and so does
`simulation`.

`cells[].cell` is the echo of the resolved cell: `name`, `subckt`, `netlist`
(the `{path, scope}` envelope — an *input*, same shape as `klt sim`'s own
`netlist`), and `pins[]` as resolved.

Each `cells[].cell.pins[]` entry carries `name`, `direction`, `function`,
and the capacitance block (issue #2512):

| Field | Type | Description |
|---|---|---|
| `capacitance_pf` | number \| null | **What the `.lib` carries** as the pin's `capacitance`. `null` for an output pin. |
| `capacitance_source` | `"measured"` \| `"declared"` \| null | Where `capacitance_pf` came from. `null` for an output pin. |
| `declared_capacitance_pf` | number \| null | The request's `pins[].capacitance_pf`, if any. |
| `measured_capacitance_pf` | number \| null | This run's own measurement — reported even when a declared value overrode it, so the override is auditable. |
| `measured_rise_capacitance_pf` / `measured_fall_capacitance_pf` | number \| null | The per-edge split. Emitted into the `.lib` as `rise_capacitance`/`fall_capacitance` **only** when `capacitance_source` is `"measured"`. |

`cells[].constraints` is the setup/hold and recovery/removal list (`[]` for a
cell that declares neither `constrained_pins` nor `async_pins`), and
`cells[].async_arcs` the measured `preset`/`clear` propagation arcs — the one
field that is **absent**, not empty, when the cell declares no `async_pins`,
so a request without them is byte-identical to before #5520. Both are
documented under "Sequential cells".

**Compatibility.** Every #2502 field is still present with its #2502 meaning
for a single-cell (`cell`) request; power tables, `leakage`, `units`,
`cells`, `comparison`, and the extra `grid` counts are additions. The
top-level `cell`/`arcs`/`leakage`/`simulation` are `null` only for a batch
(`cells`) request -- a request shape that did not exist before #2503, so no
existing consumer meets the nulls unawares. #2512 adds the five
`*_capacitance*` pin fields beside `capacitance_pf` and the
`capacitance_measurement_count` grid entry; #11919 adds the top-level
`pin_capacitance_probe` object; `capacitance_pf` itself keeps its
shape (`number | null`) but is now populated from the measurement when the
request declares nothing, where #2502/#2503 left it `null`.

**Path-field shapes.** `cell.netlist` uses the `{path, scope}` envelope
because it is an *input* being pinned (matching `klt sim`'s own `netlist`).
`liberty.path`, `simulation.testbench`/`request`/`report`, and
`roundtrip.probe_netlist` are **plain absolute strings** because they are
generated artifacts a caller opens or chains onward — the same role
`klt extract`'s `netlist_path` and `klt sim`'s `corners[].artifacts.*` fill.
Both shapes and the per-field inventory are documented in
[`../json-contract.md`](../json-contract.md)'s "Path fields: envelope vs. plain string".
A committed report must therefore not carry this envelope verbatim; see that
document's "Repo-relative provenance in *committed* artifacts".

There is deliberately **no top-level `status`**: a characterization is data,
not a verdict. The run either produced a complete model (exit `0`) or it
failed (exit `1`); there is no partial table to grade, because a missing grid
point aborts the run before anything is written.

## Round-trip verification

Before reporting success, the emitted `.lib` is parsed back through
`native/statime`'s own Liberty reader — the same `liberty.rs`/`nldm.rs` that
`klt synthesize`'s `sta` field already depends on. The extension's only
Python entry point is `critical_path_json(netlist, liberty, top, …)`, so the
check writes a structural-Verilog wrapper instantiating **every**
characterized cell once (`roundtrip-probe.v`, kept for inspection; batch
instances get private `u<i>_<pin>` ports) and asks the engine to analyse it.
A combined library the reader resolves fewer cells of than were
characterized fails the check, rather than passing on the strength of its
first cell. That exercises strictly more than a bare parse:
`liberty.rs` must parse the file, `sta.rs` must find the cell and its pins,
and `nldm.rs` must interpolate each table to produce a delay — so a file that
parses structurally but carries a malformed table still fails.

| `roundtrip.status` | Meaning |
|---|---|
| `pass` | The reader accepted the file and the engine reported a path delay through the cell. |
| `skipped` | The `klt_statime_native` extension is not installed, so **nothing was verified**. `message` says so explicitly. Never a fabricated pass. |
| `fail` | The reader (or the engine behind it) rejected the file. The run exits `1`; the file is left on disk for inspection. |

To get `pass` on a dev machine, build the extension:
`uv sync --extra dev --group statime` (or `maturin develop --release` inside
`native/statime/`).

## Accuracy against a vendor library

`--compare-to LIB` diffs the emitted `.lib` against a reference Liberty file
arc by arc (`src/klayout_tools/liberty_compare.py`, usable on its own:
`liberty_compare.compare_libraries(ours, reference)`). IHP ships a vendor
`.lib` per corner for `sg13g2_stdcell`, characterized from the same SPICE
netlists and model cards this repo fetches, so characterizing a handful of
those cells and diffing against the vendor file is a self-checking accuracy
test that needs no new library (#2498's first milestone).

### What is compared

Per cell in the emitted file:

- every `timing()` group, matched by `(output pin, related_pin)`:
  `cell_rise`, `cell_fall`, `rise_transition`, `fall_transition`;
- every `internal_power()` group, matched the same way: `rise_power`,
  `fall_power`;
- every `leakage_power()` group, matched by **input state** — our `when`
  (`"A&!B"`) is expanded to the input assignments it covers and matched to the
  reference group whose own `when` holds there. A vendor `when` may name the
  output too (IHP writes `"A&!Y"`), so output values are computed from the
  reference cell's own `function`;
- `cell_leakage_power`.

Tables are compared point by point on **our** grid. A point on a reference
grid node (our axes equal to, or a subset of, the vendor's) reads the vendor
value directly; any other point is bilinearly interpolated from the
reference table, and that table reports `interpolated: true`.

**Pin `capacitance` is not one of the compared fields.** Unlike a delay
table, a Liberty `capacitance` has no single normative definition — the
number depends on the voltage window the pin charge is integrated over and
the input slew it is measured at, and IHP documents neither choice — so
folding it into the same tolerance machinery would assert an agreement that
is not meaningful. It gets a separate, deliberately loose rough check
instead; see "Enforced by a test" below and "Pin capacitance" above for the
observed spread.

**Nothing else is silently omitted.** A group present on one side and not the
other lands in `missing`; every field reports how many points it actually
`compared`; and `summary.within_tolerance` is `true` only when every field
was compared at least once, every point is inside its bound, and `missing`
is empty — "never compared" is not "within tolerance". The text report prints
`NOT COMPARED` for a field with no compared points.

### Units

Each library's own `time_unit`, `capacitive_load_unit`, `voltage_unit` and
`leakage_power_unit` are read and every table axis, table value and leakage
number is converted to **ns / pF / pJ / pW** before comparison (energy unit =
`voltage_unit² × capacitive_load_unit`), so a reference in `1ps` / `(1, ff)`
compares correctly against klt's `1ns` / `(1, pf)` output. The tolerances'
`abs` floors are in those canonical units. A missing or unparseable unit
declaration in either file is an error naming the file and attribute — units
are never guessed. The declared units of both files are echoed in the
additive `units` object (`ours` / `reference`) of the `comparison` block;
no `schema_version` bump.

### The `comparison` block

```json
{
  "schema_version": 1,
  "ours": "/abs/out/klt_characterize_typ_1p20V_25C.lib",
  "reference": "/abs/.../sg13g2_stdcell_typ_1p20V_25C.lib",
  "units": {
    "ours":      { "time_unit": "1ns", "capacitive_load_unit": "1, pf", "voltage_unit": "1V", "leakage_power_unit": "1pW" },
    "reference": { "time_unit": "1ns", "capacitive_load_unit": "1, pf", "voltage_unit": "1V", "leakage_power_unit": "1pW" }
  },
  "tolerances": { "cell_rise": { "rel": 0.15, "abs": 0.005 }, "...": {} },
  "cells": [
    {
      "name": "sg13g2_nand2_1",
      "arcs": [
        {
          "output_pin": "Y",
          "related_pin": "A",
          "tables": {
            "cell_rise": {
              "interpolated": false, "points": 49, "violations": 0,
              "max_abs_delta": 0.14, "max_rel_delta": 0.092, "mean_rel_delta": 0.044,
              "worst": { "index_1": 1.263, "index_2": 0.3, "ours": 1.3906, "reference": 1.5308,
                         "delta": -0.1401, "rel_delta": -0.0915, "bound": 0.2296,
                         "tolerance_used": 0.610, "within_tolerance": true },
              "within_tolerance": true
            }
          }
        }
      ],
      "leakage": {
        "states": [ { "when": "A&!B", "reference_when": "A*!B", "ours": 38.31, "reference": 43.36, "...": "..." } ],
        "cell_leakage_power": { "ours": 77.37, "reference": 81.25, "...": "..." }
      },
      "missing": [],
      "notes": []
    }
  ],
  "summary": {
    "cell_count": 4,
    "fields": {
      "cell_rise": { "compared": 294, "violations": 0, "max_abs_delta": 0.215,
                     "max_rel_delta": 0.099, "worst": { "where": "sg13g2_nand2_1 B->Y cell_rise", "...": "..." },
                     "tolerance": { "rel": 0.15, "abs": 0.005 }, "within_tolerance": true }
    },
    "missing": [],
    "within_tolerance": true
  }
}
```

Every point entry carries `ours`, `reference`, `delta` (`ours - reference`),
`rel_delta` (`null` for a zero reference), `bound`
(`max(rel * |reference|, abs)`), `tolerance_used` (`|delta| / bound`; `<= 1`
passes), and `within_tolerance`. `notes` records anything the reader had to
choose (e.g. a second `when`-qualified group for one pin pair: the first is
compared, and the note says so). `ours`/`reference` are plain absolute
strings.

### The documented tolerance

A point passes when `|ours - reference| <= max(rel * |reference|, abs)` — a
relative bound with an absolute floor, because NLDM entries near zero (a 50%
delay at a slow edge into a light load; a femtojoule internal energy) make a
purely relative bound meaningless. The bounds are
`liberty_compare.DEFAULT_TOLERANCES`, and they are **not picked from thin
air**: #2503 asked for the bound an external reference (the EZ130 8T
characterization, arXiv:2609.29965v1) reports if it states one, else the
spread observed on the first comparison run. That paper was not available to
this build, so each bound below is the observed worst case, rounded up with
headroom, from characterizing `sg13g2_inv_1`, `sg13g2_buf_1`,
`sg13g2_nand2_1`, and `sg13g2_nor2_1` at `typ_1p20V_25C` on IHP's full 7x7
grid (294 points per table field, 12 leakage states, 4 cell totals) against
`sg13g2_stdcell_typ_1p20V_25C.lib`:

| Field | `rel` | `abs` | Observed worst | Observed p95 / median | Signed mean |
|---|---|---|---|---|---|
| `cell_rise` | 0.15 | 0.005 ns | 9.9% | 8.5% / 2.6% | −2.3% |
| `cell_fall` | 0.15 | 0.005 ns | 12.3% | 11.4% / 3.8% | −3.3% |
| `rise_transition` | 0.25 | 0.005 ns | 13.5% | 12.3% / 2.5% | −3.0% |
| `fall_transition` | 0.25 | 0.005 ns | 20.7% | 18.1% / 3.6% | −4.9% |
| `rise_power` | 0.50 | 0.003 pJ | 2.37 fJ | 90% / 16% (rel) | +21% |
| `fall_power` | 0.50 | 0.003 pJ | 2.44 fJ | 90% / 9% (rel) | +18% |
| `leakage_power` | 0.15 | 5 pW | 11.6% | — | −5% |
| `cell_leakage_power` | 0.10 | 5 pW | 5.2% | — | −4.9% |

What the residuals are, so a reader can tell a regression from the known
difference:

- **Timing is systematically a few percent fast, worst at slow input slews.**
  This command drives a *linear* rail-to-rail ramp; a commercial
  characterizer drives the pin from a driving cell, whose curved edge spends
  longer near the threshold. The gap grows with the input transition, which
  is where every worst-case point sits (the `index_1` = 1.263 / 2.5074 rows).
- **Internal energy agrees to ~2.5 fJ absolute, but its rise/fall split
  differs on arcs through a series stack.** For `sg13g2_nand2_1 B->Y` (B
  drives the bottom NMOS, so the stack's internal node is charged and
  discharged with the output) and `sg13g2_nor2_1 A->Y` (the PMOS mirror), the
  vendor attributes most of the internal node's energy to one edge while this
  command's symmetric split (see "Power and leakage") gives each edge half.
  The two arcs' vendor rise/fall pairs are about 1.9 / 4.1 fJ and 4.3 /
  2.0 fJ; ours are about 3.4 / 3.4 fJ — a similar cycle total, a different
  split, and relative deltas near 200% on the small entry (per-table
  medians ~80%). The other arcs (`inv_1`, `buf_1`, `nand2_1 A->Y`,
  `nor2_1 B->Y`) agree to a per-table median of 2-10% (26% for
  `nand2_1 A->Y` `rise_power`). Separately, entries at the heaviest load
  read 0.4-1.2 fJ high on those arcs: there the table is a ~2 fJ
  difference of two ~220 fJ quantities (rail energy minus
  `C_load * V**2 / 2`), so a 0.5% disagreement in the load charge
  dominates. Hence a relative bound with a 3 fJ absolute floor: it
  holds every observed point without pretending the per-edge split is a
  settled question.

  Issue #2527 investigated the stacked-arc split by tracing the internal
  node's own voltage (`x1.net1` on a standalone `sg13g2_nand2_1` /
  `sg13g2_nor2_1` instance, input held at each steady state for a long
  settle first) rather than reasoning from the rail charges alone. Both
  cells show the same asymmetry: the internal node *discharges* through
  the switching transistor in well under a nanosecond (driven hard on:
  `net1` was 1.03 V on `nand2_1`, 0 V within 0.5 ns of `B` rising) but
  *recharges* through the other, permanently-on transistor over a
  many-tens-of-ns subthreshold tail (`net1` is still only at 0.94 V, not
  its ~1.03 V steady state, 140 ns after `B` falls) — because that second
  transistor's gate never switches, so it never turns fully on either;
  `sg13g2_nor2_1`'s PMOS stack mirrors this exactly, with the roles of
  rise and fall swapped. Any window short enough to be practical for a
  characterization grid -- this command's included, `settle_ns` is a few
  input ramps' worth, not the ~100 ns the tail needs -- captures the fast
  discharge in full but only the leading edge of the slow recharge, so the
  recharge edge (`B->Y`'s rise, `A->Y`'s fall) reads low relative to its
  true, infinite-settle energy. That is a window-*length* effect: it
  shows up identically on `Q_vdd` and `Q_gnd`, so no per-edge
  rail-attribution convention -- symmetric or "vdd/gnd only" -- corrects
  it (see "Power and leakage" above for why the alternative convention is
  rejected on separate, stronger grounds anyway). Reproducing the vendor's
  own split would mean guessing the length of a characterization window
  IHP's tooling does not document, not adopting a principled rule, so the
  symmetric split stays and the tolerance above stays as the observed
  worst case rather than being tightened.
- **Leakage is a few percent low**, consistently across states; the worst
  state (`sg13g2_nand2_1` `A&!B`, −11.6%) is the one whose static current
  flows through a partially-on stack.

### Enforced by a test

`tests/test_characterize_vendor_comparison.py` has two tiers:

- **Harness unit tests** (always run, no simulator): the reader, point-by-point
  deltas, the tolerance formula, grid subsets vs. interpolation, leakage
  matching against a vendor `when` that names the output, and — the "no field
  silently omitted" concern — that a reference lacking power or leakage
  groups reports them `missing` with `compared: 0` and fails the overall
  verdict.
- **The vendor comparison** characterizes the four cells above in one batch
  run (on a 3x3 subset of the vendor's 7x7 axes, so every point reads a
  vendor value directly and the run is minutes rather than a quarter hour),
  asserts every field of every arc and every leakage state was compared, and
  asserts **each field is within `DEFAULT_TOLERANCES`** (parametrized per
  field, so a regression names the field it broke). It also checks the
  combined `.lib` round-trips through `native/statime` and the
  `--compare-to` CLI text path. It additionally rough-checks every measured
  input-pin **capacitance** against the vendor's own value for the same pin
  (a `0.7x`-`1.3x` band, bracketing the observed `0.84`-`0.98x` with margin —
  see "Pin capacitance" for why this is a ballpark check and not a tolerance).
  It needs `ngspice` plus a fetched IHP PDK with
  compiled OSDI models (`scripts/fetch-ihp-sg13g2.sh` +
  `scripts/fetch-sg13g2-sim-toolchain.sh`, or `KLT_IHP_SG13G2_ROOT` pointing
  at the `ihp-sg13g2` directory) and is skipped otherwise — CI does not fetch
  the PDK, the same local-only posture as `tests/test_pdk.py`'s real-PDK
  tier.

A change that moves any field outside its bound fails that test; widening a
bound means updating this table with the new observed spread and its cause.

## Exit codes

| Code | Meaning |
|---|---|
| `0` | Every requested cell was characterized and the `.lib` was written. With `--compare-to`, regardless of whether the comparison is within tolerance — the comparison is data, reported in `comparison.summary.within_tolerance`; the enforced bar is the automated test (see below). |
| `1` | Failed to run: malformed request, unresolvable/unparseable netlist, pin metadata that does not describe a combinational cell, a simulation that did not complete, a grid point with no measured value, a transient window too short, an emitted `.lib` the round-trip reader rejects, an unknown `--cell` name, or an unreadable `--compare-to` library. |
| `2` | Argparse usage error (as with every other `klt` subcommand). |

With `--keep-going`, `0` means at least one cell was characterized; the cells that were not are in `failed_cells` (`[{"cell": ..., "error": ...}]`, always present, `[]` when none — additive per `docs/json-contract.md`). If every cell fails the run exits `1`.

There is no pass/fail code — see "no top-level `status`" above.

## Worked example

[`examples/characterize/`](../../examples/characterize/) characterizes a
synthetic 2-input NAND with no PDK and no Docker — just `ngspice` — and, in
batch mode, an inverter plus the NAND into one library:

```bash
klt characterize examples/characterize/request.json
klt characterize examples/characterize/request-batch.json
```

See its [README](../../examples/characterize/README.md) for what to look at
in the generated testbench and `.lib`.

### Against a real library (`sg13g2_stdcell`)

```bash
# Once: fetch the PDK and compile its Verilog-A models to OSDI.
scripts/fetch-ihp-sg13g2.sh
scripts/fetch-sg13g2-sim-toolchain.sh
```

Then a request like the one under "Request" above, with `cell.netlist`
pointing at
`libs.ref/sg13g2_stdcell/spice/sg13g2_stdcell.spice`, `models.lib` at
`libs.tech/ngspice/models/cornerMOSlv.lib`, `corner.process` at `mos_tt`, and
`options.osdi_preload` listing the four compiled `.osdi` files. A 7x7 grid
for a 2-input cell is roughly a minute of ngspice on one core. Add
`--compare-to .../libs.ref/sg13g2_stdcell/lib/sg13g2_stdcell_typ_1p20V_25C.lib`
to diff the result against IHP's own library;
`tests/test_characterize_vendor_comparison.py`'s `_vendor_request` builds
exactly this request for four cells.

## See also

- [`sim.md`](sim.md) — the corner/deck machinery this command drives, and the
  meaning of `models`, `netlist_source`, and the backends.
- [`sta.md`](sta.md) / [`synthesize.md`](synthesize.md) /
  [`place-and-route.md`](place-and-route.md) — the read side of the Liberty
  path this command writes into.
- [`pex.md`](pex.md) — producing the post-extraction netlist worth
  characterizing in the first place.
- [`../json-contract.md`](../json-contract.md) — the shared envelope,
  provenance block, and path-field shapes.
