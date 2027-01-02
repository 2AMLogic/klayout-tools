- `klt sim` now reports each bisection probe's round, input and predicate
  result in `search.probes` for each measurement and corner, including failed
  probes and runs with artifact retention off (#12570).
- A `.meas` measurement declared beside a `search` now keeps the value from the
  corner's own analysis. Previously the last probe of the same analysis kind
  could replace or discard it, so a failing limit could pass (#12570).
