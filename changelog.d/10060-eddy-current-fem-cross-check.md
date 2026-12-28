- **`klt mom` eddy-current correction cross-checked against geode-fem.** The
  substrate-induced resistance and inductance change of a 100 um square loop
  over a 1e4 S/m wafer with a ground plane, at 1 GHz and 10 GHz, now has an
  independent solver comparison: an edge-element FEM oracle
  (`examples/em/substrate_eddy`, a geode-fem driver plus `compare.py`)
  measures separate box and mesh effects at each frequency. The validation
  guide compares the observed differences with those estimates: the 10 GHz
  resistance difference exceeds its estimate and is tracked in #11565
  (#10060).
