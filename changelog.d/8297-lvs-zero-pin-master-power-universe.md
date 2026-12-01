- **`klt lvs` gate-level power-pin derivation skips a library cell that
  declares zero pins** (#8297, 2026-11-30): a `gate-level-verilog` reference
  whose library declares an instantiated cell with an empty pin list used to
  contribute an empty set to the every-instantiated-master intersection,
  emptying the power/ground universe and reporting
  `power_connectivity.status: "unchecked"` for the whole design — so
  *declaring* the cell switched the power check off while *not* declaring it
  left it on. Such a master is now treated as no evidence and skipped under
  both the single-library and the per-library rule: it is absent from
  `power_pins_derivation.masters`, `libraries[]` and `master_count`, and the
  derivation equals what it would have been had the reference not instantiated
  it. When every instantiated cell declares zero pins the universe stays empty
  and the status stays `unchecked`, with a `reason` that now names the skip
  instead of claiming the reference instantiates no library cell.
