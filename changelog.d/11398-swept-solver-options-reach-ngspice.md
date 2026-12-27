- **A `corners.options` sweep now reaches the ngspice solver** (#11398, fix). The swept
  `.options` card was written ahead of the `.include`d body and `options.ngspice_options`
  on the strength of a first-card-wins reading of `$reltol`, but for a numeric tolerance
  ngspice runs with the **last** card that sets the name (`option` reports it; `$reltol`
  echoes the first), so a body-level or request-level setting of the same option silently
  masked every rung while `corners[].options` reported distinct values. Measured on
  ngspice-47. The swept card is now written after the body, `.temp` and
  `options.ngspice_options`, and still ahead of any convergence-retry card, so the corner
  value wins on the first attempt and a retry still wins on its own. A swept `seed` obeys
  the opposite rule (the first `.options seed=` card seeds the stream) and keeps its card
  ahead of the body; a point sweeping both is written as two cards, and a seed-only
  sweep's deck is byte-identical to before. A request without `corners.options` is
  unchanged. See `docs/cli/sim.md` "Corner axes".
