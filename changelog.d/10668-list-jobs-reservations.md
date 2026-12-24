- **`klt sim --list-jobs` no longer reports vCPU headroom that ignores launch
  reservations** (#10668). `fleet` gains `vcpus_reserved`, `reservation_count`
  and `oldest_reservation_at`, and `vcpu_headroom` subtracts the reserved vCPU.
  When the provisioner does not report reservations, those fields and
  `vcpu_headroom` are null and the text output says the remaining vCPU is
  unknown. That is the case on every real fleet until 2AMLogic/2am#10107 ships.
  The payload's `schema_version` is now 2 because `vcpu_headroom` changed
  meaning. `instance_headroom` is unchanged and does not account for
  reservations.
