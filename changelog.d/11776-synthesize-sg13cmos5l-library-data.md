- **`klt synthesize` has built-in data for `sg13cmos5l_stdcell`** (#11776).
  Runs against this library now pass `abc -constr` (`sg13cmos5l_buf_4`,
  6.0 fF, so `timing` can be reported), run `setundef -zero`/`hilomap` with
  `sg13cmos5l_tiehi`/`sg13cmos5l_tielo`, and exclude the five cells in the
  PDK's `synth_exclude.cells`. `klt place-and-route` shares the exclusion
  table, so it now applies `set_dont_use` to those five cells too. Mapped
  netlists, area and instance counts for this library change.
