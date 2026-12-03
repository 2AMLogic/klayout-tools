- **`klt layout-plan`'s published request schema accepts `null` for
  `pdk.variant`, `pdk.root` and `device_groups[].topology`**
  (#8699, 2026-12-02, additive — `klt layout-plan` `schema_version`
  unchanged): the normalized plan echoes an omitted PDK as
  `{"variant": null, "root": null}` and an undeclared group topology as
  `topology: null`, and the request parser already accepted those `null`s
  — but `docs/schemas/layout-plan-request.schema.json` still declared all
  three as non-nullable `string`, so an agent that copied a response's
  request-shaped fields back into a request and validated it against the
  published schema was told the response was invalid input even though
  `klt layout-plan` would have taken it. The schema now declares
  `string | null` for the three fields, `topology`'s enum admits `null`
  beside its four strings, and both PDK members keep `minLength: 1`, so
  an empty string, an unknown topology string, or any other JSON type is
  still a schema error. No parser, placement, or response change; the
  request field table in `docs/cli/layout-plan.md` documents `null` as
  unset for all three. The companion widening for
  `rows[].spacing_um`/`rows[].margin_um` lands separately (#8660).
