- **`klt gen --pdk-pcell` / `--list-pdk-pcells` load IHP's PCell libraries** (#11790):
  `ihp-sg13cmos5l` now gets the same bundled-`cni` handling as `ihp-sg13g2` (and
  `klt pdk find` reports its `pcell_shim` state), and a library bound to the
  KLayout technology `sg13cmos5l` / `sg13g2` is no longer hidden for the
  `ihp-*` variant. Vendor PCell output now goes to stderr, keeping JSON stdout clean.
