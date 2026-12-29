- **Folded `sg13cmos5l` poly resistors now value the bend term with the drawn
  width** (#11970), as that PDK's compact model does: extracted `L`/`R` of a
  folded body change by `2 / 1.85 * width_offset_um` per bend (`rhigh` +0.043,
  `rppd` -0.0065, `rsil` -0.011 µm). Reference cards that state a
  model-effective `L` worked out with the offset width need recomputing.
  `sg13g2` is unchanged: its pinned v0.3.0 model includes the offset. See
  `docs/cli/extract.md`, "Folded (serpentine) bodies".
