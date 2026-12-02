- **The op-sanity expansion-cap regression test bounds the work, not the wall clock** (#8466):
  `test_parse_netlist_fan_out_case_returns_quickly_at_the_default_cap` no longer
  asserts an elapsed time under 2 s, which failed two unrelated PRs on the
  covered Python 3.12 CI job (2.03 s and 2.02 s) while both of its functional
  assertions passed. It now keeps the `expansion_truncated` and exact
  `expanded_instances` checks, counts `_walk_instance` visits against a
  `2 * _MAX_EXPANDED_INSTANCES` budget (20,033 observed at the default cap) and
  keeps a 10 s `time.process_time()` CPU backstop;
  `test_parse_netlist_fan_out_walk_budget_trips_when_the_cap_is_disabled` is the
  negative control proving the budget trips when the cap stops working. Both
  tests now live in `tests/test_op_sanity_fan_out.py`, split out of the
  already-oversized `tests/test_op_sanity.py` so it stays within the file-size
  ratchet. No `klt` behaviour changes; tests only.
