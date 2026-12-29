- **`klt lvs` keeps its heartbeat through a held interpreter lock and can resume
  from a retained extraction** (#11647): a forked heartbeat names the open stage
  while a native KLayout call blocks the reporting thread, and
  `options.resume_extract: true` reads back the netlist an earlier
  `keep_extracted` run wrote when the layout, deck, extraction inputs and KLayout
  version all match.
