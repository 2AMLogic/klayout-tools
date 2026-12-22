# The GF180 CryoChar routing as the integration witness

Phase 4 of Epic #8890, second increment (#10005). The concrete integration
witness is the analog selection routing of
[2AMLogic/gf180-cryo-char](https://github.com/2AMLogic/gf180-cryo-char) at
commit `13d942fc0f37e44a5fb9cd2ead4b1455cbcbbc2b`: `layout/selection/route.py`
places the 29 switch banks and four MIM specimens under the north edge,
routes every bus to its pad and the MIM pins through bank 28, extracts and
probes the result, measures clearances, runs two DRC decks and records all
of it in `layout/selection/routing.json`. Its regression tests
(`verification/test_routing.py`) hold the stream to that record.

The record is kept here as data: [routing.json](routing.json), the pinned
bytes, sha256 `148579e8…a4ea0`. The same bytes gave the 33 footprints of
[#8889's geometry case](../../gf180-case.json), which records the commit and
digest under `source`. [validate_routed_witness.py](../../../scripts/validate_routed_witness.py)
reads the record against that case and writes [validation.json](validation.json).
The power-grid check uses the separately pinned [mesh measurement](power-grid.json).

## Exact inputs

| Input | Value |
|---|---|
| Record | `layout/selection/routing.json` at `13d942fc0f37e44a5fb9cd2ead4b1455cbcbbc2b`, sha256 `148579e859aa5b22c66b9ecf53fb60e5af4d9cd0506d464b5a03b063921a4ea0` |
| Routed stream | `layout/selection/routing.gds`, sha256 `4fa1f32412c5a42172bf589aa181d068d590ede793bdff1a7d495885e72a55f3` (3.9 MB, not kept here) |
| Banks | `switch_banks.gds` `9bdc810d…`, `switch-banks.json` `cd7841a8…`, `mim-abstract.json` `c1c78cfd…` |
| Tools the record names | `klt` 0.9.2, KLayout 0.30.14, open_pdks `f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7` |
| Geometry case | [gf180-case.json](../../gf180-case.json): 33 footprints, core, decoder and oscillator regions, 4 µm clearance |
| Powered selection stream | `powered_selection`, sha256 `1a74e0974271cea1f336900408c9f31985cc813af205fbda3c9bdf4c656b55fb`. Rebuilt using KLayout 0.30.14 from the CryoChar mesh, populated selection and controller at [`cb47e7e`](https://github.com/2AMLogic/gf180-cryo-char/tree/cb47e7e70944bd55ef093f6fe41654a8e1efde6f/flow/shuttle-stream/selection-power). The replay reproduced the upstream measurement record byte for byte. |

## Check results

| Category | Verdict | Evidence |
|---|---|---|
| Pin entry | pass | Eight MIM nets each reach their force and Kelvin sense pin through bank 28 (`mim_reach`, 16 pins); nine pad landings each reach from below the pad's south edge across all eight fingers. |
| Connectivity | pass | Probe clean; each bus is one net carrying its landing and the pin of every bank that has it (`F1`–`S4`: 30, 30, 24, 12, 30, 30, 24, 12 pins); the probe reports a cut riser (1) and a trunk short (30). |
| Power-grid clearance | pass on the powered stream | Saved-stream readback confirmed all 87 bank supply contacts on separate VDD and VSS rails, with 2,479 signal contacts clear of supply shorts. The power-to-dummy clearance check passed at 2 µm on Metal2 through Metal5. An opened via and an added bridge both tripped their controls. The pinned signal stream keeps the 4 µm bank corridor and its sense metal clears the decoder by 957.33 µm and the oscillator by 497.89 µm. |
| Design-rule checks | pass | Curated deck clean over 67 rules. Native deck: the eight whole-top density rules alone (`DCF.1b`, `M1.4`–`M5.4`, `MT.3`, `PL.8`), which a macro cannot set before die fill, and its control saw `M2.2a` four times. |
| Parasitic limits | miss | Off-branch loading against the per-class allocation: within for `ro` alone; `fet`, `fet_substrate`, `diode`, `moscap_*`, `mim`, `pres`, `meander` and `via_chain` exceed theirs. |

The routed floorplan is 24.19% open, leaf to outer box: 3,406,814,400,000 nm²
of footprints in a 2,880.8 × 1,560 µm box. It misses the 3% target by a
wide margin. The 2.955% arrangement of #8889 is a geometry-only result on the
same footprints: it has no channels for the risers, the trunk or the MIM
approaches, and nothing here routes it.

## Replay

Standard library only, from a clean checkout:

```sh
d=benchmarks/macro-packing
python3 scripts/validate_routed_witness.py "$d/routed/cryochar-witness/routing.json" \
    "$d/gf180-case.json" --commit 13d942fc0f37e44a5fb9cd2ead4b1455cbcbbc2b \
    --power-grid "$d/routed/cryochar-witness/power-grid.json" \
    | diff - "$d/routed/cryochar-witness/validation.json"
```

The tests include missing pads, buses and controls, along with incorrect
values in each group. The power evidence includes the hashes of the exact
layout inputs, saved powered stream and the zero-finding native via DRC
report. For physical replay, run the upstream build from the CryoChar
checkout at `cb47e7e` with KLayout 0.30.14.

```sh
python flow/shuttle-stream/selection_power.py build \
    flow/shuttle-stream/populated-selection.gds.gz flow/readout/cryo_char_ctrl.gds \
    flow/shuttle-stream/selection-power/core-mesh.gds.gz /tmp/powered.gds /tmp/power.json
cmp /tmp/power.json flow/shuttle-stream/selection-power/record.json
```

## Measurement scope

The pinned signal stream uses name joining for the two supplies. The
later powered selection stream supplies independent grid evidence.
The pinned extraction uses pin-only bank siblings, and the loading
measurements use off-branch counts against the single-branch controls.
Ten of the eleven classes exceed their allocations, so the overall
witness has `signals_verified: true` and `verified: false`.
