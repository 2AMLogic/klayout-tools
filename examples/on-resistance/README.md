# Switch on-resistance

`switch_array.py` draws a SKY130 nfet switch of `--fingers` gates on one active
stripe: neighbouring fingers share a source or drain diffusion, every region has
`--contacts` contacts, an li1 strap and two vias, and the source and drain met1
rails are fed from opposite ends. `klt extract --on-resistance-*` then solves all
the channels together with that routing. It is a measurement fixture, not a
DRC-clean or optimised power switch.

```bash
python3 switch_array.py --fingers 2000 -o switch.gds
klt extract switch.gds --deck sky130 --parasitics -o switch.spice \
  --on-resistance-port name=A,net=S,layer=metal1,box=0:-1.600:0.3:-0.600 \
  --on-resistance-port name=B,net=D,layer=metal1,box=1220.160:2.600:1220.460:3.600 \
  --on-resistance-channel class=nfet,ohm_um=2000,contact_ohm=150 \
  --on-resistance-current 0.1 --format json
```

The generator prints the two port values for the array size it wrote; the ones
above are for 2000 fingers.

The channel coefficient (2000 Ω·µm) and contact resistance (150 Ω per cut) are
illustrative inputs, not SKY130 data. See
[`docs/cli/extract.md`](../../docs/cli/extract.md) "Switch on-resistance between
two ports" for the model, the report and the recorded run time and memory.
