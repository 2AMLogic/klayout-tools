- **`klt sim --backend batch --attach <job id>` holds an attached job to the
  requested units by identity instead of passing off a report for other
  corners** (#11633; no `schema_version` bump). A job id attached from a
  directory holding neither its submit receipt nor its shard map was
  collected whatever the report said: a two-row report for units the request
  never asked for was graded as the request's own as soon as it named none of
  the requested `corner_id`s, so a caller reading the result in request order
  assigned the wrong units. Such a report now fails with `error.code:
  "batch_report_invalid"` naming the first missing requested corner unless
  every row is a requested unit by process, supplies and temperature (and
  Monte Carlo sample) — a standalone worker's own spelling of an id still
  collects — or a receipt with a matching `request_sha256` or a
  `batch-shards.json` entry ties the job to exactly these units. When the
  shard map narrows a whole request to one job's units, the report now says
  so: `environment.remote.shard` is `{unit_start, unit_count,
  request_unit_count}`, and stderr names the map.
