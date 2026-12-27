- **`klt place-and-route` writes a gf180mcu merged GDS at the family's
  required stream dbu, `0.001` µm** (#11211; gf180mcu stream bytes change).
  The merge read the routed DEF at the tech LEF's `DATABASE MICRONS 2000`
  (`0.0005` µm) and wrote `gds_path` at that dbu, while every GDS the
  gf180mcu install ships is `0.001` µm and the PDK's native DRC runset marks
  any other dbu with a whole-cell `DBU` violation. The DEF is still read,
  and every repair pass still runs, at the tech LEF's dbu; only the finished
  stream is now rescaled onto the required dbu, exactly as `klt gen` and
  `klt gen-compose` write it, in the merge's `dbu_refine` pass just before
  the GDS is written. Micrometre geometry is unchanged. `gds_dbu_um` reports
  `0.001` for gf180mcu on the full flow and on `--from-def` alike.
  `request.output_dbu_um` still wins, and a coarser value is now accepted:
  a finer target is a lossless refinement as before, a coarser one is the
  exact rescale `klt rescale` performs, and a stored value that is not a
  whole multiple of the ratio raises a `PlaceAndRouteError` naming the cell,
  layer and coordinate, with no GDS written. A refinement whose scaled
  coordinates would leave the signed 32-bit range is now refused the same
  way, where it previously wrapped them silently. To keep a gf180mcu stream at
  the LEF's `0.0005` µm, request `output_dbu_um: 0.0005`. sky130 and asap7
  output is byte-identical to before; no JSON field is added or renamed and
  `schema_version` is unchanged.
