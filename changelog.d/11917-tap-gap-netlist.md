- `klt place-and-route` warns before floorplanning when the input netlist
  already contains cells wider than the tap-cell gap. It reports instance
  counts even for excluded masters and includes them in the JSON diagnostic
  when legalization fails with `DPL-0701` (#11917).
