- **`klt signoff` item 11 names an asserted tie by what the caller asserted** (#9079, report text only).
  The line read `taps asserted by the caller: N (...)`, and
  `power_delivery.ties_checked_by_assertion` was documented as the ties whose tap region came from
  `ties[].tap_boxes`. Since #9067 an anchored tie lands in that same list, and an anchor asserts the
  tie's *net*, not its tap region, so the line and the docs misstated an anchored tie's provenance.
  The line now reads `ties asserted by the caller (tap region or net): N (...)`, and the docstrings
  and docs describe the list as the ties whose tap region **or net** rested on a caller assertion.
  The JSON is unchanged: same key, same shape, and still no way to tell the two forms apart in it.
