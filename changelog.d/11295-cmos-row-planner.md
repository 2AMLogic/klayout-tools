- Added `klayout_tools.cmos_row_plan.plan_row`, which orders and orients both
  complementary diffusion strips for minimum breaks and the most aligned
  same-net gate pairs, rejects a pinned order that cannot share diffusion at
  every adjacency, and raises `search_limit` instead of an unproven plan
  (#11295).
