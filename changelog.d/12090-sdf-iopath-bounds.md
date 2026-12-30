- **Functional verification reports overwritten SDF cell delays** (#12090).
  `options.sdf.bound_iopaths: true` times supported arcs with a per-transition
  minimum at the min corner and maximum at typ and max. It can time gf180mcu
  XOR inputs whose model paths Icarus discards. The report names merged SDF
  arcs and rewritten model paths. Strict delay-complete signoff rejects either
  an overwrite or a bound.
