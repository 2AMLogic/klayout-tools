- **`klt sim` resolves staged model dependencies in each process corner’s
  library search order** (#10324). With `options.stage_model_inputs`, every
  inline include in a model library contributes to that corner’s search path,
  including includes inside unused sections. The selected section’s nested
  `.lib` cards expand after those reads. Previously, expanding an unused
  section’s library early could change which `inner.cir` the staged job
  shipped, changing a measured current from −0.5 mA to −1 mA.
  Fresh and captured jobs follow the same order, including for multi-section
  bundles. The full model closure ships. When two corners find different files
  at a shared directive, they share one staged copy if the choice cannot change
  either circuit. Otherwise staging reports both paths before upload.
