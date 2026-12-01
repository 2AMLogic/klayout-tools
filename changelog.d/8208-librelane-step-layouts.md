- New `tests/test_librelane_step_layouts.py` runs `klt drc`, `klt diff` and
  `klt lvs` on the layouts of LibreLane's `librelane-step-unit-tests` corpus
  and asserts the verdict class each upstream `handler.py` expects (clean,
  violations or bad input; expectations transcribed at the pin, never
  executed), gated on the #8207 corpus cache, a sky130A install and the
  binaries each engine needs. Two native clean-GDS assertions require
  standalone KLayout ≥ 0.30.12 (#8394). `klayout.drc` (3 cases) and `klayout.xor`
  (6 cases; polygon counts outside each case's ignore list, labels as a
  separate fact) agree with their handlers; `magic.drc` (7 cases: all six
  asserted rows agree, including `005-bad-def` after #8296 fixed #8289; the
  upstream-ignored seventh is listed and recorded, not asserted);
  `netgen.lvs`: the AES case stops at two documented input errors (#8306);
  the two SPM cases reach the comparison on both engines since #8298 and
  report a mismatch (asserted per engine; native Netgen counts kept separate).
  Malformed inputs yield the contract error envelope. Results tables:
  `docs/design/librelane-step-layouts.md` (#8208).
