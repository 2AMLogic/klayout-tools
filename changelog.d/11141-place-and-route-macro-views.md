- **`klt place-and-route` emits an abstract LEF and Liberty timing model of the
  routed block** (#11141). The opt-in `"macro_views": true` writes
  `<top>.abstract.lef` and `<top>.timing.lib` at stage `route`, lists both with
  content hashes, the Liberty corner and the timing model's parasitics source
  in the report, and has `--check` re-hash them.
