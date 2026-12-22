# SG13CMOS5L inverter LVS fixture

`inv_1.gds` and `inv_1.spice` contain the layout and reference subcircuit
for `sg13cmos5l_inv_1`. Both come from IHP-Open-PDK commit
`f7bca32694fe3d58be0cc7d9df4b9f5db7161a14`, pinned in
[`scripts/fetch-ihp-sg13cmos5l.sh`](../../../scripts/fetch-ihp-sg13cmos5l.sh).
Copyright 2023 IHP PDK Authors. [Apache License 2.0](LICENSE).

| Fixture | File in the [pinned standard-cell library](https://github.com/IHP-GmbH/IHP-Open-PDK/tree/f7bca32694fe3d58be0cc7d9df4b9f5db7161a14/ihp-sg13cmos5l/libs.ref/sg13cmos5l_stdcell) |
| --- | --- |
| `inv_1.gds` | `gds/sg13cmos5l_stdcell.gds` |
| `inv_1.spice` | `spice/sg13cmos5l_stdcell.spice` |

To regenerate, run the following in this fixture directory with the two
upstream files in the current directory and the Python `klayout` package
available (generated with 0.30.14). The GDS copy preserves the cell's
database unit, geometry and four port labels on Metal1.text (8/25).
The SPICE excerpt preserves the pin order and both device cards verbatim.

```sh
python - <<'PY'
import klayout.db as kdb

src = kdb.Layout()
src.read("sg13cmos5l_stdcell.gds")
cell = src.cell("sg13cmos5l_inv_1")
clip = kdb.Layout()
clip.dbu = src.dbu
clip.create_cell(cell.name).copy_tree(cell)
options = kdb.SaveLayoutOptions()
options.gds2_write_timestamps = False
clip.write("inv_1.gds", options)
PY
awk '/^\.subckt sg13cmos5l_inv_1 /,/^\.ends$/' sg13cmos5l_stdcell.spice > inv_1.spice
```
