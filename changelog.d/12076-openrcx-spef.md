- **`klt extract` can write SPEF from a routed DEF with the PDK's OpenRCX
  rules** (#12076). A request document with `"engine": "openrcx"` takes the
  DEF, the cell and macro LEFs, and a tech LEF and rules file per interconnect
  corner (`min`/`nom`/`max`), writes one SPEF per corner for `klt sta`'s
  `spef`, and records the input digests and the OpenROAD version. It is a
  different model from `--parasitics`, which is unchanged.
