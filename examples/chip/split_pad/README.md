# Split bond pads: `klt chip check` on an IHP I/O library

IHP's `sg13g2_io` and `sg13cmos5l_io` cells end in a 70 x 3 µm terminal on
their outer edge; the bondable pad is a separate cell that abuts it. These
inputs describe one signal macro of each with that pad as its
[companion](../../../docs/cli/chip.md#split-bond-pads).

| File | What it is |
| ---- | ---------- |
| `io_library.sg13g2.json` | `sg13g2_IOPadInOut30mA`: edge access on `TopMetal2`. |
| `io_library.sg13cmos5l.json` | `sg13cmos5l_IOPadInOut30mA`: edge access on `TopMetal1`. |
| `make_companion.py` | Draws the companion: a 70 µm octagon of top metal with a `Passiv` (9/0) opening 2.1 µm inside it. |

## Running it

Inputs: an `ihp-sg13g2` install (IHP-Open-PDK v0.3.0) or an `ihp-sg13cmos5l`
install (commit `f7bca32694fe3d58be0cc7d9df4b9f5db7161a14`) that `klt pdk find`
resolves (`klt pdk list`), or add `--pdk-root <root>`.

```
python examples/chip/split_pad/make_companion.py --top-metal 134/0 \
    examples/chip/split_pad/bondpad_sg13g2.gds
klt chip check examples/chip/split_pad/io_library.sg13g2.json

python examples/chip/split_pad/make_companion.py --top-metal 126/0 \
    examples/chip/split_pad/bondpad_sg13cmos5l.gds
klt chip check examples/chip/split_pad/io_library.sg13cmos5l.json
```

Run the script with the Python that has `klt` installed (it needs
`klayout.db`). Both checks report `status: pass`; with `--format json` the cell
shows `edge_access_um: [5, 0, 75, 3]`, `bond_center_um: [40, -35]` and a
65.8 µm opening.

The script draws only the layers the check reads. For a layout to be
fabricated, use the PDK's own bond pad generator
(`libs.tech/klayout/tech/scripts/bondpad.py`, which needs the KLayout
application with the PDK's PCell library) and name its cell and file in
`bond_landing.companion`.

## What this does not cover

The stock IHP supply macros (`IOPadIOVdd`, `IOPadIOVss`, `IOPadVdd`,
`IOPadVss`) have their edge access selected the same way, but their rails have
no rectangle on the core-facing edge, which a `feeds` claim requires. A
complete stock IHP ring is therefore not an example here.
