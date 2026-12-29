- `klt extract --deck sg13cmos5l` recognises `sg13_moscap_n` and
  `sg13_moscap_p` from text on the gate and reports its measured width and
  length (#11792). The emitted SPICE subcircuit call connects the gate to its signal
  net and the body to its substrate or well tie. `klt lvs` compares both
  dimensions. Check `warnings[]` for labelled gates that fail recognition.
  `klt deck devices` lists the required `marker_text` for both classes.
