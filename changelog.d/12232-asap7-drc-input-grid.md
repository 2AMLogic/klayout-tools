- **The native ASAP7 DRC deck no longer changes its verdict with the input's
  database unit** (#12232). On a 1 nm layout it flagged the legal 54 nm GATE
  pitch (`GATE.S.1` / `GATE.S.3`) and missed some `M4`-`M7` `.W.3`, `V5.S.3`,
  `LIG.LISD.S.7`, `M1.S.2` and `ACTIVE.AUX.1` violations, because thresholds
  such as 34.25 nm or 0.25 nm rounded away. A layout whose grid does not
  subdivide 0.25 nm is now checked on the common grid of the two, so re-running
  DRC on such a layout can change its violation counts.
