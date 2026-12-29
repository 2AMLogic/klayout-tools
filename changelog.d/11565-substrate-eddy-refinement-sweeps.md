- **Substrate eddy-current comparison refined in the box, the mesh and the
  `klt mom` segment size.** The geode-fem cross-check of `klt mom`'s
  eddy-current correction (`examples/em/substrate_eddy`) gains a 624 µm PEC
  box whose cells match the 496 µm box inside it, a 1 µm mesh in the 496 µm
  box, `klt mom` runs at 0.5 and 0.25 µm axial segments and a sensitivity
  run reducing the wafer's relative permittivity from 11.9 to 1. The error
  estimate now takes the last step of each sweep, including the `klt mom` segment step it
  lacked, with the FEM reference at the largest box; `mesh_axes.json` records
  which cells each refinement changes, and `compare.py --adopt` reuses FEM
  runs that concurrent replays recorded. The validation guide reports the
  signed changes and the outcome for the 10 GHz resistance (#11565).
