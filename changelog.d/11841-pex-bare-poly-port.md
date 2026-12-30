- **`klt pex`: a bare-poly net can be a `--pins` port on a merged leg** (#11841).
  A net with no metal had nothing the runset-curated correspondence could probe.
  It is now probed on its identified poly, away from diffusion, so such a gate
  also receives its own parasitic cards where it was previously unmatched. A
  runset that leaves a gate's poly apart from its contact now has that gate
  reported as a merge. A pin no probe reached is refused with the cause.
