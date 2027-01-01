- **`klt signoff --attest 8` fails a metric binding that reads another
  declared corner's list element** (#12507). A digit segment in a binding's
  `field` (`result.1.fmax_mhz`) selects a list element by position, and the
  element's own `corner` / `corner_id` label was never compared with the
  corner the binding is filed under, so a mis-indexed binding attested one
  corner's value as another's and passed. The `metric` check now fails when
  the selected element is labelled as a *different corner declared in
  `corners`*; it still records `field` and `value` and additively records
  the label as `element_corner`, and the `--format text` line names both
  corners. A label that matches no declared corner (the `tt_025C_1v80`
  element filed under `tt`) cannot be judged and is not checked, and neither
  is an unlabelled element or a field that goes through no list. A passing
  check gains no key, so `--check` on an existing envelope still reports
  `match` when its bindings are correct, and `drifted` when one is
  mislabelled. Item 9 pin references are unchanged.
