# `examples/signoff/digital-in-place/`

A runnable **coupled post-layout run** for a `mixed-signal` block — the
analog partition's spec suite re-run on parasitics extracted with the routed
digital partition placed, **while the digital logic switches** — and the
`klt signoff` manifest that grades it for T1 item 7's analog claim
([#10244](https://github.com/2AMLogic/klayout-tools/issues/10244)).

Before #10244 no `klt` verb produced that evidence, so a `mixed-signal`
manifest could only record the shortfall as a declared gap beside its
`klt pex` citation (#9559). This directory is the copy-paste starting point
for the run that does, and for the `require_digital_in_place` entry that
makes `klt signoff` refuse an analog-only report — and, by naming the
digital cell it expects, a coupled report of the wrong cell
([#10301](https://github.com/2AMLogic/klayout-tools/issues/10301)).

| File | What it is |
| --- | --- |
| `generate.py` | Regenerates every file below, byte-identically. Needs only `klayout`, no PDK and no ngspice. |
| `mixed-signal.gds` | One stream, one top `MIXED_TOP`, two placed cells: `INV` (a sky130 inverter) and `ANALOG_R` (a poly resistor the inverter drives through a top-level `li1` wire). |
| `schematic.spice` | The schematic DUT: the enclosing top's own devices, declaring the pins the extracted `.SUBCKT MIXED_TOP` declares. |
| `testbench.spice` | The analog suite: generic level=1 MOS models, DC supplies, and `Vsw`, a `PULSE` source on the inverter input. |
| `pex.request.json` | The `klt sim` request: one corner, two spec rows on the analog output. |
| `manifest.json` | A `kind: "mixed-signal"` block manifest whose analog item 7 cites `pex.json` with `require_digital_in_place: true` and `digital_in_place_cell: "INV"`. |

`pex.json` and `extracted.spice` are **outputs** and are deliberately not
committed — nothing simulated here can drift from what `klt` emits.
`tests/test_pex_digital_in_place_example.py` regenerates them into a temporary
directory and grades the manifest from there.

## Running it

**From the repo root** — the manifest's evidence path is
invoking-directory-relative, like every `--manifest` citation.

```bash
uv run python3 examples/signoff/digital-in-place/generate.py   # once
EX=examples/signoff/digital-in-place
uv run klt pex $EX/mixed-signal.gds $EX/pex.request.json --deck sky130 \
    --pins A,VPWR,VGND,VOUT -o $EX/extracted.spice \
    --digital-in-place INV --digital-switch-source Vsw --backend local \
    --format json > $EX/pex.json
uv run klt signoff --manifest $EX/manifest.json
```

The `klt pex` invocation is **one request over both blocks**: one enclosing
`--top` (the stream's sole top, so none is named), one extraction, one
testbench, one report. `--digital-in-place INV` declares the placed digital
cell; `--digital-switch-source Vsw` names the testbench source that switches
it. `klt pex` refuses the declaration before anything simulates if `INV` is
not instantiated under the extracted top, or if any testbench drives `Vsw`
with something other than a `PULSE`/`PWL` card — or with one that provably
never switches during the run: equal levels (`PULSE(0 0 ...)`,
`PWL(0 0 100n 0)`), or a first edge at or past the request's 200 ns stop
time (`PULSE(0 1.8 900n ...)`).

## What the report says

The envelope's `digital_in_place` block, beside the usual `delta[]`:

```json
{
  "top": "MIXED_TOP",
  "cell": "INV",
  "instance_count": 1,
  "stimulus": {
    "sources": ["Vsw"],
    "cards": [{"testbench": 0, "source": "Vsw",
               "card": "Vsw A 0 PULSE(0 1.8 2n 0.5n 0.5n 40n 80n)",
               "tran_stop_s": 2e-07}],
    "legs": ["schematic", "extracted"],
    "verification": "source_cards_only"
  },
  "boundary_paths": {
    "inter_block_coupling": {"modelled": true, "lateral": false, "scope": "..."},
    "shared_supply_ground": {"modelled": false, "distributed_rc": false, "scope": "..."},
    "substrate": {"modelled": false, "scope": "...", "dc_tie": {...}}
  }
}
```

Read it as three separate statements:

- **The digital block was in the extracted layout.** `cell` and
  `instance_count` come from the layout hierarchy, not from the caller's
  word: `klt pex` counted the placements under `--top`.
- **What switched, where.** The same testbench runs on **both** legs, so the
  digital inputs switch on the schematic leg too — that leg has no placed
  digital neighbour to compare against, and `legs` says what each leg was
  given rather than leaving it to be inferred. `verification` is the honest
  bound on the claim: `klt pex` checked that the source cards are
  time-varying and change value before `tran_stop_s`, the request's stop
  time; it did **not** observe the logic toggling, and it did not check
  that node `A` reaches `INV` — the card is quoted so a reader can.
- **Which boundary paths the model covered.** One extraction holds both
  blocks' nets, so vertical-overlap coupling between them would be in the
  extracted netlist. This layout has no such crossover (and lateral coupling
  needs `--critical-net`), so its netlist carries **no net-to-net
  capacitor**: the blocks interact through the `li1` wire that drives the
  resistor. A **shared supply or ground path is not modelled** — `ANALOG_R`
  has no `VPWR`/`VGND` terminal, and the model gives taps on a supply pin no
  shared impedance anyway. The **substrate path is not modelled** either —
  one synthesized net with a DC tie, no network between the blocks' taps,
  though that node floats at the default tie and so couples every net's
  ground capacitance. The report says so rather than letting a `met` read as
  the full claim.

## What it grades to

```
[MET  ] T1 #7 [analog] Post-layout verification
        cite: examples/signoff/digital-in-place/pex.json (kind=pex, status=pass, ...)
        ...
        digital in place: cell=INV x1  switched_by=Vsw  legs=schematic, extracted  (source_cards_only)  boundary_paths: inter_block_coupling=modelled(lateral=off)  shared_supply_ground=not_modelled(distributed_rc=off)  substrate=not_modelled
```

Item 7 analog is `met` because the cited report passes **and** carries the
`digital_in_place` block the entry demanded, declaring the cell the entry
names; the block is quoted verbatim on the citation. The command still exits
`3`: the other T1 items are uncited
(`no_evidence`), and that is the point — a skipped check never reads as a
pass.

Omitting `--digital-in-place INV --digital-switch-source Vsw` still extracts
`MIXED_TOP` with both cells and produces the same extracted netlist. The
report passes with `digital_in_place: null` because the run made no
declaration. The example manifest then grades analog item 7 as follows.

```
[UNMET] T1 #7 [analog] Post-layout verification
        reason: digital_not_in_place
```

Declaring the wrong cell is refused the same way. `ANALOG_R` is placed
under `MIXED_TOP` too, so `klt pex --digital-in-place ANALOG_R
--digital-switch-source Vsw` runs and passes, and its report is a
well-formed coupled one. The manifest names `INV`, so `klt signoff` grades it
`digital_not_in_place`, with `detail.expected_cell: "INV"` and
`detail.reported_cell: "ANALOG_R"`. Without `digital_in_place_cell` the
manifest could not tell the two runs apart.

To extract the analog cell alone, select `--top ANALOG_R --pins VOUT`.
Its schematic and testbench must match the resistor's single labelled port.
The end-to-end test drives that port at 0.9 V and measures its average.
That extraction also passes PEX and earns `digital_not_in_place` under the
same manifest. [Analog-only control](../../../tests/test_pex_digital_in_place_example.py)

Without the opt-in, both passing controls grade analog item 7 as `met`.
A declared #9559 gap row under `spec_rows."7.analog"` keeps
item 7 `unmet` even beside a coupled report: a gap is the manifest author
saying the claim is not being made, so retire the row when the coupled run
is cited.

## Why synthetic

The inverter is three sky130 layers' worth of hand-drawn geometry and the
analog cell is a single poly resistor — enough for a real `--parasitics`
extraction against the built-in `sky130` deck, with both bodies tied in
metal so `body_bias.status` is `biased`. The models are generic level=1
MOSFETs, so the inverter is slow and the `vout_delay` limit is generous.
None of it is a manufacturable mixed-signal block, and none of the numbers
is a design result: the example demonstrates the **mechanics** — one
request, one report, what the report must say, and how `klt signoff` grades
it — not a block.

## Regenerating

```bash
uv run python3 examples/signoff/digital-in-place/generate.py
```

`mixed-signal.gds` is written with GDS timestamps suppressed, so
regeneration is byte-identical from any checkout. Re-run the `klt pex`
line above afterwards to refresh `pex.json`.
