- **`--abstract-cells` with `--abstract-cell-lef` no longer traces a macro's
  isolated internal routing** (#12398). For a large LEF-backed macro,
  conductor clusters that no pin, label or outside shape can reach are set
  aside before connectivity extraction. Applies to `klt extract` and
  `klt lvs`; connectivity and `dead_metal[]` are unchanged, while the order
  of top-level pins and anonymous net numbers may differ.
