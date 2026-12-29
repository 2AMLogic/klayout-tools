- **`klt sim --list-jobs` lists the fleet's per-hold launch reservations**
  (#11897). `fleet.reservations` carries each row the provisioner sends (null,
  not `[]`, where it sends none), and text output names the job behind each
  hold, marking request holds whose job has finished. The docs now say when
  such a hold is released, including by `klt sim --cancel`, and that a
  `--cancel` of a finished job fails without an `error.code`.
