- **`klt lvs` accepts `options.power_connectivity.domains`, so a design with
  two supply domains on one cell pin name can reach
  `power_connectivity.status: "match"`** (#8996, additive — `klt lvs`
  `schema_version` unchanged). Before, the power/ground check modelled every
  design as single-power-domain: a second supply domain riding on a cell type
  the first one uses reported `power.inconsistent_pin_net`, the finding's two
  remedies did not reach a match (`expected_nets` names one net per pin name,
  `power_connectivity: false` only opts out to `unchecked`), and an
  `expected_nets` entry had to spell an anonymous `$N` net that `klt extract`
  does not number the same way twice. `domains` is a non-empty array of
  `{"pin", "instances", "net"}` entries with an optional `cell` glob: the
  instances an entry claims must reach its net — a name, or
  `{"same_as": {"instance", "pin"}}`, the net another instance's pin reaches —
  and the instances no entry claims are graded as before (`expected_nets`, or
  cross-instance consistency). Instance globs are folded case-insensitively
  and match the `<cell>_<index>` name `klt extract --abstract-cells` assigns
  by placement rank. A declared domain whose net an instance outside it also
  reaches, or that a second entry naming the same net also claims an instance
  of, is the new `power.merged_domains` finding. Additive response
  members, present only when `domains` was declared: the block's
  `unmatched_domains` (entries whose glob matched no instance) and a
  finding's `domain_index`. On a request without `domains` the block keeps its
  exact keys; one wording change applies to it: the `power.inconsistent_pin_net`
  `description` now also names `domains` as a remedy. A wrong-shaped entry, or
  a `same_as` anchor no checked instance carries, is a clean application error
  (exit 1). `klt signoff` is unchanged: it still reads
  `power_connectivity.status`. See `docs/cli/lvs.md`, "Several power domains:
  `domains`".
