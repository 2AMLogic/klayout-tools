- **`klt pex` names the runset nets behind an unresolved merged pin**
  (#12348). Under `--engine klayout-runset`, a `merged_pin_unresolved` refusal
  for a `--pins` port that probes reached now lists each of those runset nets,
  so they can be inspected in the runset database. Which pins are refused is
  unchanged.
