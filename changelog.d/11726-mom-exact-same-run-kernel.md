- **`klt mom` full-wave self term is exact, so windings no longer need cells
  near the wire radius** (#11726, a finding of #10061). The retarded fill
  evaluated every cell pair by the midpoint rule, which puts `cell / a` on a
  cell's own integral where the exact value is `2 ln(2 cell / a) − 2`: at
  60 µm cells on a 1.13 µm wire that is seven times too much, and halving
  the cells halved a two-turn spiral's series inductance (3.44 nH to
  1.81 nH). Cell pairs inside one straight run now carry the closed-form
  static double integral of the reduced thin-wire kernel under the retarded
  phase (`collinear_pair_integral`). A straight run is mesh-converged at
  cells of any size the phase allows, the two-wire loop inductance matches
  the finite-wire Neumann formula to 3e-5 at the 5 µm test mesh, and the
  benchmark spiral (660 µm, 15 µm pitch) reads 0.590 / 0.605 / 0.607 nH at
  60 / 30 / 10 µm cells. `segment_size_um` now has to resolve the pitch
  between coupled runs, not the wire: the two-port example's two meshes sit
  2.8% and 0.4% from converged. Recorded numbers that moved with it: the
  two-wire `Z0` at 5 µm cells is 417.88 ohm (was 452.37), 2.3% under the
  infinite-line closed form, which is the finite bar's end effect rather
  than mesh error; `beta` is within 0.20% of the TEM identity (was 8.06%);
  the NEC2++ cross-check's `Z0` difference widens from 1.42% to 6.32%
  because the oracle's own 101-segment value is unconverged, while its
  S-parameters agree better (0.006% in magnitude). Series windings and the
  same-run kernel tests move to `native/mom/src/fullwave/tests/winding.rs`
  (file-size ratchet).
