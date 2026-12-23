- **`klt mom` accepts a layered dielectric substrate in its `stackup`, and the
  native solver gains a validated layered-media Green's function** (#10058,
  phase 1 of #10057). A `stackup` entry that names no `conductor` is a
  dielectric layer (`z0_um`, `z1_um`, `permittivity`, and
  `conductivity_S_per_m` or `resistivity_ohm_cm`; `ground_plane` on the bottom
  layer only). The layers reach the native request as `dielectric_stack` and
  are echoed in the report. The quasi-static Green's function of the
  stratified medium (planar layers of finite conductivity under the
  `e^{jωt}` phasor convention, optional ground plane) lives in
  `native/mom/src/layered/` and is validated against closed-form image
  charges, a dielectric slab's image series, a direct solve of the interface
  conditions and an independent finite-volume solve. In this release the
  reported capacitance still assumes one homogeneous
  `background_permittivity` medium, and a `warnings` entry says so; the
  substrate-aware capacitance solve is #10059.
