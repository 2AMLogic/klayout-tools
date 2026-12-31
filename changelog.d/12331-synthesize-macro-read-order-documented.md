- **`klt synthesize` documents where macro declarations are read** (#12331):
  after the cell library and every file in `sources`. That order decides
  the numbers in generated names, so a separate Yosys run can now be
  matched to `netlist_name_map`. The generated scripts are unchanged.
