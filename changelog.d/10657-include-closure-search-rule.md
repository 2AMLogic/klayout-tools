- **`klt sim` and the lint read include closures as ngspice does** (#10657):
  a relative `.include`/`.lib` card is searched from the directories ngspice
  read first, then beside the file that carries it. `monte_carlo.mismatch_scale`
  on sg13g2 now takes each sigma's nominal as the corner's deck ends up with it,
  and refuses a request whose corners disagree on one, or whose deck names a
  file this host cannot read. `monte_carlo.instances` refuses a control-block
  `source` whose file it cannot pin (after `cd`/`sourcepath` or an earlier
  `source`, or where the whole deck may load another copy).
