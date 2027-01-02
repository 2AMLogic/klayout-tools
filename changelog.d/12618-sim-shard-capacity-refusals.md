- **Blocking `klt sim --backend batch` corner and Monte Carlo runs show the
  last capacity refusal for each shard** (#12618). Each refused pass prints
  the provisioner's figures once and records them in `batch-shards.json`.
  The final report lists jobs still refused in `environment.remote.capacity_refusals`.
