- **`klt sim` accepts a saved device current in `options.waveform_vectors`
  under either spelling, and a refused selected write always warns**
  (#10026). A current the netlist saved with `.save @dev[id]` is named
  `i(@m.xdut.m1[id])` in `waveform.raw.json`, but ngspice's `write` refuses
  that name ("no such function as i") and takes only `@m.xdut.m1[id]`; a
  caller who copied the artifact's name into the option lost the whole
  waveform — `artifacts.waveform` and `artifacts.raw` `null` on a `pass`
  corner, with no diagnostic at all. The deck now writes the operand ngspice
  takes for either spelling (hierarchy, brackets and leading `@` intact), and
  the corner echoes the list as the caller wrote it. A selected write that
  still produces no rawfile carries the `waveform_vectors_missing` warning
  even when the log echoes no name klt can match to the list: it names the
  vector when identifiable and the whole selection otherwise. The warning is
  emitted outside grading as before, so measurements and `status` are
  unchanged, and a run that aborts before reaching the write keeps its own
  diagnostics. `i(vdd)`/`v(out)` selections are unaffected.
