- **`klt mom` eddy-current correction cross-checked against geode-fem.** The
  substrate-induced resistance and inductance change of a 100 um square loop
  over a 1e4 S/m wafer with a ground plane, at 1 GHz and 10 GHz, now has an
  independent solver comparison: an edge-element FEM oracle
  (`examples/em/substrate_eddy`, a geode-fem driver plus `compare.py`) agrees
  with the kernel within the recorded mesh-and-box tolerance, pinned by a
  test; `docs/design/mom-validation.md` and `docs/cli/mom.md` no longer list
  it as not yet done (#10060).
