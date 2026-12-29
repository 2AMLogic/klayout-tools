- **`klt synthesize`: `constraints.dont_use` now binds flip-flop mapping, which
  is how to select flip-flop drive strength** (#11930). The patterns that match
  a sequential liberty cell are passed to `dfflibmap -dont_use` as well as to
  `abc`, so excluding `sky130_fd_sc_hd__dfxtp_1` maps registers to `dfxtp_2`.
  **Behaviour change:** an existing request whose globs happen to match
  flip-flops (`*_1`, for example) now maps them differently, or fails if no
  usable flop is left. On Yosys 0.69+, where `dfflibmap` also maps latches,
  exclusions bind latch cells too: with the built-in
  `sky130_fd_sc_hd__lpflow_*`, an uncovered positive latch no longer maps to
  `lpflow_inputisolatch_1`. `cell_exclusions.effective` no longer lists a
  pattern that a sequential cell in the written netlist still matches; such a
  pattern is reported in `cell_exclusions.not_applied`.
