- `gen-compose` now checks label-derived landings against `access.keepout_layers`
  even when no via is needed. These landings warn when their distance from the
  label exceeds one search grid step (#9857).
