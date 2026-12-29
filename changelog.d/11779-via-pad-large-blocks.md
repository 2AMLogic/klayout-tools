- **`klt place-and-route` can run the ASAP7 via-pad trim on large blocks**
  (#11779). The pass still skips above 100,000 top-level via placements by
  default, and the new `via_pad_max_placements` request key (also read by
  `--from-def`) raises the bound. A skipped block now still gets
  `via_pad_trim.tip_check` violation counts, and the skip `reason` names the
  key. The M1 repairs no longer compare each trial with every pad side and cut
  in the block, or re-sort the whole layout after each edit, so their cost no
  longer grows with the square of the block size; geometry and counts are
  unchanged. See "ASAP7 via-pad trim on large blocks" in
  `docs/cli/place-and-route.md` for the expected cost.
