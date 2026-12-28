# `klayout-runset` pin-label fixtures (issue #9438)

The IHP-Open-PDK standard cell `sg13g2_inv_1` (a two-device inverter with
four top-level ports, `Y A VDD VSS`), isolated from
`libs.ref/sg13g2_stdcell/gds/sg13g2_stdcell.gds` in
[IHP-GmbH/IHP-Open-PDK](https://github.com/IHP-GmbH/IHP-Open-PDK)
(Apache-2.0), release v0.3.0 (the install's `.fetched-version`; the runset
it is compared with hashes to the pin `signoff_runset.PINNED_RUNSETS`
records for that release). The cell is flat and is copied verbatim -- every
shape on every layer -- except for its four port texts, which the shipped
cell draws on `Metal1.text` (8/25), the text layer the sg13g2 runset reads
(`rule_decks/layers_definitions.lvs`, `metal1_text = labels(8, 25)`).

| file | what it is |
| ---- | ---------- |
| `inv1_pin_labels.gds` | the four port texts (`A`, `VDD`, `VSS`, `Y`) moved to `Metal1.pin` (8/2) -- the label purpose the curated `sg13cmos5l` deck reads (`docs/cli/extract.md`, "Overriding a deck's label layers"). The runset reads 8/25, so this stream extracts with no named net and no pin. |
| `inv1_pin_and_text_labels.gds` | the same four texts on **both** 8/2 and 8/25: the control, whose ports the runset reads. |
| `inv1.cdl` | the reference: `.SUBCKT SG13G2_INV_1 Y A VDD VSS` with the cell's two model subcircuits (`sg13_lv_nmos`, `sg13_lv_pmos`) written as plain `M` cards carrying the library's own instance parameters -- the form the runset's reader converts to devices. |

The layout cell is renamed `SG13G2_INV_1` (the library spells it
`sg13g2_inv_1`) because the runset's SPICE reader upper-cases the reference,
and KLayout pairs circuits by exact name.

Regenerate the GDS variants by re-cutting the library stream (read
`sg13g2_stdcell.gds`, copy `sg13g2_inv_1` into a `SG13G2_INV_1` cell,
erase its 8/25 texts and re-insert them on the layer(s) named above) with
the pip `klayout.db` API at dbu 0.001. Measured on KLayout 0.30.12 with
the pinned deck: `inv1_pin_labels.gds` compares with every device and net
paired, 0 of 4 pins read, and one strict-port `Port mismatch '$n' vs.
'<port>'` error per port; `inv1_pin_and_text_labels.gds` matches.
