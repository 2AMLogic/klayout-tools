- **`klt lvs` echoes declared `hints.same_nets` pairs as a top-level
  `same_nets_applied` field and replays them on `--check --rerun`**
  (#8670, 2026-12-02, additive — `klt lvs` `schema_version` unchanged):
  `hints.same_nets` pairs were passed to the comparer on the first compare
  and on every `options.parameter_tolerance` retry pass, but the report
  never recorded them, so `klt lvs --check <report> --rerun` rebuilt the
  request without the anchors and reported a different compare as drift —
  a three-resistor ladder whose rounded values only paired under two
  internal anchors went from `match` (exit 0) to `drifted` with a fresh
  `mismatch` (exit 3) on unchanged inputs. The report now carries the
  declared `[layout_net, reference_net]` pairs, in declaration order and
  by resolved net name, whether the comparer confirmed or refused each one
  (a refusal is still a `hints.rejected` entry), and `--rerun` re-asserts
  them beside `hints.constant_nets` in one `hints` block. The field is
  omitted when no pair was declared and on the `netgen` and
  `klayout-runset` engines, so every other report — and the
  `klt evidence canonicalize --kind lvs` view — is byte-identical;
  `hints_applied` keeps its `hints.equivalent_pins`-only meaning. A report
  committed before the echo existed carries no `same_nets_applied` and
  replays as before, without drift on the new field alone.
  `docs/schemas/lvs-response.schema.json` describes the optional property.
