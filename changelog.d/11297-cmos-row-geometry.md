- Added `klayout_tools.cmos_row_geometry.complete_row_geometry`, which turns a
  scheduled sky130 CMOS row into its physical geometry: the n-well, implants,
  continuous poly gates with landing pads, S/D and gate contact stacks, VDD/VSS
  rails and substrate and well tie bands, with net-tagged met1 access points,
  obstacles and labels for the router. The rows it draws are clean on the
  curated sky130 deck and within tap distance, and `row_layout` writes them as
  GDS. The scheduler now also keeps a gate's field poly 0.075 µm from a taller
  neighbouring S/D region (sky130 `poly.4`), and completion takes only the
  schedule `schedule_row` gives for the input, so a schedule saved before that
  change has to be regenerated (#11297).
