- **`klt drc` can check two-mask layers** (#10984). Three new curated
  `DrcRule.check` kinds: `same_mask_space` and `diff_mask_space` check a layout
  already split into two masks (same-mask and different-mask spacing, with
  overlapping masks reported), and `mask_split` reports the shapes of a layout
  not yet split that cannot be shared between two masks: one odd cycle per
  unsplittable group, listed in the new `violations[].cycle_shapes` field, and
  notches narrower than the same-mask spacing. `mask_split` is refused under
  `--tile`. No shipped PDK deck declares these rules.
