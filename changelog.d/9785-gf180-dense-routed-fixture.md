- **`benchmarks/drc/generate_gf180_dense_routed.py` writes a deterministic
  dense-routed GF180 fixture for the Metal1 enclosure rules** (#9785). `generate`
  draws Metal1, Contact, Via1 and Metal2 wires on the GF180 layer map from a seed
  (same bytes and sha256 on every run) and prints the parameters, output hash, top
  cell, DBU and recursive shape counts; `profile` times the merges, the plain
  facing-edge check, the containment subtraction and the reduction separately on a
  written fixture; `run` runs the full curated deck in-process, with `--variant
  baseline` handing only the two Metal1 enclosure rules the plain primitive.
  With `--source` the generator arrays the cell tree of an existing layout, the
  committed `blocks/gf180-efuse-otp` `die_top`, instead of the drawn tile, which
  reproduces the slow case a drawn tile cannot.
