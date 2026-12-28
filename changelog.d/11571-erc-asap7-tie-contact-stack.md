- docs: `docs/cli/erc.md` now shows how to declare an ASAP7 diffusion tie whose
  `tap_layer` is `ACTIVE` (11/0) and which reaches the M1 rail through `SDT`
  (88/0), `LISD` (17/0) and `V0` (18/0) — a stack the spec could already
  express but never showed. Without `through` a tie's join to `connect_to` is
  plan-view overlap, so `{"tap_layer": "11/0", "connect_to": "M1"}` cannot
  join a tap the rail does not cross: every well reports `erc.missing_tie`
  and each tie is skipped `degenerate_connect_target`. The new "A tap that
  reaches the rail through two cuts" section gives the working form —
  `connect_to: "LISD"`, `through: "SDT"`, with `LISD -> V0 -> M1` left to the
  ordinary `vias[]` graph — says why `through` is required there (a
  through-less `LISD` overlap passes with every `SDT` cut deleted), why
  `tap_requires` names the implant rather than `88/0`, and why the `SDT`
  `vias[]` entry names `Gate`: `between` needs two distinct roles, and the
  pairing is a real join wherever `SDT` overlaps both, so the second role
  must be one `SDT` never overlaps in a legal layout. The `connect_to` and
  `through` entries point at it. `tests/test_erc_asap7_tie_stack.py` pins the
  outcomes on a synthetic two-rail layout whose `ACTIVE` stops short of the
  rail (#11571).
