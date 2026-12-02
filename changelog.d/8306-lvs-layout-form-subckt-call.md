- **`klt lvs` accepts `layout.form: "subckt-call"`** (#8306, 2026-11-30). A
  pre-extracted simulation-form layout netlist (Magic's, for one) is converted
  with the reference-side converter instead of refused; omitting the field keeps
  the refusal. The conversion is echoed as `layout_conversion` and replayed by
  `--check --rerun`, and sky130's `sky130_fd_pr__pfet_01v8_hvt` is now a
  curated MOS model. The pinned AES case converts fully but still reports a
  mismatch because the planar gate-level reference has pin-only cell stubs; see
  `docs/cli/lvs.md`.
