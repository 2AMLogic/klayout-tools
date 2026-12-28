# Legacy `klt lvs` Netgen report (issue #8306)

`report.json` was written by `klt lvs --engine netgen` **before** the Netgen
source route and the pin-order library digests existed -- the `src/` of `main`
at `1cce063fe`, extracted with `git archive` and run with `PYTHONPATH` -- on the
inputs beside it: a `subckt-call` layout, a
`gate-level-verilog` reference and one pin-order library, on Netgen 1.5.133.
That build compared KLayout-serialized SPICE and reported the clean buffer as
`mismatch` (one `net.unmatched`), so a replay on the source route disagrees.

`@DIR@` stands for the directory the test copies these files into; the report's
`netgen_binary` (host-local) was reduced to `netgen`, and its
`provenance.klt_version` names the checkout the run happened inside, not the
extracted build. Regenerate only by running
the pre-#8306 build, never by editing the report: its point is that no
current build wrote it. Used by `tests/test_lvs_netgen_legacy_replay.py`.
