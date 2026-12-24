- `klt sim` rewrites relative netlist `.lib` references under a forwarded
  `models.pdk_root` to the absolute library path so batch and remote jobs can
  load the selected section from their job directories (#10344).
