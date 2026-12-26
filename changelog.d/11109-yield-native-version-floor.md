- **Yield commands require `klt-yield-native>=0.2.0,<0.3`** (#11109).
  The 0.1.0 wheel could silently pass a run while ignoring count entries
  alongside samples or pooling corners despite a per-corner sigma limit.
  Upgrade with `pip install --upgrade 'klayout-tools[yield]'` and rerun
  affected analyses. Reports now identify the loaded native build.
