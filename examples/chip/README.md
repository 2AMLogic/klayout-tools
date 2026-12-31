# Chip assembly: the pad ring

[`klt chip ring`](../../docs/cli/chip.md#klt-chip-ring) on the GF180MCU
Chipathon 2026 die, with the open `gf180mcu_fd_io` I/O library.

```
klt chip ring examples/chip/eh_ring.json -o out
```

It needs an installed `gf180mcuD` PDK (`klt pdk list`).

| File | What it is |
| ---- | ---------- |
| `dies/chipathon2026_2935.json` | A [`klt.chip.die/1`](../../docs/schemas/chip-die.schema.json) die file: the 2935 µm die's 88 pad slots, four corners and block slots. |
| `eh_ring.json` | A [`klt.chip.request/1`](../../docs/schemas/chip-request.schema.json) request: five pins (`vdd`, `vss`, `clk`, `dout`, `vref`) on the west side for the block in slot EH. |
| [`split_pad/`](split_pad/README.md) | `klt chip check` inputs for an IHP I/O library whose bond pad is a separate cell. |

## Where the die file comes from

The slot geometry is transcribed from the public
[`d-m-bailey/chipathon2026-integration`](https://github.com/d-m-bailey/chipathon2026-integration)
repository; the file's `provenance` block records the revision and the date it
was read, and `notes[]` the places its sizes differ from each other. The pad and
corner placements are the ones
[YosysHQ `padring`](https://github.com/YosysHQ/padring) writes for that
project's configuration, kept as
`tests/data/chip/padring_chipathon2026_2935.def` and compared by the tests.

## Selecting another slot

Change `blocks[].slot` to another of the die file's block slots. Slots that
share a quadrant are alternatives: selecting two of them (EH and CH) is
`chip.block_overlap`. A slot owns its pad slots, so move the `pads[]` and
`power_domains[].pads[]` entries to the new slot's pads with it.
