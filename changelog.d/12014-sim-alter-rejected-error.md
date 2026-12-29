- **`klt sim` fails a corner whose `alter` ngspice rejected** (#12014).
  ngspice answers an `alter` that addresses no device it has with `Error: no
  such device or model name <name>`, carries on and exits 0, so the solve ran
  at the netlist's own value and the corner graded `pass` on it with an empty
  `diagnostics` list. The observed case is a resistor whose value expression
  reads a node (`R2 out 0 r='1k + 0*v(in)'`), which ngspice turns into a
  behavioural source that `alter` cannot address; an expression over
  `.param`s alone (`r='rp*1'`) stays an element and alters as before. Such a
  corner now carries an `error` diagnostic (`code: "netlist"`) naming the
  rejected target and grades `error`. The rule covers every `alter` a corner
  deck writes -- `analysis_steps[].alter`, `analysis.passes[].alter`, a
  `corners.supply_v` key (including a hierarchical one such as `x1.vdd`, which
  is never refused up front), a two-port excitation and a `search` probe --
  and is attributed by name against the deck's own `alter` targets, so the
  same log text from a command that is not an `alter` (a `print @dev[param]`
  readback, as the `--op-lint` probe issues) leaves the grade unchanged. To
  sweep a behavioural element, drive its value from a `.param` and sweep that
  with `corners.params`.
