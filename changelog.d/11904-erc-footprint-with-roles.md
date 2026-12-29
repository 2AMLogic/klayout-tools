- **`klt erc` accepts `expected_conductor_boxes` and `roles` on the same
  `nets[]` entry** (#11904). The footprint check and the unlabelled-conductor
  check are graded independently in one run, so a caller no longer needs two
  spec files and a merged report. `unlabelled_allowed_boxes` and
  `unlabelled_allow_device_connected` still require `roles` and narrow only
  `erc.unlabelled_conductor`.
