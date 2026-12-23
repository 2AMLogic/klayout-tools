- **`klt erc` substrate ties accept `well_boxes` together with
  `well_complement_of`** (#10379): the graded region is the boxes minus the
  named drawn layers, so a partitioned substrate tie follows the wells in the
  layout instead of relying on precomputed rectangles. Each piece needs its own
  connected tap. The pair was previously a spec error.
