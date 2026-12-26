- **`klt place-and-route`'s slack fields say which checks they cover** (#10910).
  `worst_slack_ns`, `total_negative_slack_ns` and `worst_setup_slack_ns`
  include asynchronous recovery checks, and `nominal_hold_slack_ns` and
  `worst_hold_slack_ns` include asynchronous removal checks, so a reset
  released just after the clock edge can be the check that sets them. The
  "Clock mode" section records a fixture where a removal check is the worst
  hold check, timed with ideal and with propagated clocks. Documentation
  only, with a live OpenROAD regression test for that fixture.
