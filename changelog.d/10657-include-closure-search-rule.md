- **`klt sim` and the lint read include closures as ngspice does** (#10657):
  a relative `.include`/`.lib` card is searched from the directories ngspice
  read first, then beside the file that carries it. `monte_carlo.mismatch_scale`
  on sg13g2 now takes each sigma's nominal as the corner's deck ends up with it,
  and refuses a request whose corners disagree on one.
