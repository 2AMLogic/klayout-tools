- **`klt sim --list-jobs` now reports unknown instance capacity when holds
  exist or reservation totals are missing** (#12549). In schema version 3,
  `fleet.instance_headroom` is null unless the fleet confirms an empty ledger.
  `fleet.reservation_status` and text output distinguish omitted totals, an
  unexplained null, a timeout and a ledger read failure. The vCPU calculation
  is unchanged.
