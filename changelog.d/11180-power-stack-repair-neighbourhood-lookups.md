- **`power_stack_repair` no longer scales with the square of the via-stack
  count** (#11180). The ASAP7 pass looks up each target's neighbourhood
  instead of copying or scanning the whole metal layer per target. Drawn
  patches and report counts are unchanged.
