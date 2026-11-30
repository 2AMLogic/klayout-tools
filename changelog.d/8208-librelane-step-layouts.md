- New `tests/test_librelane_step_layouts.py` runs `klt drc`, `klt diff` and
  `klt lvs` on the layouts of LibreLane's `librelane-step-unit-tests` corpus
  and asserts the verdict class each upstream `handler.py` expects (clean,
  violations or bad input; expectations transcribed at the pin, never
  executed), gated on the #8207 corpus cache, a sky130A install and the
  `klayout`/`netgen` binaries. `klayout.drc` (3 cases) and `klayout.xor`
  (6 cases; polygon counts outside each case's ignore list, labels as a
  separate fact) agree with their handlers; `magic.drc` (7 cases: six
  asserted rows agree on all but `005-bad-def`, where `klt place-and-route
  --from-def` accepts a DEF Magic rejects (#8289, a strict-xfail row); the
  upstream-ignored seventh is listed and recorded, not asserted);
  `netgen.lvs` (3 cases) stops at documented input errors (#8290, #8291).
  Malformed inputs yield the contract error envelope. Results tables:
  `docs/design/librelane-step-layouts.md` (#8208).
