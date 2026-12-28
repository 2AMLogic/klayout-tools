- **`klt place-and-route --backend batch` now runs every unit on the fleet's OpenROAD-carrying `heavy` image profile** (#9421).
  Each job's `job.json` names `image_profile: "heavy"`, so the launcher no longer starts the
  unit on the default `sim` image, which has no `openroad` and failed every unit on the
  runner after a Spot instance had already been launched. `request.batch.image_profile` is
  now read for this verb: omitted or `"heavy"` selects it, and any other name — `"sim"` and
  `"simlong"` included — is refused with `batch_image_profile_invalid` before any upload or
  launch. The selection is recorded as `environment.remote.image_profile`. `klt sim`'s own
  `image_profile` behaviour is unchanged.
