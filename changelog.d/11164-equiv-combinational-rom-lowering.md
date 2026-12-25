- `klt equiv` (default `yosys` engine) no longer rejects a combinational design
  as sequential when Yosys infers a ROM in it, for example from a `case` table,
  or when an array is filled only by `initial`. Read-only memories are lowered
  to logic before the scope check; a memory with a write port is still rejected
  (#11164).
