- **`klt sim` can require a Monte Carlo spread to be there** (#11153).
  `measurements[].population_limits` accepts a floor, `min_k_sigma`, alone or
  with `max_k_sigma`. A corner passes it only when `k * sigma` (net of
  `quantization_variance`) is strictly above it, so `min_k_sigma: 0` means "it
  varied at all". A floor that some corner cannot grade (fewer than 2 trusted
  samples) makes a measurement that would pass `inconclusive`. Requests that
  declare only `max_k_sigma` report as before.
