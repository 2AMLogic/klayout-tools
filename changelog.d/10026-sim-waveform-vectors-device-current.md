- **`klt sim` accepts both spellings of a saved device current in
  `options.waveform_vectors`**
  (#10026). A current the netlist saved with `.save @dev[id]` is named
  `i(@m.xdut.m1[id])` in `waveform.raw.json`, but ngspice's `write` refuses
  that name ("no such function as i") and takes only `@m.xdut.m1[id]`; a
  caller who copied the artifact's name into the option lost the whole
  waveform — `artifacts.waveform` and `artifacts.raw` `null` on a `pass`
  corner, with no diagnostic at all. The deck now writes the operand ngspice
  takes for either spelling (hierarchy, brackets and leading `@` intact), and
  the corner echoes the list as the caller wrote it. If a selected write
  produces no rawfile, `klt` emits `waveform_vectors_missing` when the ngspice
  log reports an unavailable vector that matches a selector or contains
  `no writable vector found`. The warning lists the matching selectors when
  available and the whole selection otherwise. Measurements, grading, and
  simulation abort diagnostics are unaffected. `i(vdd)`/`v(out)` selections
  are unaffected.
