# `klt drc`

Run a headless DRC rule deck against a GDSII or OASIS layout stream and
report violations as structured data.

```
klt drc <file> --deck sky130|gf180mcu|sg13g2|sg13cmos5l [--top <cell>] [--rules '<id|glob>,...'] [--expect-deck-hash <hash>] [--pdk <variant> [--pdk-root <path>]] [--negative-control <layout> [--negative-control-categories <A,B>]] [--format text|json]
klt drc --deck sky130|gf180mcu|sg13g2|sg13cmos5l --list-rules [--format text|json]
klt drc <file> --engine both --deck <name> [--deck-file <path> | --pdk <variant> [--pdk-root <path>]] [--repeat <N>] [--keep-deck-artifacts <DIR>] [--omit-deck-output] [--format text|json]
klt drc <file> --engine klayout [--deck-file <path> | --pdk <variant> [--pdk-root <path>]] [--timeout-s <seconds>] [--allow-deck-errors] [--allow-missing-host-tools] [--min-klayout-version <X.Y.Z>] [--klayout-binary <path>] [--repeat <N>] [--keep-deck-artifacts <DIR>] [--omit-deck-output] [--negative-control <layout> [--negative-control-categories <A,B>] [--negative-control-top-var <NAME>]] [--expect-rule-categories <N> | --expect-rule-categories-file <path>] [--expect-deck-hash <hash>] [--format text|json]
klt drc <file> --deck <name> --waivers <waivers.json> [--format text|json]
klt drc <file> --deck <name> -o <report.json[.gz]> [--format text|json]
klt drc <request.json>|-|'{...}' [--format text|json]
klt drc --check <report.json> [<file>] [--rerun] [--format text|json]
```

- `<file>` — path to a GDSII (`.gds`) or OASIS (`.oas`) file. KLayout
  auto-detects the stream format on read; the extension is not authoritative.
- `<request>` — a **request document** carrying every flag below as a field,
  in the same positional slot as `<file>` (issue #1867): a path to a JSON
  file, `-` to read the document from stdin, or an inline JSON object string.
  Mutually exclusive with the flags it replaces — see "Request document"
  below.
- `-o`, `--output PATH` — also write the report envelope to `PATH`,
  byte-identical to `--format json` stdout (gzip-compressed when `PATH` ends
  `.gz`; `--format text` still writes JSON to the file). The file is written
  for clean and violating runs alike (exit `3` included) and for
  `--engine both`; stdout and exit codes are unchanged. An unwritable `PATH`
  is the standard error envelope (exit `1`). The report is staged as a
  sibling temporary file and renamed into place, so `PATH`'s parent
  directory must be writable; a failed write preserves the previous file.
  Rejected with `--check` and `--list-rules`, which emit no run report.
  Mirrors `klt sim --report-out` (issue #4393).
- `--max-violations N` — serialize at most `N` entries in `violations[]`, the
  first `N` in the report's deterministic sort order; `0` is summary-only
  (no polygons, `coverage` kept). Either engine (issue #4464 for
  `--engine klayout`, #8215 for `--engine curated`): `violation_count`,
  `rule_counts` and `status` always carry the true totals, so a capped run
  with violations is still `violations` (exit `3`). When the cap bites the
  report gains `violations_truncated: true` and `violations_serialized`;
  both are absent otherwise (including `N` at or above the count). Default
  unlimited (output unchanged). Negative `N` and `--engine both` are
  rejected. Request field: `max_violations`. On `--engine klayout` the
  envelope emits `coverage` before `violations`, so an interrupted write on
  a dense layout still carries it.
  On `--engine curated` the cap is applied *last* — after waivers — so the
  counts are post-waiver, `coverage`, `source_cell_rollup` and
  `runset_correspondence` are the uncapped run's, and the
  `--negative-control` run is never capped. Markers are still built,
  attributed and counted in full; only serialization shrinks. `waived[]` is
  **not** capped (one full entry per waived marker), so a `--waivers` run on
  a dense layout still writes that list in full. The curated key order is
  unchanged (`violations` before `coverage`, the two cap fields directly
  ahead of `violations`), so an uncapped report stays byte-identical to
  before the flag applied to this engine.
  Rejected with `--check` (cheap or `--rerun`, any `N` including `0`):
  `--check --rerun` replays the committed report's own recorded cap
  instead (issue #8226) — see "`--check` / `--rerun`" below.
- `--max-violations-per-rule N` — serialize at most `N` entries of **each
  rule** (issue #12294), either single engine. `--max-violations` takes the
  first `N` of a list sorted by rule id, so one dominant rule can use the
  whole cap and leave the other failing rules with a count and no location;
  this cap keeps sample locations for every failing rule. Each rule's first
  `N` entries are kept, unchanged and in the report's uncapped order; `0` is
  summary-only. Everything said above about `--max-violations` holds here
  too: counts, `status` and exit code are the true ones, the cap is applied
  after waivers (a waived marker does not use a rule's quota; `waived[]` is
  not capped), and the `--negative-control` run is never capped. When the
  cap omits markers the report gains `violations_truncated: true`,
  `violations_serialized` (the length of `violations`, which need not equal
  `N`) and `max_violations_per_rule: N`; when no rule has more than `N`, the
  report is identical to an uncapped one. Negative `N`, `--engine both` and
  combining it with `--max-violations` are application errors (exit `1`).
  Request field: `max_violations_per_rule`. Compatibility: the option and
  field are additive (`schema_version` unchanged), and a consumer that
  treats `violations_truncated` as "incomplete list" needs no change. A
  `klt` that predates the option rejects the request field as unknown
  (including a `--backend batch` runner that old), and its `--check --rerun`
  reports a per-rule capped report as `drifted`, never `match`, because its
  fresh run cannot reproduce `max_violations_per_rule`.
- `--portable-paths` — rewrite the report's host paths to a form that can be
  committed (issue #8986; either engine, fresh runs only). The report gains
  `portable_paths: true`; `environment.klayout_binary` becomes its basename
  (`klayout_binary_sha256` still identifies the binary), a deck packaged
  with klt is referenced as `klayout_tools/decks/<name>`, a deck inside the
  layout's repository as a repo-relative path, and every other absolute path
  — `negative_control.file`, `provenance.waivers.file`, paths embedded in
  `deck_output` — as the `{path, scope}` envelope or `$PDK_ROOT/` token
  `klt lvs` and `klt place-and-route` write; the path fields the response
  schema types as strings (`deck`, `native_deck.deck_file`,
  `deck_artifacts.dir`) stay strings. The result passes `klt
  env-provenance lint-envelope` with an empty allow-list, and `--check` /
  `--check --rerun` still verify it. Default off: the report is byte-identical
  to before the flag existed. Refused with `--check`, `--list-rules` and
  `--list-rule-categories`, which emit no run report. Request field:
  `portable_paths`. See "Engine" → `"klayout"` → "Pinning the KLayout
  application"; under `--backend batch` the rewrite is applied on the caller
  to the collected report, not by the runner ("Batch backend").
- `--deck` — the DRC deck to run for `--engine curated` (the default);
  required in that case, ignored for `--engine klayout`. Currently: `sky130`,
  `gf180mcu`, `sg13g2`, `sg13cmos5l`. Adding a new family's curated deck (registry wiring,
  scope discipline, provenance citations) is documented in
  [`../guides/pdk-family-port-checklist.md`](../guides/pdk-family-port-checklist.md).
- `--top` — select a cell and its descendants. Omit it to check every top cell.
  For the curated engine, this hierarchy determines rule applicability,
  `layers_checked`, `layers_in_stream_without_rules`, `unchecked_rules` and
  `marker_blind_layers_in_stream`. A named cell
  absent from the stream exits `1` with a clean error. With `--engine
  klayout`, a multi-top stream **requires** `--top` (see "Engine" →
  "klayout" below). The exact requested name is recorded on the report as
  the top-level `top` field (issue #7000), so `--check --rerun` replays
  the scope.
- `--engine` — `curated` (default) or `klayout` (issue #565, opt-in). See
  "Engine" below.
- `--deck-file` — explicit path to a KLayout DRC-DSL script (`.lydrc`/`.drc`)
  to run with `--engine klayout`, overriding `--pdk`/`--pdk-root` resolution.
  klt ships one such script of its own, for ASAP7 — see "ASAP7 deck" below.
  A leading `$PDK_ROOT/` or `${PDK_ROOT}/` names a file of the PDK install —
  the form the report's own `deck` is written in (issue #11018) — and is
  placed before the run: against `--pdk-root` when given, and only that root;
  otherwise against `$PDK_ROOT` when set, then the store install of the
  variant the token's path names. Quote it so the shell leaves the token
  alone. The request field `deck_file` and the `--check --deck-file` override
  take the same token (see "Request document" → "Relative paths" and
  "`--check` / `--rerun`"); the request field also expands the `$VAR`s after
  the token (issue #11043); the flag leaves that to the shell.
- `--pdk` / `--pdk-root` — PDK variant/install-root (same resolution
  semantics as `klt lef-abstract`'s `--pdk`/`--pdk-root`, see
  [`klt pdk`](pdk.md)). For `--engine klayout`, also resolves the native deck
  script when `--deck-file` is omitted. For either engine, when given,
  records the resolved PDK in `provenance.pdk` (issue #1901) — see "Top-level
  fields" below; omitted entirely (the default), `provenance.pdk` stays
  `null`. An unresolvable variant/root exits `1` the same as any other
  application error.
  When `--deck` names a PDK family, `provenance.pdk` is resolved within that
  family (issue #4474): with no `--pdk`/`$PDK`, the lowest variant of the
  deck's family in the root is recorded (never an unrelated family's), and a
  `--pdk`/`$PDK` of a different family, or a root with no variant of the
  deck's family, fails with a `DrcError` naming both families.
  For `--engine curated` the resolved variant can also rebind deck rules
  (issues #10758, #10794): gf180mcu's `MT.1`/`MT.2a` move onto the variant's
  top metal (`Metal4`, `Metal5` or `MetalTop`) at the 9K/11K thresholds when
  the variant is `gf180mcuB` through `gf180mcuF` — see
  "Variant-bound rules" below. `$PDK` and `$PDK_ROOT` alone resolve nothing:
  without `--pdk` or `--pdk-root` no rule is rebound, and the report says so
  in `coverage.unbound_variant_rules`.
  With `--check --rerun`, these flags select the PDK the fresh re-run
  resolves into `provenance.pdk` (issue #6986) — see "Full mode (`--rerun`)"
  below.
- `--timeout-s` — wall-clock budget in seconds for each `klayout` subprocess
  (`--engine klayout` or `both` only; default `300` locally). Under
  `--backend batch` a stated value reaches the runner unchanged, and an
  unstated one is derived as 90% of `--batch-timeout-s` (issue #11420) — see
  [Batch backend](#batch-backend) → "Timeout and ceiling".
- `--allow-deck-errors` — accept a *partial* report from a deck run
  `klayout` itself reported an error for (`--engine klayout` only, issue
  #1941; ignored for `--engine curated`). Off by default: a non-zero
  `klayout` exit status or an `ERROR`-prefixed line in its output fails the
  run (exit 1) **even when a report file exists** — see "Engine" →
  `"klayout"` → "A partially-executed deck is never reported as clean".
- `--allow-missing-host-tools` — skip the host preflight that refuses to run
  a deck script shelling out to a command missing from `PATH` (`--engine
  klayout` only, issue #2333; ignored for `--engine curated`). Off by
  default: a PDK driver's *host* assumptions abort the deck before any rule
  runs, and the error the deck itself produces names something else entirely
  — see "Engine" → `"klayout"` → "A driver's host assumptions are not rule
  checking".
- `--min-klayout-version X.Y.Z` — declare the minimum standalone `klayout`
  *application* version the native deck needs (`--engine klayout` only,
  issue #2689; ignored for `--engine curated`). Omitted (the default), no
  version *check* runs -- but the binary is still probed once, softly, to
  record `provenance.klayout_version` (issue #5660). See "Engine" →
  `"klayout"` → "Declaring a minimum application version".
- `--klayout-binary PATH` — run the native deck (and the
  `--min-klayout-version` probe) with this standalone KLayout application
  instead of `klayout` on `PATH` (`--engine klayout`/`both`, issue #4950).
  Precedence: flag, then `$KLT_KLAYOUT_BINARY`, then `klayout` on `PATH`. A
  named but non-runnable binary is an error naming its source, never a
  silent fallback to `PATH`. See "Engine" → `"klayout"` → "Pinning the
  KLayout application".
- `--repeat N` — run the native deck `N` times with `--engine klayout` or
  `--engine both`. Each run starts a fresh `klayout` subprocess. The native
  report gains a `repeat` block with `requested`, `stable`,
  `distinct_marker_sets`, and each run's `violation_count` and
  `marker_set_sha256`. Run 1 supplies the native verdict and findings. A
  cross-check runs the curated deck once and embeds the block at
  `reports.native.repeat`. An unstable set prints one warning to stderr.
  The flag requires an integer from 1 to 50 and is refused for `--engine curated`.
  Request field: `repeat`. See "Engine" → `"klayout"` → "Pinning the KLayout
  application" → "Reproducibility".
- `--negative-control LAYOUT` — run the same deck first against a
  known-bad fixture and require findings (both engines; issues #3076,
  #4320). See "Engine" → `"klayout"` → "Negative control".
- `--negative-control-categories A,B` — rule categories the fixture must
  also produce (requires `--negative-control`).
- `--negative-control-top-var NAME` — the `--deck-var` that holds the top
  cell's name; the fixture run gets the fixture's own top cell in it
  (`--engine klayout` or `both`; requires `--negative-control`). See "Engine"
  → `"klayout"` → "Negative control". Request field:
  `negative_control_top_var`.
- `--expect-rule-categories N` — opt-in coverage assertion (`--engine
  klayout` only, issue #2697; ignored for `--engine curated`). `N` must be a
  positive integer; `0`, negatives and non-integers are rejected before
  `klayout` is launched. See "Engine" → `"klayout"` → "Opt-in rule-category
  assertion".
- `--expect-rule-categories-file PATH` — opt-in **exact-set** coverage
  assertion (`--engine klayout` only, issue #2806; ignored for `--engine
  curated`, like `--expect-rule-categories`, and the file is then not even
  read). Mutually exclusive with `--expect-rule-categories`. `PATH` is a
  UTF-8 manifest naming, one per line, exactly the rule categories the deck
  must declare. An unreadable file, invalid UTF-8, or a manifest with no
  names is rejected before `klayout` is launched. For a deck that declares a
  category only when it fires, a name the clean run did not declare is
  accepted only when a `--negative-control` in the same run fired it (issue
  #8979); a category that fixture fires but the manifest does not name fails
  the run (exit `1`, issue #8982). See "Engine" → `"klayout"` → "Opt-in
  rule-category set assertion".
- `--expect-deck-hash HASH` — opt-in deck-pin assertion (issue #5806): vouch
  for the deck bytes this run uses by passing the exact
  `provenance.deck.content_hash` value to expect (`sha256:<64 hex>`; take it
  from an earlier report). Compared against the run's own recorded hash after
  the run: a mismatch — or a run that recorded no deck hash at all — fails
  with the error envelope (exit `1`) naming the deck, the expected and the
  observed hash, so a deck bump becomes a loud, reviewed event instead of a
  silent re-score of locked expectations. A matching run is unchanged (exit
  code and report bytes; the assertion is not recorded in the report).
  Rejected with `--check`, `--engine both` and the listing modes. Request
  field: `expect_deck_hash`. See "Deck-pin assertion" below.
- `--check` — verify a previously committed `--format json` report instead
  of running a fresh check (issue #1106). The input path is read from the
  report itself unless `<file>` is also given, which overrides it
  (issue #2699) — see "`--check` / `--rerun`" below.
- `--rerun` — full mode for `--check`: actually re-run the DRC deck the
  report names, instead of only re-hashing its inputs. Requires `--check`.
- `--list-rules` — list the curated `--deck`'s registered rules instead of
  running DRC (issue #2768). Reads no layout; mutually exclusive with
  `<file>`, `--check` and `--list-rule-categories`. See "Rule listing and
  selection" below.
- `--list-rule-categories` — list the rule categories a **PDK-native** deck
  declares instead of running DRC (`--engine klayout` only, issue #5444).
  Reads no layout; mutually exclusive with `<file>`, `--check` and
  `--list-rules`. `--format text` prints exactly the names, one per line, so
  it feeds straight into `--expect-rule-categories-file`. See "Rule listing
  and selection" → "`--list-rule-categories`" below.
- `--rules '<id|glob>,...'` — run only the selected curated deck rules
  (issue #2768): exact rule ids and/or case-sensitive shell-style globs,
  comma-separated. **Quote globs** so the shell does not expand them. A
  proper subset is reported as partial and never counts as full DRC
  signoff. See "Rule listing and selection" below.
- `--format` — `text` (default, a human-readable summary) or `json`.

## Request document

`klt drc`'s inputs can be given as argv flags (above, unchanged) **or** as a
single JSON *request document* (issue #1867) — the same convention
[`klt lvs`](lvs.md), [`klt sta`](sta.md), [`klt synthesize`](synthesize.md),
and [`klt place-and-route`](place-and-route.md) already use. A committed
request document makes this stage's inputs reviewable as data and hashable as
a single file: the deck and deck-vars it names are exactly what a
`status: "clean"` verdict covered, so an evidence record can cite the run's
inputs by content hash instead of by quoting a shell line.

```json
{
  "schema": "klt.drc.request/1",
  "file": "design.gds",
  "deck": "sky130",
  "engine": "curated",
  "top": "design"
}
```

A `--engine klayout` run, with the native deck's own script globals:

```json
{
  "schema": "klt.drc.request/1",
  "file": "design.gds",
  "engine": "klayout",
  "deck_file": "decks/vendor.drc",
  "deck_vars": { "metal_top": "6LM", "seal": true },
  "timeout_s": 900
}
```

A switch the deck hard-codes as a constant (sky130A's `sky130A.lydrc` reads
no `$feol`; see "Overriding a deck constant"):

```json
{
  "schema": "klt.drc.request/1",
  "file": "design.gds",
  "engine": "klayout",
  "pdk": "sky130A",
  "deck_defines": { "FEOL": true }
}
```

| Field | Type | Flag it mirrors |
| ----- | ---- | --------------- |
| `schema` | string | — (optional contract identifier; omit it, or set it to `klt.drc.request/1`. A document declaring any *other* value is rejected rather than reinterpreted.) |
| `_comment` | any | — (optional annotation, issue #10096; accepted and ignored — any JSON value, never read, validated or echoed) |
| `file` | string | `<file>` — **required**; the only required field. A relative value resolves against the request document's directory, not the cwd (see [Relative paths](#relative-paths)); a missing file's error names that base directory. Under `--backend batch --engine klayout` it may instead be an `http(s)` URL, used as written (see [Release layout by URL](#release-layout-by-url)). |
| `expect_input_hash` | string | `--expect-input-hash` (`sha256:<64 hex>`). The pin of a `file` URL: required with one, refused without one and on a local run. See [Release layout by URL](#release-layout-by-url). |
| `deck` | string | `--deck` |
| `top` | string | `--top` |
| `engine` | string | `--engine` (`"curated"` or `"klayout"`) |
| `deck_file` | string | `--deck-file`. A leading `$PDK_ROOT/` or `${PDK_ROOT}/` is a token placed as the flag's is — against this request's `pdk_root` when given, else by the host order — and never joined onto the document's directory; the `$VAR`s after the token are expanded first (issue #11043) and what they produce is a path under the selected root, in which `~` is a literal directory name (see [Relative paths](#relative-paths)); any other value is a path resolved like every other field. |
| `deck_vars` | object\<string, string\|number\|bool\> | repeatable `--deck-var NAME=VALUE`. JSON `true`/`3` are rendered as the strings `"true"`/`"3"`, so a deck flag can be written as a natural JSON boolean. A key containing `=` is rejected (the flag encoding cannot represent it). |
| `deck_defines` | object\<string, bool\> | repeatable `--deck-define NAME=VALUE` (`klayout` or `both`; refused under the curated engine). The same object encoding as `deck_vars`; every value must be `true`/`false` (a JSON boolean, or the string), and each name must be a constant the resolved deck assigns exactly once as a lone boolean literal — otherwise a clean error (exit `1`) before anything launches. See "Overriding a deck constant". |
| `timeout_s` | number | `--timeout-s` (`klayout` or `both`). Omitted: the local default `300`, or under `--backend batch` a budget derived from `--batch-timeout-s` (see [Batch backend](#batch-backend)). |
| `allow_deck_errors` | boolean | `--allow-deck-errors` |
| `allow_missing_host_tools` | boolean | `--allow-missing-host-tools` |
| `min_klayout_version` | string | `--min-klayout-version` (dotted decimal, e.g. `"0.30.12"`) |
| `keep_deck_artifacts` | string | `--keep-deck-artifacts DIR` (`klayout` or `both`). A relative directory resolves against the request document’s directory. |
| `omit_deck_output` | boolean | `--omit-deck-output` (`klayout` or `both`). See "Engine" → `"klayout"`. |
| `klayout_binary` | string | `--klayout-binary` (a path, resolved relative to the request document's directory) |
| `repeat` | integer | Number of native deck runs for `klayout` or `both` (1–50). An invalid count is an application error (exit `1`) before either engine runs, as with `--repeat`. |
| `negative_control` | string | `--negative-control` (a path, resolved relative to the request document's directory) |
| `negative_control_categories` | string | `--negative-control-categories` (comma-separated) |
| `negative_control_top_var` | string | `--negative-control-top-var` (a `deck_vars` key; `klayout` or `both`) |
| `expect_rule_categories` | positive integer | `--expect-rule-categories` (booleans, floats, strings, `0` and negatives are rejected) |
| `expect_rule_categories_file` | string | `--expect-rule-categories-file` (a path, resolved relative to the request document's own directory like `deck_file`; mutually exclusive with `expect_rule_categories`. The *names* are not inlined in the request — point at the reviewed manifest.) |
| `expect_deck_hash` | string | `--expect-deck-hash` (`sha256:<64 hex>` — the exact form `provenance.deck.content_hash` emits; anything else is rejected as a clean error before the run). See "Deck-pin assertion". |
| `pdk` | string | `--pdk` |
| `pdk_root` | string | `--pdk-root` |
| `rules` | string \| array\<string\> | `--rules` — one comma-separated string (the argv spelling) or a list of selector strings, each comma-split the same way. Any other type (a number, an object, a list holding a non-string) is rejected; empty and unmatched tokens are rejected exactly as for the flag. Curated engine only. |
| `waivers_file` | string | `--waivers` (issue #3483; a path, resolved relative to the request document's own directory like `deck_file`. The waivers are not inlined — point at the reviewed file.) Curated engine only — see "Waivers". |
| `output` | string | `-o/--output` (issue #4393; a path, resolved relative to the request document's own directory like `deck_file`.) |
| `tile` | string | `--tile` (issue #4226; `"<cols>x<rows>"`, odd counts, e.g. `"3x1"`). Curated engine only — see "Abutment context". |
| `portable_paths` | boolean | `--portable-paths` |
| `max_violations` | integer | `--max-violations` (`curated` or `klayout`) |
| `max_violations_per_rule` | integer | `--max-violations-per-rule` (`curated` or `klayout`; not together with `max_violations`) |

`portable_paths` (issue #8986) and `omit_deck_output` (issue #11117) shape the
report rather than the run. For `portable_paths`, `true` rewrites the returned report's host paths to a committable
form and adds `portable_paths: true`; absent or `false` leaves the report
unchanged. Any value that is not a boolean is an application error (exit `1`).
See "Engine" → `"klayout"` → "Pinning the KLayout application". Under
`--backend batch` the field is a caller-side one: it is not forwarded to the
runner but applied on this host to the collected report, `batch_root`
included (see [Batch backend](#batch-backend)).

An unknown top-level field is an application error (exit `1`), not a silently
ignored one — a typo'd field would otherwise drop an input the caller
believed was applied. The one exception is the annotation key `_comment`
(issue #10096): it is accepted and ignored, so a generated request can carry
its own re-run instruction. Its value may be any JSON value and is never
read, validated or echoed. Nothing else is exempt — `_typo` and `_other` are
unknown fields like any other.

```json
{
  "_comment": "generated by scripts/make_drc.py; re-run: klt drc design.drc-request.json --format json",
  "schema": "klt.drc.request/1",
  "file": "design.gds"
}
```

### Which form is this positional?

`klt drc` predates the request-document convention, so the layout path and the
request document **share one positional slot** and are told apart by *value
shape*, never by position:

| Value | Read as |
| ----- | ------- |
| `-` | a request document on stdin (a layout stream is never read from stdin) |
| starts with `{` | an inline JSON request document |
| an existing file whose first non-whitespace byte is `{` | a request document file |
| anything else | a layout path |

A GDSII stream starts with the binary record header `00 06 00 02` and an
OASIS stream with `%SEMI-OASIS`, so no readable layout can be mistaken for a
request document; and a path that does not exist is still a layout path, so a
mistyped layout path keeps producing its own `file not found` error rather
than a JSON parse error.

### Precedence: mutually exclusive, not "argv wins"

**A request document may not be combined with any of this command's own input
flags** (`--deck`, `--top`, `--engine`, `--deck-file`, `--deck-var`, `--pdk`,
`--pdk-root`, `--timeout-s`, `--allow-deck-errors`,
`--allow-missing-host-tools`, `--rules`, ...). Passing both is a clean
application error
(exit `1`):

```
klt drc: `klt drc` request document is mutually exclusive with this command's
own input flags, but --deck was also given -- move the value(s) into the
request document instead
```

This is deliberate rather than an "argv overrides the document" merge: the
document exists to *be* the stage's inputs, so a flag that silently overrode
a field would make the committed file no longer authoritative and no longer
safe to cite by hash. A flag re-passed at exactly its own default value is
indistinguishable from an omitted one and is accepted (with no effect).

`--format` is unaffected — it shapes output, not the run — and `--check` /
`--rerun` select the separate re-verification mode described below, which
reads its inputs from the committed report and never from a request document.

### Relative paths

Relative paths inside the document (`file`, `deck_file`, `pdk_root`) resolve
against **the document's own directory** for the file form, and against the
current working directory for the `-` (stdin) and inline-JSON forms — there is
no request file to anchor them to in those cases. `~` and `$VAR` are expanded.
This is `klt lvs`'s convention verbatim (both use the same shared helper).

The one exception is a `deck_file` that **starts with** `$PDK_ROOT/` or
`${PDK_ROOT}/` (issue #11018). It is not expanded here and is never joined
onto the document's directory. It is placed when the deck is resolved: against
the request's own `pdk_root` when given — and only that root, so an exported
`$PDK_ROOT` cannot outvote the pin — otherwise by the host order the flag form
uses (`$PDK_ROOT` when set, then the store install of the variant the token's
path names). A committed request can therefore name a PDK-shipped deck the way
the report records it, without one machine's install path, and `--deck-file`
takes the same token. A token that names no file is the usual `deck file not
found: <expanded path>` error (exit `1`), naming the token itself when no root
is available.

Only the token itself is held back from the ordinary rule. The `$VAR`s after
it are expanded like any other request text (issue #11043), so with
`PDK=sky130A` a `deck_file` of
`$PDK_ROOT/$PDK/libs.tech/klayout/tech/drc/sky130A_mr.drc` (either spelling)
names that variant's deck under the selected root. What the variables produce
is read *under* that root, never in place of it: a value that begins with `/`
is joined beneath the root, and a `~` is a literal directory named `~`, never
`$HOME` — only a leading `~` is a home reference, and the token leads. An
unset variable stays as written, for the not-found error to name. The flag
form does not expand them itself: unquoted, the shell already has; single
quoted, `$PDK` reaches `--deck-file` as literal text.

Only a *leading* token gets this treatment at all: `$DECKS/rules.drc` is
expanded like any other `$VAR`, and `decks/$PDK_ROOT/x.drc` is an ordinary
relative path.

This is distinct from the report's `file.path`, which is a repo-relative
envelope (`{"path", "scope"}`) computed from the invocation's repo root, never
from the request document's directory. When a request's relative `file` is
missing, the error names the base directory it was resolved against.

## Rule listing and selection

An agent iterating on one violation class (say, `met1` spacing) does not need
to pay for the whole deck on every edit. Two curated-engine options (issue
#2768) support that loop: list what a deck registers, then run a selected
subset of it.

A third option, `--list-rule-categories` (issue #5444), is the **native**
engine's counterpart to `--list-rules`: it reports what a PDK-native deck
*declares*, so `--expect-rule-categories-file` has a non-circular source.

### `--list-rules`

```
klt drc --deck sky130 --list-rules
klt drc --deck sky130 --list-rules --format json
```

Lists the deck's registered rules **without reading a layout or running any
check**: no `<file>` is taken (argparse rejects combining `--list-rules` with
`<file>` or `--check`, exit `2`), and the only other input flag accepted is
`--deck` (required). Any other input flag — `--rules`, `--top`, `--pdk`, ... —
is a clean error (exit `1`) rather than silently ignored, and so is an unknown
deck. Output is deterministic: rules in deck (registration) order, which is
also the order a `--rules` subset executes in.

```json
{
  "schema_version": 2,
  "mode": "list_rules",
  "deck": "sky130",
  "engine": "curated",
  "nominal_dbu_um": 0.001,
  "rule_count": 168,
  "groups": {
    "check": { "angle": 39, "area": 10, "enclosing": 17, "...": 0 },
    "scope": { "m1": 6, "poly": 3, "...": 0 }
  },
  "rules": [
    {
      "id": "poly.width.1",
      "description": "minimum poly width",
      "check": "width",
      "layer": "66/20",
      "layer_name": "poly.drawing",
      "other_layer": null,
      "other_layer_name": null,
      "derived_layer": null,
      "scope": "poly",
      "threshold_um": 0.15,
      "threshold_max_um": null
    }
  ],
  "provenance": { "deck": { "name": "sky130", "content_hash": "sha256:..." } }
}
```

| Field | Meaning |
| ----- | ------- |
| `mode` | Always `"list_rules"` — this payload is a listing, not a report. |
| `nominal_dbu_um` | The deck's nominal database unit in um; `threshold_dbu = threshold_um / nominal_dbu_um`. |
| `rule_count` | Total registered rules in the deck. |
| `groups.check` / `groups.scope` | Rule counts per check kind and per non-empty `scope` (the existing `DrcRule.scope` metadata `coverage.deck_scope` is built from), sorted by key. |
| `rules[]` | One entry per registered rule: `id`, `description`, `check`, `layer` (`"<layer>/<datatype>"`), `layer_name`, `other_layer`/`other_layer_name` (two-layer checks), `derived_layer` (`{mode, base, intersect_with, sized_by_um}` or `null`; plus `implicit_exclude`, `subtract`, `outside_layers` and the context stages only when set — `outside_layers` lists the layers whose overlapping polygons are dropped whole after `subtract` (one merely sharing an edge is kept), as gf180mcu's 5V/6V `PL.5` does with `SramCore`), `other_derived_layer` (the same shape for a derived second operand, `null` otherwise), `edge_band` (`{context_layers, exclude_layers, band_width_um, inner_threshold_um}`, plus `strict_layers` and `mask_layers` when the spec declares any; present only on a rule that declares `DrcRule.band_spec` — gf180mcu's `nplus.enclosing.comp.1` and `pplus.space.ncomp.1`, whose `threshold_um` is the band's limit and whose interior allows `inner_threshold_um`; see "Well-band split of `nplus.enclosing.comp.1`" and "Butted-diffusion exclusions" in the gf180mcu section below), `butted_edges` (`{side, mask_layers, mask_intersect, metrics}`, present only on a rule that declares `DrcRule.butted_spec` — gf180mcu's `nplus.enclosing.comp.1` and `pplus.enclosing.comp.far.1`), `via_side_overlap` (`{trigger_um}`, plus `marker_enlarge_um` when the spec sets one; present only on a rule that declares `DrcRule.via_side_overlap_spec` — gf180mcu's eight via `*.via_side_overlap.*` rules and the contact's `metal1.via_side_overlap.contact.1`, whose `threshold_um` is the adjacent-side minimum; see `"via_side_overlap"` below), `eol_overlap` (`{narrow_width_um, side_length_um, eol_length_um}`, present only on a rule that declares `DrcRule.eol_overlap_spec` — gf180mcu's `metal1.eol_overlap.contact.1`; see `"eol_overlap"` below), `butted_diffusion` (`{diffusion, implant, other_implant}`, present only on a rule whose `DrcRule.region_spec` is a `ButtedDiffusionSpec` — gf180mcu's two `contact.butted_enclosed.*.1` rules; see `"butted_enclosed"` below), `operand` (`{clip, select, edge_length_um, slot_length_um}`, present only on a rule that declares `DrcRule.region_spec` as an `OperandSpec` — sky130's six clipped-operand resistor rules of issues #11358 and #11397, `select`/`edge_length_um`/`slot_length_um` only when set; see `"operand_enclosed"` below), `scope` (`null` when unset), `threshold_um` / `threshold_max_um` (the rule's distance threshold and optional upper bound in um; `null` for check kinds without a single distance threshold — `area`, `density`, `antenna`, `ongrid`, `angle`, `edge_straddle`, `comp_coverage`, `tap_distance`, `no_overlap` — and `threshold_max_um` is `null` unless the rule has an upper bound). Pin a threshold to a deck via `provenance.deck.content_hash`. |
| `provenance` | The shared block, pinning the deck's content hash; no `input`, since no layout was read. |

A listing **is not a DRC verdict**: it carries no `status`, `violations` or
`coverage`, exits `0` whenever the deck exists, and [`klt signoff`](signoff.md)
refuses it as an unrecognised envelope.

### `--list-rule-categories`

```
klt drc --engine klayout --deck-file sky130A.lydrc --list-rule-categories
klt drc --engine klayout --pdk gf180mcuD --deck-var tables=main \
    --list-rule-categories --format json
```

The native-engine counterpart of `--list-rules`: the rule categories a
PDK-native deck **declares** under a given `--deck-var` set, as the exact
names `--expect-rule-categories-file` wants.

**How the set is derived.** klt runs the real deck, with your `--deck-var`
set, against a *tool-generated empty layout* — a single-cell stream with no
geometry at all. KLayout's DRC DSL opens a report `<category>` the moment a
rule calls `.output(...)`, whether or not the layer holds shapes, so the
resulting report names every category whose *declaration* does not depend on
measured geometry. The `%include` closure, the `-rd` switch gates and
loop-generated names (`"M#{n}.a"`, `"Pin.f_#{met}"`, ...) are all resolved by
KLayout itself, not by a re-implementation of the deck language inside klt.

**This is not the circular derivation ["Where the expected names must come
from"](#where-the-expected-names-must-come-from) warns about.** The empty
layout is generated by klt and carries nothing from the layout you are
signing off, so the set is independent of it; the assertion then still fails
closed on your real layout, naming every `missing`/`unexpected` category.

Reads no layout of yours and reaches no verdict: `<file>`, `--check` and
`--list-rules` are rejected by argparse (exit `2`), and the only other flags
accepted are the native-deck selectors and run knobs — `--deck`,
`--deck-file`, `--pdk`, `--pdk-root`, `--deck-var`, `--deck-define`,
`--timeout-s`, `--klayout-binary`, `--min-klayout-version`,
`--allow-missing-host-tools`.
Anything else (`--top`, `--rules`, `--waivers`, `--tile`, `-o`, either
`--expect-rule-categories*` flag, ...) is a clean error (exit `1`) rather
than silently ignored. `--pdk`/`--pdk-root` resolve the deck — and any
family-defaulted deck vars — exactly as they do for a run. A `--deck-define`
is honoured the way a run honours it: the derived deck is what gets listed,
`deck_file` and `provenance.deck.content_hash` stay the installed deck's, and
`provenance.deck.defines` records the override (the text form prints
`deck defines (derived deck launched): FEOL=true` on stderr), so a manifest
for an overridden section is derived under the same override a run uses.

**`--format text` is the manifest.** stdout is *only* the names, one per
line; the count, the limitations and any deck-globals warning go to stderr.
So this is a complete round trip:

```
klt drc --engine klayout --deck-file D.lydrc --deck-var feol=true \
    --list-rule-categories > D.categories.txt
klt drc design.gds --engine klayout --deck-file D.lydrc --deck-var feol=true \
    --expect-rule-categories-file D.categories.txt
```

```json
{
  "schema_version": 3,
  "mode": "list_rule_categories",
  "engine": "klayout",
  "deck_file": "D.lydrc",
  "deck_vars": { "feol": "true" },
  "basis": "empty_layout_run",
  "rule_category_count": 3,
  "rule_categories": ["M1.a", "M2.a", "diff.1"],
  "limitations": [
    { "category": "geometry_dependent_declarations", "text": "..." },
    { "category": "deck_var_dependent", "text": "..." },
    { "category": "deck_revision_scoped", "text": "..." }
  ],
  "provenance": { "deck": { "name": "D.lydrc", "content_hash": "sha256:..." } }
}
```

| Field | Meaning |
| ----- | ------- |
| `mode` | Always `"list_rule_categories"` — a listing, not a report. |
| `deck_file` / `deck_vars` | The resolved deck and the **effective** `-rd` globals it ran under (including any defaulted by `--pdk` family resolution, or by the sky130A `--deck-var feol=true` opt-in of issue #9294). With `--deck-define`, `deck_file` is still the installed deck and the override is under `provenance.deck.defines` (issue #11721). The listing is valid only for this deck, this global set and these overrides. |
| `basis` | Always `"empty_layout_run"` — a stable token naming the derivation, so a consumer need not parse `limitations` to tell it from a future one. |
| `rule_category_count` / `rule_categories` | The sorted, deduplicated names. Never empty: see "fails closed" below. |
| `limitations[]` | `{category, text}` entries stating what the listing does **not** establish. Fixed per release, never derived from the deck, so it is always present. |
| `warnings[]` | Present only when the deck reads caller-supplied `-rd` globals and no `--deck-var` supplied any of them (issue #3816) — the one way this listing is silently wrong in the same direction a run is. |
| `provenance` | The shared block, pinning the deck's content hash (and `deck.tree` for a multi-file deck); no `input`, since no layout of yours was read. |

**What it does not establish** (also carried in every payload's
`limitations`):

- **Geometry-dependent declarations are absent.** A deck that declares a
  category only inside a branch taken on a measured quantity (`if layer.area
  > ...`, "only when an optional marker layer is present") never reaches that
  `.output(...)` on an empty layout, so the listing omits it. Verified
  empirically for this issue (KLayout 0.30.12, 2026-11-13) against a deck
  whose `*.dens` categories sat behind `if lay.area > 100.0`: absent from the
  listing, while a `-rd`-gated rule, a `# %include`d file and loop-generated
  names all listed correctly. The assertion still fails closed on such a
  category — it is named as `unexpected` on the layout that exercises it.
- **Switch-set dependence.** The listing is valid only for the `--deck-var`
  set in `deck_vars` and any `--deck-define` override in
  `provenance.deck.defines`, exactly as the assertion is.
- **Deck revision.** A listing is only valid for the deck revision it was
  made from; `provenance.deck.content_hash` is what pins that. (The hash
  currently covers the deck's own bytes, not its `%include` closure — see
  issue #5443.)

**It fails closed.** Exit `1` with an error envelope and *nothing* on stdout
when the deck errors, crashes or times out against the empty layout, and when
the report declares no category at all (every rule gated behind an unset
`--deck-var`, or a deck that only creates categories when a violation
exists). A partial report's shorter list is never printed — that would be
exactly the silently-wrong manifest this mode exists to prevent. Not every
PDK-native deck necessarily runs to completion on an empty layout; when one
does not, the error says so rather than guessing.

A listing **is not a DRC verdict**: it carries no `status`, `violations` or
`coverage`, and [`klt signoff`](signoff.md) refuses it as an unrecognised
envelope, exactly like a `--list-rules` listing.

### `--rules`

```
klt drc design.gds --deck sky130 --rules 'met1.*'
klt drc design.gds --deck sky130 --rules 'met1.space.1, via.*' --format json
```

- Tokens are comma-separated. Surrounding whitespace is trimmed.
- A token that is an exact registered id selects that rule; otherwise it is a
  **case-sensitive shell-style glob** (`*`, `?`, `[...]`, Python
  `fnmatch.fnmatchcase`) over ids. Always **quote** a glob — unquoted, the
  shell may expand `met1.*` against file names before `klt` sees it.
- Overlapping tokens are deduplicated, and the selected rules execute in deck
  order, never selector order.
- **Validated before any geometry is read.** An empty token (`'met1.*,'`,
  `' , '`) or a token matching no rule is a clean error (exit `1`) naming the
  offending token — a typo never silently shrinks the run:

  ```
  klt drc: --rules has an empty rule selector in 'met1.*,' -- pass comma-separated rule ids or quoted globs, e.g. --rules 'met1.*,via.width.1'
  klt drc: --rules selector(s) matched no rule in this deck: glob 'mett1.*' -- ids and globs are case-sensitive; see `klt drc --deck <name> --list-rules` for the registered ids
  ```

- **Unselected rules are not executed** — they are never dispatched, not run
  and filtered afterwards, which is the whole point of the flag.
- Omitting `--rules` keeps today's full-deck behaviour exactly (and the report
  carries no `rule_selection` key). Selecting every id is equivalent to a full
  run: `omitted` is empty and the status is whatever the full run's would be.

Unsupported combinations, each a clean error (exit `1`):

| Combination | Why |
| ----------- | --- |
| `--rules` or `--list-rules` with `--engine klayout` | A PDK-native runset does not share the curated rule registry; native rule-category discovery and assertions are separate work (#2806). |
| `--rules` with `--check` | `--check --rerun` replays the committed report's own recorded selection (below); a second argv selection would be ambiguous. |
| `--rules` with `--list-rules` | A listing always enumerates the whole deck. |
| `--rules` with a request document | Same mutual-exclusion rule as every other input flag — put `rules` in the document instead. |

#### What a subset reports

A `--rules` run adds one top-level block, `rule_selection`, relative to the
**full registered deck**:

```json
"rule_selection": {
  "selectors": ["met1.*"],
  "selected": ["met1.width.1", "met1.space.1", "met1.enclosing.mcon.1", "..."],
  "omitted": ["poly.width.1", "diff.width.1", "..."],
  "deck_rule_count": 168,
  "subset": true
}
```

`selectors` are the trimmed tokens as given; `selected`/`omitted` partition
the deck, both in deck order; `subset` is `true` exactly when `omitted` is
non-empty.

Every omitted rule is also a common-coverage `coverage.skipped` record with
reason **`not_selected`** — a skipped *request*, never `inapplicable`, even
when the omitted rule's layers are absent from the stream (the full deck is
what a DRC verdict is about). That reason code is what keeps a deliberate
omission distinguishable from a naturally inapplicable rule
(`no_applicable_geometry`) or an absent-layer skip (`absent_input_layer`).
Omitted rules are **not** added to the legacy `coverage.rules_skipped` /
`rules_checked` lists, which keep their meaning for the rules that were
dispatched. Deck-static fields (`coverage.deck_layers`, `layers_checked`,
`layers_in_stream_without_rules`, `deck_scope`) and `provenance.deck` still
describe the full deck. Inapplicable-rule semantics among the *selected*
rules are unchanged.

`status` and the exit code come from the common rollup table (see
"Coverage" and [`../coverage-contract.md`](../coverage-contract.md)), so a
proper subset is partial:

| Subset outcome | `status` | Exit |
| -------------- | -------- | ---- |
| a selected rule found violations | `violations` | `3` |
| every selected rule was skipped/inapplicable (zero checked work) | `not_checked` | `4` |
| selected rules ran clean, some rules omitted | `clean_partial` | `0` |
| every rule selected and clean | `clean` | `0` |

`clean_partial` is a real exit-`0` result, but **never** the verb's
unconditional `clean`: `klt signoff` does not count it as full DRC credit,
in either envelope aggregation or numbered-citation grading — see
[`signoff.md`](signoff.md), "A `--rules` subset is never full DRC credit".
Before signoff, re-run without `--rules`.

The text form adds one line, e.g.
`rule selection: 10 of 168 rules (158 omitted; partial run) -- selectors: met1.*`,
and does not list `not_selected` rules one per line under "skipped requested
rules".

#### Request documents and `--check`

The request-document field `rules` takes either spelling:

```json
{ "file": "design.gds", "deck": "sky130", "rules": ["met1.*", "via.width.1"] }
```

`--check <report>` (cheap mode) is unchanged — it re-hashes the input and
deck. `--check <report> --rerun` replays a subset report's recorded
`rule_selection.selectors` against the current deck, so a deck change that
alters what a glob matches surfaces as drift; a report with no
`rule_selection` (every report written before this flag) keeps its full-deck
interpretation. A present but malformed `rule_selection` is a clean error
rather than a silent full-deck rerun.

## Deck-pin assertion (`--expect-deck-hash`)

Every `klt drc`/`klt lvs` report records which deck bytes it ran under
(`provenance.deck.content_hash`), but nothing forced a runner to *assert* it —
so a toolchain pin bump that changed deck bytes re-scored every locked
expectation silently, with no field anywhere failing. `--expect-deck-hash`
(issue #5806) closes that gap: the caller vouches for the hash, and the run
fails loudly when it drifts.

```bash
# 1. take the hash from the accepted run's report
klt drc layout.gds --deck sky130 --format json \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["provenance"]["deck"]["content_hash"])'
#    sha256:ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad

# 2. assert it on every later run of the same locked expectation
klt drc layout.gds --deck sky130 \
  --expect-deck-hash sha256:ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad \
  --format json
```

Rules:

- The value must be exactly what `provenance.deck.content_hash` emits —
  `sha256:` plus 64 lowercase hex digits. Anything else (a bare digest, another
  algorithm's hash) is a usage error (exit `2`) before any deck runs, naming
  the form.
- The comparison happens **after** the run, against the run's own recorded
  hash, before anything is written or emitted. A **mismatch** is the error
  envelope (exit `1`), naming the deck, both hashes, and
  `klt deck resolve --content-hash <observed>` to identify the revision that
  moved — a deck change becomes a one-reviewed-change event. A
  `--backend batch` run also checks the pin on the runner before DRC starts,
  whichever the engine (see "Batch backend" → "Deck pin and provenance").
- `--print-deck-hash` answers the same question a run would, without running:
  it prints `klt deck hash`'s payload (`deck`, `content_hash`, `released`) for
  the deck the request resolves — for `--engine klayout`, the PDK-native
  script the `--pdk`/`--deck`/`--deck-file`/`--deck-var` set selects on this
  host, which `klt deck hash` cannot name. The positional is the request
  exactly as a run takes it (a document, or a layout plus flags); every
  other field is ignored and the layout is not read. Not with `--check`,
  `--rerun`, the listing modes or `--engine both`. It is how the batch
  runner's own resolution is asked for a pin (issue #11421). A
  `--deck-define` override leaves the hash the installed deck's — the pin
  names the deck, not the scratch copy a run launches — and is validated
  here, so an override the runner cannot honour fails in seconds
  (issue #11721).
- An assertion against a run that recorded **no deck hash** never passes
  silently: it is the same error envelope, because an expectation that cannot
  be checked must fail loudly, not vacuously.
- A **matching** run is byte-identical to a run without the flag: no exit-code
  change, no report field, no `schema_version` bump. The assertion is an
  input, not a recorded result.
- Not combinable with `--check` (which re-verifies the committed report's own
  recorded hash — a different use), `--engine both` (the cross-check compares
  each engine's whole-deck report unchanged) or the listing modes. Request
  field: `expect_deck_hash`.

Pin the hash, not a deck version: the hash is the identity (see
`docs/json-contract.md`).

## Batch backend

`--backend batch` runs one layout's DRC on the batch runner (issue #8360)
through the same S3 job contract and transport as
[`klt extract --backend batch`](extract.md#batch-backend) and `klt sim
--backend batch`: the same `KLT_BATCH_PROVISION_SCRIPT` /
`KLT_BATCH_JOB_BUCKET` / `KLT_BATCH_REGION` / `KLT_BATCH_PROFILE` /
`batch-fleet.env` resolution and the same runner-version preflight.

```bash
klt drc layout/top.gds --deck sky130 --pdk sky130A --format json \
    --backend batch --expect-deck-hash sha256:<the local run's hash>
```

- **Host default.** `--backend` > `$KLT_DRC_BACKEND` > `local`. A dedicated
  variable, not `$KLT_SIM_BACKEND`. `--backend local`, or no backend set, is
  byte-identical to a run before this flag existed.
- **One layout per job.** A sweep over many layouts is still one invocation
  per layout. `--check`, `--rerun`, `--list-rules` and
  `--list-rule-categories` run on this host; with an explicit
  `--backend batch` they are refused (exit `1`).
- **What is uploaded.** The git-tracked files under the layout's checkout
  (for a [layout URL](#release-layout-by-url), which has none, see there;
  narrow with `--batch-root` / `--batch-include` / `--batch-exclude`, as for
  `klt extract`; capped at 64 MiB uncompressed) plus a generated
  `request.json`: the run's own [request document](#request-document), field
  for field, executed on the runner as `klt drc request.json` with
  `KLT_DRC_BACKEND=local` (no recursion). Both forms are forwarded: argv flags
  become request fields. The layout and any `deck_file`, `waivers_file`,
  `negative_control` or `expect_rule_categories_file` must be tracked files
  under the root — so a `$PDK_ROOT/` token is refused like any other path
  outside the tree: it names a file of an install, not of the upload, and the
  token's [local placement](#relative-paths) does not apply here. `--pdk` is
  required (it selects the runner image and its PDK).
- **Refused before any S3 write.** `pdk_root`, `klayout_binary` and
  `keep_deck_artifacts` name host paths the runner cannot see or return; each
  is refused naming the field. The runner resolves its own PDK and KLayout.
- **What comes back.** The runner's report becomes this run's report, with
  runner scratch paths rewritten to your checkout and `environment.remote`
  added (`job_id`, `state`, instance, `timeout_s`, `capacity_wait_s`,
  `job_ceiling`, `stderr_tail`). The exit code is recomputed from the
  report: `0` / `3` / `4` mean what they mean locally. `-o` writes the
  collected report on this host.
- **`--omit-deck-output` is applied on this host too.** The field is not
  forwarded to the runner; `deck_output` is dropped from the collected report
  here.
- **`--portable-paths` is applied on this host, not by the runner** (issue
  #9007). The field never reaches the runner's `request.json`: the extracted
  tree there has no repository, so a rewrite on the runner could only
  collapse a `--deck-file` deck to its basename and could not see your own
  `environment.remote.batch_root`. Instead the collected report is rewritten
  here, by the same rewrite as a local `--portable-paths` run, once its
  runner paths are re-rooted under your checkout. It therefore carries the
  forms a local run writes -- `environment.remote.batch_root` the
  `{path, scope}` envelope (`{"path": ".", "scope": "repo"}` for the uploaded
  checkout), `environment.klayout_binary` the basename, an in-checkout
  `--deck-file` repo-relative (`decks/rules.drc`) -- and
  `klt env-provenance lint-envelope` exits `0` on it with an empty
  allow-list. `file` stays `{"path": null, "scope": "external"}`, as on every
  batch report. Without the field nothing changes: the report is the
  runner's as collected, `batch_root` still an absolute host path the lint
  reports.
- **Deck pin and provenance.** `--expect-deck-hash` is checked on the
  runner **before** `klt drc` starts, on either engine (issues #11120,
  #11421): the job command asks the runner's own klt for the deck's hash and,
  on a mismatch, stops with a `deck-hash assertion failed` error naming the
  job id, the expected hash and the runner's. Curated: `klt deck hash` runs
  before the tree is unpacked. `klayout`: `klt drc request.json
  --print-deck-hash` runs from the unpacked tree, so the hash is of the very
  deck the run would resolve — a `--deck-file` of the upload, or the
  PDK-native script the `--pdk`/`--deck-var` set selects there. A runner
  whose klt predates `--print-deck-hash` cannot answer, so that check skips
  itself. No rule runs in any of these cases, but an instance is still
  launched: the runner's deck is only known once the job is on it, and
  nothing checks it at submit time. The pin also travels in the request, so
  the runner asserts it again against the deck it actually ran; that post-run
  check is the only one with `--engine klayout` on a runner that could not
  answer, and it always fails closed. `--engine both` takes no pin. Either
  way a mismatch is the job's failure, never a clean report.
  `provenance.klayout_version`, `provenance.pdk` and `provenance.deck` are
  the runner's own. Pin the deck hash on every batch run whose verdict you
  compare against a local one.
- **Fields the runner's klt must be new enough for** (issue #11421). The
  runner executes `request.json` with its *own* klt, and the runner-version
  gate compares major.minor only — so a field whose meaning klt introduced in
  a later patch release would be read another way on an older runner in the
  same minor, silently unless a pin happens to catch it. The first such
  field is sky130A's `--deck-var feol=true` (issue #9294): klt 0.10.1 and
  newer select `sky130A_mr.drc`; klt 0.10.0 has no such selection and runs
  `sky130A.lydrc`, whose FEOL section never runs. A request using it, with
  `--engine klayout` or `both`, is therefore refused before `klayout` starts,
  naming the field, the runner's version and the required one, with
  `error.code: batch_runner_feature_unsupported`:

  - **before launch**, when the image pointer publishes the runner's klt
    version: exit `1`, nothing written to S3, no instance launched;
  - **on the runner, before the tree is unpacked**, when the published
    version could not be read at submit: the job command compares the
    runner's own `klt --version`, writes the error to the job's report and
    exits `1` before `klt drc` starts. A runner whose version cannot be read
    at all is refused there too, by the runner-version preflight.

  Both checks treat a prerelease of 0.10.1 (such as `0.10.1.dev12`) as
  below the floor.
  A runner at 0.10.1 or newer runs the request as before. Requests that do
  not use the opt-in — `feol` unset, `0` or `false`, another PDK variant, an
  explicit `deck_file`, or the curated engine — are not touched: their job
  command is byte-identical. Each such field's floor is declared beside the
  selection it governs (`OPT_IN_SIBLING_DECKS` in
  `src/klayout_tools/pdk_native_drc.py`).
- **`deck_defines` under batch** (issue #11721). The overrides travel in
  `request.json` as the flag's own field, and the runner's `klt drc` derives
  the deck from the runner's own install exactly as a local run would; the
  collected report carries the usual `provenance.deck.defines`. No floor is
  declared for it: a runner whose klt predates the field does not read it
  another way, it rejects the request as an unknown field (exit `1`, the job
  fails, `error.details` carries the runner's message) — never a run without
  the override. The runner-side deck pin (`--print-deck-hash`) names the
  installed deck and validates the override, so one the runner cannot honour
  fails in seconds rather than after the whole run.
- **Capacity wait.** `--wait-for-capacity SECONDS`, or the request
  document's `batch.capacity_wait_s` (the flag wins), waits through a
  `batch_no_capacity` / `batch_concurrency_cap` launch refusal exactly as
  `klt sim` does, using the same launch loop. `batch` is accepted only on
  the batch path; a local run refuses it as an unknown field, and
  batch-only flags given to a local run are refused.
- **Timeout and ceiling.** `--batch-timeout-s` (default 3000 s) bounds the
  runner's `klt drc`; the job's `timeout_seconds` is that plus the batch
  overhead (120 s). The fleet kills a job still running at its whole-job
  ceiling, `max_job_seconds`: 3600 s by default, so the largest admissible
  runner timeout with those defaults is 3480 s. The effective limit follows
  the fleet's configuration (`$KLT_BATCH_MAX_JOB_SECONDS` / the fleet env),
  not this repo. A bound above the resolved ceiling is refused before any S3
  write: exit `1` with `error.code: batch_job_ceiling_exceeded`, naming the
  ceiling, its source and the largest admissible `--batch-timeout-s`. A bound
  equal to the ceiling is submitted, and the report's `job_ceiling.check`
  reads `enforce`. `klt extract` and `klt sim` keep warning by default.
- **The deck budget under batch** (issue #11420). `--timeout-s` / request
  field `timeout_s` is the `klayout` subprocess budget on the runner exactly
  as locally, and a stated value -- `300` included -- reaches the runner
  unchanged. *Unstated*, under `--engine klayout` or `both`, it is not the
  local 300 s default: the client derives it as 90% of `--batch-timeout-s`
  (2700 s with the default) and puts that in the runner's `request.json`,
  so a large layout is no longer cut off five minutes in -- after the
  capacity wait and the Spot boot -- with advice naming a flag the
  request-document form refuses. The remainder is the runner's own `klt drc`
  work around the deck, so a slow deck meets its own actionable timeout
  (`klayout did not complete within ...s`, naming `--timeout-s` and
  `timeout_s`) before the job's `timeout` kills it. The derived budget bounds
  *each* subprocess: `--repeat`, `--negative-control` and `engine: both` run
  several, `--batch-timeout-s` still bounds them together, and a deck that
  needs more than the derived budget -- or several that do -- should state
  `timeout_s` explicitly, as before. The curated engine ignores the field:
  unstated it is not sent, stated it is forwarded and ignored -- never a
  refusal.
- **A stopped run keeps what it finished** (issue #9786). A curated run
  that is killed part-way -- `--batch-timeout-s` expiring, or the fleet
  stopping the job -- still fails exactly as above, and additionally writes
  the findings of every rule that completed to a partial artifact; see
  [Partial results after a timeout](#partial-results-after-a-timeout).
- **No fallback, ever.** Every batch failure is exit `1` with a `batch_*`
  `error.code` where the transport assigns one, or the runner's own error,
  and names the job id (`error.job_id`); DRC is never run on this host
  instead.

### Release layout by URL

A layout above the 64 MiB source-tree cap cannot be uploaded: narrowing
`--batch-root` or the globs does not help when the layout is the large file.
Give the layout as a URL with the SHA-256 of its bytes instead (issue #12363),
and the runner fetches it itself:

```bash
klt drc https://github.com/<org>/<repo>/releases/download/<tag>/top.gds.gz \
    --expect-input-hash sha256:<64 hex, e.g. from `sha256sum top.gds.gz`> \
    --backend batch --engine klayout --pdk sky130A \
    --deck-file decks/signoff.drc --max-violations 0 \
    --wait-for-capacity 600 --format json -o drc.json
```

The request-document form sets `file` to the URL and `expect_input_hash` to
the digest. No local copy of the layout or Git entry for it is needed.

- **Supported references.** `http://` or `https://` URLs that download without
  credentials (redirects are followed, as release downloads need). The URL
  must be percent-encoded and carry no user info, query or fragment: it is
  written into the job and the report, so it must not hold a token. That rules
  out pre-signed URLs and private-repository assets. Only `--engine klayout`
  takes a URL, only under `--backend batch`.
- **The pin is required** (`sha256:` plus 64 lower-case hex digits) and covers
  the exact bytes served -- for a compressed layout, the gzip file, not what it
  inflates to. A missing or malformed pin is refused before anything is
  uploaded; so is a pin given with a layout path.
- **On the runner.** After the deck pin check, if any, the job fetches the URL
  with `curl` into `.klt-release-input/` in its scratch directory, hashes the
  file and starts `klt drc` on it only when the digest matches. Deck options
  and verdict exit codes are unchanged. The runner's klt needs no support for
  the feature: its `request.json` names an ordinary file.
- **Failures** are exit `1`, name the job id and leave DRC unrun:
  `batch_input_fetch_failed` (with `curl`'s exit status and the HTTP status)
  or `batch_input_digest_mismatch` (with the expected and fetched digests). An
  instance is still launched, since only the runner reads the URL.
- **Time.** The fetch spends from `--batch-timeout-s`: `klt drc` gets what is
  left of it.
- **The source tree** holds the other tracked inputs, under the same 64 MiB
  cap. With no layout to anchor it, the default root is the checkout of
  `deck_file`, else of the current directory; `--batch-root`,
  `--batch-include` and `--batch-exclude` apply as usual. A tracked copy of
  the layout inside the selected files is still uploaded and counted.
- **Report provenance.** `environment.remote.release_input` records
  `{"url": ..., "content_hash": "sha256:..."}`, and
  `provenance.input.content_hash` is the runner's own hash of the file it ran
  -- the client fails the run if the two differ. `file` is
  `{"path": null, "scope": "external"}`, as on every batch report, so
  `klt drc --check drc.json <local copy>` needs the downloaded layout named.

### Partial results after a timeout

The curated engine builds its report only after the whole rule loop, so on a
large layout a run stopped mid-way used to leave an empty `report.json` and
lose every finished rule. On the runner, `klt drc` now appends one durable
record per rule (flushed and `fsync`-ed) to `drc-checkpoint.ndjson` in the
job's `outputs/`, so a kill at any instant loses at most the rule in flight.
The batch job command exports its path as `KLT_DRC_CHECKPOINT`; a local run
never sets it, and its report and stdout are byte-identical with or without
the variable.

When the job fails and at least one rule had completed, the collected
checkpoint becomes a `klt.drc.partial/1` artifact:

- **Where.** Beside `-o`/`--output` as `<stem>.partial.json` (`-o r.json` →
  `r.partial.json`), else `klt-<job id>.partial.json` in the temp directory.
- **How it is exposed.** The error is the one the job always raised -- same
  message, `error.code` and exit `1` -- with a line naming the file appended
  to `error.message`, and, in the JSON envelope, `error.partial_report` (the
  path) and `error.partial_rules` (`completed`, `skipped`, `pending` counts
  and the `interrupted` rule id). A stopped run reports `batch_job_timeout`
  (`remote_state: timeout`, `remote_exit_code: 124`) whichever timer ended
  it: the fleet harness files the runner's exit 124 under its own `timeout`
  state. `error.partial_report_error` says why no artifact exists when one
  was recovered but could not be written, or when a stopped run's runner
  image predates the checkpoint (below).
- **No rule finished yet** (the first rule is the slow one), or the engine is
  not `curated` (`klayout` and `both` write no checkpoint): nothing is
  recovered and the error is the plain timeout.
- **The runner image predates the checkpoint.** The *runner* writes it, so a
  batch image whose klt is older than 0.10.2 leaves none whatever the
  client's version (the runner-version gate compares major.minor only; the
  fleet's sim image was pinned at 0.10.0 on 2026-12-21). The error keeps the
  timeout and appends `no partial results: the batch runner (klt <version>)
  predates the per-rule checkpoint (klt 0.10.2); update the runner image`,
  with the same text in `error.partial_report_error`.

| Field | Meaning |
|-------|---------|
| `schema`, `schema_version`, `status` | `"klt.drc.partial/1"`, `1`, always `"partial"` -- never a verdict; there is no exit code to derive from it. |
| `job_id`, `request` | The batch job, and the request that ran (caller-side `output` / `portable_paths` dropped): the layout, deck, `top`, `rules`, ... |
| `deck`, `deck_content_hash` | The deck the runner ran and its content hash (the report's `provenance.deck.content_hash`). |
| `top`, `tile` | The run's scope, as in the report. |
| `rules.completed` | Rules checked against geometry, in deck order. |
| `rules.skipped` | Rules evaluated but inapplicable (an input layer absent): the report's `coverage.rules_skipped`. Separate from `completed`. |
| `rules.pending` | Rules not finished, in deck order. The rule the kill landed in is the first, and is also named `rules.interrupted` (`null` when the kill fell between rules). |
| `rules.not_selected` | Rules a `--rules` selection left out; they are never pending. |
| `violations`, `violation_count`, `rule_counts` | The completed rules' findings, in the report's own shape and order, **before** waivers and `--max-violations`/`--max-violations-per-rule` (none is applied to a partial). Under `--tile` they are already restricted to the centre instance. |
| `continuation.rules` | The pending rule ids: pass them to `--rules`. |

To finish the run, rerun the same layout, top and deck with only the pending
rules. Rule ids are exact `--rules` selectors, and the continuation runs the
pending rules only -- no completed rule is evaluated again:

```bash
klt drc layout/top.gds --deck gf180mcu --pdk gf180mcuD --top top --format json \
    --backend batch --batch-timeout-s 3000 -o rest.json \
    --rules "$(jq -r '.continuation.rules | join(",")' r.partial.json)"
```

The completed and continued runs together account for the same rule outcomes
as one uninterrupted run: `rules.completed` + the continuation's
`coverage.rules_checked`, `rules.skipped` + its `coverage.rules_skipped`, and
the findings of both. The continuation's own report is a `--rules` subset, so
it rolls up `clean_partial` rather than `clean` even when it finds nothing;
the combined verdict is yours to draw from the two. A rule that dominates the
runtime stays pending until it fits `--batch-timeout-s` (the
`drc: rule <id> took <n>s` lines in the error's `remote_stderr_tail` show
which rules were slow).

The artifact is rebuilt from the job's collected `outputs/`, nothing else. The
runner's own `timeout` ends the job with a non-zero exit, and the fleet
harness uploads `outputs/` on every exit path through its exit trap -- after
the runner's `timeout` and after the harness's own cap alike
(`batch-fleet-harness.sh`, read 2026-12-21; two live jobs that day returned
`report.json` and `stderr.log` from each stop). A job that uploaded nothing
has nothing to recover and reports the plain error.

## Engine

### `"curated"` (default)

`klt drc` runs fully headless via the pip `klayout` package's native
`klayout.db.Region` check primitives (`width_check`, `space_check`,
`separation_check`, `enclosing_check`, `enclosed_check`, `notch_check`,
`overlap_check`, `isolated_check`) — the same C++ polygon-processing engine
that backs KLayout's higher-level DRC-DSL scripts, invoked directly instead of through
the script runner. By default there is **no dependency on the standalone
`klayout` application binary or its `.drc`/`.lydrc` script runner** — only
`pip install klayout` (already this repo's sole runtime dependency), so the
command runs anywhere that already runs in CI.

A "deck" is our own declarative rule table (`DrcRule`: rule id, layer,
check kind, threshold, optional second layer) that drives those check
primitives — not the official sky130 `.lydrc` script executed verbatim.

#### Cost on dense `li1` (issue #8312, measured 2026-11-30)

Measurements on one pinned layout, one low-priority worker thread, KLayout
0.30.13, `klt` at `a2193e75f9d0`:
`librelane-ci-designs` @ `eef8e18b03c4d5fadbaa48a6a72c2b9aee7e5372`,
`caravel_upw/macros/user_proj_example.gds` (SHA-256 starts `0965cfe3c5e6`;
53,229 top-level placements, 129,784 `li1` shapes, 0 violations for both
rules below). The corpus is fetched by `scripts/fetch-librelane-corpora.sh`
into a gitignored cache; none of it is committed.

| Step (seconds) | `li1.space.1` | `li1.enclosing.licon1.1` |
| --- | ---: | ---: |
| Merge `li1` | 0.42 | 0.43 |
| Merge `licon1` | n/a | 0.75 |
| KLayout edge-pair check (`space_check` / `enclosing_check`) | 28.54 | 18.12 |
| Escape pass (`licon1 - li1`) | n/a | 0.61 |
| Whole rule | 28.97 | 19.96 |

On this macro the flat edge-pair primitives account for 46.66 s of the
48.93 s combined; merging and the containment subtraction are each under a
second. (A full-deck run on a loaded host, load about 13, took 50.6 s and
39.3 s for these two rules; those are upper bounds.) These figures describe
this macro on this date. They are not a per-shape cost model and do not rule
out other optimizations.

**A hierarchical region build is not a safe speed-up for spacing.** Building
both regions from one shared single-threaded `DeepShapeStore` brought the two
rules to 5.16 s and 5.51 s with identical results on the macro, but it changes
`li1.space.1` results on legal hierarchical inputs. An 824-byte layout (0.001
um DBU, four shape definitions on GDS 67/20, with rotated, mirrored and
arrayed instances) reports **7** spacing violations through the flat path and
**9** through the hierarchical one; across 40 generated mixed-hierarchy
layouts, 39 gave different spacing edge-pair counts. The curated engine
therefore keeps the flat `merged()` + `space_check` path. The enclosure
primitive and escape-geometry union agreed across the same 40 layouts, but
full public enclosure equivalence was not established, so no enclosure-only
change is shipped either.

These measurements cover two rules in the curated SKY130 deck. See
"Coverage" below for what that means for rule fidelity.

#### Hierarchical spacing experiment (issue #11248)

The curated engine flattens each top cell for `poly.space.1`, `li1.space.1`
and `met1.space.1`. An experimental `DeepShapeStore` path sped up those
checks on a large macro and missed real `li1.space.1` violations on
transformed instances. The false negatives rule out shipping that mode.

On KLayout 0.30.14, the following script writes two counterexamples. Both
place two 200 × 200 DBU squares on `li1` (GDS 67/20) in a child cell, with a
1 nm database unit. At 11× magnification, the 15 DBU gap becomes **165 nm**
in `TOP`, below the rule's 170 nm minimum. The second case starts with a
170 DBU gap and produces a spacing violation after a 45° placement is
resolved on the integer grid.

```python
import klayout.db as kdb

for name, gap, magnification, angle in (
    ("scaled", 15, 11, 0),
    ("rotated", 170, 1, 45),
):
    layout = kdb.Layout()
    layout.dbu = 0.001
    li1 = layout.layer(67, 20)
    pair = layout.create_cell("PAIR")
    pair.shapes(li1).insert(kdb.Box(0, 0, 200, 200))
    pair.shapes(li1).insert(kdb.Box(200 + gap, 0, 400 + gap, 200))
    top = layout.create_cell("TOP")
    transform = kdb.ICplxTrans(magnification, angle, False, 0, 0)
    top.insert(kdb.CellInstArray(pair.cell_index(), transform))
    layout.write(f"{name}.gds")

    readback = kdb.Layout()
    readback.read(f"{name}.gds")
    top = readback.top_cell()
    li1 = readback.find_layer(67, 20)
    store = kdb.DeepShapeStore()
    store.threads = 1
    flat = kdb.Region(top.begin_shapes_rec(li1)).merged()
    deep = kdb.Region(top.begin_shapes_rec(li1), store).merged()
    print(name, flat.space_check(170).size(), deep.space_check(170).size())
    del deep
```

The script prints `scaled 1 0` and `rotated 1 0` (flat and deep edge-pair
counts). The same loss was visible in the experimental CLI at
`d9acddcd4090282401bb94b985104211c9a63bc1`.

| Input and rule selection | Flat status / count / exit | Experimental hierarchical status / count / exit |
| --- | --- | --- |
| `scaled.gds`, full sky130 deck | `violations` / 1 / 3 | `clean` / 0 / 0 |
| `scaled.gds`, `li1.space.1` only | `violations` / 1 / 3 | `clean_partial` / 0 / 0 |
| `rotated.gds`, `li1.space.1` only | `violations` / 1 / 3 | `clean_partial` / 0 / 0 |

Run `klt drc scaled.gds --deck sky130 --format json` to see the supported
flat result. Its spacing marker spans `(2200, 0)` to `(2365, 2200)` in `TOP`
coordinates (DBU). To isolate the rotated case, run
`klt drc rotated.gds --deck sky130 --rules li1.space.1 --format json`.

**Pinned timing (2026-12-27).** The input was
`caravel_upw/macros/user_proj_example.gds` from `librelane-ci-designs` at
`eef8e18b03c4d5fadbaa48a6a72c2b9aee7e5372` (SHA-256
`0965cfe3c5e6bcfdc991b3dc6d3c6e3ffc6196a025de053de0d24f6257424008`).
The table reports medians of three runs on KLayout 0.30.14, including region
construction, `merged()` and `space_check`, with one low-priority thread
pinned to one core on a shared worker. Both paths returned zero violations
for these three rules on this macro. The pinned corpus is available via
`scripts/fetch-librelane-corpora.sh`.

| Time (seconds) | `poly.space.1` | `li1.space.1` | `met1.space.1` | Combined |
| --- | ---: | ---: | ---: | ---: |
| Flat | 1.00 | 29.63 | 0.44 | 31.06 |
| Experimental hierarchical | 0.16 | 4.67 | 0.75 | 5.58 |

The combined checks ran 5.56× faster in this benchmark. A separate
three-rule CLI measurement on 2026-12-28 used the same layout and KLayout
version, with one run per path pinned to one core. It took 97.175 s flat and
20.673 s hierarchically (4.70×).
[PR #11539 review](https://github.com/2AMLogic/klayout-tools/pull/11539#issuecomment-8134875647)

#### Large layouts

The curated engine writes nothing to stdout while it runs: stdout stays the
report (whatever `--format`) and carries no progress indicator. Its one live
signal is a **stderr** line per slow rule, printed as the rule finishes:

```
drc: rule li1.space.1 took 50.6s
```

"Slow" is 5 s or more (`klayout_tools.drc_rule_progress.SLOW_RULE_SECONDS`).
The line never reaches stdout or the JSON report — elapsed times are not
reproducible, and a committed report must still replay to `match` under
`--check --rerun` — so a run with no slow rule is byte-for-byte what it was
before. It is progress, not a warning: it prints live under `--format json`
rather than being deferred (see [`docs/json-contract.md`](../json-contract.md)
→ "Error shape"). A rule that never returns prints nothing; it is found by
elimination — the last line printed plus the deck's fixed rule order
(`--list-rules`). With `--negative-control` the control's run goes first and
prints its own lines the same way.

The line is never waited for (issue #10881): while stderr is a pipe that is
full and not being read it is skipped, and the run keeps the report and the
exit code it has when stderr is read. A checkpoint that cannot be written
(`drc: checkpoint disabled, …`) is reported the same way.

Every rule is checked against the whole layout flattened per top cell
("Limitation: whole-layout, flattened" below), so cost scales with the
geometry on each rule's layers, not with the hierarchy. Measured on the
`librelane-ci-designs` layouts (2026-11-30; klt `c31c6d29722b`, KLayout
0.30.13 `klayout` module / 0.30.12 standalone binary, open_pdks sky130A
`f6eeac7dad08` for the native deck; one core of a shared Linux worker, so
the times are upper bounds):

| Layout | Top-level placements | Top-level shapes | Curated `--deck sky130` | `--engine klayout --deck-file sky130A_mr.drc` |
| --- | ---: | ---: | --- | --- |
| `spm.magic.gds` (761 KB) | 1,084 | 9,024 | clean, 7.8 s | clean, 6.4 s |
| `user_proj_example.gds` (8.1 MB) | 53,229 | 54,877 | clean, 143 s | clean, 94 s |
| `aes_example.gds.gz` (16.2 MB, 82 MB expanded) | 104,610 | 1,122,953 | **unfinished at 51 min** (stopped) | clean, 282 s |

**Above roughly 50 k top-level placements prefer `--engine klayout` with the
PDK deck (`--pdk <variant>`), which is hierarchical**: it needs a sky130A
install and the standalone `klayout` binary, and finished the 105 k-placement
macro in under five minutes where the curated engine had not finished in 51.
The native row above is the PDK's own `sky130A_mr.drc`, whose default deck
vars skip the `m*` rules ("Comparing `sky130A_mr.drc` with the curated sky130
deck" below). `--tile` does not address size — it is the abutment-context
feature ("Abutment context" below), not a performance tiler — and
`--timeout-s` applies to `--engine klayout` only.

### `"klayout"` (issue #565 — opt-in, run the PDK's own native deck)

Wraps the standalone `klayout` application binary as a subprocess, the same
"wrap a proven engine" pattern `klt lvs`'s `"netgen"` engine uses (issue
#343) — see [`klt lvs`](lvs.md) → "Engine" → `"netgen"` for the sibling
writeup this one mirrors closely. Requires a system KLayout `klayout` binary on `$PATH` (`pip install klayout-tools` ships only the `klayout` Python module, not the application) —
not the pip `klayout` package this repo otherwise depends on exclusively; a
missing binary is a clear, actionable error (exit 1), never a traceback.

Invokes:

```
klayout -b -r <deck_file> -rd input=<file> -rd report=<tmp>.lyrdb
```

— the standard batch-mode DRC-DSL invocation KLayout's own tooling
documents, and the exact usage comment a real sky130A install's own
`libs.tech/klayout/drc/sky130A.lydrc` embeds. The report is always written
as a `.lyrdb` (RDB XML) file and parsed into the same `violations[]`/
`rule_counts` shape the curated engine produces — never trusting the
subprocess's exit code alone: `klayout -b -r` can exit `0` even when the
deck script itself errored out before reaching its own `report(...)` call,
so a missing report file is its own failure (mirroring `_run_netgen_lvs`'s
"no log file at all" check in `lvs.py`). A timeout (`--timeout-s`, default
`300`) or a malformed/unparseable report both raise a clean error rather
than guessing. A klayout that died by signal before writing the report is
that failure with its own code, `klayout_crashed` (issue #11340) — see
[Engine crash: `klayout_crashed` and the deck's thread
count](#engine-crash-klayout_crashed-and-the-decks-thread-count).

**A timeout names how far the deck got (issue #12297).** A killed run leaves
no report, so a deck can say where it is: one stdout line
`klt-drc-progress: <name>`, printed **before** the work it names and flushed
(`$stdout.flush` — KLayout buffers `puts`, and a killed process loses the
buffer). When `--timeout-s` expires, the error message ends with
`; last reached in the deck: <name>` in both formats, and the JSON envelope
carries the name as `error.last_progress`. This works with and without
`--keep-deck-artifacts`. A run stopped before the first line, or a deck that
prints none, reports the plain timeout with no name. Under `--backend batch`
the client quotes the runner's message, so the name is in `error.message`
only, and needs a runner image that has this feature. The packaged ASAP7 deck
prints a line once the input is loaded, one for the execution mode, one for
each DRM table and one for each costly rule; any `--deck-file` deck may print
its own. The lines are left out of `deck_output`; the raw `deck-stdout.log`
keeps them. On Linux and macOS the runner waits for the launcher's process
group, including a worker that outlives its wrapper, and stops that group
when the time limit expires.

The envelope also carries what else the run showed, to help judge whether a
longer limit would help (issue #12373):

- `error.progress` lists the lines reached, in order, as
  `{"name", "elapsed_s"}`. `elapsed_s` is the time since KLayout was launched
  at which `klt` saw the line. It polls stdout every 0.1 s. A large log
  can delay observation, so the difference between two entries estimates
  the first section's duration. Only the latest 1000 are listed,
  and `error.progress_omitted` counts any dropped before them.
- `error.peak_rss_bytes` is the peak resident memory of the KLayout process
  (the largest process, if the binary is a wrapper script), read from Linux's
  `/proc` just before the kill. It is absent where it cannot be read, as on
  macOS. It does not depend on the deck printing anything.
- `error.deck_execution`, for the packaged ASAP7 deck, is the report's
  [`deck_execution`](#hierarchical-execution-execution_mode-issue-12088) block: the mode that ran,
  including a hierarchical request's fallback to flat. The message says
  `execution mode: <mode>`. It is absent if the run was stopped before the
  deck had settled the mode.

Like `last_progress`, all of these are in the envelope of a local run only.

**A partially-executed deck is never reported as clean (issue #1941).** The
report file's *presence* is not a completion signal either: a PDK-native
deck typically calls `report(...)` near the top and appends rules as they
run, so a deck that aborts part-way through — an unsupported DRC-DSL
construct, a typo'd method, a rule the installed KLayout build is too old
for — still leaves a **partial** report behind covering only the rules that
ran before the abort. Before this was fixed, such a run produced `"status":
"clean"`, `"violation_count": 0`, exit `0`, while `klayout` itself exited
`1` and printed `ERROR:` lines. `klt drc` now fails the run (exit 1,
"klayout reported an error while running the deck script", carrying
klayout's own output) when **either** signal fires:

- `klayout` exited non-zero, **or**
- its stdout/stderr contains a line starting with `ERROR`.

Either signal alone is enough, because neither alone is reliable — the exit
status can be `0` on a failed deck, and a build could in principle fail
without an `ERROR` line. Only a line *starting* with `ERROR` counts, so a
deck's own output that merely contains the word (a rule named
`ERROR_CHECK.1`, KLayout's indented backtrace lines) is not misread as a
failure.

`--allow-deck-errors` is the escape hatch for a caller who has deliberately
scoped around a known-unrunnable rule: the partial report is accepted and
the run exits on its normal `0`/`3` split, but the report records what it
tolerated in an additive `engine_deck_errors` field
(`{"exit_status": <int>, "error_lines": [...]}`, and a `deck errors
tolerated (--allow-deck-errors): …` line under `--format text`), so the
verdict is never *silently* clean. That key is **omitted entirely** on an
ordinary run, so a normal `--engine klayout` payload is unchanged. The
escape hatch never tolerates a *missing* report file — there is no partial
report to accept in that case, only nothing at all. `--check --rerun`
(below) re-runs a committed report that carries `engine_deck_errors` with
the same tolerance the original invocation used, so verifying such a report
diffs it rather than failing outright.

**A deck-abort error quotes klayout's *whole* output, not just its `ERROR`
lines (issue #2333).** The `ERROR`-prefix filter above decides *whether* a
deck failed; it is the wrong filter for explaining *why*, because the line
that says why is routinely not `ERROR`-prefixed. The motivating case is a
driver that shells out to a host utility the machine does not have:

```
sh: pmap: command not found
ERROR: In .../main.drc: undefined method 'strip' for nil
ERROR: NoMethodError: undefined method 'strip' for nil in Executable::execute
```

Quoting only the `ERROR` lines left a nil dereference that reads like a
broken or mis-assembled rule deck, and dropped the one line naming the real
cause. The raised error now carries the full captured stdout/stderr (stdout
first), so **a host-level cause — a missing binary or command the driver
invokes — is visible in the same message as the DRC-DSL error it produced**,
alongside the deck-construct errors this message has always covered. Only
the message changed: what counts as a deck error is still the `ERROR`-prefix
test, so a rule named `ERROR_CHECK.1` is still not misread as a failure. An
enormous capture (a deck printing a progress line per rule) is truncated to
its tail — where the abort is — with an explicit `... (N earlier lines
omitted …)` marker, and any `ERROR` line from the omitted head repeated so
truncation never costs the detection signal.

**A driver's host assumptions are not rule checking (issue #2333).** Running
a PDK's own driver script makes that vendor's *host* assumptions part of
this engine's contract, and they routinely have nothing to do with rules. A
real open-PDK driver installs a Ruby `Logger` formatter that shells out to
procps `pmap(1)` on every log line:

```ruby
logger.formatter = proc do |_severity, datetime, _progname, msg|
  "#{datetime}: Memory Usage (" + `pmap #{Process.pid} | tail -1`[10, 40].strip + ") : #{msg}"
end
```

`pmap` is absent on macOS and on many minimal Linux images; there the
backtick yields `""`, `""[10, 40]` is `nil`, and `nil.strip` raises — so the
deck dies on its **first** `logger.info`, before executing a single rule.
Before launching `klayout`, `klt drc` therefore scans the deck script and
the files it pulls in via literal-path `require_relative`/`require`/`load`,
`# %include` or a loaded directory glob (see "Deck tree identity")
for shelled-out command names (backticks, `%x{...}`, `system`/`exec`/`spawn`,
`IO.popen`, `Open3.*`) and fails up front (exit 1) when any is missing from
`PATH`:

```
klt drc: the DRC-DSL deck script shells out to a host utility this machine
does not have, so it would abort before reporting rules (typically with a
downstream error naming something else entirely):
  - deck requires 'pmap' (not found on PATH) -- shelled out to at /pdk/main.drc:42
Install the missing utility (e.g. `pmap` ships with procps on Linux and has
no macOS equivalent), point --deck-file at a driver that does not need it,
or pass --allow-missing-host-tools to run the deck anyway.
```

The scan is **static and deliberately conservative**, and both of its error
directions are safe. A word it is not sure names a command (a Ruby-
interpolated command string, a shell builtin, a comment) is never reported —
so a shell-out it cannot see still fails exactly the way it did before,
now with the causal `sh: ...: command not found` line quoted in the
deck-abort message above. And a shell-out on a branch this run never takes
is a false positive with a one-flag answer: `--allow-missing-host-tools`
skips the preflight entirely. klt deliberately does **not** substitute
stand-ins for whatever a driver shells out to: that does not generalise, and
it would silently change what the run measured.

#### Declaring a minimum application version

The standalone `klayout` application on `PATH` and the pip `klayout` package
(which the curated engine and `klt extract` use, and which bundles its own
KLayout library) are **separate installs and are not interchangeable**:
`--engine klayout` only ever launches the application, and the pip package's
version says nothing about whether that application can run a given deck. A
deck using a DRC-DSL method newer than the installed application otherwise
aborts part-way through with a Ruby `NameError` (e.g. ``undefined local
variable or method `absolute'``).

Pass `--min-klayout-version 0.30.12` (request field `min_klayout_version`;
Python `run_drc_klayout_engine(..., min_klayout_version="0.30.12")`) to
declare the application version your deck needs. Before the deck is
launched, `klt drc` runs `klayout -v` — the same executable the deck will
use, bounded by a 15 s wall-clock timeout (`$KLT_KLAYOUT_PROBE_TIMEOUT_S`
raises it; see "Probe budget on a loaded host" below) — and compares numeric
components (`0.30.12`
is newer than `0.30.9`; decorations around the number such as `KLayout
0.28.16` or a trailing `-1` are tolerated). A detected version below the
minimum fails with exit `1`, naming the detected and required versions and
asking you to install or update the application; the deck is never launched.
A malformed minimum, or a missing, failing, timed-out or unparseable probe,
is also an error once a minimum is declared. Neither `--allow-deck-errors`
nor `--allow-missing-host-tools` bypasses it.

Without `--min-klayout-version` the same single probe still runs (issue
#5660) but fails *soft*: the parsed version is recorded as
`provenance.klayout_version` (the engine of record — the pip `klayout`
wheel's version moves to the additive `provenance.klayout_module_version`),
and an unresolvable probe records `klayout_version: null` instead of
failing a run that declared no floor and would otherwise succeed. No
compatibility is claimed or checked when the option is omitted.

#### Probe budget on a loaded host

The probe's budget is wall clock, so on a loaded shared host a scheduling
stall can trip it while the installation is fine (issue #8383: `klayout -v`
spent 0.18 s of CPU over ~10 s of wall clock under a load average around 90
on 16 vCPUs, and a deck making ~15 such calls in sequence had ~15 chances
to fail that way). Set `KLT_KLAYOUT_PROBE_TIMEOUT_S` to a finite number of
seconds `> 0` and `<= 600` to allow more time; unset or empty keeps the
`15` s default. Both probes honor it — the strict `--min-klayout-version`
check and the soft probe that runs without one — and `--list-rule-categories`
resolves the binary through the same preflight. The soft probe is shared
(issue #8726) with `klt env-provenance check-engine` and with the
`provenance.runset.klayout_application_version` probe of `klt lvs --engine
klayout-runset` / `klt extract` runsets, so the variable budgets those too.

When the strict probe times out, the error names the budget it used, the
host's 1-minute load average and logical CPU count (where the platform
reports them) and the variable, so a stalled host reads differently from a
broken install:

```
klt drc: cannot verify the minimum KLayout version (0.30.9): 'klayout -v'
did not complete within 15s (host 1-minute load average 91.20 on 16 logical
CPUs). The budget is wall-clock, so a loaded host can stall the probe while
the installation is fine: if 'klayout -v' answers quickly when run by hand,
raise KLT_KLAYOUT_PROBE_TIMEOUT_S (default 15, max 600); otherwise check
the installation.
```

An invalid value (`abc`, `0`, a negative number, `nan`/`inf`, or more than
`600`) is never ignored. With `--min-klayout-version` declared it is an
error (exit `1`) naming the variable, the accepted range and the value, and
KLayout is not started. Without a minimum the run still proceeds on the
default budget and prints a `klt: warning:` line saying so (deferred under
`--format json` like every other `klt` warning, and dropped if the run then
fails) — the soft path gains no new failure mode. The JSON envelope is
unchanged: only the `error.message` text differs.

### Pinning the KLayout application

The application is resolved from `--klayout-binary PATH` (request field
`klayout_binary`; Python `run_drc_klayout_engine(..., klayout_binary=...)`),
then `$KLT_KLAYOUT_BINARY` (the variable `klt lvs --engine klayout-runset`
also honors), then `klayout` on `PATH`. The same binary serves the
`--min-klayout-version` probe and the deck run, so an old build still fails
with `klayout_version_too_old` from its own `-v`. An explicitly named binary
that is not runnable is an error naming the flag or variable; it never falls
back to `PATH`. Every `--engine klayout` report records
`environment.klayout_binary` naming the binary that ran (issues #4950/#5844):
the resolved override path when one was in force, else the PATH-resolved
absolute path of the `klayout` that ran — the bare name `klayout` only when
nothing on `PATH` resolves — so a committed envelope can always answer
*which* `klayout` produced it. Beside it, `environment.klayout_binary_sha256`
(issue #8141) is the lowercase bare-hex SHA-256 of that file, or `null` when
the recorded path is not a readable existing file (the bare-name fallback) —
recorded, never a failure. Two builds of the same version print the same
`-v`, so `provenance.klayout_version` cannot tell them apart and only this
digest can; a wrapper script on `PATH` is hashed as the wrapper, not as the
application it launches. Every `--engine klayout` verdict report also
records `provenance.klayout_binary_source` (issue #8133) — `flag`, `env` or
`path`, naming which of those three inputs selected the binary that ran: the
one thing `environment.klayout_binary` cannot show once the flag, the
variable and `PATH` all name the same executable. It follows the input, not
the file — with both overrides set it is `flag` although either would have
run the same binary, an empty `$KLT_KLAYOUT_BINARY` falls through to `path`,
and a failed version probe (`provenance.klayout_version: null`) leaves it
unchanged. `--engine both` carries it at
`reports.native.provenance.klayout_binary_source`; `--engine curated`
reports omit it. A `--list-rule-categories` listing records
`klayout_binary` only. `klt` does not fetch KLayout — supply any build you
trust. In a pinned throwaway environment:

```
KLT_KLAYOUT_BINARY=/opt/klayout-0.30.12/klayout \
  uvx --from klayout-tools==X.Y.Z klt drc top.gds --engine klayout --pdk gf180mcu
```

Passing the preflight proves only the version. It does **not** prove an
arbitrary deck is compatible with that application; klt ships no built-in
per-PDK minimum because none has a checkable vendor requirement tied to a
deck revision.

Note what this does *not* fix: the rule tables a PDK ships are the portable
part, and there is still no way to run them **without** the vendor's driver.
Composing a deck from a PDK's rule tables directly is tracked separately.

Recording the binary has a consequence for a **committed** envelope: an
absolute tool path is exactly what `klt env-provenance lint-envelope` flags,
so an envelope or listing carrying a PATH-resolved `environment.klayout_binary`
reports one finding under an empty allow-list, and `klt env-provenance scan`
classes the same value as a `home-path` disclosure when the KLayout install
lives under `$HOME`. A default `--engine klayout` report carries a second
one: a deck packaged with klt (`asap7.drc`) is recorded in `deck` as the
absolute path of the install that holds it — only a deck inside the resolved
PDK root is tokenised.

**Committing a run report: `--portable-paths`** (issue #8986). The opt-in
`portable_paths` that `klt lvs` and `klt place-and-route` honour, passed as
the flag or as the request field, rewrites the *returned* report only — the
deck still runs on the real paths — so the envelope lints clean with no
`--allow-prefix`:

| Field | Default | With `portable_paths: true` |
| ----- | ----- | ----- |
| `environment.klayout_binary` | the absolute path of the binary that ran | its basename; `klayout_binary_sha256` is unchanged beside it, so the build is still identified |
| `deck`, a deck packaged with klt | the install's absolute path | `klayout_tools/decks/<name>` |
| `deck`, inside the resolved PDK root | `$PDK_ROOT/<relative>` (issue #8493) | unchanged |
| `deck`, any other absolute path | that path | relative to the layout's repository when inside it, else the basename |
| `native_deck.deck_file`, `deck_artifacts.dir`, the `--engine both` envelope's own `file` | as emitted | the same string forms as `deck` — the response schema types each one `string` |
| every other absolute path (`negative_control.file`, `provenance.waivers.file`, paths embedded in `deck_output` or `engine_deck_errors`) | as emitted | the `{path, scope}` envelope, a `$PDK_ROOT/<relative>` token or `<external>` in text — the forms `klt lvs` writes |

Which repository places a path is the layout's *checkout*, the one that
decides `file` (issue #9514; see [`docs/json-contract.md`](../json-contract.md)
→ "Which checkout …"): git decides each input, so a deck, a control or a
waivers file the repository excludes — above all anything in a `.git`-less
copy of a checkout staged under an unrelated repository — is its basename or
`{"path": null, "scope": "external"}`, never a path carrying that
repository's sandbox prefix. `deck_artifacts.dir` is the run's output and
follows the layout's directory, so the conventional ignored `.klt/` keeps
its handle. Every tracked or un-ignored path is byte-identical to before.

The report also gains `portable_paths: true`. With the field absent or
`false` nothing changes: no new key, no changed value. The string leaves
stay strings because `klt drc --check` reads `deck` as one and the response
schema types the others `string` — a packaged deck's reference resolves
through the existing `provenance.deck.name` fallback on any install
(issue #5709), a repo-relative deck from the repository root, and any other
deck with `--deck-file` (see "`--check` / `--rerun`"). The rewritten
envelopes still resolve: `--check` and `--check --rerun` place a
`negative_control.file` or `provenance.waivers.file` envelope against the
committed report's own repository, exactly as `file`, and full mode rewrites
its own fresh report the same way before diffing. A `--backend batch` report
takes the same rewrite (issue #9007) — applied on the caller to the collected
report, never on the runner, whose tree has no repository — so it covers
`environment.remote.batch_root` too and lints clean; see
[Batch backend](#batch-backend). One subtree is left
verbatim: `provenance.deck.options`, the `--deck-var` values, is an *input*
echo that `--rerun` replays byte for byte, so a deck variable carrying a host
path stays a finding to fix in the request rather than a silently altered
deck global.

For everything the flag does not reach — a report written before it, a
`--list-rule-categories` listing, a payload klt did not produce — the remedy
is to scrub before committing: rewrite the field with `scrub_payload` per
[`env-provenance.md`](env-provenance.md) → "Redacting a foreign payload:
`scrub_payload`". Not `lint-envelope --allow-prefix`: this repo's own CI
lint keeps an empty allow-list on purpose ("the tree passes today with an
EMPTY allow-list, and that is the property worth keeping",
`.github/workflows/ci.yml`), and `--allow-prefix` suits only a consumer
whose CI does not defend that property. The bare-name recording (`klayout`,
nothing on `PATH` resolved) is not a finding, and neither is the digest: a
hex string is not a path, so `lint-envelope`/`scan` leave
`klayout_binary_sha256` alone and `scrub_payload` carries it through
unchanged.

**Reproducibility: the marker set is not a function of the input (issue
#8141).** A marker count from `--engine klayout` is treated as a result of
the input, the deck and the KLayout version. It is not. Two official KLayout
0.30.12 builds, each run single-threaded in a fresh process on a
byte-identical 464-byte GDS with a 17-line deck, returned different marker
counts for the same `well.drc(separation(guard, euclidian) <= 15.um)
.polygons(0.001.um)` expression — `0` in 8/8 runs on one, `3` in 24/24 on
the other — although both print the same `klayout -v` string:

| Build | Binary SHA-256 | Markers per run |
| ----- | -------------- | --------------: |
| Ubuntu 24, `klayout 0.30.12-1 amd64` | `1e67b171e2582f584cff1e719244bc14a9f24dda04d3228cab1a1c0af4005395` | 0 in 8/8 |
| macOS 27.2.1, Apple Silicon | `227b0d4c1d9e92d31e0882f1f0f0f840163eccc3615b8a5a28dd43b8450ee2cf` | 3 in 24/24 |

On the macOS build the same expression inside a larger deck also *alternated
between repeated runs* — 3 markers in 4 of 12 deep-mode runs and 7 of 12
flat-mode runs — with every intermediate identical across the repeats; only
the separation stage's exclusion polygon and edge pairs varied. The
reproduction (a self-contained generator, the deck and both builds' output)
is in the issue. A deck that clears three markers on one host and reports
them on another cannot be compared, signed off or replayed from its report,
so:

- Compare `environment.klayout_binary_sha256`, not
  `provenance.klayout_version`, when deciding whether two reports came from
  the same engine.
- Run a `separation`-sensitive deck with `--repeat N` (8 is the
  reproduction's count) before signing it off: `repeat.stable: false` means
  the recorded verdict is run 1's and may not be the deck's. An unstable set
  also warns on stderr. The compared fields are the *serialized* ones, so
  under `--max-violations` a difference hidden past the cap shows only
  through `violation_count` and `rule_counts`. A run that fails is never
  folded into `stable`: with `--allow-deck-errors` a tolerated failure
  behaves as in a single run, without it the whole invocation fails with
  that error.

The cause is in the KLayout engine (`Region#drc(separation(...))` in 0.30.12
builds), **is not diagnosed, and has not been reported upstream**. klt's part
is detection and provenance; an upstream report is an operator step.

<a id="macro-record-order"></a>

**Macro record order and coincident placements (issue #12614).** A user
reported that a GDSII rewrite with KLayout Python 0.30.14 changed a
deep-mode enclosure count from zero to two in the KLayout 0.30.12
application. Flat mode gave zero for both orders. One via was placed
directly and through a child at the same location. The original macro
and rule were unavailable, so the marker change remains unverified.

A synthetic DEF merge reproduced the order change. A boundary followed
by references to `CHILD` and `VIA` became `VIA`, `CHILD`, then the boundary.
A reduced enclosure check with `one_side_allowed` and
`two_opposite_sides_allowed` ran with two threads and gave zero findings
in both modes for both orders. With less metal enclosure it found one
violation in each mode.

If your deck **explicitly supports** `run_mode=deep` and `run_mode=flat`,
hold the input bytes, deck, KLayout binary, thread count and other
variables fixed for each pair. For a one-category deck that reads this
variable, run both commands and keep both reports, including any with
exit code `3` (violations).

```bash
klt drc merged.gds --engine klayout --deck-file probe.drc \
  --deck-var run_mode=deep --expect-rule-categories 1 --format json > merged-deep.json
klt drc merged.gds --engine klayout --deck-file probe.drc \
  --deck-var run_mode=flat --expect-rule-categories 1 --format json > merged-flat.json
```

Use your deck's actual mode switch and expected category count. Native
`--rules` is unsupported. To isolate stored order, [restore the unchanged
structures](restore-cells.md) and repeat the pair on `restored.gds` with
separate report names. Check the binary digest and rule coverage, then
compare the same rule and physical locations. In the under-enclosed
control, deep mode reported a child-local `VIA` marker with
`placement_count` 2. Its `top_bbox` matched the flat marker's `bbox` under
`TOP`. For distinct placements, `top_bbox` shows only one of them.

Equal geometry says nothing about whether the enclosure meets the rule.
Flat processing can combine coincident geometry, and one local marker
can represent multiple placements. **Neither equal geometry nor fewer flat
markers justifies a waiver.** Keep the original verdict and investigate
the measured enclosure and the deck's handling of the hierarchy.

<a name="sky130a-m3-enclosure"></a>

**A diagnosed, fixed counterpart: false `m3.4` on clean sky130A geometry with
KLayout 0.30.10 (issue #8394).** The native sky130A deck's `m3.4` is
`m3.enclosing(via2, 0.065, euclidian)` on `m3 = polygons("70/20")` and
`via2 = polygons("69/44")`, neither merged. On a clean inverter from the
pinned LibreLane corpus (`klayout.drc/002-drc_vios` — the corpus's case names
are reversed, `002` is the zero-violation case — top cell `inverter`, GDS
SHA-256 `6cdba62a07b90be705b47160cefecf33a6b93cbde970aaa8a29532ca569f77fb`)
the standalone application reported four `m3.4` markers on 0.30.10 and none on
0.30.11 or 0.30.12. Measured 2026-12-01 on one Ubuntu 24.04 host with the
one-rule deck alone, `threads(1)`, one fresh process per run, in both modes
of the PDK deck (`deep`, and flat):

| Build (`klayout -v`) | Binary SHA-256 | Raw `m3`, flat / deep | `m3.merged`, flat / deep |
| -------------------- | -------------- | --------------------: | -----------------------: |
| Ubuntu 24, `klayout 0.30.10-1 amd64` | `884889834e29683111aa22987d3ac7c740ed8c3fd046061061c6861a3cac0e3b` | 4 / 4 | 0 / 0 |
| Ubuntu 24, `klayout 0.30.11-1 amd64` | `b942897c46b03cbcd5979a936041c4b882efb07b1ac5c3aa70e4ad3966d627f7` | 0 / 0 | 0 / 0 |
| Ubuntu 24, `klayout 0.30.12-1 amd64` | `1e67b171e2582f584cff1e719244bc14a9f24dda04d3228cab1a1c0af4005395` | 0 / 0 | 0 / 0 |

The geometry is clean and the markers are the engine's. Each of the four
0.30.10 markers pairs a 200 nm via2 edge with the top or bottom edge of a
*raw* metal3 polygon 50 nm away — a 284 nm sub-segment of a longer unmerged
polygon edge. Every one of those metal edges has zero length in common with
the boundary of `m3.merged`, and a 2 nm square centred on its midpoint lies
entirely inside the merged metal3. Independently, sizing all 58 via2
polygons by 65 nm leaves zero area outside merged metal3. The deck is not
blind on any build: a one-via layout with a real 50 nm metal3 enclosure is
flagged on all four sides (4 markers) and a 100 nm enclosure is accepted (0)
on 0.30.10, 0.30.11 and 0.30.12 alike, raw or merged, flat or deep. The whole
native deck agrees through `klt drc --engine klayout` with LibreLane's
switches: `violations` with 4 findings, all `m3.4`, on 0.30.10; 0 on 0.30.11
and 0.30.12.

The disposition is **fixed upstream, as measured: 0.30.11 is the first tested
build after 0.30.10 with zero**. KLayout's `Changelog` records under 0.30.10
(2026-07-25) "DRC two-layer checks now do not necessarily require merging for
the first input … the error markers may be split according to partial input
polygons", and under 0.30.11 (2026-08-23) the two reversals: [KLayout
#2416](https://github.com/KLayout/klayout/issues/2416) (fix
[#2418](https://github.com/KLayout/klayout/pull/2418), "two-layer DRC check
without merged first input produces separation violations that 0.30.9 does
not report") and [KLayout
#2423](https://github.com/KLayout/klayout/issues/2423) (fix
[#2425](https://github.com/KLayout/klayout/pull/2425), "DRC regression
(separation check)"), both closed against milestone 0.30.11.

What upstream reports, and how it compares with what was observed here. Kept
apart so the inference is not read as a finding:

- **#2416 (reported):** `separation` checks on an unmerged first input, IHP
  SG13G2 with net-property constraints; adding an explicit `.merged` to the first input
  restores the 0.30.9 result. Its report ties that to the 0.30.10 change that
  stopped merging the first input of two-layer checks.
- **#2423, `enclosing` case (reported):** a `DF.6_MV` (`enclosing`) marker, with
  `PL.5a_MV` / `PL.5b_MV` (`separation`), on a gf180mcu cell. Per [its
  reporter](https://github.com/KLayout/klayout/issues/2423#issuecomment-5329588450)
  flat mode is unchanged (7 / 7 on 0.30.9 / 0.30.10) and only deep mode
  changes (7 to 10), and "adding `.merged` to the first input of all three
  rules changes nothing, so this is not the #2416 path". The [#2423
  author](https://github.com/KLayout/klayout/issues/2423#issuecomment-5355826571)
  reports the three markers gone on their full-chip design with #2425.
- **sky130A `m3.4` here (observed):** an `enclosing` check; the false markers
  appear in flat and in deep mode on 0.30.10, and an explicit `m3.merged` gives
  zero in both, the opposite of the #2423 `DF.6_MV` signature on both
  measured axes (flat, merged control). The markers are sub-segments of raw
  metal3 edges inside merged metal3.
- **Inferred, not stated upstream:** that the sky130A `m3.4` markers come from
  the #2416 / #2418 path (an unmerged first input in a two-layer check, split
  markers) rather than the #2423 / #2425 deep-mode path. The merged-input
  control and flat-and-deep behaviour point to #2416 / #2418, but both fixes
  shipped in 0.30.11, so the measured version boundary cannot tell them apart.
  Upstream does not mention this rule or deck.

klt does not patch the deck (it is open_pdks') and, as for #8141, an upstream
report is an operator step. For klt users:

- **Which builds:** 0.30.10 is the only build measured to produce the false
  `m3.4`, and on this fixture the boundary is closed on both sides. Through
  `klt drc` on the same pinned inverter, deck and variables, 0.30.9 gives 0
  findings (exit `0`), 0.30.10 gives 4, all `m3.4` (exit `3`), and 0.30.11
  gives 0 again, each application on the libraries of its own Ubuntu package
  ([measured 2026-12-01](https://github.com/2AMLogic/klayout-tools/pull/8402#issuecomment-7301692329)).
  The one-rule deck isolates the same 0 / 4 / 0 flat and deep, explicitly
  merging metal3 gives zero in all six runs, and the 50 nm / 100 nm fault
  control behaves identically on all three builds. The 0.30.9 package
  SHA-256 is
  `a5e50f194edc6893caa26b0b76764a9c2b3ab4a9f8fa5a9ca0fe471381d702eb`; the
  vendor's download page publishes MD5, not SHA-256, and this file's MD5
  matches it. The table above has no 0.30.9 row
  because that run recorded the package digest, not the launcher's. A
  KLayout 0.30.14 build (IIC-OSIC-TOOLS 2026.11) also gave 0 / 0 on the
  one-rule deck
  ([measured](https://github.com/2AMLogic/klayout-tools/issues/8394#issuecomment-7299919560)),
  and the macOS 0.30.10 build reproduced the false marker on the whole deck,
  per the Doctor's record on PR #8294, which carries no binary digest.
  Builds older than 0.30.9 were not measured here and, by upstream's
  account, predate the change.
- **The guard is the existing floor:** `--min-klayout-version 0.30.12`
  (request field `min_klayout_version`) — the version this repo measures the
  sky130A deck on and the floor its LibreLane step rows use. Measured: with
  `KLT_KLAYOUT_BINARY` on the 0.30.10 build, the run fails with
  `klayout_version_too_old` (exit `1`, empty stdout) and the deck is never
  launched. 0.30.11 also clears this rule, and the whole deck is measured
  on it, not only this one rule: a 0.30.11 launcher on 0.30.11 libraries
  gave 0 findings, and all 33 LibreLane step-layout and metrics cases pass
  with the floor lowered to `0.30.11`
  ([measured](https://github.com/2AMLogic/klayout-tools/pull/8294#issuecomment-7299932785)).
  That zero is not a `clean` on its own: a zero-finding native run without
  an independent category assertion is `coverage_unknown` (exit `4`), and a
  negative control alone leaves it there (measured on 0.30.11:
  `coverage_unknown`, exit `4`). The full procedure is
  [`--list-rule-categories`](#--list-rule-categories) on the same deck and
  `--deck-var` set to produce a manifest, then
  `--expect-rule-categories-file <manifest>` together with
  [`--negative-control`](#negative-control) on the real run — with the
  independent 256-category manifest and the same control, 0.30.11 gave
  `clean`, exit `0`. (For a deck that declares a category only when it
  fires, that same control is what lets the set assertion accept the names
  a clean layout leaves undeclared:
  [decks that declare a category only on a finding](#finding-only-decks).)
- **Without a floor,** the signature is unmistakable: only `m3.4` fires, and
  the same deck with `m3.merged` is clean. Check
  `environment.klayout_binary_sha256` before trusting either verdict — the
  digest identifies the launcher only, hashing the file the recorded path
  names and no loaded library — and read the next bullet before trusting a
  0.30.10 `clean`: a launcher that reports `clean` on this geometry is not
  running 0.30.10's engine. The digest cannot tell that mixed run from a
  genuine one: a 0.30.10 launcher on the installed 0.30.12 libraries gave
  the same `-v` and the same recorded digest as genuine 0.30.10 and, with
  the same manifest and control, reported `clean`. The library path is
  what tells the two apart: the extracted tree's `usr/lib/klayout` in
  `LD_LIBRARY_PATH`, per the next bullet.
- **Reproducing without touching the host:** `dpkg-deb -x` the vendor
  package into a scratch directory and point `KLT_KLAYOUT_BINARY` at it
  (package SHA-256: 0.30.10
  `558ea6d6729cd119041481d22099a5c080ef59e3ebc17da9aa301d11a7faf407`,
  0.30.11 `772eb2c597dc8ec054800841246fcbf6f3440581caee53663dc93afd135027b3`).
  Set `LD_LIBRARY_PATH` to the extracted tree's `usr/lib/klayout`: the
  launcher's RUNPATH is the installed `/usr/lib/klayout`, so without it a
  0.30.10 launcher silently runs on whatever libraries are installed — on
  this host 0.30.12's, reporting 0 while `klayout -v` still says 0.30.10.

**`--deck-var NAME=VALUE` (issue #1302, repeatable).** Passes an additional
`-rd NAME=VALUE` script global to the `klayout` subprocess, beyond the
always-set `input`/`report` pair — e.g. `--deck-var feol=true --deck-var
metal_top=6LM`. Some PDK-native decks are assembled (by the PDK's own
tooling) from feature-toggle globals a PDK's own run wrapper would normally
set — FEOL/BEOL enable flags, a metal-stack/option-variant selector, etc. —
and gate every rule behind one or more of them. Without a way to set those
extra globals, every rule's enable condition evaluates to Ruby's falsy
default and the deck silently checks nothing while `klayout -b -r` still
exits `0` and writes a well-formed, *empty* `.lyrdb` report — a false
`"status": "clean"` verdict indistinguishable from a genuinely clean layout.
`--deck-var` is opt-in and additive: omitting it leaves the zero-config
`input`/`report`-only invocation unchanged, so a self-contained deck (e.g.
sky130A's `sky130A.lydrc`) needs no new flag. An entry missing the `=`
separator, or with a blank name (`=v`), is a clean error (exit 1); whitespace
around the name and value is stripped, a later repeat of a name wins, and only
the first `=` splits (issue #6738 -- the same parser `klt lvs` and `klt
extract` use). `--deck-var` is a klayout-engine-only
flag — passing it alongside `--engine curated` (the default) is silently
ignored, not rejected, the same treatment `--deck-file`/`--timeout-s`
already get for that engine mismatch. A `--deck-var` reaches only a global
the deck reads: the DRC thread count is the deck's to set, and the installed
sky130A and gf180mcu decks name it differently or not at all — see
[Engine crash: `klayout_crashed` and the deck's thread
count](#engine-crash-klayout_crashed-and-the-decks-thread-count). A switch
the deck hard-codes as a Ruby constant rather than reads as a global
(sky130A's `FEOL = false`) is out of its reach — and a `--deck-var` for it is
recorded with no effect; that takes
[`--deck-define`](#overriding-a-deck-constant---deck-define-issue-11721).

**Comparing `sky130A_mr.drc` with the curated sky130 deck (issue #4472).**
`sky130A_mr.drc` defaults `beol`, `feol` and `offgrid` to `false`, so a bare
`--deck-file .../sky130A_mr.drc` run executes no `m*` rule at all. Pass
`--deck-var beol=true` (and `--deck-var feol=false --deck-var seal=false` to
scope the run) to compare the metal rules. With those set, `m4.7` and the
curated `met4.holes_area.1` both report 20 holes on the stock
`sky130_ef_io__analog_noesd_pad`, and `met1`-`met3`/`met5` hole counts agree;
`tests/test_sky130_stock_pad_holes_crosscheck.py` pins this when a sky130A
install is present.

**FEOL checks on sky130A: `--deck-var feol=true` selects `sky130A_mr.drc`
(issue #9294).** The deck `--pdk sky130A` resolves by default,
`sky130A.lydrc`, sets its section switches as Ruby constants (`FEOL = false`,
`BEOL = true`, `OFFGRID = true`) instead of reading `$feol`/`$beol`/`$offgrid`,
so a `feol` global reached a deck that never read it: the FEOL section — the
MiM `capm.*` rules among it — could not run, and nothing in the report said
so. An explicit truthy `--deck-var feol=true` now selects the installed
sibling `sky130A_mr.drc`, which does read those globals, from the same
`libs.tech/klayout/drc/` directory the default deck resolved in. Because that
sibling defaults `feol`, `beol` and `offgrid` to `false`, the opt-in also
passes `beol=true` and `offgrid=true`, so the two sections the default deck
keeps on stay on; your own `--deck-var beol=...` / `offgrid=...` wins, and
every other `--deck-var` passes through unchanged.

```sh
klt drc design.gds --engine klayout --pdk sky130A --deck-var feol=true --format json
```

- `feol` unset, `feol=false` or `feol=0` keeps the default deck, invocation
  unchanged. An explicit `--deck-file` keeps precedence and receives only the
  globals you passed. No other variant's resolution changes.
- `provenance.deck` records the sibling (`name`) and the effective `options`
  (`{"beol": "true", "offgrid": "true", "feol": "true"}` for the bare opt-in),
  which `--check --rerun` replays as recorded. `--list-rule-categories`
  applies the same selection and reports the same `deck_vars`.
- **The two decks are not interchangeable.** `sky130A_mr.drc` is a separate
  runset whose rule inventory and rule implementations differ from
  `sky130A.lydrc`: on the pinned ciel install, the empty-layout listing
  declares 256 categories under the opt-in against 145 under the default deck,
  and `capm.*` appears only in the former. That is why the switch is opt-in,
  never automatic. `klt pdk decks` keeps marking `sky130A.lydrc` as
  `is_default`, the deck for a zero-option run, including for a run where the
  opt-in selects `sky130A_mr.drc`.
- When the resolved install ships no readable `sky130A_mr.drc`, the opt-in
  fails with exit 1, naming the deck and the `--deck-file` override, for a
  run and for `--list-rule-categories` alike; nothing is launched.

Measured on the ciel sky130A install (`f6eeac7dad085`, KLayout 0.30.12): a
0.50 × 0.50 µm `capm` (89/44) square under `TOP`, below the 1.0 µm `capm.1`
minimum width, gives no findings and `coverage_unknown` (exit 4) with `feol`
unset or `false`, and two `capm.1` findings (exit 3) with `feol=true`. The
opt-in's `provenance.deck` and `rule_counts` match an explicit
`--deck-file .../sky130A_mr.drc --deck-var feol=true --deck-var beol=true
--deck-var offgrid=true` run.

#### Overriding a deck constant (`--deck-define`, issue #11721)

`--deck-var` reaches only `-rd` globals. A deck that hard-codes its section
switches as Ruby constants is out of its reach — and the flag used to be
*accepted* beside such a deck and recorded under `provenance.deck.options`
with nothing in the report saying it had no effect. `sky130A.lydrc` is one:
`FEOL = false`, `BEOL = true`, `OFFGRID = true` at lines 46–48, no `$feol`
read anywhere. Its FEOL block — `hvi.2`/`hvi.4`, the `hvdifftap.*`,
`hvpoly.*`, `hv.diff.*`/`hv.poly.*`/`hv.nwell.1` rules, `capm.6`–`capm.10`,
and more — could be run only from a hand-edited copy of the installed deck.
`--deck-define NAME=VALUE` (repeatable) derives that copy:

```sh
klt drc design.gds --engine klayout --pdk sky130A --deck-define FEOL=true --format json
```

klt reads the deck the request resolves, rewrites each named constant's
literal, writes the result under the deck's own basename in the run's scratch
directory, and launches **that** with `klayout -r`. The installed deck is
never written. `--engine klayout` and `both` honour it; `--engine curated`
refuses it (`--deck-define requires --engine klayout or both`) rather than
dropping it. Request field: `deck_defines`, an object —
`{"FEOL": true}`.

What is accepted, and every refusal is an error envelope (exit 1) **before
anything launches**:

- `VALUE` is a Ruby boolean literal, `true` or `false` (case-insensitive on
  the command line; written lower-case). Anything else — `1`, `yes`, a
  string — is refused: only a boolean constant assignment can be rewritten.
- `NAME` is assigned **exactly once** in the deck, as `NAME = true` or
  `NAME = false` and nothing else, at the start of a line (any indent; a
  trailing comment may follow). A comparison (`NAME ==`), an `op=`
  assignment, a namespaced constant (`DRC::NAME =`), a commented-out line and
  a right-hand side with another operand (`NAME = false || other`) are not
  assignments. `sky130A_mr.drc` sets `FEOL` in both branches of an `if`
  (lines 83 and 85), so `--deck-define FEOL=true` against it — or against the
  `--deck-var feol=true` opt-in that selects it — is refused as
  "assigns FEOL as a boolean constant 2 times"; that deck reads the global,
  so `--deck-var` is its route. A name the deck assigns nowhere, or assigns
  to something else (`backend_flow = AL`), is refused too.
- The deck is a **single file**. The derived copy lives in a scratch
  directory, where a `# %include` or `__dir__`-relative include would not
  resolve, so a deck that loads other files is refused (copy the deck tree
  and pass `--deck-file`); the gf180mcu family script, which selects through
  `-rd` globals, takes `--deck-var`.

`provenance.deck` keeps the **installed** deck's `name` and `content_hash` —
so `--check`'s re-hash, `--expect-deck-hash`, `klt deck resolve
--content-hash` and the batch deck pin all still name the deck the request
resolved — and gains a `defines` block (issue #11721):

```json
"defines": {
  "source_content_hash": "sha256:81cf4f99…",
  "launched_content_hash": "sha256:efa5c6c9…",
  "changes": [{"name": "FEOL", "from": "false", "to": "true", "line": 46}]
}
```

`source_content_hash` equals `content_hash`; `launched_content_hash` is the
SHA-256 of the exact bytes `klayout -r` was given; `changes` lists each
rewrite with the 1-based line it was made at. The top-level `deck` stays the
installed deck's path (`$PDK_ROOT/…` token as before); the scratch copy is
gone when the run ends. An override to the value the deck already holds
(`--deck-define BEOL=true`) is recorded with `from == to` and derives
byte-identical content.

Every mode that touches the deck either honours the override or refuses it:

- `--check --rerun` replays the recorded `changes` (`{name: to}`) and
  re-derives the copy from the installed deck; the fresh report carries the
  same `defines` block, so a changed rewrite or deck shows as drift.
  `--check` (cheap mode) re-hashes the installed deck as ever. Passing
  `--deck-define` to `--check` is refused — the committed report's own
  overrides are what get replayed.
- `--list-rule-categories` lists the **derived** deck: `deck_file` and
  `provenance.deck.content_hash` stay the installed deck's,
  `provenance.deck.defines` records the override, and the text form prints
  `deck defines (derived deck launched): FEOL=true` on stderr. Derive a
  manifest for an overridden section under the same override a run uses.
- `--engine both` passes it to the native side (`reports.native`); an
  impossible override is an input error before either engine runs, like an
  invalid `--repeat`.
- `--negative-control` runs under the same override; an impossible one is
  the caller's own error, never attributed to the control.
- `--print-deck-hash` prints the installed deck's hash and validates the
  override, so a batch runner that cannot honour it fails in seconds.
- `--backend batch` forwards `deck_defines` in the request the runner
  executes; a runner whose klt predates the field rejects it as an unknown
  field (exit 1, the job fails) — never a run without the override.

Measured on the ciel sky130A install (`f6eeac7dad085`, KLayout 0.30.12):
two 2 × 2 µm `hvi` (75/20) squares 0.3 µm apart — below `hvi.2`'s 0.7 µm
spacing, a rule the curated deck does not transcribe and `sky130A_mr.drc`
does not declare — give no `hvi.2` finding through `--deck-var feol=true`
and one `hvi.2` finding (exit 3) through `--deck-define FEOL=true`, with
`rule_counts` and `violations` identical to a `--deck-file` run of a
hand-edited copy whose SHA-256 is the recorded `launched_content_hash`.

**Discovering a deck's globals, and the `deck_globals_not_supplied` warning
(issue #3816).** `klt pdk decks --pdk <variant>` lists the sibling decks a PDK
ships and the `-rd` globals each reads. When the deck handed to the klayout
engine reads a global with no default (`required_by_caller`) and the run
supplied none via `--deck-var`, the report gains an additive top-level
`warnings` array of shared-contract entries
(`{"category": "deck_globals_not_supplied", "count": 1, "text": ...}`). It never
changes `status`, `violation_count` or the exit code, and does not fire for a
self-contained deck such as `sky130A.lydrc`. The scan is the same static
heuristic `klt pdk decks` uses.

**Deck resolution.** `<deck_file>` is resolved, in order: `--deck-file` if
given — an explicit path, or a `$PDK_ROOT/` (`${PDK_ROOT}/`) token placed
against `--pdk-root` alone when given, else against `$PDK_ROOT` and then the
store install of the variant the token names (issue #11018; the same for
`--engine both` and `--list-rule-categories`), a token no root can place
failing with `deck file not found: $PDK_ROOT/<relative>`; otherwise the
sibling deck an opt-in `--deck-var` selects (sky130A's
`--deck-var feol=true` → `sky130A_mr.drc`, with `beol` and `offgrid` defaulted
to `true` — see "FEOL checks on sky130A" above); otherwise
`klayout_tools.pdk.drc_deck_file(variant=
--pdk, root=--pdk-root)` (issue #565), which resolves a PDK-native,
directly-runnable `<variant>.lydrc`/`.drc` script from the same
`libs.tech/klayout/drc/` directory `klt pdk find` already discovers —
mirroring `klt lvs`'s `netgen_setup_file()` PDK-asset resolver one asset
area over. Verified against a real, `volare`-fetched sky130A install: sky130
ships exactly this shape, a single self-contained `sky130A.lydrc`. gf180mcu ships a
different shape (verified against a real fetched install, issue #4002): one
family main script, `libs.tech/klayout/tech/drc/gf180mcu.drc`, that picks the
metal stack from a `variant` `-rd` global. When no variant-named deck exists,
`klt drc --engine klayout|both --pdk gf180mcuD` (no `--deck-file`) resolves
that script, defaults `--deck-var variant=<pdk variant>` (override with your
own `--deck-var`), and applies a default `--min-klayout-version 0.30.9` (the
PDK README's note; KLayout 0.28.16 was observed aborting the deck with "Heap
lost: the DeepShapeStore container no longer exists"), so an old application
fails up front with `klayout_version_too_old`. The report gains an additive
`native_deck` block (kind, variant, script path, defaulted globals, floor) and
the usual `provenance.deck` hash/options. Both that block's `deck_file` and
the report's `deck` are written as `"$PDK_ROOT/<relative>"` when the script is
inside the resolved PDK root (issue #8493), whichever way the root was
given; `--check --rerun` replays the whole `native_deck` block, with or
without the 3LM macro. The report lists RDB category declarations in `coverage.rule_categories`.
Use `--expect-rule-categories` to assert their count. An older gf180mcu layout (fragments under
`drc/rule_decks/*.drc` plus `drc/run_drc.py`) is not driven: resolution
returns nothing and you pass a `run_drc.py --macro_gen` output via
`--deck-file`.

**Metal slotting on 3LM gf180mcu.** To check slotting on a three-metal stack,
use the family deck.

```sh
klt drc block.gds --engine klayout --pdk gf180mcuA --deck-var decks=mslot --format json
```

The foundry’s `mslot.rb` reads `metal4_drawn` while checking the three lower
metals. For the auto-resolved family script, klt loads a packaged Ruby macro
before the deck when the effective stack is `3LM`. The macro supplies an empty
Metal4 layer when the PDK omits it. This keeps the slot checks in the foundry
deck and avoids maintaining a second implementation or patching the PDK.
An explicit stack such as `--deck-var metal_level=4LM` takes precedence over
the variant preset.
Other stacks and explicit `--deck-file` runs load the original script directly.

The empty Metal4 layer is not inert in the deck. `metal4_drawn` has exactly
one use site in `mslot.rb` — `mim_bottom_under_fusetop`, the only one of the
four terms unioned into `dont_slot` that does not derive from `top_metal` —
so on 3LM that term is always empty while the other three stay populated.
Both rules that read `dont_slot` shift accordingly: `MSLOT<n>.1` subtracts
less from `metal_large_slotted` and so checks a slightly larger region
(possible over-report, never a missed slotting violation), and `MSLOT<n>.9`
measures separation from `dont_slot` without the MIM-under-fusetop
contribution — the check is not vacuous, but it cannot see a
slot-to-MIM-bottom-under-fusetop separation.

On KLayout 0.30.12 with the `f6eeac7dad08` PDK, a 40 µm square of unslotted
Metal1 on 34/0 produced one `MSLOT1.1` violation (exit 3). The deck logged
slot checks for Metal1 through Metal3 and declared 27 unique categories.
Native rule IDs use `MSLOT<n>.<k>`, where `n` is the metal level. The curated
deck lists the separate `MSLOT.<k>` IDs under `coverage.unmodeled_rules`.

`native_deck.preludes` and `provenance.deck.preludes` record the macro’s name,
SHA-256 digest and reason. `klt drc --check` verifies its digest. Selecting
`decks=mslot` checks slotting alone. Without an independent category assertion,
a zero-finding native run returns `coverage_unknown` (exit 4). Asserting
all 27 slot categories returns `clean_partial` because 171 other deck IDs
were omitted on this PDK.

#### GF180 3LM deck selection

When run directly on the installed gf180mcuA three-metal/30 kÅ stack, the
PDK's `gf180mcu.drc` starts `mslot1` and aborts on the missing
`metal4_drawn` layer. The packaged macro described above lets the
auto-resolved family deck complete the slot checks on that stack.

The native runner accepts the PDK's comma-separated deck tags. Additions and
exclusions apply from left to right starting with an empty selection. Run
one of these commands to check MT30 on this stack:

```sh
klt drc layout/buck.gds --engine klayout --pdk gf180mcuA --deck-var decks=metaltop_30k --format json
klt drc layout/buck.gds --engine klayout --pdk gf180mcuA --deck-var decks=all,-mslot --format json
```

On the pinned buck layout, KLayout 0.30.12 reported one `MT30.8` violation
with the MT30-only selection (1 of 177 default deck IDs). The broader
selection started 171 decks and reported 600,751 findings in 11 categories,
including one `MT30.7` and one `MT30.8`. It omitted `mslot1` through
`mslot6`. Both commands exited 3 for violations. A narrow, isolated Metal3
rectangle also triggers `MT30.1a` under either selector. [Measured layout](https://github.com/2AMLogic/gf180-buck/blob/6fb02b8/layout/buck.gds)

With the MT30-only selector a 4 × 10 µm rectangle on layer 42/0 returned
zero findings and eight declared RDB categories: `MT30.1a`, `MT30.1b`,
`MT30.2`, `MT30.3`, `MT30.4`, `MT30.5`, `MT30.6`, and `MT30.8`.
With `--expect-rule-categories 8` satisfied, the verdict was still
`clean_partial`: the excluded deck IDs appear in `coverage.skipped` with
reason `not_selected`. Signoff withholds full DRC credit, including T1 item 3.

Read `native_deck.deck_selection` for the registry IDs selected, omitted,
observed starting and never reached. A start establishes only that the
runner entered a deck. The original buck run without the prelude started 161 decks,
including the failing `mslot1`, and never reached the remaining 16. On an abort,
`error.deck_selection` accompanies the existing `abort` and `decks_executed`
fields. Tolerating an abort with `--allow-deck-errors` also records the
selection under `engine_deck_errors`. When a parallel run fails, `abort.decks`
lists the workers the runner identified as failed. See the [JSON contract](../json-contract.md#gf180-native-drc-deck-selection).

A flat, single-PDK install (IHP-Open-PDK's SG13G2/SG13CMOS5L, see
[`docs/cli/pdk.md`](pdk.md)'s "Scope") nests its native deck one directory
deeper than open_pdks does — `libs.tech/klayout/tech/drc/<variant>.drc`,
not `libs.tech/klayout/drc/` directly (verified against a real fetched
install, issue #1399). `drc_deck_file` falls back to that nested `tech/
drc/` shape only when the open_pdks-shaped directory does not exist, so a
real open_pdks install never pays for the extra probe.

**Known limitations, relative to the curated engine:**

- **`--top` selects a single top cell.** A PDK-native DRC-DSL script reads
  the whole `$input` stream as one single-top layout, so with `--top <cell>`
  klt runs the deck against a temporary stream holding only `<cell>` and its
  subtree (your input file is untouched). A stream with more than one top
  cell and no `--top` exits `1` before KLayout is launched, with
  `error.code` `multiple_top_cells` and a message listing the top cells.
  Single-top streams are passed to the deck as-is. The temporary stream is
  GDS2 whatever the input's format: a database unit GDS2 cannot carry exits
  `1` before the deck is launched, with a message naming the unit (issue
  #10527). The requested name is recorded on the report as the top-level
  `top` field (issue #7000) whenever `--top` is given, and `--check --rerun`
  replays it.
- **External rule execution is unknown without instrumentation.** A deck
  gated by `--deck-var` can produce an empty RDB, but neither an empty report
  nor nonempty category declarations proves which checks executed. DRC v2
  preserves declarations as `coverage.rule_categories`; `rules_checked`
  contains only rules with actual findings. `coverage.known` is false and
  `unknown` names `unmeasured_rule_execution`. No findings means
  `status: "coverage_unknown"`, exit 4; actual violations retain exit 3.
- **Measurements attached to a finding.** `violations[].values` lists the
  non-geometry RDB item values in document order. For example, a deck that
  runs `evaluate_nets` and calls `put('RATIO', ar)` can emit
  `["[#RATIO] float: 16"]`. The strings preserve KLayout's tags and
  formatting. A finding with only geometry omits the field. With
  `--engine both`, look under `reports.native.violations[]`.
  `--check --rerun` compares this ordered list. KLayout 0.30.12 can emit
  multiple `put()` properties in different orders on repeated runs, so a
  reorder alone can appear as drift. The deck supplies these strings
  as evidence only. They have no effect on coverage, `coverage_unknown`,
  or the meaning of `--expect-rule-categories`.
- **Keep the raw native deck artifacts.** Pass `--keep-deck-artifacts DIR`
  with `--engine klayout` or `--engine both` to keep the `report.lyrdb`
  that supplied the violations and both full byte streams, `deck-stdout.log`
  and `deck-stderr.log`. The JSON report records the directory, SHA-256 and
  byte count for each file in `deck_artifacts` (under `reports.native` in
  a cross-check). For example,
  `klt drc chip.gds --engine klayout --pdk sky130A --keep-deck-artifacts evidence`.
  The run owns the directory through the `-o/--output` verdict write. An
  overlapping run targeting the same directory fails with `outdir_locked`.
  A later completed run replaces the files once its optional
  `--expect-deck-hash` check passes. A mismatch preserves the previous
  files and verdict. An aborted deck leaves its logs and any partial report.
- **Deck stdout as additive evidence (issue #6613).** Every `--engine
  klayout` run that produced a report carries the deck's own captured
  stdout in the additive top-level `deck_output` field:
  `{"stdout": "<text>", "truncated": <bool>, "line_count": <int>}`. The
  `klt-drc-progress:` lines (issue #12297) are not part of it, nor of its
  `line_count`. A PDK-native deck logs real execution evidence klt otherwise discarded on
  success (gf180mcu's density deck logs each computed coverage ratio;
  several decks end with a `DRC RESULT: ...` summary line). The log is
  bounded: past 500 lines only the tail is stored, `truncated: true` is
  set, and `line_count` keeps the *whole* stdout's line count (so exactly
  `line_count - 500` lines were dropped). The run's temporary work
  directory is scrubbed to `<klt-drc-klayout-workdir>` so otherwise
  identical runs store identical text. **It never changes the verdict**:
  a zero-finding, zero-category run is still `coverage_unknown` (exit 4),
  and `--expect-rule-categories 0`
  stays rejected (a count of zero certifies nothing -- see the coverage
  contract). `--rerun` excludes the field from its diff, since a deck may
  legitimately echo timings or per-run paths; treat the log as evidence a
  human or downstream consumer cites, not a status upgrade.
- **Leaving the log out of the report (issue #11117).** KLayout deck logs
  carry `Elapsed:` and `Memory:` values, so two runs of the same layout,
  deck and options write reports that differ in `deck_output` alone. Pass
  `--omit-deck-output` (request field `omit_deck_output`) to leave the field
  out, for example when committing a report as evidence and comparing a
  regeneration byte for byte:
  `klt drc chip.gds --engine klayout --pdk sky130A --omit-deck-output -o drc.json`.
  It applies to `--engine klayout` and to `reports.native` under
  `--engine both`; `--engine curated` and `--check` refuse it. Verdict, exit
  code and the fields read from the log (`engine_deck_errors`,
  `provenance.deck.options_effective`) are unchanged, and `--check --rerun`
  still reports `match`. It removes this one field only, so two places can
  still carry run-to-run log differences: `--keep-deck-artifacts` records
  hashes of the raw logs in `deck_artifacts`, and a `--engine both` run whose
  native deck failed quotes KLayout's output in `comparison.error.message`.
- **Effective gf180mcu settings.** The runset echoes its worker and thread
  counts, run mode, MIM option, metal level and top metal at startup.
  The native report records these in `provenance.deck.options_effective`,
  even without `--keep-deck-artifacts`. Replay reads the globals passed to
  the deck from `provenance.deck.options`.
- **Opt-in rule-category assertion (issue #2697).** The conservative default
  above means a layout that is genuinely clean under its PDK's own deck can
  never earn `clean` on its own. A caller who knows how many unique rule
  categories the deck declares for the given inputs (e.g. from a prior
  reviewed run) may vouch for it with `--expect-rule-categories N` (Python:
  `expected_rule_categories`; request field `expect_rule_categories`). This
  is *caller-supplied evidence*, not proof inferred from the RDB: it is only
  as trustworthy as the count you supply. After a successful run, `N` is
  compared with the number of **unique** names in `coverage.rule_categories`
  (duplicate declarations count once):
  - exact match: every declared category is recorded as checked, `coverage.known`
    is `true`, the `unmeasured_rule_execution` sentinel is absent, and zero
    findings give `status: "clean"` (exit 0). Findings still give
    `"violations"` (exit 3).
  - mismatch: the run fails (exit 1) with an error naming the expected and
    observed counts; no report is emitted.
  - a run that tolerated deck errors (`--allow-deck-errors`) can never
    satisfy the assertion, even if its partial RDB has `N` categories: the
    report stays `coverage_unknown` and records `satisfied: false`.
  - the assertion is recorded in the additive top-level `coverage_assertion`
    field: `{"kind": "expected_rule_categories", "expected": N, "observed": M,
    "satisfied": true|false}`. It is absent when the option is not given, and
    `--rerun` replays it from the committed report. Example:
    `klt drc layout.gds --engine klayout --deck-file deck.lydrc
    --expect-rule-categories 42 --format json`.
  - **a count cannot tell a swap from a match.** If one expected category
    is gated off and an unexpected one appears, the count still agrees and
    the run is graded `clean`. Prefer the set assertion below.
- **Opt-in rule-category set assertion (issue #2806).**
  `--expect-rule-categories-file PATH` (Python:
  `expected_rule_category_names=[...]`, the already-resolved names; request
  field `expect_rule_categories_file`, a path) vouches for the exact **set**
  of unique category names instead of only its size. It is the same kind of
  caller-supplied evidence as the count, graded identically when satisfied.
  - **Manifest format**: UTF-8, one exact category name per line;
    surrounding whitespace is trimmed, blank lines are ignored and duplicate
    lines are merged. Comparison is case-sensitive. There is **no** comment
    syntax and **no** glob expansion: a line `# M1.a` names the category
    `# M1.a`, and `M*.a` names the literal category `M*.a`. Names are
    compared after the same quote-stripping `coverage.rule_categories`
    applies, so write `W.1`, not `'W.1'`.
  - **Equality**: the unique names in `coverage.rule_categories` must equal
    the manifest's names exactly. Ordering and duplicate declarations do not
    matter. A missing name, an extra name, **or a same-size swap** fails the
    run (exit 1, no report) with a deterministic error listing the sorted
    names on both sides. For a manifest `A`/`B` and a deck that declared
    `A`/`C`, `--expect-rule-categories 2` passes but the set assertion fails:

    ```
    klt drc: rule-category coverage assertion failed: the deck's report declared a different set of rule categories than the expected set (--expect-rule-categories-file) vouched for (expected 2, declared 2). missing (expected, not declared): ["B"]; unexpected (declared, not expected): ["C"] -- ...
    ```
  - a satisfied set has the same effect as a satisfied count: zero findings
    give `clean` (exit 0), findings still give `violations` (exit 3). A run
    that tolerated deck errors can never satisfy it — the report stays
    `coverage_unknown` and records the mismatch (if any) instead of failing.
  - **A passed `--negative-control` is held to the manifest too (issue
    #8982).** A deck can declare a category only when it fires, so a layout
    that passes that rule declares nothing the equality above can compare: a
    finding-only category left out of the manifest is invisible on the clean
    run, which would be graded `clean` over a list that is not the deck's
    whole rule set. The control is the one place the omission shows. Any
    name in `negative_control.rules_found` that the manifest does not name
    fails the run (exit 1, no report) naming the sorted extras — before the
    layout under test is run. For a manifest of `A`/`B` and a fixture that
    fired `B` and `D`:

    ```
    klt drc: rule-category coverage assertion failed: the negative control 'bad.gds' fired rule categories the expected set (--expect-rule-categories-file) does not name: unvouched (control-fired, not expected): ["D"] -- the manifest is incomplete: a category the deck fires is missing from the vouched list, and one declared only when it fires is invisible on a layout that passes it (a category added to the deck, a changed --deck-var, or an unreviewed manifest?). Review the deck invocation and complete the expected category list.
    ```

    Add the missing names once you have reviewed them against the deck: the
    control proves only the names it fired, so the completeness of the list
    is still what your review vouches for. A `--negative-control-categories`
    name must be in the manifest as well. The count form takes nothing from
    this check — it has no names to compare — and unlike the mismatch above
    the error is **not** waived by `--allow-deck-errors`: a partial report
    may under-declare, but a finding the control fired is a category the deck
    executes however the main run went. `--check --rerun` replays the control
    and the embedded names, so a committed report re-verifies only while its
    control keeps firing names inside the recorded manifest. Under
    `--engine both` it is reported like any other native-side failure
    (`comparison.state` `engine_failed`, exit `4`, `reports.native` `null`).
  - the assertion is recorded in the additive `coverage_assertion` field
    with a **distinct `kind`**:

    ```json
    "coverage_assertion": {
      "kind": "expected_rule_category_names",
      "expected_names": ["S.1", "W.1"],
      "observed_names": ["S.1", "W.1"],
      "missing_names": [],
      "unexpected_names": [],
      "satisfied": true
    }
    ```

    The count variant (`kind: "expected_rule_categories"`, integer
    `expected`/`observed`) is unchanged. `--rerun` dispatches on `kind` and
    replays the **embedded** `expected_names`, so the original manifest file
    need not exist any more; `--check` is unaffected. A malformed or
    unknown-kind `coverage_assertion` in a committed report is a clean error
    (exit 1) before `klayout` is launched.
  - Example: `klt drc layout.gds --engine klayout --deck-file deck.lydrc
    --expect-rule-categories-file deck.categories.txt --format json`.
- <a id="finding-only-decks"></a>**Decks that declare a category only on a
  finding (issue #8979).** A deck may call `.output(...)` only inside a
  branch that depends on measured geometry — global density rules are the
  common shape:

    ```ruby
    if input(1, 0).area < input(2, 0).area * 0.3
      extent.output("R.1", "R.1 : layer 1/0 coverage below 30%")
    end
    ```

  A layout that passes such a deck declares **no** category at all, so on
  its own neither option closes the case: the set assertion fails with
  `missing (expected, not declared): ["R.1"]` (exit 1), and a negative
  control alone leaves the run `coverage_unknown` (exit 4). Combine the two
  in one run — `--expect-rule-categories-file` **plus** a
  `--negative-control` that passes — and a `missing` name is accepted when
  the control's report fired it (`negative_control.rules_found`): the
  control ran the same deck with the same options, so the rule demonstrably
  executes. The assertion is then satisfied, the name counts as checked
  (`coverage.rules_checked`), zero findings give `clean` (exit 0), findings
  still give `violations` (exit 3), and `coverage_assertion` records the
  evidence as the additive, sorted `"proven_by_negative_control"` key —
  absent whenever empty, so every other report is unchanged:

    ```json
    "coverage_assertion": {
      "kind": "expected_rule_category_names",
      "expected_names": ["R.1"],
      "observed_names": [],
      "missing_names": [],
      "unexpected_names": [],
      "proven_by_negative_control": ["R.1"],
      "satisfied": true
    }
    ```

    ```
    klt drc design.gds --engine klayout --deck-file density.drc \
        --expect-rule-categories-file density.categories.txt \
        --negative-control density-bad.gds --negative-control-categories R.1
    ```

  What the control does **not** change: a missing name it did not fire
  still fails (exit 1), and so does an `unexpected` name; the count form
  (`--expect-rule-categories`) takes no evidence from a control; a
  tolerated-error run is never satisfied; a narrowed selection is still
  gated as described below. `--check --rerun` replays the embedded names
  and the recorded control, so a committed `clean` report re-verifies as
  `match`.

  **Write that manifest by hand, and review it independently.** For a rule
  like the one above `--list-rule-categories` has nothing to list (it runs
  the deck on an empty layout, where the branch is not taken, and fails
  closed with exit 1) — so take the names from the deck's own `output(...)`
  calls under the switches you use, and review the list independently of
  any run you accept. The control proves only the names it fired. A
  finding-only rule the manifest leaves out is invisible on a layout that
  passes it — nothing in the report names it — unless the control fixture
  fires it: the run then fails closed naming it as unvouched (issue #8982,
  see the set assertion above). A rule that neither the layout under test
  nor the control fires stays invisible, so the completeness of the list is
  still exactly what your review vouches for.
- **Assertions on a narrowed GF180 selection (issue #8338).** With
  `--deck-var decks=all,-<tag>` the native deck runs every deck except the
  excluded group, and without an assertion the report stays
  `coverage_unknown` (exit 4) while still recording
  `native_deck.deck_selection` (with `omitted`) and `deck_output`. A
  matching `--expect-rule-categories` or `--expect-rule-categories-file`
  is satisfied only when the selection is fully measured: `omitted` is
  known and every selected deck started (`not_reached == []`). The
  assertion then carries `omitted_decks`, the excluded decks are listed in
  `coverage.skipped` as `not_selected`, and a zero-finding run is
  `clean_partial` (exit 0), never `clean`. If the registry could not be
  read or a selected deck never started, the assertion records
  `satisfied: false` with `unsatisfied_reason:
  "unmeasured_deck_selection"` and the run stays `coverage_unknown`. A
  count or set mismatch still fails the run (exit 1). On GF180MCU D, for
  example, `decks=all` declares 771 categories and `decks=all,-density`
  declares 763; `--expect-rule-categories 763` on the exclusion run gives
  `clean_partial`, and `771` fails with exit 1.

  **Control requirement.** `--list-rule-categories` lists declarations
  only; it cannot show that a rule ran, and a silent deck looks the same
  as a dead one. Take an exclusion run's expected count or set from a list
  reviewed for that selection, and back it with a control run on the same
  `decks=` selection over a fault fixture that must fire a named category.
  For example, a 0.1 µm-wide metal1 rectangle must report `M1.1` (exit 3).
- <a id="where-the-expected-names-must-come-from"></a>**Where the expected names must come from.** Neither assertion proves rule
  execution independently. The count or set must be established
  *independently of the layout you are accepting*: **copying
  `coverage.rule_categories` from the very run you are accepting is
  circular**, since it vouches for whatever that run did.

  Since issue #5444 klt can produce that list for you:
  [`--list-rule-categories`](#--list-rule-categories) runs the same deck,
  under the same `--deck-var` set, against a *tool-generated empty layout*
  and prints the categories it declares — one name per line on stdout, so
  the output *is* an `--expect-rule-categories-file` manifest. That is not
  circular: the empty layout carries nothing from your design, and the
  assertion still fails closed on your real layout.

  What the listing establishes and what it leaves to you:
  - **Data-dependent declarations are still yours to review.** Some decks
    declare a category only inside a branch that depends on the layout
    itself — e.g. only when a measured area exceeds a limit (so the category
    exists only when it also has findings), or only when an optional marker
    layer is present. Such a branch is never taken on an empty layout, so
    `--list-rule-categories` omits that category, and the assertion then
    reports it as `unexpected` on a layout that does exercise it. The set
    assertion's fail-closed `missing`/`unexpected` names are what identify
    these per layout; review them rather than widening the manifest blindly.
    A category that exists only when it fires is the case
    [issue #8979](#finding-only-decks) covers: add it to the manifest by
    hand and let a passed negative control prove it.
  - **Deck variables.** A `--deck-var` that gates nothing (e.g. a thread
    count) is recorded in `provenance.deck.options` and need not change the
    expectation; but a variable that selects rule groups, a metal stack or
    feature switches *does* change the declared set — which is why a listing
    records the `deck_vars` it was made under and is valid only for them. Do
    not assume deck variables in general are irrelevant.
  - **Deck revision.** A list is only valid for the deck revision it came
    from. Re-derive it when the deck changes.

  Reading the deck's own `output(...)` calls under the switches you use
  remains a valid (if laborious) source, and is the only one for a deck that
  cannot run on an empty layout at all.
- **Partial layer coverage information.** External scripts are opaque to
  the curated rule table, so layer/deck-specific legacy coverage arrays
  remain empty. They do not claim that nothing or everything was checked.
  See the [common coverage contract](../coverage-contract.md).

- **`check` is always `"external"` and `layer` echoes the rule id.** An RDB
  report's `<category>` has no structured `width`/`space`/... check-kind
  identity or separate layer name the way this repo's own `DrcRule` does —
  only whatever the deck's own `report(...)`/`.output(...)` calls named.
- **Per-instance attribution is the containment rule alone.** `source_cell`/
  `source_path` are filled by the instance-tree walk the curated engine
  starts from (see "Per-instance attribution" below): a marker whose `bbox`
  lies wholly inside one placed instance carries that instance's cell name
  and placement path. Markers contained in no single instance — top-level
  geometry, or a `bbox` straddling an instance boundary — stay `null`/`null`
  with the top `cell` as the only honest attribution, and so do markers the
  deck reported under an RDB `<cell>` other than the selected top cell
  (their coordinates are in another frame than the walk's). Those markers
  get their chip location in the separate fields described in the next
  bullet. An RDB item carries no rule or layer identity, so the curated
  engine's ownership test is not available here: a marker that merely lands
  inside an instance is filed under it, even when that instance drew none of
  it — so `source_cell` says where the marker landed, not who drew it, and an
  overlapping instance can take a stock cell's own marker (issue #11092;
  see "Per-instance attribution" below).
- **Child-cell markers: `placement_count` and `top_bbox`** (issue #11127).
  In `run_mode=deep` a deck reports most markers under a child cell, with
  `bbox`/`polygon` in that cell's frame, unlike the curated engine's top-cell
  coordinates. Every violation whose `cell` is not the selected top cell also
  carries:
  - `placement_count` — how many times the marker is placed under the top
    cell, counting each array member and each nesting path;
  - `top_bbox` — the marker's `bbox` under one of those placements (rotation,
    mirroring, magnification, nesting and arrays applied), in top-cell
    database units: the placement giving the lowest
    `(left, bottom, right, top)`, so it is the same on every run. At an angle
    that is not a multiple of 90 degrees it is the box around the rotated
    `bbox`.

  Placements are read from the input layout, not from the RDB report, so a
  deck that narrows its own source (`clip`, `touching`) does not narrow the
  count. Both fields are absent on top-cell markers. Both are `null` when the
  marker has no coordinates, when `cell` does not match exactly one layout
  cell placed under the top cell, or when the placements of a **cell
  variant** are not determined.

  KLayout's deep mode splits a cell when an operation depends on how it is
  placed, and reports `NAME:<variant>` (`inv:m0`, `inv:r90`, `inv:r0*2`,
  `inv:r0;r90`). A variant covers only some placements, and the report does
  not say which operation made the split. For example, `r0` means R0 alone
  after an edge-angle filter, but also R180 and both mirrors after an
  x/y-anisotropic sizing. A variant is located only when every split KLayout
  could have made from the variant names in the report selects the same
  placements. Mirrored or 180-degree siblings (`inv:m0`, `inv:r180`), as in
  a standard-cell block, settle it. A lone `inv:r0` beside mirrored
  placements stays `null`. Grid variants from deep-mode snapping
  (`r0(-0.002,0)`) depend on a grid the report does not record: if the report
  names any, no variant is located. One case cannot be detected: an off-grid
  placement in a snapping deck whose own variant has no marker anywhere in
  the report would still be counted.
- **`bbox`/`polygon` fidelity depends on the RDB value kind.** Every
  coordinate pair embedded in an item's reported geometry contributes to
  `bbox` (converted from the RDB's micrometre user units back to the input
  layout's own database units); `polygon` is populated only for a value
  reported as a plain closed polygon (`polygon: (x,y;x,y;...)`) — every
  other kind (`edge-pair:`, `box:`, `edge:`, ...) still bounds `bbox` but
  leaves `polygon` `null`, matching the curated engine's own "`null` if the
  check produced a degenerate edge pair" convention for the analogous case.
- **sky130A.lydrc's own `FEOL`/`BEOL` rule-group toggles are hard-coded Ruby
  locals, not `-rd`-settable script variables** — verified for issue #747 by
  running the golden-pair manifest's sky130 fixtures against a real,
  `volare`-fetched `sky130A.lydrc`: the script literally sets `FEOL = false`
  / `BEOL = true` (its own "do not change" comment) a few lines into the
  file, and there is no `$`-prefixed global this engine's `-rd` mechanism
  can override to flip it. **This means `--engine klayout` against sky130's
  default-resolved deck never checks any front-end-of-line rule** (poly,
  diff/difftap, tunm, vpp, capm, ...) **at all, regardless of what the
  input layout actually draws** — only back-end-of-line rules (li, mcon,
  m1, and everything after `if BEOL` in the script) are ever evaluated by
  this invocation shape. A caller relying on this engine as a ground-truth
  oracle for a FEOL-layer rule gets a silent `"clean"` for that layer's
  violations, not a warning — the same trap issue #747's own golden-pair
  cross-check hit and had to record as `expected_disagreement` rather than
  "fix" (there is nothing in the curated deck to fix; the native deck
  simply never ran that check). See `tests/golden_deck/README.md` for the
  concrete rule ids affected.
- **`met2`/`via1` (met1<->met2) rules live in a *different* script file,
  `sky130A_mr.drc`, not `sky130A.lydrc`.** `sky130.py`'s own `met2.width.1`/
  `met2.space.1`/`via.width.1`/`via.space.1` were transcribed from
  `sky130A_mr.drc` (a separate, standalone rule-deck script — see that
  module's own "met2/via rule coverage" provenance note), which
  `pdk.drc_deck_file()`/this engine's resolver never reaches (it only
  resolves `<variant>.lydrc`, i.e. `sky130A.lydrc`, per its own naming
  convention above). This is a *provenance* difference, not a coverage gap:
  the resolved `sky130A.lydrc` does carry its own met2/via1 rules in its
  `BEOL` block (`m2.1`, `m2.2`, `m2.5`, `via.1a`, ...), so cross-checking
  against it is meaningful — it is simply checking that file's rules, not
  the `sky130A_mr.drc` text these four were transcribed from. Verified for
  issue #747 against a real install: `met2.width.1`/`met2.space.1` agree
  with the native deck outright (tripping `m2.1`/`m2.2` respectively),
  while `via.width.1`/`via.space.1` disagree on their *clean* fixture
  (before issue #2388's `threshold_max_dbu` backfill) because `sky130A.lydrc`'s `via.1a` demands an **exact** 0.15um square
  (`edges.without_length(0.15)`, i.e. min *and* max) where this engine's
  `width_check` enforces only a minimum — recorded as an
  `expected_disagreement` in `tests/golden_deck/sky130/manifest.json`. A
  caller who specifically needs the `sky130A_mr.drc` formulation of these
  rules would have to point `--deck-file` at that file explicitly.

### `"enclosing"` / `"enclosed"` also catch zero-overlap escapes

`Region.enclosing_check`/`enclosed_check` only measure the *facing edges* of
shapes that already face each other — a shape (or part of a shape) of the
"enclosed" layer that has **no** spatial overlap with the "enclosing" layer
produces no facing edges at all, so the raw primitive reports nothing for it.
That is the *worst* case an enclosure rule exists to catch (zero enclosure,
not just insufficient margin), so `klt drc` does not rely on the primitive
alone: for every `check: "enclosing"`/`"enclosed"` rule, it additionally
flags whatever part of an otherwise-interacting enclosed shape escapes the
enclosing layer entirely — under the *same* rule id, alongside the
`enclosing_check`/`enclosed_check` edge-pair violations (see
`violations[].check` below; both violation kinds share the same `"check"`
string).

This is scoped to shapes of the enclosed layer that overlap the enclosing
layer *somewhere* (i.e. `other_layer.interacting(layer) - layer`, not a
blanket `other_layer - layer`) rather than every zero-overlap shape
unconditionally: some rules approximate an official DRM rule that is really
scoped to one sub-population of a shared layer (e.g. gf180mcu's
`poly2.enclosing.contact.1` and `comp.enclosing.contact.1` both check the
*same* `Contact` layer, against Poly2 for gate contacts and Comp for
diffusion contacts respectively — an ordinary diffusion contact has zero
overlap with Poly2 by design, not by defect, and a plain not-inside check
over the whole layer would flag every contact in every real layout against
whichever rule doesn't apply to it). Scoping to shapes that already interact
with this rule's enclosing layer keeps the fix targeted at genuine escapes
of a feature the rule already covers, at the cost of not detecting a shape
that is 100% disjoint from the enclosing layer everywhere (no part of it
interacts at all) — a residual gap tracked as a known limitation, since
closing it fully requires compound/connectivity-scoped layer expressions
this engine does not evaluate (see "Coverage" below).

### `"enclosing_adjacent"`: the two-adjacent-edges enclosure rules

`sky130A_mr.drc` pairs each primary cut-enclosure rule with a larger one that
applies to two *adjacent* edges (`li.5`, `m1.5`, `via.5a`, `m2.5`, `via2.5`,
`via3.5`). The
curated deck models them with `check="enclosing_adjacent"`, which follows the
runset exactly: the cut edges enclosed by less than the threshold
(`enclosing_check(..., projection).second_edges`) are tested for a corner,
and every cut touching a corner is one violation (reported as a polygon, once
per cut). So a cut is **legal** when its short sides are one side or two
*opposite* sides, and **flagged** when two adjacent sides are both short.
A cut with no facing metal edge at all is not reported here; the primary
`enclosing` rule already reports an escape.

`via2.5` is applied to met2 (`met2.enclosing_adjacent.via2.1`): the official
rule's message says "m3" but its code reads `m2.enclosing(via2, ...)`.
The contact level carries the same rule three times (issue #10366):

| deck rule | official id | margin | cut operand |
| --- | --- | --- | --- |
| `li1.enclosing_adjacent.licon1.1` | `li.5` (`sky130A_mr.drc`) | 0.08 um | `licon.not(areaid_ce)` |
| `met1.enclosing_adjacent.mcon.1` | `m1.5` (`sky130A_mr.drc`) | 0.06 um | `mcon.not(areaid_ce)` |
| `tap.enclosing_adjacent.licon.1` | `licon.7` (`sky130A.lydrc`) | 0.12 um | `licon.not(areaid_ce)`, in isolated tap |

All three are periphery rules (flag `P` in the SkyWater rule table), so a
core-cell contact is outside them: the `areaid:ce` exclusion is applied with
`other_layer_subtract`, and for `li.5`/`m1.5` it is the runset's own operand.
`licon.7` exists only in `sky130A.lydrc`, in a group that file keeps switched
off (`FEOL = false`), and its expression there measures every tap. The rule
table publishes it narrower, as "enclosure of licon by one of two adjacent
edges of isolated tap", and the deck follows the table: the rule reads the
tap polygons that do not abut diffusion (`layer_selection:
sky130_isolated_tap`) and drops `areaid:ce` cuts. A layout whose taps are all
butted grades it `inapplicable` (`inapplicable_empty_checked_region`).
When the rule runs, `coverage.approximated_rules` states that it excludes
the whole tap polygon if any part touches diffusion.
The runset states `licon.7` as "one of 2 opposite edges", and the deck rule
evaluates that form (`opposite_pair_cut_dbu` on the rule, 170 dbu): the parts
of the cut's edges that are *not* short must still face each other across the
cut along a common span. This is the same verdict as "no two adjacent edges
both short" while each side's margin is constant, but not where the tap steps
along a side. A tap 90 nm from part of every side, with no two short segments
touching, is a `licon.7` finding and would pass the short-corner test; a tap
short on part of two adjacent sides, whose other parts still oppose clear
edges, passes `licon.7` and would fail it. `li.5`, `m1.5` and the via rules
keep the short-corner test of their own source expressions. Only cuts with a
short edge are candidates, so an off-size cut with ample margins is left to
`licon1.width.1`. Edges more than 170 dbu apart never pair, so an oversized
cut with even one short side is a `licon.7` finding too, as in the source. A
flush edge counts as short, so a rectangular cut flush with its conductor on
two sides that meet at a corner is a finding; flush on two opposite sides (a
minimum-width `li1` strap) is legal. `li1.enclosing.licon1.1` and
`tap.enclosing.licon.1` keep
their zero threshold to catch cuts that escape their conductor. A partly
escaping cut can trigger both checks if two adjacent edges are short.

Measured against open_pdks `f6eeac7d` with KLayout 0.30.12, `li.5` and `m1.5`
report the same counts as their source expressions, and all three rules
report 0, on all 442 `sky130_fd_sc_hd` and 70 `sky130_fd_sc_hvl` cells, the
28 `sky130_ef_io` cells, the 266 `sky130_fd_pr` cells, a
`sky130_sram_1kbyte` macro and this repo's GCD macros. The unnarrowed
`sky130A.lydrc` expression for `licon.7` reports 352 cuts on 80
`sky130_fd_pr__rf_*` cells and 8580 on that SRAM macro, every one in a tap
butted against diffusion; on an isolated tap it and the deck rule agree.
Not checked: the other sides of a butted tap, which Magic holds to 0.12 um
(its `surround` counts the butted diffusion as enclosure).
`coverage.unmodeled_rules` lists `ct.4` (no curated rule), so a `clean` verdict is not read as covering it.

### `"via_side_overlap"`: the conditional via side overlap (gf180mcu `Vn.3d`/`Vn.4c`, issue #10348)

The gf180mcu runset's `via_rule_3d` (`Vn.3d`, the metal below the cut) and
`via_rule_4c` (`Vn.4c`, the metal above it) are one statement, at any metal
width: a cut side that the metal overlaps by **less than 0.04 um** requires
**0.06 um** on the cut's *adjacent* sides. Two adjacent triggering sides are a
violation outright, two *opposite* triggering sides are legal, and so is a cut
with no triggering side. A side at exactly 0.04 um does not trigger and an
adjacent side at exactly 0.06 um passes. The rule reads nothing into the
metal's width, which is what tells it apart from the narrow-line end-of-line
`Vn.3c`/`Vn.4b` (still unmodeled), and it reports nothing for a cut side with
no facing metal edge: an escape is the plain `"enclosing"` rule's to report.

`check="via_side_overlap"` is that statement's own four edge operations, run
through `klayout.db`. `DrcRule.threshold_dbu` is the adjacent-side minimum
(0.06 um) and `DrcRule.via_side_overlap_spec` carries the trigger
(`ViaSideOverlapSpec(trigger_dbu=40)`, 0.04 um), which `--list-rules` shows as
`via_side_overlap: {"trigger_um": 0.04}`. Eight rules cover Via1-Via4 on both
metals of the 5LM stack (`metal1.via_side_overlap.via1.1` for `V1.3d`,
`metal2.via_side_overlap.via1.1` for `V1.4c`, and so on up to
`metal5.via_side_overlap.via4.1` for `V4.4c`), and their markers are the
runset's: one per polygon of its `l1.or(l2)` -- the strip between an
adjacent cut side and the metal edge that falls short of 0.06 um, the whole
cut when two adjacent sides trigger, and both as two markers when one cut
has a triggering corner and a short adjacent side, so a count here is the
native deck's. `"enclosing_adjacent"` above is the
single-threshold special case and cannot hold both values. The first
operation is a facing-edge check, so it takes the `"enclosing"` reduction
of issue #9785 when that pays.

`ViaSideOverlapSpec.marker_enlarge_um` (issue #11309) grows each marker by
that distance before the two terms are joined. gf180mcu's contact rule
`CO.6b` (`contact.rb`) is the `Vn.3d` statement on `contact.not(sramcore)`
with `.polygons(0.001.um)`, which the runset applies as a one-database-unit
enlargement: the strip beside a short adjacent side reaches the cut it sits
against and the OR makes one marker of them, where the via rules report two.
`metal1.via_side_overlap.contact.1` carries `marker_enlarge_um: 0.001` and
`other_layer_subtract` for the `SramCore` exclusion; the via rules leave it
at `0.0`, so their markers are unchanged.

Until issue #10348 neither id was transcribed and both were disclosed as
narrow-metal end-of-line companions: `klt gen spiral_inductor` landings and
the `examples/row-mix-gf180` layout read `clean` here while the foundry
runset flagged them. `tests/test_drc_gf180mcu_via_side_overlap.py` runs the
issue's margin fixture at every via level and re-runs the unmodified runset
where a `klayout` binary and a gf180mcuD install are available;
`tests/test_drc_gf180mcu_contact_eol.py` does the same for `CO.6b`.

### `"eol_overlap"`: a cut at the end of a narrow line (gf180mcu `CO.6a`, issue #11309)

`rule_decks/contact.rb`'s `CO.6a`: a Metal1 line at most 0.34 um wide must
extend 0.06 um past a contact at its end. The runset finds the line with
`metal1.width(0.34.um + 1.dbu).with_length(0.24.um, nil, both)` -- two
facing edges at most 0.34 um apart, each at least 0.24 um long -- and its
ends as the Metal1 edges shorter than 0.34 um that join one edge of each
orientation and are neither of them; `contact.edges.enclosed(<ends>, 0.06.um,
projection)` then reports each contact edge an end overlaps by less than
0.06 um.

`check="eol_overlap"` is those edge operations in `klayout.db`.
`DrcRule.layer` is the conductor and `other_layer` the cut;
`DrcRule.threshold_dbu` is the end overlap (0.06 um) and
`DrcRule.eol_overlap_spec` (`EolOverlapSpec(narrow_width_dbu=340,
side_length_dbu=240, eol_length_dbu=340)`) the three line selections, which
`--list-rules` shows as `eol_overlap: {"narrow_width_um": 0.34,
"side_length_um": 0.24, "eol_length_um": 0.34}`. A line more than 0.34 um
wide -- a strap -- is never measured, whatever the end margin, and neither is
a cut side, which faces no end edge: the side margins stay `CO.6`'s (0.005
um) and `CO.6b`'s. The bounds are the runset's own: a line exactly 0.34 um
wide qualifies (the width check takes one unit more), but its end edge is
then 0.34 um long and no end edge, so a contact at such a line's end is not
reported. There is no `SramCore` exclusion, and the conductor is drawn
Metal1 (34/0) alone, as `CO.6` reads it; the runset's `metal1` includes
dummy Metal1 (34/4), so a line completed by dummy still reports here.

Until issue #11309 the id was disclosed as an end-of-line companion (issue
#3968) and a contact 0.03 um from the end of a 0.30 um line read `clean`
here while the foundry runset flagged it. The via rules `Vn.3c`/`Vn.4b`
are the same statement on a via with 0.28 um sides and stay untranscribed.
`tests/test_drc_gf180mcu_contact_eol.py` runs the issue's fixtures and
re-runs the unmodified runset where a `klayout` binary and a gf180mcuD
install are available.

### `"butted_enclosed"`: a cut on butted diffusion (gf180mcu `CO.5a`/`CO.5b`, issue #11309)

A butted pair is one `Comp` split between the two implants.
`rule_decks/contact.rb`'s `CO.5a` takes `ncomp.interacting(pcomp).
not_overlapping(pcomp)` -- the N+ diffusion that touches the P+ one without
sharing area with it -- and requires it to enclose every contact touching it
by 0.10 um, euclidian; `CO.5b` mirrors it on `pcomp`. A contact beside the
butting edge but on the other implant is the mirrored rule's to report, and
where the implants overlap the diffusion under both is not a butted pair.

`check="butted_enclosed"` resolves its own layers, like the operand checks
below: `DrcRule.layer` is the cut and `DrcRule.region_spec` a
`ButtedDiffusionSpec` naming the shared `diffusion`, the `implant` whose
butted polygons enclose the cut, and the `other_implant` it butts against
(`--list-rules`: `butted_diffusion: {"diffusion": "22/0", "implant": "32/0",
"other_implant": "31/0"}`). `contact.butted_enclosed.nplus.1` (`CO.5a`) and
`contact.butted_enclosed.pplus.1` (`CO.5b`) report one edge pair per contact
edge within 0.10 um of the butted implant's boundary. An absent context
layer is an empty region, never a skipped input: with no butted diffusion
in the stream the rules have nothing to measure and are graded inapplicable
(`inapplicable_empty_checked_region`). `CO.9`, the contact straddling the
butting edge, is a separate rule and stays untranscribed.

Until issue #11309 both ids were disclosed as unmodeled and a contact 0.05
um from the butting edge read `clean` here. `tests/test_drc_gf180mcu_contact_butted.py`
runs the issue's fixtures and re-runs the unmodified runset where a
`klayout` binary and a gf180mcuD install are available.

### Required containment for single-population cuts (`require_containment`, issue #2726)

The zero-overlap escape term above is deliberately scoped with
`Region.interacting`, so a cut that touches the enclosing layer nowhere is
invisible to it. For a **single-population** cut layer -- a `ViaN` that must
always sit on both adjacent metals -- a deck can opt in with
`DrcRule(require_containment=True)` on an `"enclosing"`/`"enclosed"` rule.
Contract:

- Every merged cut shape under the selected cell (hierarchy included) must lie
  entirely inside the merged conductor; the escaped part (`cut - conductor`) is
  reported as a polygon violation under the rule's `id`. There is no
  interaction pre-filter, so an edge-only touch, a sliver of overlap, a cut over
  a hole, or a cut on empty space all fail.
- `threshold_dbu` is still an ordinary margin (deficient margin fails,
  equality passes); `0` means pure geometric containment and exact boundary
  coincidence passes.
- If cuts exist but the conductor layer is absent from the stream (or has no
  shapes under the selected cell), the rule is **checked** against an empty
  conductor and every cut is reported; the absent layer does not appear in
  `coverage.layers_checked`. With no cut shapes the rule is vacuous
  (inapplicable), exactly as before.
- It is valid only on `"enclosing"`/`"enclosed"` with an `other_layer` and no
  `derived_layer`; anything else raises `DrcError` before layer-presence
  shortcuts apply. The default (`False`) keeps the #318 behaviour, so shared
  populations such as gf180mcu Contact vs Poly2/Comp are unaffected.

### `report_escapes=False` — extension rules without the escape term (issue #3001)

The #318 zero-overlap escape term (above) is right for a *containment* rule
(a cut must sit inside its conductor) and wrong for an *extension* rule whose
enclosed layer is legitimately wider than the enclosing one in other
directions. gf180mcu's `SB.10` (`sab.enclosed(poly_sab, 0.22)`: poly must
extend 0.22 um past the SAB edge) is the case: a correct SAB-blocked poly
resistor has SAB overhanging the poly sideways, and the default escape term
would flag that overhang on every cell. A `DrcRule` with
`report_escapes=False` reports only the marginal facing-edge shortfall —
exactly the DRC-DSL statement, which has no escape term. The default (`True`)
keeps every other rule's behaviour unchanged; the flag is ignored by every
check kind except `"enclosing"`/`"enclosed"`.

The `sg13cmos5l` deck opts in for all eight via-stack relationships (cut /
lower / upper): Via1 Metal1/Metal2, Via2 Metal2/Metal3, Via3 Metal3/Metal4,
TopVia1 Metal4/TopMetal1. The lower sides reuse the existing
`metalN.enclosing.viaN.1` rules (thresholds and provenance unchanged); the
upper sides are new curated rules `metal2.enclosing.via1.1`,
`metal3.enclosing.via2.1`, `metal4.enclosing.via3.1` at threshold 0 -- a
topology assertion, with no foundry margin invented for them (TopVia1's upper
side is the existing `topmetal1.enclosing.topvia1.1`).

Remaining limitations: `Cont` against `Activ | GatPoly` (Contact layer `6/0` is
still unread by the sg13cmos5l deck) needs compound-region/population
semantics and is **not** covered; other PDKs' via stacks have
not been reviewed for this opt-in and keep the legacy behaviour. The sg13g2
deck opts in for every cut side it models (issue #5916): Cont's Metal1 upper
landing (new curated `metal1.enclosing.cont.1`), Via1-Via4's modelled lower
landings plus new curated upper landings (`metal2.enclosing.via1.1`,
`metal3.enclosing.via2.1`, `metal4.enclosing.via3.1`, `metal5.enclosing.via4.1`),
TopVia1 both sides, and TopVia2 both sides; its `mim.enclosing.topvia1.1`
keeps the legacy behaviour (TopVia1 is shared between the MIM-cap population
and ordinary Metal5->TopMetal1 routing) and its Cont lower side stays
uncovered exactly as sg13cmos5l's does above.

gf180mcu is opted in (#5915) on every single-population cut side:
`metal1.enclosing.contact.1`, `metal1.`/`metal2.enclosing.via1.1`,
`metal2.`/`metal3.enclosing.via2.1`, `metal3.`/`metal4.enclosing.via3.1` and
`metal5.enclosing.via4.1` (plus the pre-existing non-cut
`ldmos_xtor.enclosing.mvpsd.1`). Four sides stay on the legacy behaviour
because the cut lands on one of several disjoint populations and the engine
has no compound-layer expression for "one of": `poly2.enclosing.contact.1` /
`comp.enclosing.contact.1` (a contact lands on poly2 *or* comp), and
`metal4.enclosing.via4.1` / `mim.enclosing.via4.1` (a MiM via4 lands on the
`mim` plate rather than on Metal4). A fully orphan cut is therefore still not
reported by those four rules. sky130 is opted in (#5737) on eight single-population sides
(`li1.enclosing.licon1.1`, `met1.enclosing.mcon.1`,
`met1.`/`met2.enclosing.via.1`, `met2.`/`met3.enclosing.via2.1`,
`met4.enclosing.via3.1`, `met5.enclosing.via4.1`). Seven sky130 cut sides stay
on the legacy behaviour because each is one of several disjoint populations:
`diff.`/`tap.`/`poly.enclosing.licon.1` (a diffusion licon never touches
poly), `met3.enclosing.via3.1` and `capm.enclosing.via3.1` (a capm via3 lands
on capm, not met3), `met4.enclosing.via4.1` and `capm2.enclosing.via4.1`
(likewise for capm2).

asap7 has **no** cut-containment gap, and `require_containment` does not apply
to it: it is a native KLayout DRC-DSL deck (`decks/asap7.drc`), not a curated
`DrcRule` deck, and carries no `enclosing`/`enclosed` rule of the curated kind.
Its via-level containment rules already report a fully orphan via:
`V1.AUX.1`-`V3.AUX.1` and `V4.AUX.1`-`V7.AUX.1` are
`via.not_inside(lower & upper)`, `V8.AUX.1`/`V9.AUX.1` the same against
`M8 & M9` / `M9 & PAD`, and `V0.AUX.1` flags a V0 that does not interact with
M1 and LISD/LIG. (A hand-drawn `V1` with no `M1`/`M2` nearby reports
`V1.AUX.1` under `--engine klayout`.) The per-side `*.EN.*` rules there only
measure a margin on vias that already land, so they need no flag.

#### Verifying "zero new findings" for a `require_containment` opt-in (issue #6174)

Every `require_containment` opt-in (#5883 family: #5737 sky130, #5915 gf180mcu,
#5916 sg13g2) is gated on "zero new findings on the existing corpus". (asap7 sits
under the same #5883 umbrella but needs no opt-in -- see above -- so the recipe
reaches it only when a new asap7 rule is added.)
That corpus is **two** trees, and `tests/corpus/<pdk>/` alone is the smaller
one for most PDKs (`tests/corpus/` has no sg13g2 tree at all, yet the repo
tracks ten real sg13g2 layouts). Enumerate both:

```bash
ls tests/corpus/<pdk>/                                  # fixture corpus
git ls-files 'blocks/<prefix>*/output/*.gds*'           # mirrored block layouts
```

`<prefix>` is the PDK's block-directory prefix, which is not always the PDK
name: `sg13g2-` (and `sg13cmos5l-` for the sg13cmos5l deck), `gf180-` plus the
`gf180mcu_fd_sc_mcu*` cells, `sky130-` plus the `sky130_fd_sc_hd__*` cells,
`asap7-`. Run `git ls-files 'blocks/*/output/*.gds*'` unfiltered and read the
directory names if in doubt. Then run `run_drc(path, "<pdk>")` on every layout
at the merge base and at the PR head, and report **any layout whose
`rule_counts` changed**, naming the rule and the before/after count.

Pre-existing violations are baseline, not new findings: the `blocks/` layouts
are snapshots mirrored from the downstream canary repos by
`.github/workflows/refresh-canaries.yml` and several are known-violating, so
nothing gates on their DRC status. Only the delta attributable to the new rule
counts, and a delta there is evidence to triage (a true positive belongs
upstream in the canary repo, not in a waiver here), not an automatic blocker.
A mirror's known findings are recorded in its own `blocks/<slug>/NOTE.md`
under "Known DRC findings" (format in `blocks/README.md`, pinned to the
staged file's sha256 and re-checked by `tests/test_gallery_block_drc_findings.py`);
the li.5 / licon.7 / m1.5 findings #10413's rules raised on three sky130
mirrors are kept that way (issue #10427).
Worked example: opting sg13g2 in (PR #6065) added `metal2.enclosing.via1.1: 0
-> 12` on `blocks/sg13g2-bandgap/output/bandgap_amp.gds` only; all 12 are true
positives (250 x 250 dbu Via1 centred on a Metal2 boundary, half outside) and
the other nine sg13g2 layouts were unchanged.

### Sized/derived-layer rules (`DerivedLayer`)

Some DRM rules are defined against a derived geometry rather than a single
drawn `(layer, datatype)` — e.g. gf180mcu's `MIMTM.1` is measured to the MiM
stack's "virtual bottom plate": its purpose-drawn top-plate layer (`FuseTop`)
oversized by a fixed margin, restricted to wherever the bottom-plate
conductor (`Metal4`) already comes near it. `DrcRule`'s optional
`derived_layer` field (a `DerivedLayer(base, sized_by_um, intersect_with,
mode)`, issue #345) expresses exactly this: the checked region becomes a
computed combination of drawn layers instead of `layer`'s own raw drawn
shapes. `layer` stays required and continues to name the rule's reporting
identity (`violations[].layer`, `coverage`), independent of
`derived_layer`'s inputs — except in `"scope_other"` mode, where
the raw `layer` is what the selected `other_layer` shapes are measured
against.

`mode` selects which combination:

| `mode` | Checked region | Used by |
| --- | --- | --- |
| `"sized_intersection"` (default) | `intersect_with.interacting(base) & base.sized(sized_by_um)` — only shapes of `intersect_with` that already touch the *unsized* `base` region somewhere, clipped to `base`'s outline oversized by `sized_by_um` | gf180mcu `mim.space.1`, `mim.no_overlap.via3.1` |
| `"scope_other"` | A two-layer check requires `intersect_with` to build the zone and `other_layer` to supply the polygons. It measures polygons sharing area with the zone against raw `layer` shapes. Boundary contact alone selects nothing (#11285). | gf180mcu `mim.enclosing.via4.1` |
| `"overlapping"` | `base.overlapping(intersect_with.sized(sized_by_um))` — whole `base` polygons that share **area** with the (optionally guard-banded) second layer | gf180mcu `comp.width.mv.1`, `comp.space.mv.1` |
| `"not_interacting"` | `base.not_interacting(intersect_with.sized(sized_by_um))` — whole `base` polygons that do not touch it at all | gf180mcu `comp.width.1`, `comp.space.1` |
| `"union"` | `base + intersect_with` — the boolean join of both layers (`sized_by_um` unused); the rule is skipped only when **both** inputs are absent, so geometry on either layer alone is still checked | sg13g2 `activ.enclosing.cont.1` |
| `"implicit_implant"` | The union of `base & intersect_with` and the portion of `base` outside all `implicit_exclude` layers. Absent masks contribute empty regions. | sg13g2 N+ Activ NWell enclosure and external spacing |

An unknown `mode` is a `DrcError` naming the rule id, not a silent fallback
to the default.

`"union"` (issue #2688) is the one mode that *enlarges* the checked region.
It exists because dropping a `.join(X)` term from an official rule's
enclosing region is not a conservative approximation the way dropping a
`.not(X)` carve-out is: sg13g2's `Cnt.c` measures Cont enclosure against
`Activ.drawing` (1/0) joined with `Activ.mask` (1/20), and IHP's own HBT
PCell (`npn13G2`) supplies its contact enclosure on `Activ.mask`. Checking
`Activ.drawing` alone reported two violations per HBT instance inside a
vendor PCell the caller cannot edit. A stream drawing only `Activ.mask` is
now checked (and reports `Activ.mask` geometry under the rule's stable
`layer: "Activ.drawing"` identity); a stream drawing neither Activ layer
skips the rule as `inapplicable` (`no_applicable_geometry`). The input
stream is never modified — the join is computed in memory.

`DrcRule.other_layer_selection` (also issue #2688) narrows a two-layer rule's
`other_layer` side to a whole-polygon sub-population. One value, `"squares"`,
keeps the *merged* `other_layer` polygons that are squares
(`Region.squares()`, the complement of the DRC-DSL `non_squares` selector),
so contact bars are neither margin-checked nor reported as escapes by that
rule. `activ.enclosing.cont.1` uses it to match `Cnt.c`'s `cont_sq`
selection. It remains a **corrected subset** of `Cnt.c`, not an equivalent:
the official rule's `DigiBnd`/`SRAM` (separate 0.05um/0.006um rules),
`svaricap`, and `EdgeSeal` carve-outs are not modelled, so this rule can
still over-report (never under-report) contacts inside those regions.

`"not_butted"` (issue #7970) is the other value: on a `derived_layer` rule
it drops every `other_layer` polygon that touches a butted diffusion pair,
gf180mcu's `nplus.not_interacting(ncomp_butted)`. See "Butted-diffusion
exclusions" in the gf180mcu section below.

`DrcRule.other_layer_subtract` (issue #7954) subtracts drawn layers from a
two-layer rule's `other_layer` region before the rule runs, so every term
of the rule sees the subtracted operand: the `Region.*_check` edge pairs,
and for `"enclosing"`/`"enclosed"` the zero-overlap escape term as well. It
transcribes a foundry `cut.not(marker)`: gf180mcu's
`comp.enclosing.contact.1` checks `Contact` minus `SramCore` (108/5), the
PDK deck's `contact.not(sramcore)`.
The subtraction is geometric — a cut straddling the marker keeps its
unmasked part, which is still measured — and each marker is read through
the hierarchy the way `other_layer` itself is. An absent marker layer is an
empty region: nothing is subtracted and the rule is never skipped.
`coverage.deck_layers` and the rule's `klt deck rules` entry both list the
subtraction layers. A `Dualgate` shape overlapping only `SramCore` produces
no CO.4 voltage-domain warning. Overlap with the checked `Comp` or `Contact`
layers can still trigger the warning. CO.4 reports violations on `Comp` at
its 0.07 µm enclosure threshold. A rule that subtracts without naming an
`other_layer` raises a `DrcError` that names the rule.

`DerivedLayer.subtract` and `DrcRule.other_derived_layer` (issue #11308)
extend both to a rule whose **two** operands are boolean combinations of
drawn layers. `subtract` names drawn layers carved out of a derived region
after its mode and context stages, with the same semantics as
`other_layer_subtract`: a geometric clip, read through the hierarchy, an
absent layer an empty region that never skips the rule. When the second
operand of a two-layer check is itself such a combination,
`other_derived_layer` (a `DerivedLayer`; `other_layer` stays unset, and
`layer` stays the reporting identity) replaces the `other_layer` region the
way `derived_layer` replaces the checked one. The rule is skipped as
`inapplicable` when an input of either operand is absent, and
`other_derived_layer` takes the `sized_intersection`, `overlapping` and
`not_interacting` modes. gf180mcu's `contact.separation.poly2.1` (`CO.7`)
is the first rule to use them: `contact.and(comp).not(otp_mk)` against the
gate `poly2.and(comp).not(res_mk).not(otp_mk)` — see "COMP contact to gate
Poly2 spacing (`CO.7`)" in the gf180mcu section below. `klt drc
--list-rules` reports `subtract` inside a `derived_layer` block only when
set, and an `other_derived_layer` block (`null` on every other rule) beside
it.

This exists because an *unscoped* version of some rules would be actively
wrong, not merely conservative: gf180mcu's `mim.enclosing.via4.1`
(`MIMTM.2`) holds a `Via4` to 0.4um of raw `Metal4` enclosure — a blanket
"`Metal4` must enclose every `Via4` by 0.4um" check with no scoping would
flag ordinary `Metal4`-`Via4`-`Metal5` routing throughout *any* layout
using that stack, since routing vias use a much smaller enclosure than a
MiM cap's bottom plate requires. Scoping the rule to the `Via4` that
overlap the virtual bottom plate (`Metal4` that already overlaps a
`FuseTop` shape) keeps ordinary routing (no MiM structure nearby) out of
the rule entirely, so it never trips — see
`test_run_drc_gf180mcu_mim_enclosing_via4_ordinary_routing_clean` in
`tests/test_drc.py` for the regression fixture proving this, and
`DerivedLayer`'s own docstring (`src/klayout_tools/decks/__init__.py`) for
the full derivation. `derived_layer` is a general mechanism, not specific to
MIM capacitors or gf180mcu — any future deck (this one or sky130) can use it
for another rule whose official scope needs a sized/boolean layer
expression.

For a `"sized_intersection"` separation rule whose `other_layer` equals
`intersect_with`, the derived region lies on the same metal it measures
spacing against. In gf180mcu's `mim.space.1` (#1033), the derived region is
the virtual bottom plate and `other_layer` is `Metal4` itself. `run_drc()` scopes that `other_layer` side too: rather than
a plain set-subtraction of the (partial, sizing-clipped) derived region,
it excludes the *whole* `Metal4` polygon for any polygon that already
overlaps the raw, unsized `base` region anywhere — the same
`.interacting(base)` pre-filter `region`'s own construction already applies.
This matters because a `Metal4` shape that only partly falls inside the
oversized `base` window would otherwise be split by a plain subtraction into
a "derived" fragment and a "leftover" fragment that exactly touch at the
sizing cutoff (zero gap) — a real `separation_check` reports that touching
seam as a violation, an artefact of one continuous physical shape being cut
in two by the derivation, not a real spacing gap. Excluding matching
`other_layer` polygons wholesale avoids this: a `Metal4` shape either
contributes to the plate (and is fully excluded from "other") or is
genuinely separate geometry (and is fully included), never both.

That exclusion is total, so the excluded polygons are never measured
against *each other* by the `separation_check` — which for `mim.space.1`
would drop half of the official rule (`MIMTM.1` is spacing to the bottom
plate metal "whether adjacent MiM **or** routing metal", and a neighbouring
capacitor's plate metal is excluded along with this one's). `run_drc()`
measures that half separately, as a peer-to-peer `isolated_check` among the
excluded plate-bearing polygons, and reports its edge pairs under the same
rule id — the same additive "supplementary result under one rule id"
pattern `_run_check`'s `outside_region` escape term already uses (#318).
`isolated_check` measures spacing between *different* polygons only, unlike
`space_check`, which also measures intra-polygon notches: a slot cut in one
capacitor's own wide plate metal never splits it into two "plates". The peer
check runs on the whole plate-bearing polygons rather than the sizing-clipped
plates, so a shared bottom plate carrying two top plates further apart than
`2 * sized_by_um` is still one polygon with no gap to measure; the residual
conservatism that trades for is documented in `gf180mcu.py`'s `mim.space.1`
note.

That exclusion also hid a plate's own lead (issue #10759): a `Metal4` lead
that leaves the bottom plate and runs back beside it closer than 1.2 um is
merged into the plate's polygon, so it was excluded along with the plate and
never measured, where the PDK's own deck reports `MIMTM.1`. `run_drc()` now
measures each plate-bearing polygon against the part of itself that is the
virtual bottom plate — the PDK deck's own
`topmin1_metal.separation(mimtm_virtual)` operands, one polygon at a time —
and reports those edge pairs under the same rule id. The polygon is left
uncut: cutting the virtual plate out would leave a cut edge touching it at
the sizing cutoff with zero gap, the synthetic seam the whole-polygon
exclusion exists to avoid. A lead that runs back beside its plate and a slot
cut in that plate are the same shape, a notch in one polygon, so this also
reports the far wall of a slot within 1.2 um of the virtual bottom plate, as
the PDK deck does; #1033 had kept that clean. A pair that touches at the
join is kept when it spans a wedge: its two edges leave the join at less
than a right angle and the gap opens within the pair, as it does for a lead
that leaves the plate at an angle, which the PDK deck reports too
(#10796). Edges meeting at a right angle or steeper are never paired, with
one degree of tolerance so that a perpendicular lead stays clean when a
rotated layout is snapped to the database grid, and the slivers that
snapping gives a join are dropped as well.

### Voltage-domain rule pairs (`_LV`/`_MV`, issue #1110)

The `"overlapping"`/`"not_interacting"` modes exist for a different problem:
a DRM rule whose threshold *depends on whether the geometry is marked*,
published as two columns rather than one number. gf180mcu's `Dualgate`
(55/0) marks its 5 V/6 V thick-oxide domain, and the DRM's `Comp`
width/space rules are 30 % larger inside it:

| Official rule | `klt drc` rule id | Threshold | Checked region |
| --- | --- | --- | --- |
| `DF.1a_LV` | `comp.width.1` | 0.22 um | `Comp` polygons touching no `Dualgate` |
| `DF.1a_MV` | `comp.width.mv.1` | 0.30 um | `Comp` polygons overlapping `Dualgate`, outside the `MVSD`/`MVPSD` drain markers |
| `DF.3a_LV` | `comp.space.1` | 0.28 um | `Comp` polygons touching no `Dualgate` |
| `DF.3a_MV` | `comp.space.mv.1` | 0.36 um | `Comp` polygons overlapping `Dualgate` |

Before #1110 the two `_LV` rules checked the *whole* `Comp` layer, so a
0.25 um stripe drawn entirely inside `Dualgate` — illegal at 5 V — reported
`status: "clean"` against the 3.3 V column (issue #552's reproducer). It now
reports a `comp.width.mv.1` violation, while the identical stripe drawn
*outside* `Dualgate` stays clean, unchanged.

`nwell.width.mv.1` (`NW.1a_MV`, issue #11142) uses the same `"overlapping"`
selection: `Nwell` polygons sharing area with `Dualgate` must be at least
0.86 um wide. It has no `_LV` partner: `NW.1a_LV` stays in
`coverage.unmodeled_rules`.

Two properties of the selection are load-bearing, and both are transcribed
verbatim from the PDK's own executable deck
(`libs.tech/klayout/tech/drc/rule_decks/comp.rb`, formerly `drc/rule_decks/comp.drc`: `comp_56v =
comp.overlapping(dualgate)`, `comp_3p3v =
comp.not_interacting(v5_xtor).not_interacting(dualgate)`):

- **Whole polygons, never clipped.** A `Comp` shape only partly inside the
  marker is assigned to one column in its entirety. A boolean
  `and`/`not` clip would instead cut it at the marker's edge and a
  `width`/`space` check would then measure that cut as a narrow sliver that
  exists nowhere in the drawn layout.
- **An absent marker layer never disables the unmarked rule.** A stream that
  draws no `Dualgate` at all — the ordinary thin-oxide-only case — still
  runs `comp.width.1`/`comp.space.1` against the full `Comp` layer:
  `"not_interacting"` treats a missing second layer as an empty region
  rather than skipping the rule (the `"overlapping"` halves do skip, and
  appear in `coverage.rules_skipped`).

The 10 V module's LDMOS layers have rules of their own (issue #4569); see "10 V
drain-extended LDMOS (`MDN.*`/`MDP.*`) rules" below.

Only these two rule pairs are voltage-scoped today. Every other gf180mcu
rule still encodes the 3.3 V column, which is what
[`coverage.voltage_domain_warnings`](#coveragevoltage_domain_warnings) now
warns about — see that section for how the warning's gate distinguishes
them.

**Dualgate's own rules (issue #3791).** The deck checks `Dualgate` (55/0)
itself only for `dualgate.width.1` (`DV.5`, 0.7 um) and `dualgate.space.1`
(`DV.2`, 0.44 um), plus `dualgate.ongrid.1`. The remaining official
`dualgate.drc` rules (`DV.1`, `DV.3`, `DV.6`, `DV.7`, `DV.8`, `DV.9`, which
need compound or cross-layer expressions) and the other `_MV` columns are not
transcribed; they are listed in `coverage.unmodeled_rules`, so a `clean`
verdict on a layout that draws `Dualgate` does not mean full 5 V/6 V coverage.

### Fixed-size rules: `"width"` with a maximum (`threshold_max_dbu`, issue #2370)

A `"width"` rule normally encodes one bound — the minimum, `threshold_dbu`,
checked by `klayout.db.Region.width_check`. Some published rules are
*fixed-size* instead: gf180mcu's `CO.1` ("min/max contact size → 0.22um")
and `Vn.1` ("min/max Vian size → 0.26um") require every contact/via cut to be
exactly a 0.22 × 0.22 um (resp. 0.26 × 0.26 um) square, a minimum **and** a
maximum. `DrcRule.threshold_max_dbu` adds that second bound; `contact.width.1`
and `via1.width.1`–`via4.width.1` set it equal to their own `threshold_dbu`.

Issue #2388 backfilled the identical treatment onto the equivalent
fixed-size cut/via rules in the other three decks. **Twelve rules took the
field; one was found not to need it at all.** Each rule that took
`threshold_max_dbu` sets it equal to its own `threshold_dbu` — these are fixed
sizes, not ranges.

| Deck | Rules | Upstream source shape |
|---|---|---|
| `sg13cmos5l` | `via1.width.1`–`via3.width.1`, `topvia1.width.1` | `<layer>_nseal.without_bbox_min/max(...)` |
| `sg13g2` | `cont.width.1`, `via1.width.1`–`via4.width.1`, `topvia1.width.1`, `topvia2.width.1` | `cont_sq.without_bbox_width(0.16um)` / `<layer>_nseal.without_bbox_min/max(...)` |
| `sky130` | `via.width.1`, `via2.width.1`, `via3.width.1`, `via4.width.1` | `via_not_mt.drc(length > 0.15)` (`via.1a_b`) / the `via2.1a_b`, `via3.1_b`, `via4.1_b` max-length halves (0.2 / 0.2 / 0.8 um) |

sg13g2's `cont.width.1` (and `cont.space.1`) set `layer_selection="squares"`
(issues #2943, #3139), mirroring upstream's `cont_sq`: only square merged Cont
polygons are measured, so contact bars and rows of abutting 0.16 µm contacts
(drawn inside the PDK's own `npn13G2`/`rsil` cells) are not reported as one
oversized contact. They belong to the PDK's separate `CntB.*` family, which
this deck does not yet transcribe.

**A `layer_selection` decides coverage, not just measurement** (issue #5435).
Applicability is settled *after* the selection runs, on the same per-top-cell
merged region the check itself measures: a rule whose selected region is empty
in **every** top cell measured zero polygons and could not have failed, so it
is `inapplicable` with reason `inapplicable_empty_checked_region` — the #3587
token for "this layer *is* drawn, but this rule's checked region is empty" —
and is **not** listed in `coverage.checked` / `coverage.rules_checked`. On a
stream whose whole Cont population is bars, `cont.width.1` and `cont.space.1`
report exactly that, instead of a `clean` verdict naming two rules that
measured nothing. Non-empty in at least one top cell and the rule stays
`checked` with its violations unchanged; the layer absent from the stream
altogether is still `no_applicable_geometry`, and the rule's layer still
appears in `coverage.layers_checked` when some *other* rule reads it (here
`cont.ongrid.1` does). Inapplicable work never makes a run partial, so the
verdict stays `clean`.

The grading is confirmed per check kind rather than assumed: it applies to the
kinds where an empty primary region provably reports nothing
(`width`/`space`/`notch`/`isolated`, the two-layer kinds, `area`, `density`,
`ongrid`/`angle`, `antenna`), and deliberately not to `net_space` (which
rebuilds its own regions and never reads the selected one) or to an
`enclosing` rule with `require_containment`, where an empty primary region
*is* the violation — every cut unlanded on its conductor (#2726). A rule with
no `layer_selection` is graded exactly as before, from layer presence.

sg13g2's `cont.width.1`/`via1.width.1`–`via4.width.1` and sky130's
`via.width.1` were first deferred behind issue #2585: `klt gen` and
`klt gen compose` drew every cut at a PDK-generic `gen.CONTACT_SIZE_UM`
(0.22 um), over the foundry maximum on all six layers, so enforcing the max
half would have turned the generator/composer tests red — correctly, because
that geometry really did violate the rule. Issue #2585 clamps cuts on these
layers to their fixed size (`cut_fixed_size_um` in `gen_layer_params.py`,
which now reads the deck's `threshold_max_dbu` directly), and the six rules
then took the field.

Issue #2443 backfilled the four rules #2388's scope left min-only: sg13g2's `topvia2.width.1` (already carrying the field on main by then) and sky130's `via2.width.1`/`via3.width.1`/`via4.width.1`.

Sky130's `via.width.1`/`via2.width.1`/`via3.width.1`/`via4.width.1` each still carry one residual approximation: the official rule also requires the cut be **rectangular** (`via.1a`/`via2.1a`/`via3.1`/`via4.1`),
which a bounding-box bound cannot express — an L-shaped or cross-shaped cut
fitting inside its fixed-size box would pass. See that rule's own docstring in
`sky130.py`.

**Two more rules joined this deferral list in issue #2594**, which found
sky130's two *lowest* cut layers to be fixed-size as well — `licon.1`
(`licon.not(prec_resistor).drc(length != 0.17)`, "min/max. licon length :
0.17um") and `ct.1` (`mcon.edges.without_length(0.17)`, split in
`sky130A_mr.drc` into `ct.1_a`/`ct.1_b`). Before #2594 the curated deck had
no width rule of **any** kind on `licon1` (66/44) or `mcon` (67/44), so the
0.22 µm cut the generators drew there was invisible to `klt drc --deck
sky130` even in principle. That issue adds the minimum halves
(`licon1.width.1`/`mcon.width.1`, both 0.17 µm) and clamps the generator side
via `_PDK_CUT_FIXED_SIZE_UM`. Both rules now check the 0.17 µm maximum
as well (#2835). For `licon1.width.1`, the deck subtracts the intersection of
`rpm` or `urpm`, `psdm`, and poly that interacts with `poly_rs`. Any remaining
part of a cut is measured. For `mcon.width.1`, the deck selects whole, hole-free
contacts outside `areaid:ce`, as in the seal-enabled runset. A shared edge or
corner keeps the contact in scope. Any positive overlap exempts the entire contact.
The maximum uses bounding-box dimensions. Separate rectangularity checks, resistor
head dimensions (`licon.1b/c`), and ring-width checks (`ct.3/ct.3_a`) remain
outside the curated deck.

`met2.width.1` was considered for the same backfill and found *not* to need
it: its own upstream rule (`m2.1`, in both `sky130A_mr.drc` and the resolved
`sky130A.lydrc`) is `m2.width(0.14, euclidian)` — a plain minimum-width check
with no maximum counterpart, confirmed by the #747 golden-deck cross-check
recording no disagreement for it. No `threshold_max_dbu` was added, and the
"Four more" grouping below that previously listed it as approximating a
max-bound rule has been corrected.

The maximum is measured as a **bounding-box size** bound, not as an inverted
`width_check`:

- No `Region` primitive reports an upper-bound width violation, and the
  obvious geometric substitute (shrink the region by half the maximum, flag
  whatever survives) measures the distance between *facing* edges only. An
  over-long contact drawn 0.22 × 2 um has a perfectly legal 0.22 um
  facing-edge width — it collapses to nothing when shrunk and would go
  unreported — yet it is exactly the geometry `CO.1` forbids.
- So `run_drc` uses `Region.with_bbox_max(0, max + 1, inverse=True)`: the
  merged polygons whose *larger* bounding-box dimension exceeds the maximum.
  An oversized square, an elongated bar, and an L-shaped cut are all flagged;
  a cut whose bounding box is exactly the threshold is legal and stays clean.
- Because the bound is measured on the axis-aligned envelope, a
  non-axis-aligned cut (e.g. a 45°-rotated square) is measured conservatively
  by its envelope rather than its true size. These rules' official geometry is
  an axis-aligned square, so no realistic drawn cut hits this.

Violations from the maximum half are reported under the **same rule id** and
the same `check: "width"` string as the minimum half, additive to it — the
same pattern `"enclosing"`/`"enclosed"`'s zero-overlap escape term already
uses. Like an `"area"` violation (and unlike an edge-pair one), each carries
the violating polygon itself.

`threshold_max_dbu` is valid only on `check: "width"`, must not be below the
rule's own `threshold_dbu`, and is rescaled by the same `dbu_scale` as every
other linear threshold (see "Database units" below). A deck that breaks either
rule fails loudly with a `DrcError` naming the rule id, rather than having the
field silently ignored.

### `"area"` / `"density"` / `"antenna"` check kinds (issue #812)

Three more check kinds exist alongside `"width"`/`"space"`/`"notch"`/
`"isolated"` (single-layer) and
`"separation"`/`"enclosing"`/`"enclosed"`/`"overlap"` (two-layer) above.
The `sky130` deck authors five `"area"`-kind rules (issue #1955 — see
"Coverage" below); `"density"`/`"antenna"` remain unused by either shipped
deck, and `"density"` in particular is deliberately deferred (this
engine's windowed implementation has no floorplan-boundary concept — see
its own paragraph below), a separate follow-on from #1955's area-only
scope.

**`"area"`** — single-layer, minimum and/or maximum polygon area. Driven by
`klayout.db.Region.with_area(min_area, max_area, inverse=True)`, which
returns the *violating* polygons directly (a `Region`, not the `EdgePairs`
collection every check above returns) — each is reported as its own
`violations[]` entry, the same way an `"enclosing"`/`"enclosed"` rule's
zero-overlap-escape term already is. Uses two new `DrcRule` fields instead
of `threshold_dbu`: `area_min_dbu2`/`area_max_dbu2`, in **square** database
units of the deck's own nominal dbu — rescaled by `dbu_scale ** 2` (the
*squared* nominal-to-actual dbu ratio), not the plain `dbu_scale` a linear
distance threshold uses, since an area scales with the square of a linear
rescaling. At least one of the two must be set. `other_layer`/
`derived_layer` are unused.

**`"density"`** — single-layer, windowed area-fill fraction. No native
`Region` primitive computes this, so `run_drc` tiles the checked layer's own
drawn extent (`region.bbox()` — there is no chip-boundary layer concept in
this engine, unlike the real density decks the open PDKs ship, which scope
their one ratio to a `prBoundary` polygon; see "No deck authors a
`"density"` rule" under [Coverage](#coverage)) into non-overlapping
`density_window_um` x `density_window_um` squares and flags any window
whose covered-area fraction falls outside
`[density_min, density_max]` (either bound may be omitted for "no
floor"/"no ceiling"; at least one must be set). Each violating window is
reported as one `violations[]` entry, `bbox`/`polygon` set to the window's
own rectangle. `density_window_um` is a real physical size in micrometres,
rescaled against the *input layout's own* `dbu` directly — like
`DerivedLayer.sized_by_um`, not like `threshold_dbu`/the area fields above,
since a window size has no natural "nominal dbu" the way a distance or area
threshold does. Only whole windows entirely inside the checked extent are
tiled; a remainder narrower than one window at the right/top edge is left
unchecked — a documented approximation of this first cut, not a defect.

**`"antenna"`** — two-layer, and the one deliberate approximation of the
three. **This is not a net-aware antenna/process-antenna-area-ratio (PAAR)
check.** A real antenna rule accumulates conductor area *per net*, reset at
each via level — this purely-geometric engine has no connectivity/net
information available to `drc.py` (net extraction is a separate code path,
`extract.py`, not wired in here), so it cannot compute that. Instead,
`run_drc` sums `layer`'s and `other_layer`'s total merged area across the
*whole checked cell* (no per-net split) and reports a single flat violation
when their ratio exceeds the new `antenna_ratio_max` field — or when `layer`
has nonzero area but `other_layer` has none at all anywhere in the cell (an
undefined/infinite ratio, always worse than any finite maximum). The
reported `bbox` is `layer`'s own merged bounding box and `polygon` is always
`null`, since no single real polygon "is" this flat, whole-cell violation
the way there is for an `"area"` check. This mirrors how `"enclosing"`/
`"enclosed"` above already document their own approximation of the official
rule they check — a future golden-pair author authoring a real `"antenna"`
rule against this primitive must not assume more precision (in particular,
no per-net isolation) than it actually has.

### `"operand_enclosed"` / `"edge_straddle"` / `"edge_length_space"` / `"operand_separation"` check kinds (issue #11358)

Four checks over an *operand* that is a boolean clip of two or three drawn
layers, declared with `DrcRule(region_spec=OperandSpec(clip=...,
select=..., edge_length_um=..., slot_length_um=...))` on
`check="operand_enclosed"`, `"edge_length_space"` or `"operand_separation"`;
`"edge_straddle"` takes no spec. sky130's precision-poly-resistor rules are
the first users (see "Poly resistor checks" above). Each reports through the ordinary `violations[]`
shape — edge pairs with a `polygon` hull, escapes as whole polygons — with
`check` set to the kind and `threshold_dbu` rescaled to the stream's dbu like
every other distance.

- **Operand**: `clip` layers plain-intersected; with `select=(a, b)`, further
  intersected with the whole `a` polygons that touch `b` (`poly.interacting
  (poly_rs)`). Every operand layer must be in the stream or the rule is
  *inapplicable* (`coverage.inapplicable`, `no_applicable_geometry`).
  If the layers exist but their clip is empty in every selected top cell,
  the reason is `inapplicable_empty_checked_region`.
- **`"operand_enclosed"`**: `other_layer` encloses the operand by
  `threshold_dbu` (`Region.enclosed_check`), plus one polygon per part of the
  operand that escapes the cover. Unlike `"enclosed"`, an `other_layer`
  absent from the stream is an empty cover and the rule still runs: every
  operand polygon is reported, which is the defect (a marked resistor with no
  `psdm`). `other_layer` is therefore not a vacuity layer for this kind.
- **`"edge_straddle"`**: each edge of `layer & other_layer` that is not an
  edge of `other_layer` itself is one violation, a two-point segment where
  `other_layer` crosses the boundary of `layer`. `threshold_dbu` is unused
  (`threshold_um: null` in `--list-rules`).
- **`"edge_length_space"`**: the operand's edges of length
  `edge_length_um` keep `threshold_dbu` from each other. KLayout applies
  the exact length selector after conversion to stream database units.
  Applicability is graded on those edges: if no selected top cell has one,
  the rule is `inapplicable_empty_checked_region` even when the operand
  itself is non-empty.
- **`"operand_separation"`**: the operand keeps `threshold_dbu` from
  `other_layer` minus the operand, or from its other polygons when
  `other_layer` is unset. With `edge_length_um` set, a pair whose two complete
  operand edges both have that length is left to `"edge_length_space"`. With
  `slot_length_um` set (this kind only), the slots are the operand polygons
  with an edge of that length: without `other_layer` only slots are spaced
  from each other (no slot: `inapplicable_empty_checked_region`); with it,
  each slot is also spaced from the operand's non-slot polygons.

### `"no_overlap"` check kind (issue #11665)

A boolean two-layer rule: `DrcRule(check="no_overlap", other_layer=...)`
reports every whole `other_layer` polygon that shares **area** with the
checked region (`layer`, or its `derived_layer` when the rule declares one),
one violation per polygon, drawn whole with `check: "no_overlap"`. A polygon
whose edge only meets the region's boundary is not reported, and a cut wholly
inside the region is — the case no `Region.*_check` primitive can express,
since every other two-layer kind measures a distance between facing edges.
`threshold_dbu` is unused (`threshold_um: null` in `--list-rules`). An absent
`other_layer`, or an absent input layer of the checked region, leaves the rule
inapplicable like any other rule with nothing to measure. The first user is
gf180mcu's `MIMTM.10` (`mim.no_overlap.via3.1`, see "Sized/derived-layer
rules" above): `Via3` must not sit on the MiM virtual bottom plate.

### `"comp_coverage"` check kind (issue #3587)

A region rule rather than a distance check, declared with
`DrcRule(check="comp_coverage", region_spec=CompCoverageSpec(...))`. It
reports the rule's `layer` (the checked layer) minus every
`covered_by_any` layer, after exempting — *whole polygon* — any checked
polygon that touches or overlaps an `exempt_markers` polygon. gf180mcu's
`comp.coverage.1` (DRM `DF.12`) is the first user: `Comp` not covered by
`Nplus` or `Pplus` is forbidden, except `Comp` under the Schottky-diode
marker (241/0).

- **Reporting**: one violation per residual polygon (`check:
  "comp_coverage"`, real `bbox` and `polygon`). Evaluated flat, per top cell,
  on merged regions.
- **Empty covering/marker layers never skip the rule**: an absent `Nplus`,
  `Pplus` or marker layer is an empty region, so unimplanted `Comp` is
  reported. Only the *checked* layer matters for applicability.
- **Coverage**: checked layer absent → `inapplicable`
  (`no_applicable_geometry`). Checked layer drawn but empty after the marker
  exemption (all of it under a marker) → `inapplicable`
  (`inapplicable_empty_checked_region`), and the rule is not counted in
  `rules_checked`. Otherwise it is in `rules_checked`.
- `klt drc rules` lists the covering and marker layers in the rule's
  `layers`.

### `"tap_distance"` check kind (issue #3607)

A second region rule, declared with `DrcRule(check="tap_distance",
region_spec=TapDistanceSpec(...))`. It reports every *whole* active polygon
that does not lie within `max_distance_um` of a tap. gf180mcu's
`comp.tap_distance.nwell.lv.1` (DRM `DF.13_LV`: PCOMP inside a well, taps are
NCOMP inside the well) and `comp.tap_distance.psub.lv.1` (DRM `DF.14_LV`:
NCOMP outside any well, taps are PCOMP outside the well) are the first users,
both at 20 µm for the 3.3 V column. Their 5 V/6 V siblings
`comp.tap_distance.nwell.mv.1` (`DF.13_MV`) and
`comp.tap_distance.psub.mv.1` (`DF.14_MV`) apply a 15 µm reach to active
overlapping `Dualgate` (issue #3793). The `latchup_mk` marker rules are not
declared.

The descriptor carries `well_domain` (`"inside"` / `"outside"`), `voltage`
(`"lv"` / `"mv"`), `max_distance_um`, `step_um` (default 0.5) and the
`nwell`/`dnwell`/`lvpwell`/`nplus`/`pplus`/`res_mk`/`dualgate`/`v5_xtor` layers
it reads. A malformed descriptor (unknown domain/voltage, non-positive
distance or step, distance not a multiple of the step) raises `ValueError`
when the deck module is imported.

- **Semantics** follow the pinned upstream deck, not a per-point reading of the
  DRM text: selection is of whole polygons that do not interact with the tap
  reach region, so a long active with one end near a tap is legal. The check
  therefore under-reports **monotonically** — it can only miss a missing-tap
  defect, never invent one — and a violation count of 0 does **not** establish
  the DRM `DF.13`/`DF.14` universal form ("every point of the diffusion lies
  within the rule's distance of a tap"): the count is not a sound acceptance
  criterion for missing-tap closure. [`klt tap-distance`](tap-distance.md) is
  the verb that asserts the universal form per point; assert on its
  `measurement.measured_max_distance_um`. For `inside`, each `step_um`
  octagon growth step is clipped to `all_nwell = (DNWELL − LVPWELL) ∪ Nwell`.
  A nearby N+ tap can therefore reach P+ diffusion within the same deep N-well
  even where no Nwell is drawn. The `outside` check uses a diamond candidate
  filter refined by a Euclidean separation check. See the [design spike and
  DF.13 correction](../design/gf180mcu-comp-checks-spike.md#5-discrepancies-source-vs-drm-text-vs-issue-proposal).
- **Reporting**: one violation per selected polygon (`check: "tap_distance"`,
  real `bbox` and `polygon`). Evaluated flat, per top cell, on merged regions.
- **Empty tap layers never skip the rule**: with active present and no tap
  drawn (or every tap under a `res_mk` marker), the active is reported.
- **Voltage markers**: `dualgate` / `v5_xtor` are marker reads. `lv` selects
  active touching neither; `mv` selects active overlapping `dualgate`. The two
  selections are **not complements** (the deck's D3 approximation): active
  touching `v5_xtor` without `Dualgate` is evaluated by *neither* voltage
  column — it is removed from `DF.13`/`DF.14` evaluation, not moved to the
  stricter column. A rule
  that reads the marker is not part of `coverage.voltage_domain_warnings`.
- **Coverage**: `comp` absent → `inapplicable` (`no_applicable_geometry`).
  `comp` drawn but the voltage-selected active region empty →
  `inapplicable` (`inapplicable_empty_checked_region`), not counted in
  `rules_checked`. A `max_distance_um` or `step_um` that is not a whole number
  of database units on the layout's `dbu` is *skipped* with reason
  `grid_not_representable` rather than rounded. The four gf180mcu rules
  declare their D1/D3 approximations on the rule
  (`DrcRule.approximations`, issue #5805), so every run that checks one —
  including, and especially, a zero-violation run — discloses them under
  [`coverage.approximated_rules`](#coverage).
- `klt drc rules` reports `value_um: null` for these rules and exposes
  `well_domain`, `voltage`, `max_distance_um` and `step_um` under `limits`.

- **Generator output is tap-clean on gf180mcu.** DF.13_LV/DF.14_LV are in the
  default deck and are not suppressed or relaxed (the 20 µm limit is the
  published rule). `klt gen mos_array` / `diff_pair` draw well/substrate tap
  pads (or the guard ring, when `add_guard_ring` is set) of the right polarity
  on gf180mcu, so their output and `gen-compose` output of those blocks passes
  the whole deck. An array deeper than about 17 µm from every side is out of
  reach of perimeter pads and still reports `comp.tap_distance.*`; that is a
  real missing-tap finding, as is any hand-drawn layout without taps.

### `"net_space"` check kind (issue #3572)

A net-aware spacing check: it measures `layer` against itself at
`threshold_dbu` like `"space"`, but reports only facing edges of polygons on
**different nets**. Declared with `DrcRule(check="net_space",
net_spec=NetSpaceSpec(tap_and=..., chain=...))`. sg13cmos5l's `nwell.space.2`
(`NW.b1`, 1.80 um between NWells of different nets) is the first user, so
`NW.b1` is no longer listed in `coverage.unchecked_rules`.

- **Connectivity model** (`NetSpaceSpec`): KLayout `LayoutToNetlist` over a
  straight chain. The *tap* is `layer` intersected with every `tap_and` layer
  (sg13cmos5l: `Activ` & `nSD`, an n+ well tie); it joins the well it sits in,
  then `chain[0]`, `chain[1]`, ... in order (sg13cmos5l: `Cont`, then
  `Metal1`). Touching shapes on one layer join. A well with no tap is its own
  net.
- **What is not modelled** (never silently treated as connected, so such wells
  may be *over*-flagged, not passed): connections through layers outside the
  chain (Metal2+/Via*, TopMetal*, poly/Activ jumpers), `NWell.pin` labels and
  substrate connectivity. Each deck states its own list next to the rule.
- **Different nets inside hierarchical vendor cells** (issue #4520): the check
  runs on flattened geometry and takes nets only from the modelled chain above;
  labels and connectivity inside a macro are not read. Two wells inside an
  unlabeled hard macro that are tied only above Metal1 therefore read as
  different nets and are flagged. This is deliberate: treating nets in an
  unlabeled macro as "unknown" would silently pass real violations. A report on
  a layout instancing a foundry SRAM macro can show many `nwell.space.2`
  findings that the PDK's own `NW.b1` does not; the cause for a specific macro
  is *unverified* (the PDK rule uses its own net derivation and intersects with
  PWell). Use `source_cell_rollup` and `--waivers` to make the policy call;
  both are curated-engine-only (a `--engine klayout` report carries
  `source_cell`/`source_path` per marker to read by hand, but no rollup, and
  refuses `--waivers`).
- **Foundry `npn13G2` HBT cells** (issue #5386): the `metal1.space.1`,
  `metal2.space.1` and `via1.space.1` rules are plain flat spacing checks with
  no HBT-region exception. Measured with the real PDK `sg13g2_pr.gds` (PDK
  0.3.0, KLayout 0.30.13, klt `0.9.2.dev805`): one `npn13G2` instance and a
  3-instance row at 8 um pitch both report **0** markers for all three rules
  (curated engine); a 3-instance row at 6.8 um pitch reports 2 `psd.space.1`
  markers and none for these three. The reported hundreds of `via1.space.1`
  hits inside `npn13G2_base_*` were therefore **not reproduced**, and whether
  the official IHP deck agrees is *unverified*: `--engine klayout` on the same
  streams returned `coverage_unknown` (`unmeasured_rule_execution`), so no
  curated-vs-official comparison exists. If a stream does show markers whose
  `source_cell` is inside a PDK cell, treat the cause as unverified; use
  `source_cell_rollup` and `--waivers` to make the policy call. Both levers
  are curated-engine-only: an `--engine klayout` stream still carries
  `source_cell`/`source_path` per marker to read by hand, but no rollup, and
  `--waivers` is refused there.
- **Reporting**: ordinary edge-pair violations (`check: "net_space"`, real
  `bbox` and `polygon`, rule id, provenance), identical in shape to `"space"`.
  Evaluated flat per top cell. Corner-to-corner gaps use Euclidean distance;
  wells that touch or overlap merge into one polygon and are never flagged.
- **Contract**: additive only -- a new `check` string and no new JSON field.
  `nwell.space.1` (geometric, same- and different-net) is unchanged and still
  over-flags same-net pairs between 0.62 um and its threshold.

### `"poly_res"` check kind (issues #11185, #11191)

A region rule declared with `DrcRule(check="poly_res",
region_spec=PolyResSpec(statement=..., ...))`, for poly-resistor runset
statements that select a body by several markers at once. The statement names
its chapter (`HRES`, `PRES` or `LRES`), which picks the bodies and the
implant, and is evaluated as the runset writes it
(`src/klayout_tools/drc_poly_res.py`), flat per top cell on merged regions.
Absent layers are empty regions, so a body with no implant at all is still
checked.

- **Reporting**: `check: "poly_res"`, with a real `bbox` and `polygon`. A
  single edge-pair statement gives one violation per pair; a statement the
  runset ORs together gives one per merged polygon, so counts need not equal
  the native deck's.
- **Attribution**: `source_cell`, and so a `--waivers` cell entry, follows the
  layers the statement measures or clips to. A gap between shapes of two cells
  is attributed to neither.
- **Coverage**: a rule whose selection is empty in every top cell is
  inapplicable (`inapplicable_empty_checked_region`), or
  `no_applicable_geometry` when its reporting layer is not drawn at all.
- **`--list-rules`**: `threshold_um` is the statement's distance
  (`hres.coverage.res_mk.1` and `pres.coverage.res_mk.1` compare edges and
  report `0.0`).
- **Contract**: additive only -- a new `check` string and no new JSON field.

### Two-mask check kinds (`same_mask_space`, `diff_mask_space`, `mask_split`, issue #10984)

Checks for a layer printed with two masks (double patterning), where two
shapes on **one** mask need more space than shapes on **different** masks.
`threshold_dbu` is a spacing in all three, two shapes violate it only when
they are strictly closer (Euclidean), and `--list-rules` reports it as
`threshold_um`. No shipped PDK deck declares these rules; a deck opts in with
ordinary `DrcRule` rows. For an invented process needing 80 nm on one mask and
40 nm between masks, on a 1 nm database unit:

```python
# Layout already split: mask A on 10/1, mask B on 10/2.
DrcRule(
    id="m1.same.1",
    description="Same-mask M1 spacing",
    check="same_mask_space",
    layer=(10, 1),
    other_layer=(10, 2),
    threshold_dbu=80,
)
DrcRule(
    id="m1.diff.1",
    description="Different-mask M1 spacing",
    check="diff_mask_space",
    layer=(10, 1),
    other_layer=(10, 2),
    threshold_dbu=40,
)
# Layout not yet split: one layer, 10/0.
DrcRule(
    id="m1.split.1",
    description="M1 must split into two masks",
    check="mask_split",
    layer=(10, 0),
    threshold_dbu=80,
)
```

A **shape** is one polygon of the merged layer, flattened per top cell:
drawn shapes that touch or overlap are one shape on one mask, and close pairs
are found across instance boundaries.

**`same_mask_space`** measures each mask against itself, exactly as `"space"`
would (notches included). The violation's `layer` names the mask at fault. It
runs when **either** mask is drawn, and is `inapplicable` only when neither is.

**`diff_mask_space`** measures the gap between the two masks. It also reports
every area where the masks **overlap**, as a polygon violation, which
`"separation"` does not do. It needs both masks and is `inapplicable` when
either is absent. Its violations carry mask A (`layer`) as their `layer`.

**`mask_split`** takes one unsplit layer and joins every two shapes closer
than the threshold: they must go on different masks. It measures the exact
distance between shapes, at any edge angle. The other two kinds, and the notch
report below, measure as `"space"`, `"separation"` and `"notch"` do, and
KLayout's angle limit there can skip some 45-degree or any-angle pairs that
`mask_split` finds. It reports:

- **One violation per group of joined shapes that cannot be two-coloured**,
  naming the shapes of one odd cycle in it. `bbox` covers those shapes,
  `polygon` is `null`, and `cycle_shapes` lists them in cycle order: each is
  too close to the next, and the last to the first. A group holding several
  odd cycles is reported once, so fix it and run again.
- **One violation per notch** narrower than the threshold within one shape,
  since a polygon is on one mask. `bbox`/`polygon` mark the notch, and
  `cycle_shapes` holds the one shape.

An additive field, on `mask_split` violations only:

| Field | Type | Description |
| --- | --- | --- |
| `cycle_shapes` | array\<object\> | The shapes involved, each `{"bbox": {"left", "bottom", "right", "top"}, "polygon": [[x, y], ...]}` in database units (`polygon` is the outer outline; holes are not listed). |

Limits:

- `mask_split` is **refused under `--tile`** (exit `1`; `1x1` is allowed).
  A chain of close shapes can run through any number of instances, so a finite
  array filtered to its centre instance cannot say whether the placed layout
  splits. Check the assembled layout untiled, or leave the rule out with
  `--rules`. The two split-layout kinds are local spacing checks and tile like
  any other.
- `mask_split` does not check the different-mask minimum. Shapes closer than
  that can go on neither mask: add an ordinary `"space"` rule on the unsplit
  layer for it.
- No mask assignment is output, a polygon is never cut across two masks
  (stitching), and more than two masks are not supported.
- `derived_layer`, `layer_selection` and the other region-reshaping `DrcRule`
  fields are rejected with the rule id.

### `"ongrid"` / `"angle"` check kinds (issue #2642)

Two single-layer **vertex** check kinds, as opposed to the distance checks
above: they measure where a polygon's corners sit, not how far apart its
edges are. Both exist because the open PDKs' own shipped KLayout decks
declare a manufacturing-grid/angle rule group and ship it **switched on** —
sky130's `sky130.lydrc` sets `OFFGRID = true  # manufacturing grid/angle
checks` and emits, per drawn layer:

```ruby
m1.ongrid(0.005).output("m1_OFFGRID", "x.1b : OFFGRID vertex on m1")
m1.with_angle(0 .. 45).output("m1_angle", "x.3a : non 45 degree angle m1")
```

Before #2642 the curated decks had no rule of either kind, on any layer or
any PDK, so a `klt drc` `"clean"` verdict said nothing about a defect class
the PDK's own deck actively flags. The gap was invisible unless you
cross-checked `klt precheck --grid-um 0.005` (a separate, deck-independent,
caller-supplied census — see [`precheck.md`](precheck.md)) against a clean
`klt drc` run on the same layout and noticed the two disagreed.

**`"ongrid"`** — single-layer, one new field, `grid_um`. Every vertex of the
checked layer's merged polygons must land on a `grid_um` x `grid_um` grid;
each vertex that does not is one violation. Driven by
`klayout.db.Region.grid_check(gx, gy)`, the exact primitive the DRC-DSL's own
`layer.ongrid(g)` compiles to, so the curated verdict is the native deck's
verdict on this rule rather than an approximation of it.

`grid_um` is a **real physical distance**, converted against the layout's own
`dbu` at run time — *not* `threshold_dbu`, which is authored in the deck's
nominal dbu and rescaled by `dbu_scale` (see [Database units](#database-units-dbu)).
A manufacturing grid is a property of the process, so 0.005 um stays 0.005 um
whatever unit the stream is written at. Each violation's marker is a
degenerate (single-point) edge pair, so `bbox` is a point (`left == right`,
`bottom == top`) at the offending vertex and `polygon` is `null`.

A stream whose `dbu` is itself a whole multiple of the grid (a 10 nm-dbu
stream against a 5 nm grid) cannot express an off-grid coordinate at all, so
the rule reports nothing and still counts as checked — that is the true
answer, not a silenced one. A `dbu` that is neither a divisor nor a whole
multiple of the grid (6 nm against 5 nm) *does* have off-grid coordinates but
no exact integral grid for the primitive to use: that rule is **skipped**,
with reason `grid_not_representable` in `coverage.skipped` (so the run is
`clean_partial`, not an unqualified `clean`), rather than silently rounding
the published grid to a value the deck never declared. Every other rule —
including the `"angle"` half, which is dimensionless — still runs.

**`"angle"`** — single-layer, one new field, `angle_limit_deg`: the minimum
*interior* corner angle, in degrees. A corner whose interior angle is
**strictly less** than the limit is a violation; one exactly at it is legal
(so a 45-degree limit passes a 45-degree chamfer and flags anything sharper,
and a 90-degree limit rejects every acute corner). Driven by
`klayout.db.Region.with_angle(0.0, limit, False)`, which is what the DRC-DSL
`layer.with_angle(0 .. limit)` evaluates on a polygon layer. Each violation's
marker holds the two edges forming the offending corner.

**What `"angle"` is not.** The upstream rule descriptions read "non 45 degree
angle m1", but the primitive they invoke is a *minimum-angle bound*, not an
"every edge lies on a multiple of 45 degrees" test: two edges meeting at 100
degrees pass it however far off-axis they are. Verified empirically (KLayout
0.30): a 30-60-90 triangle reports its 30-degree corner under a 45-degree
limit and both its 30- and 60-degree corners under a 90-degree one, while a
rectangle and a 45-degree-chamfered octagon report nothing under either. A
curated rule transcribed from such a source rule mirrors the primitive and
the value the source uses, and documents the gap, rather than "correcting"
the rule into something whose verdict is no longer comparable to the PDK
deck's own — the same fidelity rule every other transcription here follows.

Neither kind uses `threshold_dbu`, `other_layer`, or `derived_layer`. Both
are vacuous when their layer is absent (no polygons, so no vertices and no
corners), so an absent layer classifies as `inapplicable`, like every other
single-layer kind.

### `"edge_orientation"` check kind

This single-layer rule checks the direction of each boundary edge of the
merged layer, including hole boundaries. Set `orientation_step_deg` to 90
for horizontal and vertical edges, or 45 to also allow both diagonals.
Each violation marks the endpoints of one failing segment. A square with a
45-degree chamfer produces one marker at step 90 and none at step 45.
An internal seam between touching polygons produces no marker.

For sky130, `coverage.approximated_rules` names each checked
diffusion (65/20) and tap (65/44) angle rule (`.angle.1` outside
`areaid_en & uhvi`, `.angle.2` inside), plus `li1.angle.1` (67/20),
`poly.angle.1` (66/20), and `met1.angle.1` to `met5.angle.1` (68/20 to
72/20) where only the corner bound ran, including on clean layouts. In
open_pdks `f6eeac7d`, Magic's `sky130A.tech` applies 90-degree edge rules
(`x.2`) to `allactive`, `*locali,rli` and `allpoly,polyfill`, and 45-degree
edge rules (`x.3a`) to `allm1,m1fill` and `allm2` to `allm5`. The KLayout
`sky130A_mr.drc` runset uses polygon corner bounds instead: 90° outside
`areaid_en & uhvi` and 45° inside on diffusion and tap, 45° on local
interconnect (`x.3a`), 90° on poly (`x.2`), and 45° on met1 to met5
(`x.3a`). The curated deck keeps these rules comparable to the KLayout
corner checks and discloses Magic's separate edge-direction requirement.
A 45-degree poly chamfer and a 2:1 metal jog both pass these corner
checks. Their reports name the unchecked edge-direction rules.

### `"both"` — cross-check the two engines (issue #3973)

```
klt drc <file> --engine both --deck <name> [--deck-file <path> | --pdk <variant> [--pdk-root <path>]] [--repeat <N>] [--keep-deck-artifacts <DIR>] [--omit-deck-output] [--format text|json]
```

Runs the curated deck (`--deck`) and the PDK-native deck on the **same
layout** and reports where they differ. It is a comparison surface over the
two existing engines, not a third verification engine: the response embeds
both raw reports **verbatim** under `reports.curated` / `reports.native`
(each keeps its own `status`, coverage and findings), and adds an `identity`
block (layout `content_hash`, PDK, curated and native deck identity, klt
version, and both KLayout versions) and a `comparison` block.
`identity.klayout_version` is the **curated** engine's KLayout version (the
pip wheel); `identity.native_klayout_version` is the **native** binary's own
`-v` version, which can differ (`null` when the native report records none). If the two runs hashed different
layouts or resolved different PDK variants, the command fails (exit 1)
rather than comparing them. `--rules` and `--waivers` are refused (the
cross-check compares whole-deck reports); the native-engine flags
(`--deck-var`, `--timeout-s`, `--allow-deck-errors`, ...) pass through. The
request document accepts `"engine": "both"`.

To retain the evidence behind a cross-check, pass `--repeat N` and
`--keep-deck-artifacts DIR` together. The curated deck runs once.
Native run 1 supplies the comparison, the native contribution to the status
and exit code, and the files listed in `reports.native.deck_artifacts`.
`reports.native.repeat.runs` records all `N` native runs. If any native run
times out or raises a deck error, the cross-check reports the native failure
with `reports.native: null` and preserves the curated report.

Comparison is by **region, not by rule id or count**: zero vs non-zero plus
bbox overlap (the precedent is `docs/design/magic-oracle.md`), so 1 vs 2
markers over the same spot agree. Only rules an explicit mapping group pairs
up (`drc_crosscheck.RULE_MAPPING`, curated rule ids ↔ native RDB categories)
are compared. **The shipped mapping is minimal**: a wrong pairing manufactures
false agreement or disagreement, so groups are added one at a time with a
verified equivalence. It currently carries exactly one group, for `gf180mcu`:
curated `comp.enclosing.contact.1` ↔ native `CO.4` (verified 2026-11-16, issue
#5720: both engines flagged the same 16 contact-enclosure markers in the same
cell, overlapping exactly). Deliberately *absent*: `comp.width.mv.1` ↔
`DF.1a_MV` — since #5719 both sides exclude the `mvsd`/`mvpsd`-marked LDMOS
drains, but by different mechanisms: the PDK deck by boolean clip
(`comp_56v.not(mvsd.or(mvpsd))`), the curated rule by `DerivedLayer`'s
whole-polygon context stage. The two therefore still diverge on a polygon
straddling a marker boundary (dropped whole here, clipped remainder there —
a documented modelling divergence, see `decks/gf180mcu.py`), so the pair is
an unverified divergence, not the verified equivalence a mapping group
requires. Every rule outside
a group is `unmapped`, and an unmapped rule can never produce `agree_*` — so a
real gf180mcu run still reports `not_comparable` (with the contact-enclosure
group's own verdict under `groups`), and the per-engine reports remain the
complete picture.

`comparison.native_fired` lists the native categories outside all mapping groups
that produced at least one marker, sorted by `id`. Each entry gives the native
`id`, its `markers` total from `reports.native.rule_counts`, and the curated
deck's disposition. Text output prints one line per entry. An empty array means
the native run completed with no findings outside the mapping. The field is
absent when `reports.native` is `null`.

| `curated` | Meaning |
|---|---|
| `transcribed` | One or more curated rules cite the native id in `provenance.rule_id`. The entry lists them in `curated_rules`, sorted by `rule`. Each rule's `checked` flag records membership in `reports.curated.coverage.rules_checked`. |
| `unmodeled` | The curated coverage lists the id in `unmodeled_rules` or as the `rule` of an `unchecked_rules` entry. |
| `undisclosed` | No citation or disclosure matches, and every rule in the curated deck has a citation. |
| `unknown` | No citation or disclosure matches, and the curated rule table is unavailable or has uncited rules. |

An exact citation takes precedence over a disclosure. If neither matches,
gf180mcu also recognizes layer-specific metal and via spellings and three
low-voltage (`_LV`) spellings. For example, `M1.1` resolves to the
`Mn.1` citation of `metal1.width.1` alone. A `transcribed` entry records a
citation. Only a verified mapping group can produce an `agree_*` state.

When `comparison.state` is `not_comparable`, `comparison.reason` (issue #5720,
optional, absent on every other state) names which of three causes applied,
most-fundamental first:

| `comparison.reason` | Meaning |
|---|---|
| `mapping_empty` | no group is defined for this deck at all — no comparison was attempted |
| `group_not_covered` | a defined group's rules did not all run on both sides (a `groups[].state` of `not_covered`) |
| `unmapped_rules_ran` | every defined group was covered, but rules outside the mapping ran on either side (`unmapped.curated` / `unmapped.native` non-empty) |

| `comparison.state` | Meaning |
|---|---|
| `agree_clean` | every mapped group covered by both sides, no findings, and **no unmapped rule ran on either side** |
| `agree_violations` | as above, both sides flag the same regions |
| `disagreement` | in a covered mapped group, one engine flagged a region the other did not (`groups[].only_curated` / `only_native` list the bboxes) |
| `not_comparable` | a group not covered by both sides, no groups, or rules on either side outside the mapping (`unmapped.curated` / `unmapped.native`) — an unmapped rule can never produce `agree_*` |
| `native_unavailable` | no native deck (including no installed PDK of `--deck`'s family, #5211), no `klayout` binary, or missing host tools; `reports.native` is `null` |
| `engine_failed` | the native run raised any other error; `reports.native` is `null` |

`status` is `violations` if either engine found some, else the first
no-verdict token, else `clean_partial`/`clean`. A native run that did not
complete is `not_checked` (exit 4) — **never clean** — and does not mask
curated violations (still `violations`, exit 3). Exit codes are the usual
0/3/4, derived from each embedded report's own rollup code. A curated-side
error (bad file, unknown deck) is an ordinary exit-1 error.

**Live comparison prerequisite (documented, not run here).** A live
comparison needs: the `klayout` binary on `PATH`; an open PDK checkout whose
native deck the packaged PDK resolver finds (e.g. `klt pdk` for `gf180mcuD`),
or an explicit `--deck-file`; and the deck's host tools (`--allow-missing-host-tools`
only for a debug probe). The case to try first is the study's wide-metal
gf180mcu gap (`docs/design/custom-transistor-layout-study.md` §4.3 item 5):
a wide-metal layout where the native deck flags spacing the curated deck does
not model. Expected outcome today: `not_comparable` with the native finding
visible in `reports.native` — i.e. the gap is exposed, not silently passed. No
live run is required for merge.

## Coverage

The `sky130` deck is a **curated starter subset**, not the full sky130
design rule manual (which spans hundreds of rules). It currently covers 168
rules — width, spacing, area, and enclosure checks across the `poly`, `diff`,
`tap` (issue #2321), `rpm`/`urpm` marker width (issue #3030), the
`rpm.3`/`rpm.7` resistor rules (issue #10367), the marked-body and slot
resistor rules `rpm.4`/`.5`/`.8` and `licon.2b`/`.2c`/`.2d` (issue #11358)
and the poly-contact `npc` enclosure `licon.15` (issue #11397),
`li1`, `met1`, `licon1`, `mcon`, `met2`, `via` (met1&lt;-&gt;met2 via1),
`met3`-`met5`, `via2`-`via4`, `capm`/`capm2` (MiM-cap top plates), and
`nwell` (issue #1420; `nwell.enclosed.hvi.1`, issue #3031; `tap.enclosed.nwell.1`, the n+ tap's `difftap.10` enclosure, issue #9037), and `npc`/`nsdm`/`psdm` (issue #2934) layers, plus the source deck's entire
manufacturing-grid/corner-angle (`OFFGRID`) group across 38 layers (issue
#2642, see "Manufacturing grid and corner angle" below) — transcribed
directly from the official
community sky130 KLayout DRC deck
([`fossi-foundation/open-pdks`](https://github.com/fossi-foundation/open-pdks),
`sky130/klayout/sky130.lydrc` and `sky130.lyt`; GPLv3). The `met2`/`via`
rules (issue #513) were cross-checked against a real sky130A PDK install's
own current deck (`libs.tech/klayout/drc/sky130A_mr.drc`), whose rule
ids/values for every rule already curated here (`poly.1a`, `li.1`, `li.3`,
`m1.1`, `m1.2`, `m1.4`, `licon.5`, `licon.8`, `ct.2`) match exactly,
confirming it carries the same content. Each rule in
`src/klayout_tools/decks/sky130.py` cites the exact source rule id (e.g.
`"poly.1a"`) and comment it was transcribed from.

Broken down by check kind:

| kind         | count |
| ------------ | ----: |
| `width`      |    23 |
| `space`      |    16 |
| `isolated`   |     4 |
| `enclosing`  |    17 |
| `enclosed`   |     4 |
| `enclosing_adjacent` | 7 |
| `separation` |     3 |
| `area`       |    10 |
| `ongrid`     |    38 |
| `angle`      |    39 |
| `operand_enclosed` | 3 |
| `operand_separation` | 2 |
| `edge_length_space` | 1 |
| `edge_straddle` | 1 |
| **total**    |**168**|

(`enclosed` includes `nwell.enclosed.hvi.1`, issue #3031 — `sky130A_mr.drc`'s
`nwell.9`, "HVnwell must be enclosed by hv marker": a well that touches `hvi`
(75/20) must lie wholly inside it, with no margin required; a well that never
touches `hvi` is not an HV well and is not flagged. **Approximation**: the
runset's marker is `hvi | rdl | uhvi | vhvi`; only `hvi` is read here, so a
well touching `hvi` while also sitting inside an `rdl` (74/20), `uhvi` (74/22)
or `vhvi` (74/21) marker would be flagged.)

(`enclosing_adjacent` is the seven two-adjacent-edges enclosure rules, issues #3316 and #10366 — see "`enclosing_adjacent`" above. `isolated` is `nwell.space.1`, issue #1654 — see below. `area` is the
five `met{1..5}.area.1` minimum-area rules, issue #1955, plus the five
`met{1..5}.holes_area.1` holes-area rules, issue #1976 — see the next
paragraph. `ongrid`/`angle` are the `OFFGRID` group, issue #2642 — the
angle count is one short of the grid count because one layer,
`areaid.rfdiode`, is grid-checked but not angle-checked by the source deck.
`enclosed` also includes `poly.endcap.diff.1`, issue #2936, `tap.enclosed.nwell.1`, issue #9037, and `poly_rs.enclosed.rpm.1`, issue #10367 — see below. `separation` is `capm.5`, `cap2m.5` and, since issue #10367, `rpm.7`. The four
`operand_*`/`edge_*` kinds are the seven clipped-operand resistor rules of issues #11358 and #11397 — see
"`operand_enclosed` / `edge_straddle` / `edge_length_space` / `operand_separation`" below.)

`poly.endcap.diff.1` (issue #2936) transcribes `poly.8` ("min. poly extention
gate (endcap)", 0.13 µm): gate poly must extend at least 0.13 µm past the
diffusion edge at every transistor, along the full gate width. It uses the
`DerivedLayer(mode="gate_endcap")` derivation (`diff` edges under or flush
with `poly`, pushed 0.13 µm outward) paired with `check="enclosed"` and a zero
threshold, so a *flush* gate end — the case the source `.lydrc`'s own
`enclosing(...).without_area(0)` drops — is reported. Not checked: the
SRAM-core 0.11 µm variant and `poly.7` (diffusion extension past poly,
0.25 µm). `klt gen mos_array`/`diff_pair` draw 0.15 µm endcaps on sky130 so
generated devices stay clean.

`nwell.width.1`/`nwell.space.1` (issue #1420) close this deck's original
gap on the well layer: before these two rules, `DECK` had *zero* rules
referencing `nwell` (64/20), even though `EXTRACTION_DECK` has always used
that exact layer for PMOS device recognition and body-net derivation — a
layout with illegally-close, effectively-merged well islands passed `klt
drc` cleanly on the very layer its own extraction correctness depends on.
`nwell.space.1` uses this engine's `"isolated"` check kind (issue #1654),
matching its source rule's own `isolated` semantics exactly: spacing is
measured between distinct nwell polygons only, never a concave notch carved
into one merged nwell polygon — see its own docstring in `sky130.py`. One more
official well rule — `difftap.8`, `nwell`'s 0.18 µm enclosure of p+ diffusion
(`diff.and(psdm)`) — is deliberately **not** transcribed; see the "nwell
(well-layer) rule coverage" note in `sky130.py`'s own module docstring for
the full reasoning.

`tap.enclosed.nwell.1` (issue #9037) transcribes its n+ tap counterpart
`difftap.10` ("min. n+tap enclosure by nwell", 0.18 µm): an n+ tap -- a `tap`
polygon under `nsdm`, which is what a well tie is -- must be enclosed by
`nwell` by 0.18 µm. The scope is a `DerivedLayer(mode="overlapping")` selection of
the whole `tap` polygons that share area with `nsdm` — the source clips `tap`
to `nsdm`, so a tap only partly under its implant is measured whole here —
and the source's `tap.not(uhvi)` exemption is not modelled, so a tap inside
`uhvi` is held to the same margin; both differences are strict. A tap no
`nsdm` covers, a tap under `psdm`, and an `nsdm`-covered tap that touches no
`nwell` (a substrate tie) are not flagged, so a layout drawing no `tap` at
all (every `sky130_fd_sc_hd` cell) leaves the rule skipped.

**Precision-poly-resistor head rules are not checked (issue #3077).** The
deck has no rule for the contacts on a precision poly resistor's heads:
`licon.1b` (0.19 µm contact width) and `licon.1c` (2.0 µm contact length,
and the 2.16 µm poly-contact-extension that `sky130A.tech`'s DRC reports as
"poly contact extends poly resistor by < 2.16um"), nor `rpm.1`'s minimum
mask width. The ordinary 0.17 µm size check excludes these heads. A
`klt gen res_array` `high`/`xhigh` cell reads `clean` here, and since issue #5704 the generator also draws its end heads
to the 2.16 µm extension — the two verdicts no longer disagree on that rule
for generated cells (verified live, 2026-11-17: the pre-#5704 cell reported
`licon.1c + li.5` under Magic `drc(fast)`/`drc(full)` while this deck said
`clean`; the fixed cell reports `No errors found.` under both). Both
`licon.1c` and `rpm.1` were head-geometry-derived — measured 2026-11-15
(Magic 8.3.683, open_pdks sky130A `c6d73a35f524`, klt
`0.9.3.dev3+gd5d57daf9a14`): a uniform 0.2 µm marker (`spacing_um` <= 0.4)
left `rpm.1` unchanged while head length alone cleared it. For
arbitrary layout a `klt drc --deck sky130` pass still is not evidence the
heads meet `licon.1b/c` — the deck has no such rule;
`klt drc --engine klayout` (the PDK's own `sky130A_mr.drc`) is the
independent check. The published licon count per terminal (`rpm.1h`/`rpm.1i`)
is not checked either — see "Poly resistor checks" below. This gap is
documentation-only: no field of the JSON
`coverage` object changes.

**Poly resistor checks (issues #10367, #11358).** The curated deck checks `rpm.7`
(`rpm.separation.poly.1`, 0.2 µm) and `rpm.3` (`poly_rs.enclosed.rpm.1`,
0.2 µm) from `sky130A.lydrc`. The spacing check measures facing edges on
`rpm` and `poly`. The enclosure check measures whole polygons of
`poly_rs & psdm` that touch `poly`. The
source clips its operand to `poly & poly_rs & psdm`, so a `poly_rs` shape
reaching past its `poly` is measured whole: strict, and declared in
`coverage.approximated_rules` as `whole_polygon_selection`. The `psdm` term
is load-bearing — the n+ ESD resistors of `sky130_fd_io` draw `poly_rs`
without it and are outside the operand — and the rule reads `rpm` only, so
an `xhigh` resistor under `urpm` is not checked.

Since issue #11358 the same source's `rpm.4`, `rpm.5`, `rpm.8`, `licon.2b`,
`licon.2c` and `licon.2d` are checked too, each on a boolean clip of two or
three layers (an `OperandSpec`, see the check kinds below), and since
#11397 so is `licon.15`:

- `rpm.4` (`poly_rs.enclosed.psdm.1`, 0.11 µm) and `rpm.5`
  (`poly_rs.enclosed.npc.1`, 0.095 µm) enclose `poly & poly_rs & rpm`, the
  legacy operand, in `psdm` and `npc`. The published `prec_resistor` also
  intersects `psdm` (and takes whole `poly` polygons overlapping `poly.rs`),
  which would leave `rpm.4` asking `psdm` to enclose part of itself and a
  resistor drawn without `psdm` with nothing to check; the deck measures the
  legacy clip and reports a missing `psdm` or `npc` as the escape it is
  (`source_operand`). The approximation cuts both ways: where `poly_rs` or
  `rpm` covers only part of a resistor, the rest of the published
  `prec_resistor` is **not** measured, so a clean report does not establish
  published `rpm.4`/`rpm.5` there.
- `rpm.8` (`rpm.straddle.poly.1`) is `rpm.and(poly).edges.not(poly.edges)`:
  each edge of the clip that is not a drawn `poly` edge is where `poly`
  crosses the `rpm` boundary. Interior, flush and disjoint `poly` are clean.
- `licon.2b` (`licon.slot_edge.space.1`, 0.35 µm) spaces the 0.19 µm edges of
  the resistor licon `licon & poly.interacting(poly_rs) & rpm` (the legacy
  predicate; `sky130A_mr.drc`'s `prec_resistor` adds `urpm` and `psdm` to
  its own exemption operand, these lines do not). A **slot** is a resistor
  licon with a 2.0 µm edge (the legacy selector; an off-width slot is still
  spaced, its width being `licon.1b`'s). The published `licon.2b` applies to
  two `slotted_licon` (0.19 µm × 2.0 µm); like the legacy line, the deck
  selects every 0.19 µm edge of a resistor licon whatever the contact's
  length, so it also reports, for example, two 0.19 µm × 1.0 µm contacts
  (`source_operand`, stricter). `licon.2c`
  (`licon.slot.separation.1`, 0.51 µm) spaces two slots on every edge pair
  but the two 0.19 µm edges `licon.2b` allows, which is the published rule
  ("except for rule licon.2b") rather than the legacy line. That line carries
  no such exemption and names every resistor licon, squares included, as its
  second operand; the slots are in that operand too, so under KLayout's
  default edge shielding the pinned predicate **can miss** pairs inside the
  marked `poly`: two slots side by side, or a slot and a square, 0.505 µm
  apart report nothing there (KLayout 0.30.12, open_pdks `f6eeac7d`). A clean
  native `licon.2c` therefore does not establish those spacings. `licon.2d`
  (`licon.slot.separation.licon.1`, 0.51 µm) is the legacy line (resistor
  licon against every licon outside it) plus the published slot-to-square
  pairs inside the marked `poly`. The `licon.2c` and `licon.2d` splits are
  declared `published_semantics`.
- `licon.15` (`licon.enclosed.npc.1`, 0.1 µm) encloses `licon & poly` in
  `npc`, a poly licon with no `npc` at all included (`source_operand`: the
  published `poly_licon` also drops a licon on `diff` or `tap`, which
  `licon.14`/`licon.17` keep off `poly`). `klt gen` draws the `npc` around
  every poly contact it draws on sky130 (`mos_array`/`diff_pair`/`esd_device`
  with `gate_contact`, and every flavour of `res_array`, issue #11397), so a
  generated cell is clean here. A contact landed **by hand** on the bare-poly
  gate port of a `mos_array`/`diff_pair`/`esd_device` without `gate_contact`
  is the lander's to cap — 0.1 µm of `npc` around the cut — or it is reported; see
  `gen.md`'s `gate_contact` note.

NOT ENFORCED, from the same two source tables:

| case | why |
| ---- | --- |
| `rpm.1h`, `rpm.1i` | one licon per `xhrpoly_0p69` terminal, two per `xhrpoly_1p41`. The terminal is `prec_resistor & li`, but the limit needs the device's width class, a per-device classification no `DrcRule` primitive makes. Published only: neither pinned runset checks it. Listed in `coverage.unmodeled_rules`. |
| `urpm` forms of `rpm.3` / `rpm.7` | the proposed 0.2 µm body enclosure and 0.2 µm spacing to exterior poly for `xhigh`. No published rule or runset id names them: `p029-rpm_dotdash.csv` scopes both to `rpm`, and `sky130A_mr.drc` line 748 uses `urpm` only to exempt a licon. An `xhigh` resistor under `urpm` alone is checked by none of the `rpm.*` rules, so there is no id to list in `coverage.unmodeled_rules`. |
| `licon.18` | "Npc must enclose poly_licon" is the zero-margin form of `licon.15`, so a poly licon with no `npc` **is** reported, under `licon.15`. The legacy line 397 instead reports every `npc` polygon touching no `licon & poly` — every transistor gate — which contradicts the text. Listed in `coverage.unmodeled_rules`. |
| `licon.1b` / `licon.1c` | the 0.19 µm × 2.0 µm slot size itself: see "Precision-poly-resistor head rules are not checked" above. |

`poly.9`, `licon.1b/c` and
`hvnwell.8` remain in `coverage.unmodeled_rules`: `poly.9` needs an AND with
a three-layer union on one side and a three-layer union on the other,
`licon.1b/c` a whole-polygon selection by the polygon's own edge lengths plus
two rectangular bounds, and `hvnwell.8` the "different nets" condition on an
hvi-scoped derived region. The legacy `poly.9` and `hvnwell.8` expressions
also report nothing on their textbook violations: the clipped fragment's
edges coincide with its parent shape's, and KLayout's default edge shielding
suppresses every pair (KLayout 0.30.12, open_pdks `f6eeac7d`, measured
2026-12-22). A literal transcription would have enforced nothing.

**MiM capacitor spacing (`capm.8`) remains unmodeled.** The legacy
`sky130A.lydrc` checks via1 (68/44) beside a plate over met2. This deck uses
the met3 plate stack. On that stack Magic's `sky130A.tech` checks via2
(69/44) against the plate. It grows the imported cut by 40 nm and checks
100 nm clearance. On the pinned PDK, a 135 nm axial gap fails and 140 nm
passes. Magic also flags a via2 fully covered by the plate. A two-layer
separation check measures facing edges and misses a covered cut.

Other approximations in the curated deck include the following rules.
`diff.width.1` and `tap.width.1` (issue #2321) are the two
curated halves of one rule defined on a *compound* layer expression (a
boolean union of two mask layers — `difftap.1`'s `diff.or(tap)`), each
checking one drawn layer of the union, because the native
`Region` check primitives check one layer, or one layer against one other
layer, at a time — they do not evaluate arbitrary layer expressions the way
the DRC-DSL script runner does. `li1.enclosing.licon1.1` and
`tap.enclosing.licon.1` (issue #2321) are no longer among them: they are the
containment halves of `li.5` and `licon.7`, whose margins the
`enclosing_adjacent` rules enforce (issue #10366). `licon1.width.1` and `mcon.width.1` (issue
#2594) carry both halves (as of issue #2835) of the two fixed-size cut rules
`licon.1` ("min/max. licon length : 0.17um") and `ct.1`
("minimum/maximum width of mcon : 0.17um"). The cut selections above exclude
precision-resistor geometry and ring-shaped or `areaid:ce` mcon. Rectangularity
(`licon.1_c`, `ct.1`) remains unchecked. The max-size halves of `via.width.1`/`via2.width.1`/`via3.width.1`/`via4.width.1` are now enforced (`via2`-`via4` as of issue #2443):
`DrcRule.threshold_max_dbu` (issue #2370/#2388) encodes `via.1a_b`'s 0.15 um
cap exactly, after issue #2585 stopped `klt gen compose` drawing that cut
oversized — see "Fixed-size rules" above. The rectangularity requirement
(the cut must be square, not merely bounded in size) stays a residual,
documented approximation: a bounding-box bound cannot reject an L-shaped cut
that fits inside the cap's box (0.15 um for `via`, 0.2/0.2/0.8 um for
`via2`/`via3`/`via4`). The adjacent-edge refinements of `met1.enclosing.via.1`
and `met2.enclosing.via.1` run as separate `enclosing_adjacent` rules
(`via.5a` and `m2.5`). (`met2.width.1` was previously
grouped in this list too;
issue #2388 re-checked it and found its own upstream rule, `m2.1`, is a
plain minimum-width check with no maximum counterpart in either
`sky130A_mr.drc` or the resolved `sky130A.lydrc` — confirmed by the #747
golden-deck cross-check recording no disagreement for it — so it was never
actually an approximation of a max-bound rule and is not listed here.)
Every approximation is called out explicitly in its rule's docstring; the
threshold *values* used are always the real, unmodified source values; the
two zero-threshold containment rules are described next.

**No deck authors a `"density"` rule, and that is a decision, not an
unstated gap (issue #1975).** The `"density"` check kind exists (issue #812,
documented above) but no rule in any shipped deck uses it, and none is
planned until the precondition at the end of this note is met. The reasoning
comes from reading what the open PDKs' own density decks actually do, in the
same pinned install this deck's rule values are verified against
(`fossi-foundation/open-pdks` at
`f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7`, i.e. `ciel enable --pdk sky130
f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7`; the density decks are byte-identical to
the earlier `c6d73a3` build's):

- **`sky130A_mr.drc` — the deck this repo transcribes from — contains no
  density rules at all.** The only density-shaped rules anywhere in its
  sibling `sky130A.lydrc` are `vpp.5a`/`vpp.5b`/`vpp.5c`, which bound
  met3/met4/met5 coverage *inside each `vpp` (vertical-parallel-plate
  capacitor) marker polygon* at 0.25/0.3/0.4 via `with_area(0 ..
  area(vpp.and(mN)) * ratio)` — a per-polygon ratio between two layers, not
  a windowed density, and not expressible by the `"density"` primitive
  either.
- **The one real sky130 density deck is not windowed.**
  `libs.tech/klayout/drc/met_min_ca_density.lydrc` computes a *single*
  whole-design ratio per layer, with `chip_boundary = input(235, 4)`
  (`prBoundary`; magic's `BOUND`) as the denominator — `full_area =
  chip_boundary.area` — and reports its verdict on `chip_boundary` itself,
  one violation for the whole design. There is no window size in that file
  to transcribe. Its companion `gf180mcu_density.lydrc`, shipped in the same
  directory, has exactly the same shape (one `comp` ratio against
  `input(235, 4)`, `0.7` max).
- **Its bounds are inverted, and include fill.** Each rule is written on the
  *complementary-area* ("ca") density, `1 - metal_area / full_area`, with a
  floor: `li1.pd.1d`, `m1.pd.1d`, `m2.pd.1d`, `m3.pd.1d`, `m4.pd.1d` at
  `0.4`, `m5.pd.1d` at `0.24` — algebraically *maximum* metal densities of
  0.6 and 0.76. The numerator unions each metal with its own fill layer
  (`li1fill` 56/28, `m1fill` 36/28, `m2fill` 41/28, `m3fill` 34/28, `m4fill`
  51/28, `m5fill` 59/28) and excludes the via datatype (44) from the metal
  wildcard.

So the windowed primitive is not merely a loose approximation of these
rules — it is the wrong shape for them. Transcribing `m1.pd.1d` against it
would require inventing a window size the source rule does not have,
reporting N per-window violations where the source reports at most one
design-level one, and dropping the fill term; the resulting rule would
borrow an official id for geometry the official deck never evaluates. That
violates this section's own standing convention that transcribed thresholds
are "always the real, unmodified source values," so a caveated transcription
was rejected rather than shipped with a warning attached.

The engine change that *would* make these transcribable is therefore not a
floorplan-*windowed* tiler but a boundary-scoped **whole-region** ratio: a
`DrcRule` that names a boundary layer, sums the checked layer (optionally
unioned with a fill layer) inside it, and compares the single fraction
against `density_min`/`density_max`. That is deferred because it would be
inert here today: **nothing this repo ships draws 235/4** (a composed layout can opt in via `klt gen-compose`'s `options.boundary`, #3998; see [`gen-compose.md`](gen-compose.md)).
Verified across `examples/`, `blocks/`, and `tests/corpus/` — the sky130
standard cells carry 236/0 (`OUTLINE`) and 81/4 (`areaid.standardc`), the
generator and routing outputs carry neither, and no `klt` verb emits a
`prBoundary`. A boundary-scoped rule added now would silently check nothing
on every layout in the corpus. The precondition for revisiting is a
chip-level assembly step that emits a real `prBoundary` — at which point the
rule ids, bounds, and fill layers above are the transcription source.

**Measured (issue #4844, sky130A from ciel, KLayout 0.30.12).** With
`options.boundary` set, `klt drc --engine klayout --deck-file
.../gf180mcu_density.lydrc` runs headless and its denominator is exactly the
drawn 235/4 rectangle: a gf180 `comp` 22/0 rect covering 89.6% of the boundary
yields one `comp.density` violation reported on the boundary rect, while the
same content without a boundary is a vacuous pass (`chip_boundary.area` = 0).
The deck keys on gf180 `comp` 22/0, so it passes vacuously on pure sky130
content even with a boundary, and `klt drc` reports `coverage_unknown` (exit 4)
for it when clean because it declares no rule categories.

`li1.enclosing.licon1.1` (issue #551) and `tap.enclosing.licon.1` (issue
#2321) carry a 0.0 um threshold, i.e. "`li1` (or `tap`) must actually cover
the `licon1` cut it lands on", reported entirely by the zero-overlap escape
term described above. They close the same asymmetry as gf180mcu's
`metal1.enclosing.contact.1` below: `diff` and `poly` (the layers *below*
`licon1`) were checked by `licon.5`/`licon.8`, but `li1`, the conductor
immediately *above* it, was not. Their source rules, `li.5` and `licon.7`,
publish 0.08 um and 0.12 um, but only on one of every two *adjacent* edges
of a cut, and real layout takes advantage of that: a minimum-width `li1`
strap sits exactly flush with the cut on two opposite edges, so an
unconditional 0.08 um enclosure check flags correct-by-construction geometry
(measured against this repo's own corpus: 6-56 sites per standard cell, 6566
across the OpenROAD-produced GCD macro). The published margins are therefore
separate rules, `li1.enclosing_adjacent.licon1.1` and
`tap.enclosing_adjacent.licon.1` (issue #10366; see "`enclosing_adjacent`"
above), which report nothing on that corpus.

`met1.area.1`/`met2.area.1`/`met3.area.1`/`met4.area.1`/`met5.area.1`
(issue #1955) are five of the ten `"area"`-kind rules the kind-breakdown
table above counts: a minimum-area check for every metal layer this deck
already covers with a width/space rule, transcribed from the same real
sky130A install cited above — `sky130A_mr.drc`'s `m1.6`/`m2.6`/`m3.6`/
`m4.4a`/`m5.4`. Before these, the deck had no `"area"`-kind rule at all (the
check primitive existed since issue #812, but no rule used it), so a
minimum-area violation — a routine defect class in automated P&R output —
passed `klt drc` with a bare `status: "clean"` verdict and no rule having
looked at it.

`met1.holes_area.1`/`met2.holes_area.1`/`met3.holes_area.1`/
`met4.holes_area.1`/`met5.holes_area.1` (issue #1976) are the other five
`"area"`-kind rules: the holes-area *companion* of each rule above,
transcribed from the same install's `m1.7`/`m2.7`/`m3.7`/`m4.7`/`m5.7`. Each
scopes the area threshold to the checked layer's **holes** (the interior
voids of a merged metal region — an enclosed slot in a wide plate or a
fill pattern) rather than the metal polygon itself, via
`DerivedLayer`'s new `"holes"` mode (`klayout.db.Region.holes()`, see
`DerivedLayer`'s own docstring in `src/klayout_tools/decks/rules.py`). A
plate with no holes at all derives an empty region under this mode, which
stays clean, not an error. `"density"`/`"antenna"` remain unused entirely —
density in particular stays a separate follow-on, since a real density
check scopes to a floorplan boundary this engine's windowed `"density"`
implementation has no concept of (see "`"area"`/`"density"`/`"antenna"`
check kinds" above).

### Manufacturing grid and corner angle (the `OFFGRID` group, issue #2642)

Unlike every other rule family above, this one is transcribed from its source
block **in full**: all 38 layers `sky130.lydrc`'s `if OFFGRID ... end` block
checks get an `<layer>.ongrid.1` rule at the single published grid, 0.005 um
(`x.1b`), and all but one get an `<layer>.angle.1` rule at that layer's
published limit (`x.3a`, 45 degrees, on the implant/well/metal layers; `x.2`,
90 degrees, on `poly`, the cut/via layers, and `mf`). The per-layer table
lives in `_OFFGRID_ROWS` in `src/klayout_tools/decks/sky130.py`, in the source
block's own line order so it can be diffed against the upstream file directly.

Layers covered (deck naming; the source script's own variable name in
parentheses where it differs): `dnwell`, `nwell`, `pwbm`, `pwde`, `hvtp`,
`hvtr`, `lvtn`, `ncm`, `diff`, `tap`, `tunm`, `poly`, `rpm`, `npc`, `nsdm`,
`psdm`, `licon1` (`licon`), `li1` (`li`), `mcon`, `vpp`, `met1` (`m1`), `via`,
`met2` (`m2`), `via2`, `met3` (`m3`), `via3`, `nsm`, `met4` (`m4`), `via4`,
`met5` (`m5`), `pad`, `mf`, `hvi`, `hvntm`, `vhvi`, `uhvi`, `pwell_rs`,
`areaid_re`.

Three transcribed absences, recorded rather than inferred — the issue's own
"never silently default" requirement:

- **`areaid_re` (areaid.rfdiode, 81/125) is grid-checked but not
  angle-checked.** It is the one layer in the OFFGRID block with an `ongrid`
  call and no `with_angle` call; its angle constraint lives in the `FEOL`
  block instead, under a different rule id (`rfdiode.1`), which this deck
  does not transcribe. Hence 38 `ongrid` rules and, with the `diff`/`tap`
  pairs below, 39 `angle` rules.
- **`diff`/`tap` angle is a rule pair split by `areaid_en & uhvi`.** The
  source block splits each of those two layers by a *three-input* derived
  layer — `diff.not(areaid_en.and(uhvi)).with_angle(0 .. 90)` (`x.2`) versus
  `diff.and(areaid_en.and(uhvi)).with_angle(0 .. 45)` (`x.2c`).
  `<layer>.angle.1` is the first, 90 degrees outside the intersection of the
  two markers, and `<layer>.angle.2` the second, 45 degrees inside it; the
  scope is the same geometric clip, a named `layer_selection`
  (`sky130_cuts.en_uhvi_scope`), since `DerivedLayer` combines only two drawn
  layers. A layout that draws neither marker has an empty inside region, and
  `<layer>.angle.2` is reported `inapplicable`. Before issue #10366 both
  layers carried the 45-degree limit everywhere, so a diff or tap corner
  between 45 and 90 degrees outside the marker passed. These four are also
  the only rules in the group left voltage-*dependent* (their source rule
  has a second published column); every other rule in the group is
  `voltage_independent`.

  What the pair does **not** catch is a 45-degree *edge*: `with_angle` bounds
  the interior corner angle, and a chamfer or octagon has 135-degree corners,
  so neither this deck nor the PDK runsets select it at a 90-degree limit
  (KLayout 0.30.14: an octagon reports 0, a 45-45-90 triangle 2). Magic's
  `angles allactive 90` rejects such an edge.
- **`capm`/`capm2` (MiM-cap top plates) get no grid or angle rule at all,**
  because the source OFFGRID block checks neither — even though both carry
  width/space/enclosure rules here and sit directly on `via3`/`via4` and
  `met3`/`met4`, every one of which *is* checked. An off-grid MiM top plate
  therefore still reads clean, by transcription rather than by oversight. The
  full list of modelled-but-unchecked layers, with reasons, is
  `OFFGRID_UNCHECKED_LAYERS` in `sky130.py`, and
  `tests/test_drc_offgrid.py` fails if a future layer joins the deck without
  landing in one list or the other.

**gf180mcu has the grid half only (issue #3001).** The PDK runset's
`rule_decks/geom.drc` opens with the same on-by-default `if OFFGRID` group
(`run_drc.py --no_offgrid` disables it), and the `gf180mcu` deck now carries
an `<layer>.ongrid.1` rule at its single published grid, 0.005 um, for every
curated layer the runset grid-checks (`_OFFGRID_ROWS` in
`src/klayout_tools/decks/gf180mcu.py`; `klt deck rules --deck gf180mcu`
lists the live set; the runset layers with no curated GDS number are listed
in its `OFFGRID_UNCHECKED_LAYERS`). There is **no**
`"angle"` rule: the runset's `<layer>_angle` statements are
`edges.without_angle(0).without_angle(45)…` edge-direction checks, not the
`with_angle` corner-angle primitive sky130 uses. The curated gf180mcu deck
does not transcribe those direction checks. Before the grid rules were added,
a `klt gen mos_array` guard-ring cell the runset
failed with `contact_OFFGRID` read `clean` here.

**`sg13g2` and `sg13cmos5l` remain uncovered.** They author no
`"ongrid"`/`"angle"` rule yet: the check kinds are PDK-agnostic, but each
deck's grid/angle values have to be transcribed from *its own* signoff deck,
which is separate work per PDK and is not done here.

Antenna coverage, unlike density, is **not** a gap in the toolset — it is
simply a different verb. `klt erc` (issue #860) produces a per-gate
antenna-ratio verdict against a sky130 limit table on a routed layout, with
the per-net connectivity a real process-antenna-area-ratio check needs and
`klt drc`'s purely-geometric `"antenna"` primitive (above) deliberately does
not have. See [`docs/cli/erc.md`](erc.md); this deck's *not* authoring an
`"antenna"`-kind `DrcRule` is a scoping choice, not missing capability.

The `gf180mcu` deck is likewise a **curated starter subset**. Rather than
quote a rule total that stales with every transcription issue, this
description names the rule families and points at the live sources:
`klt deck info --deck gf180mcu` ([`deck.md`](deck.md#klt-deck-info)) reports
the current count as `enforced_rule_count`, and
`klt deck rules --deck gf180mcu` ([`deck.md`](deck.md#klt-deck-rules)) lists
every rule. The deck's core is width, spacing, and enclosure checks across
the `Poly2`, `Comp` (diffusion/active), `Nplus`/`Pplus` (implant),
`Contact`, `Via1`-`Via4`, `Metal1`-`Metal5`, and `MetalTop`
layers (among them `Comp` width and spacing and the gate Poly2/COMP rules, as
`_LV`/`_MV` pairs scoped to the `Dualgate` voltage-domain marker — see "Voltage-domain rule pairs"
above), plus a first increment of well/substrate-tap coverage (`Nwell`
spacing and Nwell-tap enclosure), the two implant layers' context-free
rules (width, spacing, space to the opposite-type diffusion, gate overlap,
and extension beyond their own diffusion — issue #2369), one bipolar
(BJT)-specific device rule
(`DRC_BJT` mark-layer separation), the MiM capacitor stack
(`Metal4`/`FuseTop` bottom-/top-plate spacing and overlap, the virtual
bottom plate's `Via4` overlap and its `Via3` exclusion, see "Sized/derived-layer
rules" above), and
the bond-pad chapter's one hard, coded rule (`Metal5`'s overlap of the
`Pad` passivation opening, 5LM variant only) — transcribed from the
published GlobalFoundries 180nm MCU **Design Rule Manual**
([`google/gf180mcu-pdk`](https://github.com/google/gf180mcu-pdk),
`docs/physical_verification/design_manual/`; Apache License 2.0),
specifically the "7.4 Nwell" (`NW.*`), "7.5 Comp" (`DF.*`), "7.7 Poly2"
(`PL.*`), "7.8 Nplus" (`NP.*`), "7.9 Pplus" (`PP.*`), "7.12 Contact"
(`CO.*`), "7.13 Metaln" (`Mn.*`, extended to
`n = 2..5`), "7.14 Vian" (`Vn.*`, `n = 1..4`), "7.15 MetalTop" (`MT.*`),
"9.1 Bond Pad" (`PAD.*`), "10.4.2
MIM Capacitor, Option B" (`MIMTM.*`), and "10.7 DRC_BJT Mark Layer"
(`BJT.*`) sections. Unlike
sky130 (transcribed from a live, KLayout-runnable `.lydrc` script), most of
this deck cites the DRM's own published rule ids (e.g. `"DF.1a"`, `"PL.1"`,
`"CO.1"`, `"Mn.1"`, `"MT.1"`, `"MIMTM.1"`, `"NW.2a"`, `"DF.4d"`, `"BJT.3"`)
and numeric values directly, because the snapshot of the companion KLayout
DRC-deck repo
([`google/globalfoundries-pdk-libs-gf180mcu_fd_pv`](https://github.com/google/globalfoundries-pdk-libs-gf180mcu_fd_pv))
originally consulted did not open-source the core FEOL/BEOL width/space/
enclosure checks as executable rule-deck code. That is no longer true of a
current PDK build: the conductor-over-cut enclosure rules added in issue
#551 (`CO.6`, `V1.3a`, `Vn.3b`/`Vn.4a` — see the next paragraph) are
re-derived from a real fetched install's own
`libs.tech/klayout/tech/drc/rule_decks/{contact,via}.rb`
(`ciel enable --pdk gf180mcu f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7`;
re-verified against that tree 2026-10-16, thresholds unchanged from the
earlier `c6d73a3` build's `drc/rule_decks/{contact,via1,via2,via3,via4}.drc`.
gf180mcu's LVS-derived extraction deck was re-verified against the same tree in #3540 and now cites `f6eeac7`), and each cites both its DRM rule id and the executable
statement it was re-derived from. The same install's `comp.drc` (issue
#1110's `_LV`/`_MV` voltage-split rules) and `{nplus,pplus}.drc` (issue
#2369's `NP.3a`/`NP.5a`/`NP.5b` and `PP.*` mirrors, whose `PCOMP`/`NCOMP`/
gate derivations only the executable deck states) are cited the same way.
The families enumerated above are the deck's core, not its whole rule
table: later issues added the deck-wide `<layer>.ongrid.1` family (see
"gf180mcu has the grid half only" above), `Dualgate`'s own width and
spacing (see "Voltage-domain rule pairs" above), the `Comp` coverage and
tap-distance rules (see the `"comp_coverage"` and `"tap_distance"` check
kinds above), and the salicide-block (`SB.*`), ESD-implant (`ESD.*`),
guard-ring-marker (`GR.*`), e-fuse (`EF.*`) and 10 V LDMOS (`MDN.*`/`MDP.*`)
rules described in the paragraphs below — `klt deck rules --deck gf180mcu`
is the complete list.

**"7.5 Comp"/"7.7 Poly2"/"7.12 Contact" are only partially transcribed, and
such a gap has had a documented real-world cost (issue #1575).** This deck
models `DF.1a`/`DF.3a`/`DF.4d`/`DF.6` from "7.5 Comp",
`PL.1`/`PL.3a`/`PL.4`/`PL.5a`/`PL.5b` from "7.7 Poly2", and
`CO.1`-`CO.4`/`CO.6`/`CO.7` from "7.12 Contact". Running gf180mcu's own
official signoff deck (`libs.tech/klayout/drc/run_drc.py`, table `main`)
against `klt gen mos_array`'s documented-default gf180mcu output once found
real violations of `DF.6`, `PL.4`, `PL.5a`, `PL.5b`, `CO.7` and `DF.12`, while
`klt drc --deck gf180mcu` reported the same output `status: "clean"` because
none of the six was checked. All six are checked now (`DF.12` as
`comp.coverage.1`, `CO.7` as `contact.separation.poly2.1`, the other four as
below). See [`klt gen`](gen.md)'s "PDK-family support" section for that
reproduction and the generator geometry fix (issue #1577).

**Gate end cap, field-Poly2 space and COMP overhang, `PL.4`/`PL.5a`/`PL.5b`/
`DF.6` (issue #12046).** Transcribed from the foundry's executable
`rule_decks/poly2.rb` and `comp.rb`, each as a 3.3 V / 5 V-6 V pair split by
`Dualgate`:

| Official rule | `klt drc` rule id | Threshold |
| --- | --- | --- |
| `PL.4_LV` / `PL.4_MV` | `poly2.endcap.comp.1` / `.mv.1` | 0.22 um Poly2 end cap beyond COMP |
| `PL.5a_LV`, `PL.5b_LV` | `poly2.separation.comp.1` | 0.10 um field Poly2 to COMP |
| `PL.5a_MV`, `PL.5b_MV` | `poly2.separation.comp.mv.1` | 0.30 um field Poly2 to COMP |
| `DF.6_LV` / `DF.6_MV` | `comp.enclosing.poly2.1` / `.mv.1` | 0.24 / 0.40 um COMP beyond the gate |

A gate stripe ending flush with the COMP edge is reported by both the end-cap
and the overhang rule, and field Poly2 abutting COMP by the separation rule
(and, as in the foundry deck, by the end-cap rule). `DF.6` reads only COMP
that a Poly2 shape overlaps. `otp_mk` (173/5), `ymtp_mk` (86/17) and the
10 V LDMOS drain markers `MVSD` (210/0) and `MVPSD` (11/39) are subtracted
from Poly2 as the runset does, so an end cap reaching into a marker counts only
up to its edge. `DF.6` also subtracts `SramCore` (108/5). The 5 V-6 V `PL.5`
rule then keeps the remaining Poly2 polygons `outside` `SramCore`, which
includes ones only touching it. Known differences from the runset:

- A COMP polygon touching `MVSD` or `MVPSD` is **not checked** by any of these
  rules, including its part outside the marker. The pinned runset (open_pdks
  `f6eeac7d`) clips COMP at the marker instead, which reports `PL.4_MV` and
  `DF.6_MV` on the PDK's own 10 V PCells; later upstream revisions drop those
  findings.
- `V5_XTOR` is not read: geometry touching it outside `Dualgate` is checked
  at 3.3 V, where the runset checks neither column.
- `DF.6`'s gate selection does not subtract `res_mk`.

**COMP contact to gate Poly2 spacing, `CO.7` (issue #11308).** The deck
transcribes `CO.7` (0.15 µm, `contact.separation.poly2.1`) from the
foundry's executable `rule_decks/contact.rb`:
`contact.and(comp).not(otp_mk).separation(tgate.not(otp_mk), 0.15.um,
euclidian)`, with `tgate = poly2_drawn.and(comp).not(res_mk)`. The subject is
the COMP contact; the other operand is the gate Poly2 over the same COMP, so
field Poly2 and a `RES_MK` resistor body are never measured, and `O.CO.7`
(the OTP variant) stays unmodeled. Unlike `CO.3`/`CO.4`, `CO.7` has no
`SramCore` exclusion. Both operands are boolean combinations of drawn
layers, carried as a `DerivedLayer` on each side of the rule (see
"Sized/derived-layer rules" above), so the transcription is exact. Until
#11308 `CO.7` sat in `coverage.unmodeled_rules` and a clean run passed a
source/drain contact 0.14 µm from its own gate.

**High-sheet poly-resistor (`HRES.*`) rules (issue #11185).** All twelve ids
`rule_decks/hres.rb` emits are checked (`HRES.11` is not a DRC check), by the
`"poly_res"` check kind above, in `decks/gf180mcu_poly_res.py`:

| Rule id | Runset id | Checks |
| ------- | --------- | ------ |
| `hres.space.resistor.1` | `HRES.1` | `Resistor` markers of high-sheet bodies 0.4 um apart |
| `hres.width.poly2.1` | `HRES.2` | body width 1 um |
| `hres.space.poly2.1` | `HRES.3` | body spacing 0.4 um |
| `hres.enclosing.resistor.poly2.1` | `HRES.4` | `Resistor` 0.4 um past the body |
| `hres.separation.poly2.1` | `HRES.5` | `Resistor` 0.3 um from `Poly2` without `SAB` |
| `hres.separation.comp.1` | `HRES.6` | `Resistor` 0.3 um from `COMP` |
| `hres.enclosing.pplus.contact.1` | `HRES.7` | `Pplus` 0.2 um around each contact on a body |
| `hres.separation.sab.contact.1` | `HRES.8` | `SAB` 0.22 um from each contact on a body |
| `hres.enclosing.sab.poly2.1` | `HRES.9` | `SAB` 0.28 um past the body across its width |
| `hres.overlap.pplus.sab.1` | `HRES.10` | `Pplus` overlaps `SAB` by exactly 0.1 um |
| `hres.coverage.res_mk.1` | `HRES.12a` | `RES_MK` coincides with the body between its `Pplus` heads |
| `hres.space.res_mk.1` | `HRES.12b` | a large `RES_MK` 20 um from another |

A body is `Poly2` interacting `SAB`, `RES_MK` and `Resistor`. The runset also
requires it to touch `Pplus`, so a body whose heads carry no `Pplus` passes the
native deck unexamined. The curated deck does not select by `Pplus`, and
reports more than the runset in three places: `HRES.7` also reports a head
contact with no `Pplus` near it, `HRES.9` does not require the `SAB` to touch
`Pplus`, and `HRES.10` also reports each stretch of a `SAB` edge inside a body
that no `Pplus` overlap runs along (including the sides of a `SAB` narrower
than the body, which `HRES.9` reports too). As in the runset, a `DNWELL` body
without `SAB` is not selected, although `klt extract` recognises it as a device.

`klt gen res_array` `1k`/`2k`/`3k` units are clean at `width_um >= 1`. Below
that, their 0.42 um default included, `HRES.2` reports every unit, as the
native deck does and as the generator's `warnings[]` says.

**Low-sheet poly-resistor (`PRES.*`, `LRES.*`) rules (issue #11191).** The two
unsalicided poly-resistor chapters, `rule_decks/pres.rb` for a `Pplus` body
and `rule_decks/lres.rb` for an `Nplus` one, write the same nine statements;
all nine ids of each are checked by the `"poly_res"` check kind above, in
`decks/gf180mcu_poly_res.py`:

| Rule id (`pres.` / `lres.`) | Runset id | Checks |
| ------- | --------- | ------ |
| `width.poly2.1` | `PRES.1` / `LRES.1` | body width 0.8 um |
| `space.poly2.1` | `PRES.2` / `LRES.2` | spacing 0.4 um between two bodies (not a notch inside one) |
| `separation.comp.1` | `PRES.3` / `LRES.3` | body 0.6 um from `COMP`, or overlapping it |
| `separation.poly2.1` | `PRES.4` / `LRES.4` | body 0.6 um from `Poly2` without `SAB` |
| `enclosing.pplus.poly2.1` / `enclosing.nplus.poly2.1` | `PRES.5` / `LRES.5` | the implant 0.3 um past the body, heads included |
| `enclosing.sab.poly2.1` | `PRES.6` / `LRES.6` | `SAB` 0.28 um past the body across its width |
| `separation.sab.contact.1` | `PRES.7` / `LRES.7` | `SAB` 0.22 um from each contact on a body |
| `coverage.res_mk.1` | `PRES.9a` / `LRES.9a` | `RES_MK` coincides with the body the implant and `SAB` cover |
| `space.res_mk.1` | `PRES.9b` / `LRES.9b` | a large `RES_MK` 20 um from another |

`PRES.8` and `LRES.8` are not DRC checks. A body is `Poly2` interacting `SAB`
and `RES_MK` that no `Resistor` marks (a `Resistor`-marked body is the
`HRES.*` chapter's, alone: `lres.rb` does not exclude it, so an `Nplus` one is
checked under `LRES.*` by the runset and under `HRES.*` only here). The runset
clips the body to the implant it checks before testing `SAB` and `RES_MK`, so
an implant that never reaches them selects nothing and a bare or heads-only
doping reads `clean`. The curated deck instead picks the chapter by the implant
that *overlaps* the body and then checks the whole body, and so reports more
than the runset wherever that clip hides geometry. Any rule above can report a
fault on a part of the body the implant does not reach (`PRES.5` / `LRES.5` is
then reported there too), and two differences are worth spelling out:

- `PRES.5` / `LRES.5` also report each part of a body its implant does not
  cover, so a body whose doping stops at its heads (which the runset cannot
  see at all) reports its uncovered body, and a bare head reports the head
  rather than the coincident edge the runset marks. A body that *no* implant
  overlaps could be either class, so both `PRES.5` and `LRES.5` report it and
  no other rule guesses a class for it; `klt extract` reads the same body as
  no device (`unmodelled_poly`, `marked_unrecognised`).
- `PRES.9a` / `LRES.9a` also report a `RES_MK` that does not coincide with the
  body when the runset's selection would be empty, as on the heads-only body.

`9b` reads `RES_MK` alone, so one bad marker pair is reported under
`HRES.12b`, `PRES.9b` and `LRES.9b`, as the three runsets each emit it. The
default gf180mcu `generic` `klt gen res_array` cell reports no `PRES.*`
finding; an explicit `width_um` below 0.8 reports `PRES.1` once per unit, as
the native deck does.

**Salicide-block (`SB.*`) rules (issues #3001, #9059).** The deck transcribes
the five `rule_decks/sab.rb` rules the existing check kinds express exactly:
`SB.1`/`SB.2` (`sab.width.1`/`sab.space.1`, 0.42 um), `SB.4`
(`sab.separation.contact.1`, SAB to contact, 0.15 um), `SB.10`
(`poly2.enclosing.sab.1`, poly extension past SAB, 0.22 um, with
`report_escapes=False` — see above) and `SB.13` (`sab.area.1`, minimum SAB
area, 2 um^2, below the bound only — a shape of exactly 2 um^2 passes). The
runset measures `SB.2` and `SB.13` on `sab.outside(otp_mk)`; `OTP_MK` is not a
curated layer, so every SAB shape is checked. Until then a poly-resistor cell
with SAB too close to a contact or a poly that stops short of the SAB read
`clean`, and until #9059 so did a SAB shape under 2 um^2 — the default gf180mcu
`klt gen res_array` output among it, with a 1.72 um^2 SAB per unit. Since
#9085 that generator sizes each unit's SAB to clear `sab.area.1` at any
`length_um`/`width_um` (2.0 x 1.01 um, 2.02 um^2, at its defaults), so the
default output is `clean`; against the PDK's own deck it reports no `SB.*`
finding either (see [`klt gen`](gen.md)'s `res_array` note for the SAB size
and the rule ids of that run). The
five rules are built in `decks/gf180mcu_sab.py`, and the rest of the group is
deliberately not transcribed; the block comment there names each rule with its
reason: `SB.3`/`SB.5a`/`SB.5b`/`SB.9`/`SB.15a`/`SB.15b` are scoped to
"unrelated" COMP/Poly2/implant (`not_overlapping` derivations the
`DerivedLayer` modes cannot state exactly), `SB.6`/`SB.7`/`SB.11` need
COMP-side enclosure/overlap variants, `SB.8` is a Boolean `contact & sab`,
`SB.12`/`SB.14*`/`SB.16` need `ESD_MK`/`LVS_IO`/gate recognition. `SB.4` also
does not report SAB drawn *over* a contact (`Region.separation_check` reports
nothing for overlapping shapes; the runset reports it under `SB.4` and
`SB.8`).

**ESD implant (`ESD.*`) and guard-ring marker (`GR.*`) rules (issue #3792).**
The deck transcribes the `esd.rb` / `guard_ring.rb` rules the existing check
kinds express exactly, under scopes `ESD` and `GR`: `ESD.1`/`ESD.2` (ESD
width / space, 0.6 um), `ESD.4b` (overlap of COMP, 0.45 um), `ESD.5a`/`ESD.5b`
(ESD area / enclosed-hole area, 0.49 um^2), `ESD.8` (space to Nplus / Pplus,
0.3 um, one rule per implant) and `GR.2` (COMP, Nwell, Poly2, Metal1-5 and
MetalTop at least 10 um from `GUARD_RING_MK`, 167/5).

Issue #11142 adds the rules that need a derived region, built in
`decks/gf180mcu_esd_gr.py`:

| Official rule | `klt drc` rule id | Checks |
| --- | --- | --- |
| `ESD.3a` | `esd.separation.ncomp.1` | ESD at least 0.6 um from NCOMP (`Comp` AND `Nplus`) |
| `GR.4` | `{metal1..metal5,metaltop}.width.guard_ring_mk.1` | metal shapes sharing area with `GUARD_RING_MK` at least 12 um wide |
| `GR.6` | `comp.width.guard_ring_mk.1` | `Comp` shapes sharing area with `GUARD_RING_MK` at least 16 um wide |
| `GR.11` | `guard_ring_mk.interacting.pad.1` | every `GUARD_RING_MK` shape interacts with a `Pad` (37/0) shape |

`GR.11` fires even when the stream draws no `Pad` layer at all, so a
guard-ring marker without a pad opening is a violation. The runset registers it
under `guard_ring_wedge` (tagged `wedge`), which its default `decks=all`
selection runs; for a die that does not use wedge bonding, waive it
(`--waivers`) or select it out (`--rules`).

The remaining upstream rules (`ESD.3b`/`4a`/`6`/`7`/`9`/`10`/`pl`,
`GR.1`/`3`) need derived second operands (PCOMP), edge selections, gate
recognition, `LVS_IO` or polygon selectors the check kinds lack. They are
listed in the deck's `UNTRANSCRIBED_RULES` with a reason each, and every
`klt drc --deck gf180mcu` report names them in `coverage.unmodeled_rules`
(whatever the stream draws). That field is informational and not graded, so a
violation-free run stays `clean` and still passes `klt eval` / `klt signoff`;
read `unmodeled_rules` to see what a `clean` does not cover.

**eFuse (`EF.*`) rules (issue #4316).** `rule_decks/efuse.rb` defines 27
rule ids; the deck transcribes the three families the existing check kinds
express exactly, under scope `EF`: `EF.14` (`efuse_mk.enclosing.lvs_source.1`,
EFUSE_MK must enclose LVS_SOURCE 100/8), `EF.17` (`efuse_mk.space.1`, 0.26 um)
and `EF.20` (`plfuse.separation.{comp,nplus,esd,sab,resistor}.1`, PLFUSE to
each layer, 2.73 um). The other 24 ids need the derived `cathode`/`anode` poly
regions, `non_rectangles`, edge-length tests or polygon selectors; they are
listed with a reason each in `_EFUSE_UNMODELED_RULES` and reported in
`coverage.unmodeled_rules`, so a `clean` verdict on a fuse-bearing layout is
not read as full eFuse coverage.

**10 V drain-extended LDMOS (`MDN.*`/`MDP.*`) rules (issue #4569).**
`rule_decks/ldnmos.rb` registers 35 rule ids and `ldpmos.rb` 38. The deck now
draws MVSD (210/0), MVPSD (11/39; `ldpmos.rb` is driven by MVPSD, not MVSD) and
LDMOS_XTOR (226/0), so a PDK-drawn `nfet_10v0_asym` no longer lists them in
`layers_in_stream_without_rules`. Only three rules are exact from drawn layers
and are transcribed, under scopes `MDN`/`MDP`: `MDN.1` (`mvsd.width.1`, 1 um),
`MDN.14` (`mvsd.separation.dnwell.1`, 6 um; the runset's extra
`mvsd.not_outside(dnwell)` overlap term is not covered, as for `SB.4`) and
`MDP.6` (`ldmos_xtor.enclosing.mvpsd.1`, every MVPSD inside LDMOS_XTOR), plus
`mvsd.ongrid.1`/`mvpsd.ongrid.1`. The other 70 ids run on derived regions
(`poly_mdn`, `ldnmos_source`, `pcomp_holes`, ...) or are connectivity-aware
(`conn_space`/`conn_separation`); each is in `UNTRANSCRIBED_RULES` with a reason
and reported in `coverage.unmodeled_rules`, so a `clean` verdict on an LDMOS
layout is not read as full coverage. `--engine both` against the native deck
agrees on `MDN.1` for a sub-1 um MVSD; the native runset aborts on a minimal
layout once it reaches its connectivity rules (`MDN.2*`), so the remaining
transcribed rules were not compared.

The conductor *above* a cut is checked as well as the layers below it
(issue #551). `Contact` previously had `CO.3` (Poly2) and `CO.4` (Comp) —
both *below* the cut — and nothing above it, so a contact whose Metal1 strap
missed one of its edges reported `status: clean`. `metal1.enclosing.contact.1`
(`CO.6`, 0.005 um) closes that, and eight more rules do the same for every
via level in both directions: `metal1`/`metal2` around `Via1` (`V1.3a` at a
literal 0.0 um, `V1.4a` at 0.01 um), `metal2`/`metal3` around `Via2`
(`V2.3b`/`V2.4a`), `metal3`/`metal4` around `Via3` (`V3.3b`/`V3.4a`), and
`metal4`/`metal5` around `Via4` (`V4.3b`/`V4.4a`), all 0.01 um. Each maps
exactly onto the PDK deck's own `cut.enclosed(metal, d) OR cut.not(metal)`
form — the same pair of conditions `klt drc` reports for an `"enclosing"`
rule (see "`"enclosing"` / `"enclosed"` also catch zero-overlap escapes"
above) — so none of the nine is an approximation. The via **end-of-line**
companions (`Vn.3c`/`Vn.4b`) are *not*
transcribed (they are listed in `coverage.unmodeled_rules`, issue #3968): each conditions a 0.06 um margin on a narrow-metal
end-of-line predicate, the same class of gap as sky130's `m2.6` above. The
contact deck's `CO.6a` is that statement on a contact and is transcribed
since issue #11309 as `metal1.eol_overlap.contact.1` (see `"eol_overlap"`
above), with its adjacent-side companion `CO.6b` as
`metal1.via_side_overlap.contact.1`. `Vn.3d`/`Vn.4c` are not end-of-line
rules: the conditional via side overlap, at any metal width, is transcribed
since issue #10348 (see `"via_side_overlap"` above).

`comp.enclosing.contact.1` (`CO.4`, COMP overlap of contact, 0.07 um) is
scoped the way the foundry deck scopes it (issue #7954). The PDK's own
`rule_decks/contact.rb` checks `contact.not(sramcore)` — for the
`enclosed(comp, 0.07.um, euclidian)` term and for the escape term alike — so
a contact inside `SramCore` (108/5) is outside the rule. The curated rule
subtracts that marker from its `Contact` operand
(`DrcRule.other_layer_subtract`, see "Sized/derived-layer rules" above),
cutting a contact at the marker edge rather than dropping it whole. Before
#7954 the curated rule passed the whole `Contact` layer and reported every
contact inside `SramCore`: the #5084 campaign measured 55,208 curated `CO.4`
markers inside the two `SRAMCORE` rectangles of the `tt_um_essen` layout,
against zero from the foundry deck. `SramCore` (108/5) is now a deck layer: a
stream that draws it lists it under `coverage.deck_layers`/`layers_checked`
rather than `layers_in_stream_without_rules`. `CO.3`
(`poly2.enclosing.contact.1`) takes the same subtraction (issue #7960), and
so does `CO.6b` (`metal1.via_side_overlap.contact.1`, issue #11309), whose
upstream operand is the same `contact.not(sramcore)`.

**Butted-diffusion contact enclosure (`CO.5a`/`CO.5b`, issue #11309).**
`contact.butted_enclosed.nplus.1` and `contact.butted_enclosed.pplus.1`
require the N+ (P+) diffusion butted against the other implant to enclose
every contact touching it by 0.10 um, euclidian —
`ncomp.interacting(pcomp).not_overlapping(pcomp)` and its mirror in
`rule_decks/contact.rb`. They are `check="butted_enclosed"` rules (see
`"butted_enclosed"` above) and are inapplicable on a layout with no butted
diffusion. `CO.9`, the contact straddling the butting edge, is not
transcribed and stays in `coverage.unmodeled_rules`.

The DRM 9.2 bond-pad *guideline* table (`PAD.1`, `PAD.2`, `PAD.5`–`PAD.20`) is
not evaluated either (issue #4001): only 9.1's `PAD.4` is a coded rule. They
are listed in `coverage.unmodeled_rules`, so a `clean` verdict says nothing
about pad opening size or spacing, pad-to-circuit clearance or via overlaps.

Some gf180mcu rules approximate an official DRM rule in some way — either a
compound-layer context our single/two-layer check primitives can't isolate
(`comp.space.1`/`comp.space.mv.1`, `poly2.space.1`,
`poly2.width.1`, `nwell.enclosing.comp.1`), a marker layer this deck's
curated layer set doesn't draw (`comp.width.1`/`comp.space.1` model the
`Dualgate` half of the PDK's own thin-oxide region but not its `v5_xtor`
half; `comp.width.mv.1` excludes the `mvsd`/`mvpsd` LDMOS drain markers the
official `DF.1a_MV` clips out — both drawn layers since issue #4569 — via
`DerivedLayer`'s whole-polygon context stage (issue #3484) since issue
#5719, which matches the official boolean clip wherever the PDK's own LDMOS
PCells draw (marked drain COMP lies fully under the marker) but drops a
marker-straddling polygon whole where the official rule would check its
clipped remainder), the axis-aligned-envelope
conservatism of a fixed-size bound (`contact.width.1`'s and
`via1.width.1`-`via4.width.1`'s squares — *both* bounds are enforced as of
issue #2370, see "Fixed-size rules" above, but the maximum is measured on
the bounding box, so a hypothetical non-axis-aligned cut is measured by its
envelope rather than its true size), an array-density context our primitives
have no notion of (`via1.space.1`-`via4.space.1`, which use the ordinary
two-via `Vn.2a` threshold rather than the tighter `Vn.2b` one that applies
inside a >=4x4 via array), a plate-outline-vs-whole-polygon choice in one
half of one rule (`mim.space.1`'s "adjacent MiM" half, see below), or
context our engine has no data for at all — net-potential
(`nwell.space.1`) or device connectivity (`bjt.separation.comp.1`), both of
which require netlist/connectivity information the geometry-only check
primitives don't have, or a well/butting context selected by a boolean our
engine cannot evaluate (issue #2369's six implant rules:
`nplus.space.pcomp.1`/`pplus.space.ncomp.1` keep the `DNWELL`/`LVPWELL`
branches `NP.3b`/`PP.3b` at the stricter 0.16 µm;
`nplus.enclosing.poly2.1`/`pplus.enclosing.poly2.1` measure every transistor
gate rather than only the matching channel type, because the official
`ngate`/`pgate` is a four-layer boolean. The implant rules select well and
butted-diffusion edge portions as described below. Each is called out in its
rule's docstring in `gf180mcu.py`; the threshold values used are always the
real, unmodified DRM values, and every implant approximation errs strict
(over-flagging), never permissive -- **with one exception, fixed in issue
#2634**: `pplus.enclosing.comp.1`'s official `PP.5b` only ever applies to a
`PCOMP` shape "(1) Inside NWELL (2) outside LVPWELL but inside DNWELL"; a
`PCOMP` shape with no `Nwell`/`Dnwell` context anywhere instead falls under
`PP.5di`/`PP.5dii` ("outside DNWELL"), whose own threshold is as low as
0.02 µm -- the ordinary case for a `ppolyf_u_*` poly resistor's P+
substrate tap, confirmed a false positive against a real fetched
`rule_decks/pplus.drc` and against two gf180-ldo cells that are clean on
the PDK's own deck. `pplus.enclosing.comp.1` now carries a
`requires_any_layer` gate (`Nwell`, `Dnwell`): a layout drawing neither
anywhere skips the rule entirely rather than misapplying the flat 0.16 µm,
while a layout drawing either is checked as "Edge-selected `PP.5`" below
describes. Its mirror,
`nplus.enclosing.comp.1`, needed no such gate: `NP.5b`'s own two
sub-cases -- "(1) inside LVPWELL (2) outside Nwell and DNWELL" -- both
resolve to the same 0.16 µm regardless of well context, verified the same
way.

**Well-distance split of the `PCOMP` rules (issue #3484).** The flat 0.16 µm
used to flag the substrate tap of every unmodified gf180mcu PDK
`endcap`/`filltie` cell (`Pplus` 0.08 µm beyond the tap, `Nplus` 0.08 µm
away, ~0.48 µm from the cell's `Nwell`), so a placed-and-routed digital macro
could never reach a clean DRC. `nplus.space.pcomp.1` still selects whole
PCOMP polygons. A PCOMP within 0.429 µm of Nwell or DNWELL stays on the
0.16 µm rule. Its complement, including layouts with no well, uses
`nplus.space.pcomp.far.1` (`NP.3cii`, 0.08 µm). `NP.3bii` keeps the strict
threshold. Pplus enclosure selects portions of a PCOMP edge under `PP.5`
as described below. The mirrored `pplus.space.ncomp.1` selects its threshold
by well depth (#7970).

**Well-band split of `nplus.enclosing.comp.1` (issue #7955).** The same flat
0.16 µm flagged an NCOMP tap sitting deep inside a large `Nwell`. The foundry
deck (`rule_decks/nplus.drc`) measures an NCOMP edge two ways, selected per
edge by its distance from the boundary of a pure Nwell: `NP.5di` needs
0.16 µm within 0.429 µm of the boundary, `NP.5dii` only 0.02 µm deeper
inside. A tap with 80 nm of `Nplus` on every side, well inside the well, is
legal there and was reported on all four edges here.
`nplus.enclosing.comp.1` keeps its id, its `enclosed` check kind and its
0.16 µm `threshold_dbu`, so `--rules nplus.enclosing.comp.1` selects both
limits, and declares the split with `DrcRule.band_spec`
(`drc_edge_band.EdgeBandSpec`). The checked region's edges are divided per
edge -- never by clipping the tap polygon, which would leave an artificial
edge at the cut for the check to measure -- into:

- the **band**: the part within 0.429 µm of the boundary of a pure `Nwell`
  (a well polygon touching no `DNWELL` polygon), held to 0.16 µm with the
  `projection` metric (`NP.5di`);
- the **interior**: the part deeper than 0.429 µm inside such a well, held to
  0.02 µm (`NP.5dii`);
- inside `DNWELL`, the near and far portions of eligible NCOMP edges at
  0.16 µm and 0.02 µm respectively, both by projection (`NP.5ci` and
  `NP.5cii`, issue #8930). The near band is the union of `LVPWELL` polygons
  interacting with `DNWELL`, grown by 0.429 µm.
- remaining edges, including taps crossing a `DNWELL` boundary, at the
  strict 0.16 µm limit with `NP.5b`'s projection metric and butted-edge mask.

An edge exactly 0.429 µm inside a pure Nwell is in the band. On a 1 µm `Comp`
square with 80 nm of `Nplus`, the single rule reports **0** markers with a
1 µm `Nwell` margin on every side, **4** with a 250 nm margin, **4** at a
10 nm `Nplus` margin deep inside the well, and **0** at 200 nm -- the foundry
expressions' own counts for the same geometry. A 20 nm margin passes in the
interior and a 160 nm margin passes in the band, both at equality. With
250 nm of `Nwell` on the left and 1 µm on the other three sides it reports
three markers: the full left edge and the leftmost 179 nm of the top and
bottom edges, the stretch of them inside the band. `--list-rules` shows the
band under the rule's `edge_band` key.

The two pure-Nwell checks follow the foundry's `nwell.not_interacting(dnwell)`.
Contact with `DNWELL` anywhere on a well excludes that whole polygon from
`NP.5d`. A tap must overlap some `Nwell` in area to qualify for the
well-depth checks. Taps with only external well contact use the strict
fallback. In a qualifying well, the enclosure is measured to the edges of
`nplus.not(dnwell).not_outside(nwell)`. A nearby `DNWELL` can therefore cut
the implant short even when both the tap and its well are clear of `DNWELL`.
On coarse grids, the two enclosure limits and the signed well inset round
to the nearest layout unit, with half-unit ties toward positive infinity.

Inside DNWELL, the rule selects whole NCOMP and Nplus polygons
independently. Each must lie wholly in DNWELL and have some area outside
LVPWELL (layer 204/0, listed in `edge_band.lvpwell_layers`). Both NP.5c
checks remove Pplus-coincident stretches from the NCOMP edges. On a 1 µm
square with 80 nm of Nplus extension and an LVPWELL 250 nm to its right,
only the right edge and the rightmost 179 nm of the top and bottom edges
fall short. NP.5b also measures eligible edges against unbutted Nplus
segments inside LVPWELL or outside both Nwell and DNWELL. Where two foundry
statements report the same stretch, both markers count.

**`Pplus`-coincident edges (issue #7987).** Both pure-Nwell checks drop
the checked NCOMP edges that coincide with a `Pplus` edge, segment by
segment, and the interior alone drops them from the enclosing `Nplus`
edges too -- the deck's `.not(pplus.edges)` in `NP.5di`'s and `NP.5dii`'s
checked edges and in `NP.5dii`'s `Nplus` edges alone. The rule's
`edge_band` object carries the mask as `mask_layers: ["31/0"]`. An NCOMP
edge butted to a PCOMP inside a well is therefore not measured in either
class, where the band alone reported it at zero extension (the foundry deck
hands a butted pair to `NP.6`). An NCOMP edge that merely *faces* a
`Pplus`-coincident `Nplus` edge is still held to 0.16 µm in the band --
`NP.5di` keeps its operand -- and is not measured in the interior. With
`Pplus` over only part of a side, the rest of the side is reported as
before. The rule id, check kind and `threshold_dbu` are unchanged.

On the issue's fixtures, all on a 1 nm grid: with `Comp` from (0, 0) to
(4000, 2000), `Nplus` from (−160, −160) to (2000, 2160), `Pplus` from
(2000, −160) to (4160, 2160) and `Nwell` from (−1000, −1000) to (6000,
3000) the rule reports **0** markers, where it reported a zero-width box at
x = 2000 from y = −20 to 2020; the same with the `Nwell`'s right edge at
x = 2200 reports **0**, where it reported one from y = 0 to 2000. With
`Comp` from (0, 0) to (1000, 1000), `Nplus` from (−160, −160) to (1010,
1160) and `Pplus` from (1010, −160) to (1500, 1160), so only the enclosing
edge coincides, the deep case reports **0**, where it reported (1000, −17)
to (1010, 1017), and the case with the `Nwell`'s right edge at x = 1200
reports **1**, (1000, 0) to (1010, 1000) -- the pinned `NP.5di` box with
identical bounds. A `Pplus` that coincides with no `Nplus` edge masks
nothing.

Replayed on the eight pinned layouts of the two tables below, with inputs
checked against the campaign catalogue hashes (curated engine on the
`klayout` 0.30.13 wheel; the pinned `NP.5b`, `NP.5di` and `NP.5dii` bodies
at commit `10ee7fc`, run flat on one thread with the KLayout 0.30.12
binary):

| Layout | Before | After | Pinned tables |
| --- | ---: | ---: | ---: |
| `tt_um_analog_factory_test` | 8 | 0 | 0 |
| `tt_um_LPCAS_TTGF0P3_TP1` | 3 | 0 | 0 |
| `tt_um_74hct00` | 12 | 0 | 0 |
| `tt_um_algofoogle_gf_analog` | 33 | 0 | 0 |
| `tt_um_essen`, `tt_um_tnt_gf_555`, `tt_um_tnt_gf_vco`, `tt_um_cw_testbuffer` | 0 | 0 | 0 |

"Before" is the rule ahead of this change. Each of the 56 markers it
removes equals, bounding box for bounding box and with multiplicity, a
marker of the pinned statements run without their three
`.not(pplus.edges)` terms. After the change the rule's markers equal the
unmodified statements' on every layout: none.

The strict fallback still covers taps that only touch or partly enter DNWELL
and taps wholly inside LVPWELL within DNWELL. It measures by projection
against the implant edges the butted selection leaves (issue #7970). The `PCOMP`
side is deliberately not given a band: its own foundry rules differ. A
`PCOMP` inside an `Nwell` is always within reach of the oversized well, so
`pplus.enclosing.comp.1` holds it to 0.16 µm however deep it sits -- which
is also what the foundry deck requires there, since `PP.5b` measures
against the `Pplus` edges *inside* the well and only `PP.5d` (taps outside
a well) is distance-split.

**Butted-diffusion exclusions and the `NCOMP` well-depth split (issue
#7970).** The pinned `rule_decks/{nplus,pplus}.drc` do not measure an
implant against the diffusion it is butted to. A butted pair is one `Comp`
split between `Nplus` and `Pplus`: along the shared edge neither implant
extends past its own diffusion, and the foundry tables drop that geometry
before measuring. The curated rules kept it, so four spacing and
far-enclosure categories reported 180 markers on five Tiny Tapeout layouts
where the pinned tables report none. They now carry the foundry selections:

- **Spacing** (`nplus.space.pcomp.1`, `nplus.space.pcomp.far.1`,
  `pplus.space.ncomp.1`): `other_layer_selection="not_butted"` drops every
  `other_layer` polygon that touches a butted pair -- a polygon of the
  other implant's diffusion (`other_layer` AND
  `derived_layer.intersect_with`) touching one of the derived layer's. That
  is the deck's `nplus.not_interacting(ncomp_butted)` (`NP.3d`/`NP.3e`
  permit zero space there), mirrored for `pplus`: the implant of the pair
  is not measured at all, while an unrelated implant with a sub-minimum gap
  in the same cell still is. Both Nplus rules keep ordinary shielded
  `separation`, like the pinned `NP.3cii`.
- **`pplus.space.ncomp.1` by well depth**: `PP.3ci` needs only 0.08 µm from
  an NCOMP part at least 0.429 µm inside a pure Nwell; `PP.3a` and `PP.3cii`
  keep 0.16 µm everywhere else. The rule keeps its id and its 0.16 µm
  `threshold_dbu` and declares the split with `DrcRule.band_spec`, as
  `nplus.enclosing.comp.1` does -- but cut by *area*, as the pinned deck
  cuts it. Both well-depth checks clip Pplus to the pure Nwell. `PP.3a`
  separately measures NCOMP outside that well or under `LVPWELL`
  (`strict_layers`) against the full selected Pplus at 0.16 µm. When NCOMP
  crosses the well boundary, each statement contributes its own markers. With Nwell from (−2000, −2000) to (5000, 5000), COMP from (0, 0) to
  (1000, 1000), Nplus from (−200, −200) to (1200, 1200) and Pplus 60, 80,
  100, 160 and 200 nm from the COMP's right edge, the rule reports 1, 0, 0,
  0 and 0 markers; with no well, or with the well edge within 0.429 µm, the
  100 nm gap is still reported.
- **Enclosure**: `DrcRule.butted_spec`
  (`drc_butted_diffusion.ButtedEdgeSpec`) names, segment by segment, the
  edges of one operand that coincide with an edge of a mask. The rule identifies visible edge pairs with a shielded
  `Region.enclosed_check` using the declared metric. It cuts coincident
  stretches from their original edges and measures the remaining segments
  by `projection`. The curated rule retains the shielding introduced in #7955.
  For example, a PCOMP ending at x = 1000 nm with enclosing Pplus ending at
  x = 1010 nm reports one pair on that side. Adding a Pplus sliver spanning
  x = 1015–1019 nm leaves that pair in place. The pinned `PP.5di` table
  also reports a pair from x = 1000 to x = 1019 nm on the same checked edge.
  `NP.5b` masks the enclosing `Nplus` edges with `PCOMP` and `PP.5di` masks
  the checked `PCOMP` edges with `Nplus`. In the ordinary butted pair each
  implant runs past the `Comp` above and below, so 0.16 µm stubs of the
  coincident edge remain: `projection` does not pair them with the butted
  edge, where `euclidian` did. On `nplus.enclosing.comp.1` the selection
  applies to `NP.5b`'s implant edges. The NP.5c and NP.5d statements use
  their own Pplus masks.

`--list-rules` shows the edge selection under the rule's `butted_edges` key.

Replayed on the five pinned layouts, with inputs checked against the
campaign catalogue hashes (curated engine on the `klayout` 0.30.13 wheel;
the pinned table bodies, commit `10ee7fc`, run flat on one thread with the
KLayout 0.30.12 binary):

| Curated rule | Pinned statements | Before | After | Pinned tables |
| --- | --- | ---: | ---: | ---: |
| `nplus.space.pcomp.1` | `NP.3a`, `NP.3ci` | 11 | 0 | 0 |
| `nplus.space.pcomp.far.1` | `NP.3cii` | 34 | 0 | 0 |
| `pplus.space.ncomp.1` | `PP.3a`, `PP.3ci` | 117 | 0 | 0 |
| `pplus.enclosing.comp.far.1` | `PP.5di` | 18 | 0 | 0 |
| `nplus.enclosing.comp.1` | `NP.5b` | 29 | 11 | 0 |

"Before" is these rules ahead of the change, on top of the #7955 band. The
markers removed -- 8 on `tt_um_analog_factory_test` and 3 on
`tt_um_LPCAS_TTGF0P3_TP1` for `nplus.space.pcomp.1`, 28 and 6 for
`nplus.space.pcomp.far.1`, 24 / 76 / 9 / 8 for `pplus.space.ncomp.1`
(analog factory test, `tt_um_essen`, LPCAS, `tt_um_tnt_gf_vco`), 12 and 6
for `pplus.enclosing.comp.far.1`, and 12 and 6 of `nplus.enclosing.comp.1`
-- match, bounding box for bounding box and with multiplicity, what the
pinned tables report in the campaign ledger's experimental copy (butted
geometry retained, `PP.3ci` at 0.16 µm, `euclidian` metric). The four
spacing and far-enclosure categories now agree with the unmodified pinned
tables. What does not: the 11 `nplus.enclosing.comp.1` markers left on the
analog factory test (8) and LPCAS (3) are NCOMP edges butted to a PCOMP
inside an Nwell, which `NP.5di`/`NP.5dii` drop and the #7955 band keeps --
they equal those two statements run without their `.not(pplus.edges)`.
Issue #7987 drops those 11 markers. The edge-selected `PP.5` measurement
below removes the 445 `pplus.enclosing.comp.1` markers recorded before #7969. The four
far-well bounds the ledger saw only with edge shielding off were
butted-pair markers and are gone; on the Linux KLayout 0.30.12 binary the
copy's ordinary shielded `NP.3cii` reported all 28 of them by itself.

The three layouts the campaign's last shard added, which the ledger did not
compare, replay the same way (`tt_um_74hct00`, `tt_um_algofoogle_gf_analog`
and `tt_um_cw_testbuffer`; "before" and "after" as above, pinned tables
zero throughout):

| Curated rule | Pinned statements | Before | After |
| --- | --- | ---: | ---: |
| `nplus.space.pcomp.1` | `NP.3a`, `NP.3ci` | 49 | 0 |
| `nplus.space.pcomp.far.1` | `NP.3cii` | 68 | 0 |
| `pplus.space.ncomp.1` | `PP.3a`, `PP.3ci`, `PP.3cii` | 98 | 0 |
| `pplus.enclosing.comp.far.1` | `PP.5di` | 45 | 0 |
| `nplus.enclosing.comp.1` | `NP.5b` | 90 | 45 |

Every marker these layouts lose matches its statement in the experimental
copy, bounding box for bounding box and with multiplicity, and the 45
`nplus.enclosing.comp.1` markers they keep (12 and 33) equal `NP.5dii`
without its `.not(pplus.edges)`; issue #7987 drops them.

**Edge-selected `PP.5` (issue #7969).** `pplus.enclosing.comp.1` and
`pplus.enclosing.comp.far.1` no longer select whole `PCOMP` polygons: each
`PCOMP` edge portion is held to 0.16 µm (`PP.5b`, `PP.5dii`) or 0.02 µm
(`PP.5di`) by its own context, as the foundry `rule_decks/pplus.drc` selects
it, and a marker is the one offending edge portion. A `PCOMP` wholly outside
`DNWELL` is split by a 0.429 µm band around a *pure* `Nwell` (one touching no
`Dnwell`): the edge portions inside the band are the strict rule's, the rest
the far rule's, so a tap with one edge near a well is no longer flagged on
its far side -- the 434 outside-well markers of the #5084 corpus ledger. A
`Pplus` edge portion coincident with an `NCOMP` edge is not measured, and
both 0.16 µm checks use the `projection` metric, which removes the ledger's
other 11. A `PCOMP` not wholly outside `DNWELL` is the strict rule's. Still
strict: a `PCOMP` inside both `DNWELL` and `LVPWELL` (the untranscribed
`PP.5ci`/`PP.5cii` split) or straddling a `DNWELL` boundary keeps the flat
0.16 µm with `euclidian` metrics, and so does a `PCOMP` edge portion inside
the band that coincides with an `Nplus` edge. On the far portion,
`PP.5di` excludes the Nplus-coincident segments and measures the remaining
visible enclosure by projection at 0.02 µm (#7970).

A context stage is `near` (touching the context layers), `far` (the
complement) or `overlapping` (sharing area with them, not merely touching;
issue #12046, used by gf180mcu `comp.enclosing.poly2.1`/`.mv.1` to select COMP
that carries a gate).

`DerivedLayer` also takes an optional **second context stage**
(`context2_layers`, `context2_sized_by_um`, `context2`, issue #3682): the same
near/far whole-polygon partition applied *sequentially* to the stage-1
result, so the stages AND together (`near` then `far` = inside the first
context but outside the second; `near` then `near` = inside both). Stage 2
requires stage 1, and `context2`/`context2_layers` must be set together
(`DrcError` naming the rule id otherwise). A context layer absent from the
stream is empty: stage-2 `near` yields nothing, `far` keeps everything, and
the rule is not skipped. `klt drc --format json` emits the `context2*` keys
under a rule's `derived_layer` block only when set, so other rules' JSON is
unchanged. The sg13cmos5l `nwell.enclosing.{pactiv,nactiv}.hv.1` /
`.dig.1` pairs use it (ThickGateOx `near`, then DigiBnd `far` / `near`).

The DRM's rules scoped to the MiM "virtual bottom plate" — `MIMTM.1`
(minimum bottom-plate spacing to other bottom-plate-or-routing metal,
transcribed as `mim.space.1`), `MIMTM.2` (minimum bottom-plate overlap of
`Via4`, transcribed as `mim.enclosing.via4.1`, issue #345) and `MIMTM.10`
(no `Via3` on the bottom plate, transcribed as `mim.no_overlap.via3.1`,
issue #11665) — all
use the `derived_layer` primitive described above rather than being
approximated against raw `Metal4` at large (`MIMTM.2` selects the `Via4`
overlapping the plate with it, then measures their enclosure by raw
`Metal4`, issue #11285), so a design with **zero** recognised MiM
structures (no `FuseTop` shapes at all) produces zero violations for either
rule, not the false positives an unscoped whole-`Metal4` check would
produce against ordinary routing or PDN power-stripe geometry. `mim.space.1`
was fixed this way in issue #1033 — before that, it approximated `MIMTM.1`
as a general `Metal4`-to-`Metal4` `"space"` check across the whole drawn
layer, over-flagging any two ordinary `Metal4` shapes spaced tighter than
1.2 um regardless of whether the layout drew a MiM capacitor anywhere (this
was confirmed in practice against a real OpenROAD-routed digital block with
a `Metal4` PDN grid and zero MiM devices: 188 false-positive `mim.space.1`
violations, all attributable to top-level PDN/routing geometry, none to a
qualified library cell). Because `"space"` is a single-region check
primitive, `mim.space.1` is instead expressed as a `"separation"` check
between the derived virtual bottom plate and the rest of `Metal4` — see
"Sized/derived-layer rules (`DerivedLayer`)" above, and `drc.py`'s
`run_drc()` for how the `"other"` side of that separation check further
excludes any `Metal4` shape that is itself part of the same virtual-plate
construction (not just a plain set-subtraction, which would produce a
spurious violation at the sizing cutoff of a plate that straddles the
oversized `FuseTop` window).

`MIMTM.1` covers spacing to the bottom plate metal "whether adjacent MiM
**or** routing metal". The separation check above measures the routing-metal
half against `Metal4` unrelated to any plate, and since issue #10759 a third
measurement takes each plate-bearing polygon against its own virtual bottom
plate, so a lead that leaves the plate and runs back beside it is reported,
as the PDK deck reports it. The adjacent-MiM half is measured alongside them
as a peer-to-peer `isolated_check` among the plate-bearing `Metal4` polygons
that the "other" side excludes, reported under the same `mim.space.1` rule
id (see "Sized/derived-layer rules (`DerivedLayer`)" above). That peer check
runs on whole plate-bearing polygons rather than the sizing-clipped plate
outlines, which is one of two approximations left in this rule: two
neighbouring MiM caps whose plate metals face each other across routing
tails closer than 1.2 um are flagged even when the plates proper clear the
rule (the conservative direction, and confined to `Metal4` that already
touches a `FuseTop`). Measuring clipped outlines instead would split a
*shared* bottom plate carrying two top plates more than 2 x 1.06 um apart
into two "plates" and report a violation across continuous metal — a false
positive of exactly the kind #1033 removed. The other is at a lead's join:
the PDK deck also draws a zero-width edge pair at the corner where a lead
meets its own plate, which is not reported here, and a lead within one
degree of perpendicular to the plate edge reads as perpendicular and is
not reported either.

`MIMTM.10` (issue #11665) reads "(a) There cannot be any Vian-2 touching
MIM bottom plate Metaln-1 (b) MIM bottom plate Metaln-1 can only be connected
through the higher Via (Vian-1)". It is transcribed as `mim.no_overlap.via3.1`,
a `"no_overlap"` rule (see `"no_overlap"` check kind above) against the same
virtual bottom plate: every whole `Via3` polygon sharing area with the plate
is one violation, reported on layer `Via3`. Until #11665 the rule was listed
in `coverage.unmodeled_rules`, and the foundry deck's own
`rule_decks/mim_b.rb` (`topmin1_via.and(topmin1_metal.and(fusetop))`) only
sees the area under `FuseTop`, so a `Via3` in the 0.6 µm plate ring or on a
landing tab outside `FuseTop` passed both decks. Two scope decisions are
deliberate. A `Via3` on the same `Metal4` polygon but beyond the 1.06 µm
zone — a long lead away from the plate — is **not** reported: the virtual
bottom plate is the DRM's own "bottom plate" for every `MIMTM` rule, and
holding the whole `Metal4.interacting(FuseTop)` polygon to the rule would be
stricter than the foundry deck on that lead. A cut whose edge only meets the
zone's boundary shares no area with the plate and is not reported, as in the
foundry deck's `.and`. `tests/test_drc_gf180mcu_mim_via3_plate.py` pins both,
the issue's two reproducer rows, a `Via3` on `Metal4` that does not touch
`FuseTop`, a plate contacted only by `Via4`, and a layout with no `FuseTop`.

Coverage does **not** yet include: `Pplus`/`Nplus` implant-specific rules
(width/space/enclosure of the implant layers themselves), `LVPWELL` or
`DNWELL`, the remaining `BJT.*` rules (`BJT.1`/`BJT.2`, which key off
`DNWELL`), the MIM Option-A (`MIM.*`) rule set (a different, 3-metal-layer
process variant this deck doesn't model — see `gf180mcu.py`'s docstring), or
5V/6V high-voltage variants beyond the `DF.1a`/`DF.3a` `Comp` pairs (issue
#1110), the gate Poly2/COMP pairs (issue #12046) and the other `_MV` rules
described above: `coverage.unmodeled_rules` lists the rest of the DRM's `_MV`
column.

The `sg13g2` and `sg13cmos5l` decks (IHP-Open-PDK families) are likewise
curated starter subsets, but documented alongside the rest of that PDK
family's resolution details rather than here — see
[`pdk.md`](pdk.md)'s "How far the SG13G2 curated deck goes" and "How far
the SG13CMOS5L curated deck goes" sections for their own per-surface
coverage tables and gaps.

**SG13G2 N+ Activ at NWell boundaries.** The `nwell.enclosing.nactiv.*` and
`nwell.space.nactiv.*` rules use the pinned maximal runset's NAct region.
Activ (1/0) is N+ wherever drawn nSD (7/0) overlaps it, or wherever both
pSD (14/0) and nSD.block (7/21) are absent. Partial mask coverage clips the
implicit region. The deck applies its ThickGateOx and DigiBnd partitions
to the combined region. A rule with no N+ Activ in its voltage domain is
inapplicable. At legal enclosure or spacing it appears in `coverage.rules_checked`.

**sg13g2's `nwell.enclosing.pactiv.1` exempts text-recognised `SVaricap`
varactors (issue #5442).** The PDK's `NW.c` does not measure NWell enclosure
of *every* P+ Activ: it first drops whole P+ Activ polygons interacting with
a recognised `SVaricap` (`sg13g2_maximal.drc`:
`lNw_c = PActLV.ext_not(PActLV.ext_interacting(SVaricap))`). This deck models
that carve-out, deriving `SVaricap` exactly as the runset does — an N+ Activ
plate crossed by a GatPoly gate, inside NWell over nBuLay, carrying an
`SVaricap` text label on `63/0` — so a stream instantiating the PDK's own
varactor is not reported against a threshold the foundry never applies to it,
and needs no `--waivers` entry to reach `status: clean`. Recognition is
geometry plus the label only: no cell-name matching, and a missing layer, a
missing label or an incomplete stack exempts nothing (the rule is still
*checked*, never skipped). The rule's `description` states the carve-out, in
`--list-rules` and in every violation record. The sibling rules whose upstream
operands carry their own text-marker exclusions — `nwell.enclosing.pactiv.hv.1`
(`NW.c1`), the `nwell.space.*` rules and `activ.enclosing.cont.1` — are **not**
modelled and are still held to the ordinary (stricter) threshold.

**sg13g2's `MIM` rule group: `MIM.c`/`MIM.d` are modeled, `MIM.a`/`MIM.b`/
`MIM.e`/`MIM.f`/`MIM.gR` are not (issue #2581).** Of the `sg13g2` deck's 45
rules, two carry `scope: "MIM"` — the MiM-capacitor plate pair's own rules,
transcribed from IHP-Open-PDK's `rule_decks/beol/6_11_mim.drc`:

| rule id (this deck) | official id | check | value |
| --- | --- | --- | --- |
| `metal5.enclosing.mim.1` | `MIM.c` | `enclosing` (`Metal5` 67/0 over `MIM` 36/0) | 0.60 µm |
| `mim.enclosing.topvia1.1` | `MIM.d` | `enclosing` (`MIM` 36/0 over `TopVia1` 125/0) | 0.36 µm |

Before these two landed, `DECK` carried **no** `MIM` rule at all, so any
stream drawing the 36/0 plate — `klt gen cap_array` on this family, or a
caller's own externally-drawn MiM geometry — was reported `status: "clean"`
whatever its plate geometry was, with the bare `36/0` pair under
`coverage.layers_in_stream_without_rules` the only signal that anything went
unchecked. That is not hypothetical: `cap_array` drew a 0.50 µm `Metal5`
enclosure against `MIM.c`'s own 0.60 µm minimum for the generator's whole
life (issue #2576 — see `gen.md`'s own `sg13g2`/`cap_array` note), and this
deck could not see it. `36/0` is now reported under `coverage.layers_checked`
instead; `129/0` (`Vmim`, the MIM↔TopMetal1 via this family's own PyCells
draw) legitimately stays uncovered — neither rule reads it.

`MIM.c` is one rule with two upstream terms —
`mim_drw.enclosed(metal5_drw, 0.60um).polygons.join(mim_drw.not(metal5_drw))`
— and both are reported here under the one rule id: the enclosure term is
`enclosing_check` directly, and the "MIM with no `Metal5` under it" term is
this engine's own zero-overlap-escape term (see
"`"enclosing"`/`"enclosed"` also catch zero-overlap escapes" above). One
documented residue: that term is scoped to `MIM` shapes interacting with
`Metal5` *somewhere*, so a `MIM` polygon with no `Metal5` anywhere near it is
not flagged, where upstream's plain Boolean `not` would flag the whole
polygon. The `.interacting(...)` pre-filter is engine-wide and deliberate
(same section), and a MiM plate with no bottom plate at all is not the
realistic failure mode — a bottom plate sized short of the margin is, and
that is caught exactly.

The other `MIM.*` ids are a *different kind* of gap from the approximations
listed for sky130/gf180mcu above — they are not approximated, they are not in
the `main` tables this deck transcribes at all. `MIM.a` (min. `MIM` width,
1.14 µm), `MIM.b` (min. `MIM` space, 0.6 µm), `MIM.e` and `MIM.f` are
defined and executed only in IHP-Open-PDK's separate, stricter top-level
`sg13g2_maximal.drc` runset, which no rule in this deck is sourced from;
whether the curated decks should model that runset at all is an open
repo-wide question, not something #2581 decided as a side effect.
`MIM.f` and the maximum-area rule `MIM.g` are checked before layout, on a
netlist's device sizes, by [`klt device-limits`](device-limits.md).
`MIM.gR` falls under the standing "no `area`/`density` rules" carve-out for a
second reason as well: it is a `RECOMMENDED`-gated *whole-chip* total-area
budget (174800 µm²), a sum over the layout rather than the per-polygon bound
`check: "area"` expresses.

Coverage is expected to grow incrementally in follow-on issues, for every
deck.

## Macro-scale, machine-generated (standard-cell) layout

`klt drc` was first exercised against hand-drawn analog layout only — a
handful of shapes, one or two drawn layers, shallow hierarchy. Issue #436
ran it against the first machine-generated, macro-scale target: a real
`sky130_fd_sc_hd` standard-cell GCD macro produced end to end by
`klt synthesize` + `klt place-and-route` (real Yosys + real OpenROAD, see
`tests/corpus/README.md`'s provenance note) — thousands of
instances, one level of real hierarchy, and routing-layer usage across
`met1`-`met5` plus vias, none of which the analog fixtures exercise. `klt
drc` itself required **no code changes**: it ran cleanly (no crash,
`status`/`violation_count`/`coverage` all well-formed) in about two seconds
against this layout, confirming the whole-layout-flattened design (see
"Limitation: whole-layout, flattened" below) scales to macro-scale,
deep-instance-count input without a special case.

The run did surface four `diff.enclosing.licon.1` violations, originally
documented here as a genuine property of the **input** (row gaps between
adjacent standard-cell instances that a filler-cell insertion stage, which
`klt place-and-route` does not yet run, would close). Issue #995 showed
that reading was wrong: **all four were false positives from `klt drc`
itself**, and the fixture now reports `"status": "clean"`.

The mechanism (fixed in `_run_check`): `run_drc` built each checked
`Region` straight from the raw shape iterator, and `Region.enclosing_check`
measures the *primary* region's raw polygon edges rather than its merged
outline. `sky130_fd_sc_hd__and3_1` draws its own `diff` as two abutting,
unmerged rectangles; each flagged `licon1` cut sits 25 dbu from that
internal seam — every one of the four reported edge pairs was exactly 25
dbu wide, entirely inside one cell instance — while the *merged* `diff`
region encloses it by ~925 dbu on that side, far beyond the rule's 0.04 um
margin. Both regions are now merged before any check runs, which only ever
removes false positives: a merged region covers the same area with weakly
fewer edges, so a genuine enclosure shortfall still reports (pinned by
`test_run_drc_sky130_diff_enclosing_licon_touching_shapes_real_shortfall`).

Splitting one layer's geometry into several touching shapes is an ordinary
GDS authoring/tiling choice, not a drawn defect, so this class of report
was never a real violation to fix in the layout.

**Update (issues #1420/#1430/#1442/#1443):** the `"status": "clean"` state
above did not last. Issue #1420 added this deck's first `nwell`-layer
rules, and this same fixture's flattened, merged `nwell` geometry genuinely
violated them — 184 violations (142 `nwell.space.1` + 42
`nwell.width.1`), tracked as issue #1430. The root cause was a real gap in
`klt place-and-route`'s sky130 row/cell placement: no filler-cell insertion
across abutting standard-cell rows, so adjacent rows' `nwell` geometry fell
short of the required spacing/width. Issue #1442 fixed the underlying
defect (an unconditional row-rail obstruction before routing, un-gating
`filler_placement` even without `request.power`), and issue #1443
regenerated this fixture with that fix applied — `klt drc --deck sky130`
reports `"status": "clean"`, `violation_count: 0` again today, this time
because the row gaps are actually filled, not because of the earlier
`_run_check` merging fix. See `tests/test_drc.py`'s
`test_openroad_gcd_fixture_produces_well_formed_report` for the current
regression pin.

### gf180mcu standard-cell row abutment (#1028)

Issue #1028 reported that checking a row of abutted
`gf180mcu_fd_sc_mcu9t5v0` standard-cell instances (adjacent library-cell
placements with zero overlap at the library's own declared cell-outline
pitch — an ordinary, correct digital place-and-route pattern) against the
`gf180mcu` deck produced false-positive `comp.enclosing.contact.1`,
`contact.space.1`, `metal1.space.1`, and `poly2.space.1` violations. Two
distinct findings, both verified against real `gf180mcu_fd_sc_mcu9t5v0`
corpus GDS (`tests/corpus/gf180mcu/`), not synthetic geometry:

- **A row of real standard-cell instances abutted at the library's own true
  pitch is DRC-clean today.** Tiling the real `and2_1` corpus cell at its
  own cell-outline shape's width (4.48um, read from the GDS's own `(0,0)`
  layer — the real "`SIZE`" the reproducer needed) — as a single-cell row,
  a heterogeneous multi-cell row, and a 3x3 row-flipped grid — reports
  `status: "clean"` for every rule, including all four the issue named. The
  `enclosing`/`enclosed` half of that (`comp.enclosing.contact.1`) is
  covered by the same `_run_check` `.merged()` fix #995/#998 already made
  (above); the three `*.space.1` rules dispatch through a different code
  path (`_SINGLE_LAYER_CHECKS`, `Region.space_check`) that #995/#998 never
  touched, but `space_check`'s own `merged_semantics` already tolerates an
  exact zero-gap abutment seam with no engine change needed — pinned by
  `test_run_drc_gf180mcu_row_abutment_real_pitch_clean` in
  `tests/test_drc.py`.
- **The issue's own reproduction script's pitch was itself the bug, not
  `klt drc`.** It assumed a flat `2.8` um pitch for `and2_1` rather than
  reading the cell's real 4.48um outline width — a pitch narrower than the
  real cell, so consecutive instances *genuinely overlap* by 1.68um rather
  than merely abut. Reproducing that literal (incorrect) pitch against
  current `origin/main` reproduces the issue's exact reported rule counts
  (`comp.enclosing.contact.1: 2`, `contact.space.1: 4`,
  `metal1.space.1: 4`, `poly2.space.1: 2`) — real, correctly-detected
  violations from a corrupted (overlapping) placement, not a false
  positive — pinned by
  `test_run_drc_gf180mcu_row_abutment_issue_reported_pitch_is_real_overlap`.

**By design, not a coverage gap: a genuine sub-dbu residual gap between
otherwise correctly-pitched instances still reports a real
`metal1.space.1` violation, and this is intentionally not loosened.**
`and2_1`'s power/ground rail (`Metal1`) is drawn flush to the cell's own
outline specifically so that row abutment forms one continuous rail; any
nonzero gap — even a single database unit (0.001um at this deck's nominal
scale) — between two instances leaves two real, facing rail edges closer
than `metal1.space.1`'s 0.23um threshold, which `space_check` correctly
flags. A real place-and-route flow that leaves any such residual gap (a
DEF->GDS-merge or router-output snapping artifact) has a genuine rail
discontinuity — precisely the defect a filler-cell/rail-continuity
insertion stage exists to close — so `klt drc` treats it as a real
violation rather than tolerating an arbitrary gap magnitude. Pinned by
`test_run_drc_gf180mcu_row_abutment_subdbu_gap_real_shortfall`, the same
"merging only removes false positives, a genuine shortfall still flags"
monotonic guarantee #995/#998's own `..._real_shortfall` test pins for the
`enclosing`/`enclosed` check family, extended here to `*.space.1`.

## Mixed sky130_fd_sc_hd + analog-macro layout (Epic #393 Phase 3, #456)

Extending the macro-scale check above, issue #456 ran `klt drc` against a
genuinely **mixed** layout: a real `klt gen diff_pair` analog block,
LEF-abstracted (`klt lef-abstract`, #438/PR #448) and placed as a hard
macro via `klt place-and-route`'s `request.macros` field (#438/PR #448)
alongside ~15 real `sky130_fd_sc_hd` standard-cell instances — real Yosys
0.67 + real OpenROAD `26Q3-771-g7cfb2105c9`, merged into one top cell.

Because the whole-layout-flattened design ("Limitation: whole-layout,
flattened" below) has no region concept at all, a rule deck cannot be
scoped to "see" only one of the two domains — every rule already runs
against every shape in the flattened `Region`, standard-cell or macro
alike, by construction. This was confirmed two ways, not just asserted:

1. **A pre-existing violation** (`diff.enclosing.licon.1`, the same class
   documented above) was found in the standard-cell region of the
   unmodified layout — direct evidence the deck was already evaluating
   that domain. (#995 later showed this rule's reports on unmodified
   `sky130_fd_sc_hd` geometry were the merge false positive described
   above, so treat this as evidence the *rule ran* there, not that the
   layout had a real defect; point 2 below is the load-bearing half of the
   finding either way.)
2. **A known violation (`poly.width.1`, an undersized `poly.drawing` shape)
   was injected at a caller-chosen location inside each region separately**
   — once inside the macro's own placed footprint, once inside the
   standard-cell core area, well outside the macro — and `klt drc` reported
   both, each with a `bbox` matching its injection point exactly (plus a
   third, incidental `poly.enclosing.licon.1` hit where the injected macro-
   region shape landed adjacent to the macro's own real `licon1` contact —
   further evidence the check engine is reasoning about real macro
   geometry, not skipping it).

No code change was needed for either domain to be checked — this is a
verification finding, not a fix. See #456 for the full transcript
(descriptor, LEF, synthesized netlist, and injection script).

## Reserved annotation layer

Both decks read a fixed, enumerable set of `(layer, datatype)` pairs (a
deck's `coverage.deck_layers`, below). Any GDS layer number outside that set
is, by construction, invisible to `klt drc` and `klt extract` today — but
"invisible today" is an emergent property of the current deck tables, not a
guarantee, since both decks are curated starter subsets that are expected to
grow (see "Coverage" above). Recording a floorplan reservation, an
out-of-scope region, or a black-box sub-cell placeholder in the GDS stream
needs a layer number that stays unclaimed as that coverage grows — not a
number picked only because it happens to be unused by today's deck code.

**Reserved for annotation: GDS layer numbers 990-999, any datatype.** Use
`(994, 0)` as the single canonical pair when one value is wanted. This was
verified against each PDK's **full official layer table**, not just the
numeric range the curated decks currently read (sky130's 64-97, gf180mcu's
21-127 — see "Coverage" above for why relying on that narrower range would
be unsafe: neither deck yet covers every layer its own PDK defines, e.g.
gf180mcu's implant/`LVPWELL`/`DNWELL`/high-voltage gaps noted above):

- **sky130**: cross-checked against KLayout's own bundled `sky130`/`sky130A`
  technology's full named `layer_map(...)` (the `.lyt`/`.lyp` triad KLayout
  ships for this PDK; 90 distinct layer numbers spanning drawing, pin,
  label, net, blockage, and metal-option/PSA sublayers) plus the SkyWater
  `open_pdks`-adjacent Mabrains KLayout PCell layer constants
  (`layers_def.py`, which additionally names `rpm_high`/`urpm` on layer 79 —
  a real sky130 device layer, used by this repo's own `res_generic_po`
  exclusion list in `sky130.py`, that is absent from the display `.lyp` but
  present in the process). Every sky130 layer number found across those
  sources is `<= 235` (`prBoundary.boundary`, `235/4`, the highest by a wide
  margin — the rest top out at `127`).
- **gf180mcu**: cross-checked against GlobalFoundries' own KLayout
  technology layer-properties file (`gf180mcu.lyp`, published in the
  `google/gf180mcu-pdk` repo and byte-identical across the `gf180mcuA`-`D`
  process-corner variants; 117 named entries covering every physical mask
  plus the DRC-result marker layers KLayout's ruledeck runner uses). The
  highest layer number present is `241` (a text/marker layer); the highest
  drawn-mask layer is `227`.

990-999 sits roughly 750 layer numbers above the highest number found in
either PDK's full official layer table. That gap is deliberate headroom for
"a second PDK family" whose own layer-numbering convention is unknown
today: every published open-source PDK layer table checked for this project
so far stays in the low hundreds, so a three-digit reservation starting at
990 is safe against any PDK that follows the same convention, with margin
to spare even if a given deck's *own* coverage keeps growing toward its
PDK's full layer set.

**Verifying the reservation stays inert.** Draw the annotation on a layer in
the 990-999 range, run `klt drc --deck <deck> <file> --format json` against
it, and confirm `coverage.layers_in_stream_without_rules` includes the
`"994/0"`-style entry for that layer while `violation_count` is unaffected
by it (see "`coverage`" below). The extraction-side analogue,
`ignored_layers`, provides the same check for `klt extract` — see
[`docs/cli/extract.md`](extract.md) → "Reserved annotation layer". Both
fields already exist and need no new code for this purpose: they are
exactly the "still inert" signal a future deck increment would have to
break for the reservation to stop being safe, and that break would be
visible in these fields the moment it happened.

`klt layers` and `klt stats` also **name** shapes on a reserved layer rather
than reporting them as ordinary, unrecognised geometry: each `layers[]`
entry carries an `annotation: true` field when its `(layer, datatype)` falls
in the 990-999 range — see [`docs/cli/layers.md`](layers.md) → "Semantics
and guarantees" and [`docs/cli/stats.md`](stats.md) → "Semantics and
guarantees".

## ASAP7 deck (`--engine klayout`, issues #2760, #2810, #2811)

klt ships its own KLayout DRC-DSL deck for the open ASAP7 7 nm predictive
FinFET PDK, because the pinned lambdapdk (v0.2.17) ships the ASAP7 Design
Rule Manual but no KLayout deck. The deck is
[`src/klayout_tools/decks/asap7.drc`](../../src/klayout_tools/decks/asap7.drc);
it is installed with the package, next to its declared rule-id list
[`asap7_rules.py`](../../src/klayout_tools/decks/asap7_rules.py)
(`klayout_tools.decks.asap7_rules.DECK_PATH`).

### ASAP7 capability by release

What each published `klayout-tools` release ships for ASAP7, derived from
`CHANGELOG.md` and the tagged tree (`git show vX.Y.Z:src/klayout_tools/decks/asap7.drc`).
Pick a pin from this table, not from the unreleased examples in this page.

| Release | DRC deck (`asap7.drc`) | FinFET LVS | Extraction |
|---|---|---|---|
| `0.5.0` | none (no ASAP7 deck) | no | none |
| `0.6.0` | none (no ASAP7 deck) | no | none |
| `0.7.0` | 106 rule categories, FEOL + MOL only (no M1-M9 / V1-V9) | refused: `klt lvs` with `layout.deck: asap7` errors "does not yet compare FinFET devices" (#2813) | `asap7` FinFET extraction deck |
| `0.8.0` | 263 rule categories, FEOL + MOL + BEOL M1-M9 / V0-V9 | supported (`options.finfet_bulk`) | `asap7` FinFET extraction deck |

`--expect-rule-categories` in the example below (272 on the current deck; 263
on `0.8.0`), and FinFET LVS, need `0.8.0` or later; on `0.7.0` use the 106-category deck and expect `klt lvs`
to refuse FinFET devices.

`klt deck info --deck asap7` reports the extraction deck module and the
packaged `asap7.drc` as separate artifacts (`content_hash` vs
`drc_deck.content_hash`); see [`deck.md`](deck.md#klt-deck-info).

```bash
klt drc layout.gds --engine klayout \
    --deck-file "$(klt deck path --deck asap7 --format json | jq -r .path)" \
    --expect-rule-categories 272 --format json
```

`klt deck path --deck asap7` ([`docs/cli/deck.md`](deck.md)) prints the
installed script's absolute path, so the invocation works from a wheel /
`uv tool` install, not only a source checkout.

`asap7` is deliberately not a curated DRC deck, so it is absent from
`klt drc --help`'s `--deck` list and `klt drc --deck asap7` exits 1 with an
error naming this route; `klt deck info` reports it as
`provides: ["extraction", "klayout_drc"]`.

`--pdk asap7` does not resolve this deck: `klt pdk` finds an ASAP7 process
tree (#2759) but not a deck inside it, so pass `--deck-file`. The output is
the standard `--engine klayout` envelope described in "Engine" above.

**Scope today: FEOL, MOL and BEOL M1-M9 / V0-V9.** Phase 1 (#2760) checks
DRM Tables 3.1.1 (geometry) to 3.10.3 (LIG) and V0 width/connectivity from
Tables 3.11.1-2. Phase 2 (#2810) adds the BEOL stack: `V0.LIG.A.1`,
`V0.M1.EN.1`, M1-M3
(Table 3.12.1), V1-V3 (Table 3.13.1), M4-M7 (Tables 3.14.1-3.14.2 and
3.16.1-3.16.2), V4-V7 (Tables 3.15.1 and 3.17.1), M8-M9 (Tables
3.18.1-3.18.2) and V8-V9 (Table 3.19.1), and applies
`GEOMETRY.NONORTHOGONAL` to every BEOL drawing layer. Every other rule in
Tables 3.1-3.19 is listed under "Not implemented" below with its reason and
tracking issue: the track- and enclosure-relative V0-V3 rules are #3147,
the track-, net- and M8-direction-dependent M4-M7 / V4-V7 rules are #3155,
the ambiguous M8-M9 wide-metal spacings are
#3156, and the FEOL/MOL gaps are #2812. The DRM states no density rule,
so the deck checks none (see "Density" below), and the pinned shipped cells
are the acceptance gate for every implemented rule (#2811, see "Shipped
standard cells" below).

**The pinned library is not fully clean against this deck.** Ten shipped
cells trip `SDT.ACTIVE.AUX.2` by design (SDT drawn taller than ACTIVE, so an
SDT horizontal edge is not on an ACTIVE edge); the list and rationale are in
"Retained deviations" under "Shipped standard cells" below. In a routed block,
an `SDT.ACTIVE.AUX.2` hit that lies on an instance of one of those cells is
expected library content, not a router error. The deck does not waive these
hits, so they stay in the report; recognise them by the cell name, not by
filtering the rule. Match on the marker's `source_cell` after folding it to
the listed name: drop a trailing `$VAR<n>` (a layout variant of the base cell,
for example `BUFx4_ASAP7_75t_R$VAR1` or `BUFx4_ASAP7_75t_R$VAR12`), then the
`_ASAP7_75t_<VT>` suffix, and compare what is left with the list (`BUFx4`). A
cell whose folded name is not on the list stays unclassified. "Retained
deviations" below says what the shipped-cell gate does and does not cover.

**Source.** Every rule is transcribed from the ASAP7 PDK Design Rule Manual,
PDK Release 1p7 (`asap7_drm_201207a.pdf`, under
`lambdapdk/asap7/base/docs/` after `scripts/fetch-pdks.sh`; BSD-3-Clause,
Arizona State University). Each rule's line in the deck names its DRM table;
the DRM is cited, not copied, and no PDK content or GDS is committed.

**Drawing scale: 1x.** Thresholds are the DRM's nanometre values applied to
layouts drawn at 1x, in micrometres. This matches the pinned standard cells
(`asap7sc7p5t_28_R.gds.gz`: FIN 7 nm tall, GATE 20 nm wide on a 54 nm
pitch, 270 nm cells). Some ASAP7 distributions draw at 4x; this deck does not
support that. A 4x layout fails the exact-width rules (`FIN.W.1`,
`GATE.W.1`) wholesale rather than passing, which
`tests/test_drc_asap7_deck.py::test_drawn_scale_convention_is_1x` checks.
The 0.00025 um dbu from `asap7.lyt` represents every DRM value.

**Input database unit.** The input does not have to use that dbu. When its grid
is not a subdivision of 0.25 nm (the 1 nm of the pinned tech LEF, for one), the
deck checks on the common grid of the two, so a legal 34 nm GATE gap stays legal
and thresholds such as 34.25 nm or 0.25 nm are not rounded away. No geometry
moves, and report coordinates stay in the input's database units
(`tests/test_drc_asap7_input_grid.py`).

**Layers.** GDS numbers are those the pinned `asap7.lyp` names (`fin
drawing - 2/0`, ...), which equal the DRM mask IDs (Tables 2.1.1-2.4.1). A
test cross-checks the deck against the fetched `.lyp`.

**M1–M3 spacing in the deck and routing LEF.** On all three layers the
packaged deck applies Table 3.12.1 according to the lengths and orientation
of the facing edges. For the projected rules the lengths below are edge
lengths, and the minimum is the gap between those edges.
[Packaged deck predicates](../../src/klayout_tools/decks/asap7.drc)

| Rule on each layer | Edge condition | Minimum |
| --- | --- | --- |
| S.1 | Both edges > 36 nm | 18 nm projected |
| S.2 | One edge ≤ 36 nm and the other > 36 nm | 25 nm projected |
| S.3 | Both edges 24–36 nm inclusive | 27 nm projected |
| S.4 | Both edges < 24 nm | 31 nm projected |
| S.5 | One edge < 24 nm and the other 24–36 nm inclusive | 31 nm projected |
| S.6 | Less than one database unit of projected overlap (0.25 nm) | 20 nm Euclidean corner distance |

The public ORFS ASAP7 platform selects a 1× tech LEF with a plain
`SPACING 0.018` (18 nm) on M1, M2 and M3. The end-of-line and corner
clauses further qualify that spacing. The values in the next table are
in **µm**, as written in the LEF. [Pinned platform configuration](https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts/blob/82ac25be57125cc724388ef89f01ce65f9ba3dcc/flow/platforms/asap7/config.mk#L12)

| Layer | End-of-line spacing and keepout | Convex-corner spacing |
| --- | --- | --- |
| M1 | `EOLKEEPOUT 0.01825 EXTENSION 0.0 0.0 0.031`. The first value selects the end width. The forward extension is 0.031. | `CORNERONLY 0.01 WIDTH 0.018 SPACING 0.018` |
| M2 | `SPACING 0.018 ENDOFLINE 0.025 WITHIN 0.02 ENDTOEND 0.031 PARALLELEDGE 0.025 WITHIN 0.02` and `EOLKEEPOUT 0.025 EXTENSION 0.0 0.0125 0.031 CORNERONLY` | `WIDTH 0.0 SPACING 0.02` |
| M3 | `SPACING 0.018 ENDOFLINE 0.025 WITHIN 0.0125 ENDTOEND 0.031 PARALLELEDGE 0.025 WITHIN 0.02` and the same `CORNERONLY` keepout as M2 | `WIDTH 0.0 SPACING 0.02` |

To assess router legality, apply the full LEF clauses to the particular
geometry, including the end-width threshold, extensions and parallel-edge
conditions. S.1 is the case where the two numbers coincide — its 18 nm
minimum equals the LEF's plain `SPACING 0.018` — and that coincidence does
not establish router legality; the end-of-line and corner clauses still
apply. For example, in the rectangle fixture two wire ends have an
18 nm lateral gap and a 7 nm longitudinal offset. Their corner distance is
√(18² + 7²) ≈ 19.31 nm, which triggers S.6. KLayout reported 15 markers
on the fixture across M1–M3. OpenROAD routing acceptance requires a separate
router measurement. [Pinned M1–M3 LEF declarations](https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts/blob/82ac25be57125cc724388ef89f01ce65f9ba3dcc/flow/platforms/asap7/lef/asap7_tech_1x_201209.lef#L111-L242) · [Rectangle fixture](https://github.com/2AMLogic/klayout-tools/issues/7532)

**PAD (`96/0`) and the PAD layer's rules (#3807).** PAD is the one layer the
deck reads that `asap7.lyp` does not name. The deck reads it as DRM mask `96`
(Table 2.3.1, cited from the deck; not re-read against the PDF for #3807),
and the DRM is the authoritative source because the deck is transcribed from
it. The pinned lambdapdk v0.2.17 files do not agree and do not settle it:
`asap7.layermap` names `Pad` only as `Pad/SPNET|PIN|LEFPIN 95/251` (its
`Pad/NET 95/1` line is commented out), which puts it on V9's number `95`;
`asap7.lyp` has no PAD entry; `asap7_tech.lef` defines a `Pad` routing layer
with no stream number. The deck is not renumbered to `95`, which would collide
with V9. A test pins these file facts so a pin bump that changes them fails.

**The deck has no rule for the PAD layer itself.** The DRM states none (no
width, spacing, area, enclosure-by-V9 or density rule for PAD); the only PAD
rules are `V9.PAD.EN.2` and `V9.AUX.1` (Table 3.19.1). The tech LEF's `Pad`
width (0.04 um), spacing table and 20 % / 80 % density are router settings,
not DRM rules (see "Density"), so no threshold is taken from them. A `clean`
verdict therefore says nothing about shapes on PAD, and a pad pitch or array
constraint cannot be stated. `klt drc --engine klayout` with the packaged
`asap7.drc` reports this in `coverage.unchecked_rules` as
`{"rule": "PAD.*", "layer": "96/0", "description": ...}` whenever the layout
has shapes on `96/0`; a layout without them reports `[]` as before. The
declaration is `asap7_rules.UNCHECKED_AREAS`, and the rule-category contract
(`--expect-rule-categories`) is unchanged.

### Checking abutment-designed cells

`klt drc` judges the top cell alone, in free space. A standard cell built to
be abutted in a row can therefore report width or pitch violations
(`FIN.W.2`, `GATE.S.3`, `NSELECT.W.1`, `PSELECT.W.1`, `WELL.W.1`) that a
placed row does not have, because its shapes end at the cell outline. The
shipped-cell gate avoids this by placing each cell between two `INVx1`
neighbours. `coverage.isolation_only_rules` names these rules, with
`"reason": "isolation_only"`, whenever their layer is present, so a boundary
artifact is not read as a real violation. To check the abutted context, instance
the cell two or three times edge to edge in a new top cell and run `klt drc`
on that; the marker stays, because it describes the check, not the outcome.

To check flipped row stacks that share a rail, build the placements with
`klayout.db` and run `klt drc` on the result. A minimal MX / MY / R180 recipe
(`cell` is your cell's name, `H` its height and `W` its width in dbu):

```python
import klayout.db as db

ly = db.Layout()
ly.read("cell.gds")
src = ly.cell("cell")
top = ly.create_cell("stack_top")
H, W = 270 * 4, 54 * 4 * 6  # 270 nm tall, six gate pitches wide, at 0.25 nm dbu
for row, trans in enumerate((db.Trans.R0, db.Trans.M0, db.Trans.R0, db.Trans.M0)):
    # M0 mirrors about the x axis: shift it up one height so the rails meet.
    dy = (row + (1 if trans == db.Trans.M0 else 0)) * H
    for col in range(3):
        top.insert(db.CellInstArray(src.cell_index(), db.Trans(trans, col * W, dy)))
# For R180 offset by (W, H); for MY (db.Trans.M90) offset x by W.
ly.write("stack.gds")
```

Then `klt drc stack.gds --engine klayout --deck-file <deck> --top stack_top`.
For the pairwise question -- is every ordered pair of a set of cells clean
side by side, mirrored and stacked across a shared rail -- use
[`klt abut-check`](abut-check.md) (curated decks only; at most 2000 cases). It
composes the pairs itself and reports violations keyed by
`(cell A, cell B, orientation)`. Other placement contexts (offset stacks, three
or more cells, a PDK-native deck such as `asap7.drc`) are still built as above:
those placements are the consumer's to own.

### Opt-in fin / gate grid origin (`FIN.GRID.1`, `GATE.GRID.1`)

`FIN.S.1` and `GATE.S.1` judge neighbour spacing only, so a cell whose shapes
all moved by the same off-grid offset is still reported `clean`. Two opt-in
rules check the absolute origin. They are not among the 272 default ids; they
run only when a `--deck-var` declares the origin (nanometres, the drawn 1x
scale), and with neither set the deck output, categories and coverage are
unchanged:

| `--deck-var` | Rule id | Checks |
|---|---|---|
| `fin_y_origin_nm` | `FIN.GRID.1` | the lower edge of every FIN sits a whole number of 27 nm vertical pitches from the origin (DRM Table 3.3.1) |
| `gate_x_origin_nm` | `GATE.GRID.1` | the left edge of every GATE sits a whole number of 54 nm horizontal pitches from the origin (DRM Table 3.4.1) |

```bash
klt drc cell.gds --engine klayout --deck-file "$(klt deck path --deck asap7 --format json | jq -r .path)" \
    --deck-var gate_x_origin_nm=17 --deck-var fin_y_origin_nm=10
```

The DRM states the pitches but no absolute origin, so the origin is yours to
declare (a cell drawn like the shipped `INVx1`, with gates at x = 17 + 54k nm
and fins at y = 10 + 27k nm, passes with `17` / `10`; the same cell with `0` /
`0` fails). Only the FIN lower edge and GATE left edge are held to the grid,
so a fin or gate whose width is wrong is `FIN.W.1` / `GATE.W.1`, not a second
grid report. `--expect-rule-categories` stays `272` for the default run;
add the opt-in ids to the count when you set the vars.

### Hierarchical execution (`execution_mode`, issue #12088)

The packaged deck checks the whole layout flat. One deck variable turns on
KLayout's deep mode, which checks a repeated cell once per cell variant
instead of once per placement:

```bash
klt drc layout.gds --engine klayout \
    --deck-file "$(klt deck path --deck asap7 --format json | jq -r .path)" \
    --deck-var execution_mode=hierarchical \
    --expect-rule-categories 272 --format json
```

A request document writes `"deck_vars": {"execution_mode": "hierarchical"}`,
and a direct `klayout -b -r asap7.drc` run takes
`-rd execution_mode=hierarchical`. The values are `flat` (the default) and
`hierarchical`; anything else fails the run. The variable is recorded in
`provenance.deck.options`, so `--check --rerun` replays the same mode.

**It is not a general speed-up.** It helps a little when few cells are placed
many times and is far slower when there are many distinct cells ("Runtime and
memory" below). Measure on your own layout; `--timeout-s` defaults to `300`.

**The report** of every packaged-deck run carries `deck_execution`:

| Field | Meaning |
| --- | --- |
| `mode` | what ran: `flat` or `hierarchical` |
| `requested_mode` | the `execution_mode` given (`flat` when none was) |
| `flat_rules` | hierarchical runs only: the rules that were evaluated flat |
| `fallback_reason` | only when hierarchical was asked for and flat ran |

The text form adds an `execution mode:` line when hierarchical was asked for.
An edited copy of the deck, or any other deck, gets no `deck_execution`.

**Magnified and non-90-degree placements.** If any instance is magnified or
rotated by an angle that is not a multiple of 90 degrees, the whole layout is
checked flat (`fallback_reason`:
`magnified_or_non_orthogonal_placement`). Deep mode measures a child cell
before the placement is rounded onto the database grid, so it misses real
violations there: two `M1` tips 11 dbu apart placed at 11x (`M1.S.4`), or
exactly 27 nm apart placed at 45 degrees (`M1.S.3`). Both are fixtures.

**Rules evaluated flat.** `ACTIVE.S.2A`, `ACTIVE.W.2`, `GATE.ACTIVE.AUX.3`,
`GCUT.AUX.2`, `LIG.GATE.AUX.1`, `LIG.LISD.S.6`, `LIG.LISD.S.7`,
`LIG.SDT.S.8`, `SDT.W.3`, `V0.M1.EN.1`, `V1.M1.EN.1`, `V1.M2.EN.2` and
`V2.M3.EN.2`. **Why these.** Their markers are reported in the top cell, as
in a flat run. With `deep` alone, differential runs differed from flat in:

- `ACTIVE.W.2`: missed. Deep mode calls a merged polygon with a hole
  non-rectilinear, so the width-increment check skips it.
- `GATE.ACTIVE.AUX.3`, `GCUT.AUX.2`, `LIG.GATE.AUX.1`: missed edges that
  coincide across cells.
- `ACTIVE.S.2A`, `LIG.LISD.S.6`: missed net-aware pairs.
- `V0.M1.EN.1`, `V1.M2.EN.2`, `V2.M3.EN.2`: extra markers.

`SDT.W.3`, `V1.M1.EN.1`, `LIG.LISD.S.7` and `LIG.SDT.S.8` were not seen to
differ; they share a construct with the rules above and stay flat with them.

**How counts differ from flat.** The declared rule categories and the verdict
match the flat run, and every flat marker overlaps a hierarchical marker of the
same rule. `violation_count`, `rule_counts` and `violations[]` need not match:

1. A violation inside a repeated cell is one marker per cell or cell variant
   (`NAME:<variant>`), with `placement_count` and `top_bbox` ("Child-cell
   markers" above). On the fixture, flat reports 10 `M1.W.1` and hierarchical
   reports 8 markers whose `placement_count` values add to 10.
2. One violation between differently placed instances can be reported by both
   variants. On the fixture one flat `M1.S.6` appears twice, with the same
   `top_bbox`, so `placement_count` values do not always add to the flat count.
3. Shielding can differ where a third shape lies between two edges. One mode
   then reports an edge pair, or part of one, that the other leaves out: seen
   as additional hierarchical pairs (`ACTIVE.WELL.S.4`, tiled geometry) and as
   a shorter one (`V9.S.1`). The pairs against the third shape are reported by
   both.

KLayout 0.28 names cell variants `NAME$VAR<n>` instead of `NAME:<variant>`;
`klt` does not place those, so their `placement_count` and `top_bbox` are
`null`.

**Evidence, and its limit.** `tests/test_drc_asap7_hierarchical.py` compares
the modes marker by marker in top-cell coordinates: repeated, rotated,
mirrored and arrayed instances; magnified and 45-degree placements; every
deck rule fixture; the flat-rule fixtures split across cells and instances;
and the pinned RVT standard cells. Equivalence is established by comparison
on those and on randomly generated hierarchies, not proven for every layout.
The flat default remains the reference.

#### Runtime and memory

Measured 2026-12-29 with KLayout 0.30.12, running the deck directly
(`klayout -b -r`) on one core of a shared Linux worker. Layout A is 10,000
placements of 12 pinned RVT cells in alternating `R0` / `M0` rows, medians of
three runs:

| Layout A | Flat | Hierarchical |
| --- | ---: | ---: |
| Wall time | 52.1 s | 43.4 s |
| Peak resident memory | 954 MiB | 878 MiB |
| Report items | 1,666 | 4 |

The flat-evaluated rules (above all the net model and the end-cap and edge
checks) still cost their flat time, which limits the gain. This script writes layout A after
`scripts/fetch-pdks.sh`:

```python
import klayout.db as kdb

src = kdb.Layout()
src.read(
    "pdks/lambdapdk/lambdapdk/asap7/libs/asap7sc7p5t_rvt/gds/asap7sc7p5t_28_R.gds.gz"
)
out = kdb.Layout()
out.dbu = src.dbu
top = out.create_cell("TOP")
boundary = src.find_layer(100, 0)
cells = []
for base in (
    "INVx1 INVx2 BUFx2 NAND2xp5 NOR2xp33 AND2x2 OR2x2 XOR2x1 "
    "AOI21xp5 OAI21xp5 DFFHQNx1 FILLERxp5"
).split():
    name = f"{base}_ASAP7_75t_R"
    cell = out.create_cell(name)
    cell.copy_tree(src.cell(name))
    box = kdb.Region(src.cell(name).begin_shapes_rec(boundary)).bbox()
    cells.append((cell, box))
height = cells[0][1].height()
for r in range(100):
    x = 0
    for c in range(100):
        cell, box = cells[(5 * r + c) % len(cells)]
        flip = r % 2 == 1
        y = (r + 1) * height + box.bottom if flip else r * height - box.bottom
        top.insert(
            kdb.CellInstArray(cell.cell_index(), kdb.Trans(0, flip, x - box.left, y))
        )
        x += box.width()
out.write("layout_a.gds")
```

Layout B is the opposite case, 3,871 distinct cells with 7,935 top-level
placements (`write_case_hierarchy(path, all_cases())` from
`tests/helpers/`), one run each: flat 4.1 s and 480 MiB, hierarchical 149 s
and 561 MiB.

### Rule ids (the contract)

Each RDB category is the DRM rule name verbatim (DRM section 1.2.3). Where the
DRM says a rule "applies to the layers PSELECT, SLVT, LVT, and SRAMVT as
well" (section 3.7), or that the M1 / V1 / M4 / V4 / M6 / V6 / M8 / V8
rules apply to the layers above them (sections 3.12-3.19), the mirrored rule
substitutes the layer name. These 272 ids are declared once, in
`asap7_rules.RULES`; renaming or dropping one is a breaking change, and a
test fails if the deck, that list, the fixtures or this table drift apart.
Pass `--expect-rule-categories 272` so that a deck
which silently drops a category fails the run (exit 1) instead of reporting
`clean`.

**THICKOX (`111/0`) is predictive.** The DRM has no thick-oxide (I/O) layer or
rule, so the `THICKOX.*` ids are not DRM rules: the 111/0 stream number, the
27 nm marker enclosure, 54 nm marker spacing, 30 nm minimum Lg and 54 nm
minimum channel width are all assumptions (basis per rule in Approximations
below), not foundry values. They are checked only on ACTIVE/GATE interacting
with the marker; a core device is unaffected. `Table 3.7.1` in the table is the
select-layer table they are modelled on. LVS/extraction of marked devices is
not covered.

**SRAMDRC scoping.** Per DRM 1.2.2 note 7 a plain rule applies to geometry that
does not interact with SRAMDRC (overlap *or* touch), and its `SRAM.*` variant
applies to ACTIVE that does. Every polygon therefore falls under exactly one of
the two, with the SRAM thresholds (13.5 nm well spacing / enclosure and select
enclosure, 432 nm^2 area) replacing the 27 / 46 / 864 values. A polygon that
only touches SRAMDRC is held to the SRAM values and is also reported by
`SRAM.ACTIVE.AUX.2`. The section 3.7 select mirrors get ids of the form
`SRAM.PSELECT.ACTIVE.EN.3` (the DRM names only `SRAM.NSELECT.*`). The pinned
PDK ships no SRAM cells, so the shipped-cell regression exercises none of this;
the generated fixtures do, each with a no-SRAMDRC control.

| DRM table | Rule ids |
| --- | --- |
| Table 3.1.1 | `GEOMETRY.NONORTHOGONAL` |
| Table 3.2.1 | `WELL.W.1`, `WELL.W.2`, `WELL.S.1`, `WELL.S.2`, `WELL.A.1A`, `WELL.A.1B`, `WELL.GATE.EX.1`, `WELL.GATE.EX.2` |
| Table 3.3.1 | `FIN.W.1`, `FIN.W.2`, `FIN.S.1`, `FIN.AUX.1` |
| Table 3.4.1 | `GATE.W.1`, `GATE.W.2`, `GATE.S.1`, `GATE.S.2`, `GATE.S.3`, `GATE.AUX.1`, `GATE.ACTIVE.AUX.3`, `GATE.ACTIVE.EX.1`, `GATE.ACTIVE.EX.2`, `GATE.ACTIVE.S.4` |
| Table 3.5.1 | `ACTIVE.FIN.EX.1`, `ACTIVE.W.1`, `ACTIVE.W.2`, `ACTIVE.W.3`, `ACTIVE.S.1`, `ACTIVE.S.2A`, `ACTIVE.S.2B`, `ACTIVE.WELL.S.4`, `ACTIVE.WELL.EN.1`, `SRAM.ACTIVE.WELL.S.5`, `SRAM.ACTIVE.WELL.EN.2` |
| Table 3.5.2 | `ACTIVE.A.1A`, `ACTIVE.A.1B`, `SRAM.ACTIVE.A.2A`, `SRAM.ACTIVE.A.2B`, `ACTIVE.AUX.1`, `SRAM.ACTIVE.AUX.2` |
| Table 3.6.1 | `GCUT.W.1`, `GCUT.ACTIVE.S.1`, `GCUT.GATE.EX.1`, `GCUT.GATE.S.2`, `GCUT.S.3`, `GCUT.AUX.1`, `GCUT.AUX.2`, `GCUT.AUX.3` |
| Table 3.7.1 | `NSELECT.W.1`, `NSELECT.W.2`, `NSELECT.ACTIVE.EN.1`, `NSELECT.ACTIVE.EN.2`, `SRAM.NSELECT.ACTIVE.EN.3`, `SRAM.NSELECT.ACTIVE.EN.4`, `NSELECT.GATE.EX.1`, `NSELECT.GATE.EX.2`, `PSELECT.W.1`, `PSELECT.W.2`, `PSELECT.ACTIVE.EN.1`, `PSELECT.ACTIVE.EN.2`, `SRAM.PSELECT.ACTIVE.EN.3`, `SRAM.PSELECT.ACTIVE.EN.4`, `PSELECT.GATE.EX.1`, `PSELECT.GATE.EX.2`, `SLVT.W.1`, `SLVT.W.2`, `SLVT.ACTIVE.EN.1`, `SLVT.ACTIVE.EN.2`, `SRAM.SLVT.ACTIVE.EN.3`, `SRAM.SLVT.ACTIVE.EN.4`, `SLVT.GATE.EX.1`, `SLVT.GATE.EX.2`, `LVT.W.1`, `LVT.W.2`, `LVT.ACTIVE.EN.1`, `LVT.ACTIVE.EN.2`, `SRAM.LVT.ACTIVE.EN.3`, `SRAM.LVT.ACTIVE.EN.4`, `LVT.GATE.EX.1`, `LVT.GATE.EX.2`, `SRAMVT.W.1`, `SRAMVT.W.2`, `SRAMVT.ACTIVE.EN.1`, `SRAMVT.ACTIVE.EN.2`, `SRAM.SRAMVT.ACTIVE.EN.3`, `SRAM.SRAMVT.ACTIVE.EN.4`, `SRAMVT.GATE.EX.1`, `SRAMVT.GATE.EX.2`, `NSELECT.PSELECT.AUX.1`, `VT.AUX.2`, `THICKOX.ACTIVE.EN`, `THICKOX.S`, `THICKOX.GATE.L`, `THICKOX.ACTIVE.W` |
| Table 3.8.1 | `SDT.W.1`, `SDT.W.2`, `SDT.W.3`, `SDT.S.1`, `SDT.GATE.S.2`, `SDT.ACTIVE.OV.1`, `SDT.LISD.OV.2`, `SDT.GATE.AUX.1`, `SDT.ACTIVE.AUX.2`, `SDT.ACTIVE.AUX.3`, `SDT.LISD.AUX.4`, `SRAM.SDT.W.4`, `SRAM.SDT.ACTIVE.OV.3`, `SRAM.SDT.LISD.OV.4` |
| Table 3.9.1 | `LISD.W.1`, `LISD.S.1`, `LISD.S.2`, `LISD.S.3`, `LISD.A.1`, `SRAM.LISD.S.4`, `SRAM.LISD.AUX.1` |
| Table 3.10.1 | `LIG.W.1`, `LIG.S.1`, `LIG.S.2`, `LIG.S.3`, `LIG.S.4`, `LIG.S.5`, `LIG.LISD.S.6`, `LIG.LISD.S.7`, `LIG.SDT.S.8` |
| Table 3.10.2 | `LIG.GATE.S.9A`, `LIG.GATE.S.9B`, `LIG.GATE.S.10`, `LIG.GCUT.S.11`, `LIG.A.1`, `LIG.LISD.A.2`, `LIG.GATE.A.3`, `SRAM.LIG.GATE.A.4`, `LIG.GATE.AUX.1` |
| Table 3.10.3 | `LIG.LISD.OV.1`, `LIG.GATE.EX.1`, `SRAM.LIG.AUX.2`, `SRAM.LIG.GATE.OV.2` |
| Table 3.11.1 | `V0.W.1`, `V0.M1.EN.1` |
| Table 3.11.2 | `V0.AUX.1`, `V0.LIG.A.1` |
| Table 3.12.1 | `M1.W.1`, `M1.S.1`, `M1.S.2`, `M1.S.3`, `M1.S.4`, `M1.S.5`, `M1.S.6`, `M1.A.1`, `M2.W.1`, `M2.S.1`, `M2.S.2`, `M2.S.3`, `M2.S.4`, `M2.S.5`, `M2.S.6`, `M2.A.1`, `M3.W.1`, `M3.S.1`, `M3.S.2`, `M3.S.3`, `M3.S.4`, `M3.S.5`, `M3.S.6`, `M3.A.1` |
| Table 3.13.1 | `V1.W.1`, `V1.AUX.1`, `V2.W.1`, `V2.AUX.1`, `V3.W.1`, `V3.AUX.1`, `V1.M1.EN.1`, `V2.M2.EN.1`, `V3.M3.EN.1`, `V3.M4.EN.2`, `V3.M4.AUX.2`, `V1.M2.EN.2`, `V2.M3.EN.2` |
| Table 3.14.1 | `M4.W.1`, `M4.W.2`, `M4.W.3`, `M4.W.5`, `M4.S.1`, `M4.S.2`, `M5.W.1`, `M5.W.2`, `M5.W.3`, `M5.W.5`, `M5.S.1`, `M5.S.2` |
| Table 3.14.2 | `M4.AUX.1`, `M4.AUX.2`, `M4.AUX.3`, `M5.AUX.1`, `M5.AUX.2`, `M5.AUX.3` |
| Table 3.15.1 | `V4.S.1`, `V4.S.3`, `V4.AUX.1`, `V5.S.1`, `V5.S.3`, `V5.AUX.1`, `V4.W.1`, `V5.W.1`, `V4.M5.AUX.2`, `V5.M6.AUX.2`, `V4.M4.EN.1`, `V4.M5.EN.2`, `V5.M5.EN.1`, `V5.M6.EN.2` |
| Table 3.16.1 | `M6.W.1`, `M6.W.2`, `M6.W.3`, `M6.W.5`, `M6.S.1`, `M6.S.2`, `M7.W.1`, `M7.W.2`, `M7.W.3`, `M7.W.5`, `M7.S.1`, `M7.S.2` |
| Table 3.16.2 | `M6.AUX.1`, `M6.AUX.2`, `M6.AUX.3`, `M7.AUX.1`, `M7.AUX.2`, `M7.AUX.3` |
| Table 3.17.1 | `V6.S.1`, `V6.S.3`, `V6.AUX.1`, `V7.S.1`, `V7.S.3`, `V7.AUX.1`, `V6.W.1`, `V6.M7.AUX.2`, `V6.M6.EN.1`, `V6.M7.EN.2`, `V7.M7.EN.1`, `V7.M8.EN.2` |
| Table 3.18.1 | `M8.W.1`, `M8.W.2`, `M8.W.3`, `M8.W.4`, `M8.W.5`, `M8.S.1`, `M8.S.2`, `M8.S.3`, `M9.W.1`, `M9.W.2`, `M9.W.3`, `M9.W.4`, `M9.W.5`, `M9.S.1`, `M9.S.2`, `M9.S.3` |
| Table 3.18.2 | `M8.A.1`, `M8.L.1`, `M9.A.1`, `M9.L.1` |
| Table 3.19.1 | `V8.W.1`, `V8.S.1`, `V8.S.2`, `V9.W.1`, `V9.S.1`, `V9.S.2`, `V8.M8.EN.1`, `V8.M9.EN.2`, `V9.M9.EN.1`, `V9.PAD.EN.2`, `V8.AUX.1`, `V9.AUX.1` |

### Approximations

| Rule id | DRM table | How it differs from the DRM text |
| --- | --- | --- |
| `GEOMETRY.NONORTHOGONAL` | Table 3.1.1 | applied to every drawing layer the deck reads (FEOL, MOL, M1-M9, V0-V9); the PAD layer is read only by `V9.PAD.EN.2` and `V9.AUX.1` |
| `FIN.S.1` | Table 3.3.1 | exact pitch checked edge-to-edge for minimum-width shapes: neighbours closer than two pitches must sit exactly one pitch apart; alignment of shapes two or more pitches apart is not checked |
| `GATE.S.1` | Table 3.4.1 | exact pitch checked edge-to-edge for minimum-width shapes: neighbours closer than two pitches must sit exactly one pitch apart; alignment of shapes two or more pitches apart is not checked |
| `GATE.S.3` | Table 3.4.1 | centre-to-centre distance checked as edge-to-edge spacing <= 34 nm, exact for 20 nm GATE (GATE.W.1) |
| `SRAM.ACTIVE.AUX.2` | Table 3.5.2 | 'do not intersect' read as sharing no area with SRAMDRC; the DRM's 'completely outside' and 'may not touch' are both covered by reporting ACTIVE that touches SRAMDRC without overlapping it |
| `THICKOX.ACTIVE.EN` | Table 3.7.1 | PREDICTIVE, not a DRM or foundry rule (THICKOX 111/0 is an assumed number): marker encloses ACTIVE of a marked device by 27 nm, the core NSELECT.ACTIVE.EN.2 value; ACTIVE only partly covered or touching the marker is also reported |
| `THICKOX.S` | Table 3.7.1 | PREDICTIVE, not a DRM or foundry rule (THICKOX 111/0 is an assumed number): marker-to-marker spacing 54 nm, the core NSELECT.W.2 value; abutting or overlapping markers merge and are not reported |
| `THICKOX.GATE.L` | Table 3.7.1 | PREDICTIVE, not a DRM or foundry rule (THICKOX 111/0 is an assumed number): minimum horizontal GATE width (Lg) 30 nm on a gate crossing ACTIVE under the marker, 1.5x the core 20 nm; GATE.W.1 still requires exactly 20 nm, so a conforming marked gate also trips it |
| `THICKOX.ACTIVE.W` | Table 3.7.1 | PREDICTIVE, not a DRM or foundry rule (THICKOX 111/0 is an assumed number): minimum vertical ACTIVE width (channel width) 54 nm, two ACTIVE.W.2 steps, on ACTIVE crossed by a GATE under the marker |
| `SRAM.PSELECT.ACTIVE.EN.3` | Table 3.7.1 | mirror of SRAM.NSELECT.ACTIVE.EN.3 / .4 (section 3.7 applies the table to this layer as well; the DRM lists no separate id) |
| `SRAM.PSELECT.ACTIVE.EN.4` | Table 3.7.1 | mirror of SRAM.NSELECT.ACTIVE.EN.3 / .4 (section 3.7 applies the table to this layer as well; the DRM lists no separate id) |
| `SRAM.SLVT.ACTIVE.EN.3` | Table 3.7.1 | mirror of SRAM.NSELECT.ACTIVE.EN.3 / .4 (section 3.7 applies the table to this layer as well; the DRM lists no separate id) |
| `SRAM.SLVT.ACTIVE.EN.4` | Table 3.7.1 | mirror of SRAM.NSELECT.ACTIVE.EN.3 / .4 (section 3.7 applies the table to this layer as well; the DRM lists no separate id) |
| `SRAM.LVT.ACTIVE.EN.3` | Table 3.7.1 | mirror of SRAM.NSELECT.ACTIVE.EN.3 / .4 (section 3.7 applies the table to this layer as well; the DRM lists no separate id) |
| `SRAM.LVT.ACTIVE.EN.4` | Table 3.7.1 | mirror of SRAM.NSELECT.ACTIVE.EN.3 / .4 (section 3.7 applies the table to this layer as well; the DRM lists no separate id) |
| `SRAM.SRAMVT.ACTIVE.EN.3` | Table 3.7.1 | mirror of SRAM.NSELECT.ACTIVE.EN.3 / .4 (section 3.7 applies the table to this layer as well; the DRM lists no separate id) |
| `SRAM.SRAMVT.ACTIVE.EN.4` | Table 3.7.1 | mirror of SRAM.NSELECT.ACTIVE.EN.3 / .4 (section 3.7 applies the table to this layer as well; the DRM lists no separate id) |
| `ACTIVE.S.2A` | Table 3.5.1 | 'same net' is conductor connectivity through transistor source/drain ACTIVE, SDT, LISD, LIG, GATE (not cut), V0, M1-M9 and V1-V9 only: ACTIVE is split at the GATE, the substrate and WELL are not modelled, and a shape that reaches no other conductor is a net of its own; horizontal spacing only (Table 3.5.2 note 2 calls the vertical check an error); the gap is measured between ACTIVE polygons, between the source/drain regions of ACTIVE a GATE crosses (tap ACTIVE is not a source/drain region); SRAMDRC is not excluded, as note 1 requires |
| `SDT.ACTIVE.AUX.2` | Table 3.8.1 | 'coincide' read as 'lies on and overlaps an ACTIVE horizontal edge', per Fig. 3.8.1(d), which accepts SDT overhanging ACTIVE horizontally |
| `LIG.LISD.S.6` | Table 3.10.1 | 'same net' is conductor connectivity through transistor source/drain ACTIVE, SDT, LISD, LIG, GATE (not cut), V0, M1-M9 and V1-V9 only: ACTIVE is split at the GATE, the substrate and WELL are not modelled, and a shape that reaches no other conductor is a net of its own; spacing is Euclidean, in any direction |
| `LIG.LISD.S.7` | Table 3.10.1 | 'same net' is conductor connectivity through transistor source/drain ACTIVE, SDT, LISD, LIG, GATE (not cut), V0, M1-M9 and V1-V9 only: ACTIVE is split at the GATE, the substrate and WELL are not modelled, and a shape that reaches no other conductor is a net of its own; corner-to-corner read as Euclidean spacing between edges whose projections onto each other overlap by less than one database unit |
| `LIG.SDT.S.8` | Table 3.10.1 | 'same net' is conductor connectivity through transistor source/drain ACTIVE, SDT, LISD, LIG, GATE (not cut), V0, M1-M9 and V1-V9 only: ACTIVE is split at the GATE, the substrate and WELL are not modelled, and a shape that reaches no other conductor is a net of its own; spacing is Euclidean, in any direction |
| `LIG.LISD.OV.1` | Table 3.10.3 | any LIG/LISD overlap is treated as 'connected together' |
| `SRAM.LISD.S.4` | Table 3.9.1 | both polygons must interact with SRAMDRC, as the DRM words it; a pair with only one of them in scope is covered by neither this rule nor `LISD.S.3` (which takes polygons lying completely outside SRAMDRC) |
| `SRAM.LIG.GATE.OV.2` | Table 3.10.3 | the DRM gives no direction; read as the horizontal overlap across the gate width, as Fig. 3.10.2(c) draws it, measured on the LIG/GATE intersection |
| `V0.W.1` | Table 3.11.1 | stated along the M1 length; checked in both directions (V0 is as wide as M1 across the track per V0.M1.AUX.3) |
| `M1.S.6` | Table 3.12.1 | corner-to-corner read as Euclidean spacing between edges whose projections onto each other overlap by less than one database unit |
| `M2.S.6` | Table 3.12.1 | corner-to-corner read as Euclidean spacing between edges whose projections onto each other overlap by less than one database unit |
| `M3.S.6` | Table 3.12.1 | corner-to-corner read as Euclidean spacing between edges whose projections onto each other overlap by less than one database unit |
| `V1.W.1` | Table 3.13.1 | stated along the M2 length; checked in both directions (the via is as wide as M2 across the track per V1.M2.AUX.2) |
| `V2.W.1` | Table 3.13.1 | stated along the M3 length; checked in both directions (the via is as wide as M3 across the track per V2.M3.AUX.2) |
| `V3.W.1` | Table 3.13.1 | stated along the M4 length; checked in both directions (the via is as wide as M4 across the track per V3.M4.AUX.2) |
| `V3.M3.EN.1` | Table 3.13.1 | stated by Table 3.13.1 note 2 |
| `M4.W.3` | Table 3.14.1 | even multiples are enumerated up to the W.2 maximum, measured per polygon across the track; wider shapes are reported by M4.W.2 only |
| `M4.AUX.1` | Table 3.14.2 | uses the DRM's default metal-grid offset of 0 nm (note 1); a layout built with a non-zero offset is not supported |
| `M4.AUX.2` | Table 3.14.2 | applied to rectangles exactly W.1 wide across the track; uses the DRM's default metal-grid offset of 0 nm (note 1); a layout built with a non-zero offset is not supported |
| `M5.W.3` | Table 3.14.1 | even multiples are enumerated up to the W.2 maximum, measured per polygon across the track; wider shapes are reported by M5.W.2 only |
| `M5.AUX.1` | Table 3.14.2 | uses the DRM's default metal-grid offset of 0 nm (note 1); a layout built with a non-zero offset is not supported |
| `M5.AUX.2` | Table 3.14.2 | applied to rectangles exactly W.1 wide across the track; uses the DRM's default metal-grid offset of 0 nm (note 1); a layout built with a non-zero offset is not supported |
| `M6.W.3` | Table 3.16.1 | even multiples are enumerated up to the W.2 maximum, measured per polygon across the track; wider shapes are reported by M6.W.2 only |
| `M6.AUX.1` | Table 3.16.2 | uses the DRM's default metal-grid offset of 0 nm (note 1); a layout built with a non-zero offset is not supported |
| `M6.AUX.2` | Table 3.16.2 | applied to rectangles exactly W.1 wide across the track; uses the DRM's default metal-grid offset of 0 nm (note 1); a layout built with a non-zero offset is not supported |
| `M7.W.3` | Table 3.16.1 | even multiples are enumerated up to the W.2 maximum, measured per polygon across the track; wider shapes are reported by M7.W.2 only |
| `M7.AUX.1` | Table 3.16.2 | uses the DRM's default metal-grid offset of 0 nm (note 1); a layout built with a non-zero offset is not supported |
| `M7.AUX.2` | Table 3.16.2 | applied to rectangles exactly W.1 wide across the track; uses the DRM's default metal-grid offset of 0 nm (note 1); a layout built with a non-zero offset is not supported |
| `V4.S.1` | Table 3.15.1 | checked between any two vias whatever their nets: the same-net (S.1) and different-net (V4.S.2) thresholds are equal, so different-net pairs are reported under S.1 |
| `V4.S.3` | Table 3.15.1 | corner-to-corner read as Euclidean spacing between edges whose projections onto each other overlap by less than one database unit |
| `V5.S.1` | Table 3.15.1 | checked between any two vias whatever their nets: the same-net (S.1) and different-net (V5.S.2) thresholds are equal, so different-net pairs are reported under S.1 |
| `V5.S.3` | Table 3.15.1 | corner-to-corner read as Euclidean spacing between edges whose projections onto each other overlap by less than one database unit |
| `V6.S.1` | Table 3.17.1 | checked between any two vias whatever their nets: the same-net (S.1) and different-net (V6.S.2) thresholds are equal, so different-net pairs are reported under S.1 |
| `V6.S.3` | Table 3.17.1 | corner-to-corner read as Euclidean spacing between edges whose projections onto each other overlap by less than one database unit |
| `V7.S.1` | Table 3.17.1 | checked between any two vias whatever their nets: the same-net (S.1) and different-net (V7.S.2) thresholds are equal, so different-net pairs are reported under S.1 |
| `V7.S.3` | Table 3.17.1 | corner-to-corner read as Euclidean spacing between edges whose projections onto each other overlap by less than one database unit |
| `V4.W.1` | Table 3.15.1 | checked on the via's bounding box |
| `V5.W.1` | Table 3.15.1 | checked on the via's bounding box |
| `V6.W.1` | Table 3.17.1 | the DRM says 'along the length of M5'; read as M7, the metal V6 lands on (V6.M7.AUX.2); checked on the via's bounding box |
| `V4.M4.EN.1` | Table 3.15.1 | the DRM says 'on two opposite sides'; read like 'at least two opposite sides' (Fig. 3.15.1(b)): either opposite pair may meet the minimum |
| `V5.M5.EN.1` | Table 3.15.1 | the DRM says 'on two opposite sides'; read like 'at least two opposite sides' (Fig. 3.15.1(b)): either opposite pair may meet the minimum |
| `V6.M7.EN.2` | Table 3.17.1 | the DRM says 'on two opposite sides'; read like 'at least two opposite sides' (Fig. 3.15.1(b)): either opposite pair may meet the minimum |
| `V7.M8.EN.2` | Table 3.17.1 | the DRM says 'on two opposite sides'; read like 'at least two opposite sides' (Fig. 3.15.1(b)): either opposite pair may meet the minimum |
| `M8.W.2` | Table 3.18.1 | a shape's length is the longer side of its bounding box |
| `M8.W.3` | Table 3.18.1 | a shape's length is the longer side of its bounding box |
| `M8.W.4` | Table 3.18.1 | a shape's length is the longer side of its bounding box |
| `M8.W.5` | Table 3.18.1 | the DRM prints the operator of this maximum as '>='; read as '<=' |
| `M8.L.1` | Table 3.18.2 | feature length read as polygon edge length (no definition in the DRM) |
| `M9.W.2` | Table 3.18.1 | a shape's length is the longer side of its bounding box |
| `M9.W.3` | Table 3.18.1 | a shape's length is the longer side of its bounding box |
| `M9.W.4` | Table 3.18.1 | a shape's length is the longer side of its bounding box |
| `M9.W.5` | Table 3.18.1 | the DRM prints the operator of this maximum as '>='; read as '<=' |
| `M9.L.1` | Table 3.18.2 | feature length read as polygon edge length (no definition in the DRM) |
| `V8.S.2` | Table 3.19.1 | corner-to-corner read as Euclidean spacing between edges whose projections onto each other overlap by less than one database unit |
| `V9.S.2` | Table 3.19.1 | corner-to-corner read as Euclidean spacing between edges whose projections onto each other overlap by less than one database unit |

Related notes:

- **Exact widths.** `FIN.W.1` (== 7 nm) and `GATE.W.1` (== 20 nm) are
  checked on each shape's bounding box, so any other height or width fails.
  Bent shapes are reported by `FIN.AUX.1` / `GATE.AUX.1`.
- **Fin and gate grids vs. the manufacturing grid.** The `--engine klayout`
  path does no manufacturing-grid (`OFFGRID`) check of its own; that group
  belongs to the curated engine (`tests/test_drc_offgrid.py`). Fin and gate
  placement is checked only through the pitch rules above, relative to
  neighbouring shapes, not against an absolute grid origin.
- **Multi-patterning.** FIN (SAQP) and GATE (SADP) are multi-patterned
  (Table 2.1.1), but their tables state no same-mask/different-mask spacing,
  so they need no colouring. M1-M3 and V0-V3 are single-exposure EUV (Table
  2.3.1). M4-M7 (SADP) and V4-V7 (LELE) are multi-patterned, but the DRM
  tables do not split any threshold by mask either: `M4.S.1` / `M4.S.2`
  (and their M5-M7 counterparts) hold "regardless of the edge lengths and
  mask colors", and the V4-V7 spacings are stated per net, not per mask. So
  no rule here is approximated for want of colouring; what M4-M7 do need is
  routing-track assignment (W.4, S.3-S.5), listed under "Not implemented".
- **Routing direction and grid (M4-M7).** The DRM fixes the routing
  direction per layer (M4 and M6 horizontal, M5 and M7 vertical; sections
  3.14 and 3.16), so "vertical" / "horizontal" widths and spacings are
  checked as stated, swapped for M5 / M7. `AUX.1` (edges on the 24 / 32 nm
  grid) and `AUX.2` (minimum-width shapes on the 2N x W.1 tracks) use the
  DRM's default grid offset of 0 nm (note 1); a layout built with a
  non-zero offset is not supported. Because every edge across the track
  sits on that grid, a width or spacing one dbu below its minimum also
  trips `AUX.1`; the fixtures expect both ids for those cases.
- **M8-M9 wide-metal spacing.** `M8.S.4`-`M8.S.8` (and M9) condition the
  spacing on "one of the edges" being 60-80, 80-120, ... 1000+ nm. Read as
  edge lengths, `M8.S.5`-`M8.S.8` would override `M8.S.1` (two edges >= 80
  nm need 40 nm) for every edge it covers, and `M8.S.4` (60 nm for a 60-80
  nm edge) would override `M8.S.2` (43 nm) and `M8.S.3` (46 nm) for every
  such edge. Fig. 3.18.1 labels S.1-S.8 by W1 / W2 width ranges, but even as
  width classes `M8.S.5` (80-120 nm wide needs 80 nm) contradicts `M8.S.1`
  (two shapes of 80 nm or more need 40 nm), so the DRM supports no
  consistent reading; they are not checked (#3156).
- **V3 width across M4.** Section 3.14 specifies horizontal M4 routing.
  `V3.M4.AUX.2` checks that both horizontal edges of an overlapping V3 lie
  on the local M4 boundary along their entire length. `V3.AUX.1` covers
  cuts that miss M4 or only touch its edge.
- **Via enclosure.** `V2.M2.EN.1`, `V3.M3.EN.1`, `V3.M4.EN.2` and the
  V4-V9 enclosure rules ("on (at least) two opposite sides") flag a via only
  when its enclosure is short on the left/right pair *and* on the top/bottom
  pair, so they need no routing direction; a coincident edge is a 0 nm
  enclosure. For `V1.M1.EN.1`, either the horizontal or vertical pair must
  clear 5 nm at one end and 2 nm at the other. Both ends at 4 nm fail.
  `V0.M1.EN.1`, `V1.M2.EN.2` and `V2.M3.EN.2` are the upper-metal end caps
  ("(5 & 5) | (5 & 0)"): see "Upper-metal end caps" below.
- **Shipped-cell BEOL.** The pinned standard cells draw M1, V1 and M2 (and
  V0), so the M1/M2/V1 rules run against them; they are clean under every
  BEOL rule here. They draw nothing on M3-M9 or V2-V9, so those rules are
  exercised by the generated fixtures only.

### Density

**The pinned DRM states no density rule, so the deck checks no density.**
Reviewed source: ASAP7 PDK Design Rule Manual, PDK Release 1p7,
`asap7_drm_201207a.pdf` as shipped by lambdapdk v0.2.17 (79 PDF pages,
SHA-256 `0091ea9ecc54f1331428821e1a7356ec4a7a13d49c2924a60305c11587c478e9`),
reviewed for #2811:

- Table 1.2.1 (rule types, p. 9) lists `A`, `EN`, `EX`, `GEOMETRY`, `L`,
  `LUP`, `OV`, `R`, `S`, `SRAM`, `W` and `AUX`. There is no density type.
- Chapter 3 has sections 3.1 (Geometry Check) to 3.19 (V8-V9), one per layer
  group. None of them has a density section, and no table gives a minimum or
  maximum layer density, a density window or step, or a fill requirement.
  The DRM never uses the words "density" or "fill" for a rule.
- Outside the DRM, lambdapdk v0.2.17 carries density numbers only in router
  and flow setup files, and the deck does not take rules from them. The APR
  tech LEF (`base/apr/asap7_tech.lef`) gives `MINIMUMDENSITY` /
  `MAXIMUMDENSITY` on two layers only: `M5` (15 % / 90 %, 20 um window,
  10 um step) and `Pad` (20 % / 80 %, 100 um window, 50 um step). It gives
  none for M1-M4 or M6-M9. The DRM has no matching rule, the deck does not
  read PAD (`V9.PAD.EN.2` above), and a limit on M5 alone does not describe
  the metal stack, so these LEF numbers are not used as DRM rules. The
  density values in lambdapdk's Python setup are a yield defect density and
  an OpenROAD placement-utilisation target, not layout density rules.
  `asap7.lyp` and `asap7.lyt` have no density rule.

No threshold is taken from shipped-cell geometry, the tech LEF or another
PDK, and no `*.DEN.*` id is declared, so `--expect-rule-categories` does not
change. If a later DRM revision adds density rules, they need a pin bump and
their own fixtures. `asap7_rules.DENSITY_DISPOSITION` records this decision
in code.

### Integer-multiple vertical widths (`ACTIVE.W.2`, `SDT.W.3`)

DRM Tables 3.5.1 and 3.8.1 (Figs. 3.5.1 and 3.8.1: `= N x ACTIVE.W.1` /
`N x SDT.W.2`, `N` a positive integer) require the *vertical* width increment
of ACTIVE, and of SDT outside SRAMDRC, to be a whole multiple of 27 nm. This is
checked exactly, not approximated, and is not a bounding-box test: each merged
rectilinear polygon is cut at every x where one of its vertices (hull or
hole) lies, the cross-section inside each strip is a stack of rectangles, and
each rectangle's height is that polygon's local vertical width there. Any
height that is not a whole multiple of 27 nm, compared in integer database
units (0.25 nm), is reported, so a stepped polygon is judged step by step and
abutting boxes are judged as the one merged polygon they form. Horizontal
widths are not constrained, SDT interacting with SRAMDRC is excluded as the
DRM says (ACTIVE.W.2 has no SRAM qualifier), and non-rectilinear shapes are
left to `GEOMETRY.NONORTHOGONAL`. The shipped-cell regression below needed no
new deviation.

### Net-aware spacing (`ACTIVE.S.2A`, `LIG.LISD.S.6`, `LIG.LISD.S.7`, `LIG.SDT.S.8`)

These four rules (DRM Tables 3.5.1 and 3.10.1, Figs. 3.5.2 and 3.10.1) apply
only to shapes "not on the same net" / "on different nets". The deck builds
the minimum conductor model they need with KLayout's connectivity engine and
nothing more (no LVS, no devices): two shapes are one net when a chain of
overlapping or touching conductors joins them.

| Conductor | Joined to |
| --- | --- |
| source/drain ACTIVE (ACTIVE the GATE crosses, minus the GATE) | SDT |
| SDT | source/drain ACTIVE, LISD |
| LISD | SDT, LIG, V0 |
| LIG | LISD, GATE (not cut by GCUT), V0 |
| V0 | LISD, LIG, M1 |
| M1-M9 and V1-V9 | the stack, metal to via to metal |

What is deliberately *not* a connection: a GATE and the ACTIVE it crosses
(the channel never joins the regions on either side of it, so an ACTIVE
polygon is cut at each GATE before it is given a net); a metal that overlaps
LISD, LIG or a via without a via between them; LIG over ACTIVE; the substrate
and WELL. A shape that reaches no other conductor is a net of its own, so it
is "different" from every neighbour. Tap ACTIVE (no GATE crosses it) is not a
source/drain region and is not part of `ACTIVE.S.2A`. The model reaches all
the way up (M9 / V9) so that a remote connection is never missed: a pair
joined only on M5 is still one net.

- **`ACTIVE.S.2A`** (92 nm, horizontal) is measured between the facing
  vertical edges of two source/drain regions of different nets, like
  `ACTIVE.S.2B`'s ACTIVE spacing, and kept only where no ACTIVE lies between
  the two edges. That keeps the pair of regions either side of one gate (one
  transistor, 20 nm apart inside one ACTIVE) out, and keeps Fig. 3.5.2(b)
  (two lobes of one ACTIVE polygon either side of a notch, split by gates)
  in. Table 3.5.2 note 2 says the foundry deck also checks vertical spacing
  by mistake and that such violations may be waived; only horizontal spacing
  is checked here. Note 1 (SRAMDRC) is not excluded: the rule applies there
  too.
- **`LIG.LISD.S.6`** and **`LIG.SDT.S.8`** (14 nm) are Euclidean spacing in
  any direction between a LIG polygon and a LISD (SDT) polygon of a different
  net. SDT lies inside its LISD in a conforming layout (`SDT.LISD.AUX.4`), so
  the SDT rule is only distinguishable from the LISD one where SDT sticks out
  of its LISD; the fixtures draw exactly that (and report
  `SDT.LISD.AUX.4` with it).
- **`LIG.LISD.S.7`** (15 nm) is the corner-to-corner case, read like
  `M1.S.6`: Euclidean spacing between edges whose projections onto each other
  overlap by less than one database unit. The fixtures use a 9 x 12 nm
  offset (exactly 15 nm) and one dbu inside it (14.8 nm, which `LIG.LISD.S.6`
  does not see).

The generated fixtures (`tests/helpers/asap7_drc_fixtures.py::_net_cases`)
draw each pair twice, identical locally: once with nothing joining the two
shapes and once with a chain that does, either a V0 / M1 / V0 bar or a V0 /
M1 / V1 / M2 route whose two ends are on opposite sides of the pair. They
also check a bridge missing one via, a metal overlapping both shapes with no
via, a bridge to the wrong source/drain region of a transistor (the GATE
does not join them), the threshold and one dbu inside it, a corner pair at
and below the 15 nm / 14 nm distances, and facing edges that overlap by one
dbu. The shipped-cell regression needed no new deviation.

### Upper-metal end caps (`V0.M1.EN.1`, `V1.M2.EN.2`, `V2.M3.EN.2`)

DRM Table 3.11.1 states `V0.M1.EN.1` as "Minimum enclosure of V0 by M1 on
two opposite sides >= (5 & 5) | (5 & 0) nm". Table 3.13.1 states
`V1.M2.EN.2` in the same words for V1 by M2, and section 3.13 applies it to
V2 by M3 (`V2.M3.EN.2`). The deck reads it as it reads `V1.M1.EN.1` ("5 &
2"): `a & b` pairs a lower bound with a side, and the operator is `>=` for
every bound. Of two opposite sides, one must be enclosed by at least 5 nm
and its opposite by at least 5 nm (the `5 & 5` case) or by at least 0 nm
(the `5 & 0` case). Either pair of sides (left / right or top / bottom)
and either order qualifies, so no routing direction is needed.

- **An opposite end strictly between 0 and 5 nm is legal**: it meets the
  `5 & 0` bound. The DRM draws only the ends of that range. Fig. 3.11.1(b)
  and Fig. 3.13.1(b) each show two vias that are flush with the metal at
  one end and enclosed at the other, both labelled with the rule, and
  take the corner-to-corner distance between their flush ends as
  `V0.S.3` / `V1.S.3` ("both without a 5 nm end-cap"): a 5 nm end cap is a
  property of one end of one via.
- **A side is a 5 nm end only along its whole length.** The check reads
  the via edges facing the metal, split where the metal boundary steps. A
  side that is 5 nm past the via over part of its length and 2 nm over the
  rest is not a 5 nm end, and two such fragments on one side cannot stand
  in for opposite sides.
- **The 0 nm bound means covered.** KLayout's `enclosing` check reports
  only via edges that the metal covers, so the deck also takes the via
  edges that are neither inside the metal nor on its boundary; any such
  edge fails the rule. A via that sticks out of its metal is reported
  here and, for V1 and V2, by `V1.AUX.1` / `V2.AUX.1`. A via with no metal
  above it at all is left to the `AUX.1` rules.

The fixtures (`tests/helpers/asap7_drc_enclosure_fixtures.py`) put the via
under a 26 nm bar that is 4 nm past it across and runs `e0` / `e1` nm past
its two ends. They pass `5 & 5` and `5 & 0` with the bar horizontal and
vertical, `0 & 5`, and the intermediate `5 & 2.5`, `5 & 4.75` and `4.75 &
5`. They fail a required end one database unit short (`4.75 & 0` with the
bar horizontal and vertical, `0 & 4.75`, `4.75 & 4.75` horizontal and
vertical), a bar 4 nm past the via on all four sides, a side that is 5 nm
over part of its length and 2 nm over the rest, and a via one database unit
out of the end of its metal (horizontal and vertical).

The pinned shipped cells pass in all three libraries, and every via end
in them is either flush or at least 5 nm; none lies between, so the cells
confirm the flush case and leave the intermediate reading to the table's
`>=`. Measured on each of the 212 cells of a library on its own (the counts
are the same in R, L and SL): of 8,576 V0, 165 meet the rule only as `5 &
0`, with one end flush on left / right (150) or top / bottom (15), and the
others have a pair with both ends at least 5 nm (7,369 on left / right,
1,042 on top / bottom); of 389 V1, 25 meet it only as `5 & 0` and 364 have
both left and right ends at least 5 nm. The shipped-cell regression
needed no new deviation.

**Runtime.** `V1.M1.EN.1` and these three end-cap rules are the costliest in
the deck on a large flat routed block: together 132 s of 175 s in a flat run
on a 1.05-million-shape slice. A hierarchical run evaluates them flat too.
Size `--timeout-s` accordingly; see the
[runtime profile](../design/asap7-drc-runtime-profile.md) (issue #12297).

### Not implemented

DRM rules in Tables 3.1-3.19 that the deck does not check yet. The same ids
are reported, sorted, in `coverage.unmodeled_rules` of a `--engine klayout`
run with this deck. Rows group
ids that share a table, reason and tracking issue. Section 3.13 extends the
V1 rules to V2 and V3 (and note 2 adds `V3.M3.EN.1`); sections 3.14-3.19 do
the same for M5, V5, M7, V7, M9 and V9, whose V9 enclosure is by PAD (mask 96,
read by number: the pinned asap7.lyp has no PAD entry).
Nothing in Tables 3.14-3.19 is left out for want of mask colouring.

| Rule ids | DRM table | Reason | Tracked by |
| --- | --- | --- | --- |
| `GATE.AUX.2` | Table 3.4.1 | no distance bound, but a topological condition (a GATE column split into separate polygons, Fig. 3.4.2(a)); the DRM does not say how far two GATE polygons may overlap sideways to share a column, so the predicate needs that reading ratified before it is enforced | #2812 |
| `ACTIVE.AUX.3` | Table 3.5.2 | no distance bound, but a topological condition (a slot cut into a vertical ACTIVE edge, Fig. 3.5.4(b)); the DRM defines neither 'notch' nor its size, so the predicate needs that reading ratified before it is enforced | #2812 |
| `ACTIVE.LUP.1` | Table 3.5.2 | DRM-confirmed 30 um maximum, but the DRM defines no tap layer, distance metric or connectivity test; no sound predicate yet (evidence: [ACTIVE.LUP.1 evidence](#activelup1-evidence)) | #2812 |
| `V0.S.1` | Table 3.11.1 | The deck lacks routing direction and track assignment to distinguish same-track from parallel-track pairs. Shifted cuts in Fig. 1.2.6(c) need 27 nm. For strictly nested projections, the choice between 18 and 27 nm is unverified. | #3147 |
| `V0.S.2`, `V0.S.3`, `V0.S.4` | Table 3.11.1 | At T-shaped M1 landings a 25 nm corner gap can face two flush ends on one axis and two 5 nm caps on the other. The 30 and 23 nm bounds give different results. | #3147 |
| `V0.LISD.EN.2`, `V0.LISD.EN.3` | Table 3.11.2 | '== 3 nm on at least two opposite sides' is expressible without a routing direction, but the literal '==' contradicts the pinned shipped cells (100 V0 in 57 of 212 RVT cells are enclosed by LISD by more than 3 nm on every opposite pair, e.g. 4 / 2 nm across and 27 / 36 nm along); the cells satisfy only the 'at least 3 nm' reading, so the exact check is not shipped | #3147 |
| `V0.LIG.EN.4` | Table 3.11.2 | V0 encloses LIG by at least 1 nm on opposite sides. Each pinned RVT, LVT and SLVT library has 1,413 selected V0 wholly inside LIG. Figure 3.11.2(a) shows V0 protruding beyond LIG. Of the 6,312 selected cuts per library, 4,899 protrude by exactly 1 nm on both sides. The 1,413 fully covered cuts occupy 208 of 212 cell masters and have no LISD overlap. They include 18 nm square V0 centered in 22 nm square LIG. The rule needs clarification for V0 wholly inside LIG. | #3147 |
| `V0.LIG.AUX.2` | Table 3.11.2 | V0 edges parallel to the LIG length must clear LIG. In each pinned library, 4,899 selected cuts touch horizontal LIG only on their vertical V0 edges. A square LIG has no unique length axis. Rotating the square-LIG fixture by 90° preserves the 360 nm² overlap and exchanges which pair of V0 edges touches LIG. | #3147 |
| `V0.M1.AUX.3` | Table 3.11.2 | a 24 × 18 nm via in a 24 nm square fits only one assumed track direction. 5,395 V0 cut sites in each pinned library fit horizontal M1 and would fail a vertical-only width check. | #3147 |
| `V1.S.1` | Table 3.13.1 | The deck lacks routing direction and track assignment to distinguish same-track from parallel-track pairs. Shifted cuts in Fig. 1.2.6(c) need 27 nm. For strictly nested projections, the choice between 18 and 27 nm is unverified. | #3147 |
| `V1.S.2`, `V1.S.3`, `V1.S.4` | Table 3.13.1 | In the pinned routed slice every close pair passes with the sole axis that carries a full 5 nm strip on at least one end of each cut, but each fixed-axis reading flags one family whole: 2,357 of 2,357 V1 pairs on the vertical ends and 1,104 of 1,104 V2 pairs on the horizontal ends, and each pinned library's six close V1 pairs behave the same. The DRM fixes no M2 or M3 routing direction and Fig. 3.13.1 shows straight landings only, so a junction's two candidate facing ends have no ratified choice | #3147 |
| `V1.M2.AUX.2` | Table 3.13.1 | a 24 × 18 nm via in a 24 nm square fits only one assumed track direction. All 389 V1 cut sites in each pinned library span horizontal rectangular M2. This sample supplies no direction for square M2 landings. | #3147 |
| `V2.S.1` | Table 3.13.1 | The deck lacks routing direction and track assignment to distinguish same-track from parallel-track pairs. Shifted cuts in Fig. 1.2.6(c) need 27 nm. For strictly nested projections, the choice between 18 and 27 nm is unverified. | #3147 |
| `V2.S.2`, `V2.S.3`, `V2.S.4` | Table 3.13.1 | In the pinned routed slice every close pair passes with the sole axis that carries a full 5 nm strip on at least one end of each cut, but each fixed-axis reading flags one family whole: 2,357 of 2,357 V1 pairs on the vertical ends and 1,104 of 1,104 V2 pairs on the horizontal ends, and each pinned library's six close V1 pairs behave the same. The DRM fixes no M2 or M3 routing direction and Fig. 3.13.1 shows straight landings only, so a junction's two candidate facing ends have no ratified choice | #3147 |
| `V2.M3.AUX.2` | Table 3.13.1 | a 24 × 18 nm via in a 24 nm square fits only one assumed track direction. The three pinned libraries contain no V2 cut sites to constrain the interpretation on M3. | #3147 |
| `V3.S.1` | Table 3.13.1 | The deck lacks routing direction and track assignment to distinguish same-track from parallel-track pairs. Shifted cuts in Fig. 1.2.6(c) need 27 nm. For strictly nested projections, the choice between 18 and 27 nm is unverified. | #3147 |
| `V3.S.2`, `V3.S.3`, `V3.S.4` | Table 3.13.1 | The pinned routed slice holds no V3 pair closer than 59.09 nm, and every one of its 4,347 cuts carries the 11 nm M4 strip V3.M4.EN.2 demands on both horizontal ends, so geometry that satisfies EN.2 and the exact width V3.M4.AUX.2 always presents two capped horizontal facing ends and only the 23 nm bound can apply: each 27/30 nm case coincides with an EN.2 violation, and an arm across the track breaks AUX.2, so no available geometry exercises the choice the table leaves open | #3147 |
| `M4.W.4` | Table 3.14.1 | 'spans an even number of minimum-width tracks' is, for the AUX.1 grid the deck enforces, the same condition as W.3's even multiple of the minimum width, which the deck already reports; a separate check would add no violations at the default 0 nm offset | #3155 |
| `M4.S.3`, `M4.S.4`, `M4.S.5` | Table 3.14.1 | defined against the routing tracks (adjacent tracks, parallel run length); the deck has no per-shape track assignment, and the DRM leaves 'adjacent' and the track pitch undefined (Fig. 3.14.2 shows only min-width tracks at 2 x W.1 pitch), so any reading would be a guess | #3155 |
| `M4.AUX.4` | Table 3.14.2 | 'wide' is not defined, and with the default 0 nm offset every multiple of the AUX.1 grid is a track edge, so the rule has no checkable reading | #3155 |
| `M5.W.4` | Table 3.14.1 | 'spans an even number of minimum-width tracks' is, for the AUX.1 grid the deck enforces, the same condition as W.3's even multiple of the minimum width, which the deck already reports; a separate check would add no violations at the default 0 nm offset | #3155 |
| `M5.S.3`, `M5.S.4`, `M5.S.5` | Table 3.14.1 | defined against the routing tracks (adjacent tracks, parallel run length); the deck has no per-shape track assignment, and the DRM leaves 'adjacent' and the track pitch undefined (Fig. 3.14.2 shows only min-width tracks at 2 x W.1 pitch), so any reading would be a guess | #3155 |
| `M5.AUX.4` | Table 3.14.2 | 'wide' is not defined, and with the default 0 nm offset every multiple of the AUX.1 grid is a track edge, so the rule has no checkable reading | #3155 |
| `M6.W.4` | Table 3.16.1 | 'spans an even number of minimum-width tracks' is, for the AUX.1 grid the deck enforces, the same condition as W.3's even multiple of the minimum width, which the deck already reports; a separate check would add no violations at the default 0 nm offset | #3155 |
| `M6.S.3`, `M6.S.4`, `M6.S.5` | Table 3.16.1 | defined against the routing tracks (adjacent tracks, parallel run length); the deck has no per-shape track assignment, and the DRM leaves 'adjacent' and the track pitch undefined (Fig. 3.14.2 shows only min-width tracks at 2 x W.1 pitch), so any reading would be a guess | #3155 |
| `M6.AUX.4` | Table 3.16.2 | 'wide' is not defined, and with the default 0 nm offset every multiple of the AUX.1 grid is a track edge, so the rule has no checkable reading | #3155 |
| `M7.W.4` | Table 3.16.1 | 'spans an even number of minimum-width tracks' is, for the AUX.1 grid the deck enforces, the same condition as W.3's even multiple of the minimum width, which the deck already reports; a separate check would add no violations at the default 0 nm offset | #3155 |
| `M7.S.3`, `M7.S.4`, `M7.S.5` | Table 3.16.1 | defined against the routing tracks (adjacent tracks, parallel run length); the deck has no per-shape track assignment, and the DRM leaves 'adjacent' and the track pitch undefined (Fig. 3.14.2 shows only min-width tracks at 2 x W.1 pitch), so any reading would be a guess | #3155 |
| `M7.AUX.4` | Table 3.16.2 | 'wide' is not defined, and with the default 0 nm offset every multiple of the AUX.1 grid is a track edge, so the rule has no checkable reading | #3155 |
| `V4.S.2`, `V5.S.2` | Table 3.15.1 | needs net connectivity to tell different-net pairs from same-net ones; the threshold equals S.1's, and the deck's net-independent S.1 check reports these pairs | #3155 |
| `V6.S.2`, `V7.S.2` | Table 3.17.1 | needs net connectivity to tell different-net pairs from same-net ones; the threshold equals S.1's, and the deck's net-independent S.1 check reports these pairs | #3155 |
| `V7.W.1`, `V7.M8.AUX.2` | Table 3.17.1 | stated along / across the M8 length, but the DRM gives no M8 routing direction (Table 3.18.1 is direction-free) | #3155 |
| `M8.S.4` | Table 3.18.1 | read literally (edge length) it overrides M8.S.2-S.3: an edge of 60-80 nm would need 60 nm, so S.2's 43 nm and S.3's 46 nm could never apply to it; the intended width-class reading is not stated | #3156 |
| `M8.S.5`, `M8.S.6`, `M8.S.7`, `M8.S.8` | Table 3.18.2 | read literally (edge length) they override M8.S.1-S.3: every edge of 80 nm or more would need 80-1000 nm, so S.1's 40 nm could never apply; the intended width-class reading is not stated | #3156 |
| `M9.S.4` | Table 3.18.1 | read literally (edge length) it overrides M8.S.2-S.3: an edge of 60-80 nm would need 60 nm, so S.2's 43 nm and S.3's 46 nm could never apply to it; the intended width-class reading is not stated | #3156 |
| `M9.S.5`, `M9.S.6`, `M9.S.7`, `M9.S.8` | Table 3.18.2 | read literally (edge length) they override M8.S.1-S.3: every edge of 80 nm or more would need 80-1000 nm, so S.1's 40 nm could never apply; the intended width-class reading is not stated | #3156 |

### V0–V3 spacing on parallel tracks

Tables 3.11.1 and 3.13.1 require 18 nm on the same upper-metal track. On
parallel tracks they require 18 nm for fully or partially aligned cuts and
27 nm for unaligned cuts. Section 1.2.2, note 10 defines those terms by
Figure 1.2.6. The following straight-track controls use the along-track
interval `[0, 18]` nm for the first cut. [ASAP7 DRM, pp. 5, 8, 42 and 49](https://github.com/The-OpenROAD-Project/asap7_pdk_r1p7/blob/58d72c9d291e186a77468586ab0c43d8a21eda6a/docs/asap7_drm_201207a.pdf)

| Second cut (nm) | Alignment in Figure 1.2.6 | Required clearance |
| --- | --- | --- |
| `[0, 18]` | Both ends coincide, as in (a) | 18 nm |
| `[0, 24]` | One end coincides, as in (b) | 18 nm |
| `[5, 23]` | The projections overlap by 13 nm and both ends are shifted, as in (c) | 27 nm |
| `[−2, 22]` | The shorter projection fits strictly inside the longer one. Neither end coincides. | 27 nm if a corresponding end must coincide, 18 nm if covering the shorter projection suffices |

The gdscheck V1 deck assigns 18 nm to cuts on neighboring tracks whenever their
projections overlap. The shifted control follows Figure 1.2.6(c), which shows
that overlapping cuts with both ends shifted can be unaligned. [gdscheck V1 deck](https://github.com/aesc-silicon/gdscheck/blob/4468a66b2bb5a26c65cccaacc9f889a2ac451992/pdks/asap7/decks/v1.yml#L13-L29)

The endpoint and containment readings agree on all five examples in Figure 1.2.6.
They disagree at 22 nm clearance on straight M1–M3 wires in either orientation,
and at 24 nm clearance on horizontal, 24 nm wide M4 wires at 48 nm pitch.
The public DAC26 KLayout deck reports 0, 1 and 0 S.1 markers at clearances
of 18, 22 and 27 nm for the fully aligned, shifted and strictly nested controls
on vertical M2 and horizontal M3. The ASU Calibre reference result for the
strictly nested pair is unknown. [DAC26 KLayout deck](https://github.com/ASU-VDA-Lab/DAC26_DRC_Benchmark/blob/4b150766a049238ed4ac512914a71b6008df436f/testcase/asap7/asap7.lydrc#L695-L720) · [ASU Calibre deck distribution](https://asap.asu.edu/download)

Counting distinct rectangular cut sites before track assignment, the routed
UCIe slice has 15,481 V0, 93,410 V1, 1,508 V2 and zero V3 pairs at Euclidean
edge distance ≤27 nm. Each pinned RVT, LVT and SLVT library has 1,737 V0,
seven V1 and zero V2 or V3 pairs across its 212 individual masters. No pair
in either corpus has strictly nested projections on either axis and a
clearance from 18 nm inclusive to 27 nm exclusive on the other axis.

### V0 corner spacing at M1 ends

Table 3.11.1 and Figure 3.11.1(b,c) use the M1 end that faces the other
V0. Two facing 5 nm caps require 23 nm of corner spacing, one requires
27 nm and two flush ends require 30 nm. For example, two 18 nm square cuts
separated diagonally by 15 nm on x and 20 nm on y have 25 nm of corner
spacing. With two straight M1 landings the pair passes only when both
facing ends have caps, even if each far end has 5 nm of metal.

At a T junction, both arms can enclose a cut. The junction control has corner
offsets of 20 nm on x and 15 nm on y. Each 18 nm wide
horizontal arm ends flush toward the other cut, and each 18 nm wide vertical
arm extends 5 nm in that direction. A common LISD landing supplies both cuts.
Both orientations pass all 272 enabled categories, including `V0.M1.EN.1`. Section 1.2.1 defines an end-cap by the upper
metal enclosure. Figure 3.11.1 illustrates straight landings. Neither
identifies which arm supplies the facing end in this junction. Classifying
an entire via by the presence of any cap also loses the flush facing ends
from Figure 3.11.1(c).

Each pinned RVT, LVT and SLVT library contains 8,576 unique V0 sites in
212 masters. Per library, 29 pairs have strictly disjoint x and y projections
and diagonal spacing below 30 nm. Measuring a full 5 nm strip on all four
sides gives exactly one candidate axis per cut in these pairs. Using each
cut's own axis, all 29 clear their applicable bound. Assuming horizontal
for every cut instead flags one pair. Assuming vertical flags 28. The
shipped examples establish the result when each cut supplies one candidate
axis. The two-axis junction remains unresolved.

### Topology gaps: `GATE.AUX.2` and `ACTIVE.AUX.3`

Both rules are auxiliary rules with no numeric value, which is why they were
first filed as having "no distance bound". Reading the pinned DRM (Table
3.4.1 with notes 2-3 and Fig. 3.4.2(a)/(d); Table 3.5.2 and Fig. 3.5.4(b))
and running the deck on generated drawings shows each is a topological
condition, not an unbounded distance. **Both stay declared gaps** and the
deck's rule categories are unchanged; this section records the evidence and
the predicate a separately reviewed implementation would start from.
`tests/test_drc_asap7_deck.py::test_topology_gap_probes_stay_silent` pins the
measurements below.

**`GATE.AUX.2`** -- "GATE may not be discontinuous along the vertical axis".
Fig. 3.4.2(a) marks two same-column GATE polygons separated by empty space
illegal; Fig. 3.4.2(d) and note 2 say a cut is drawn as one GATE polygon with
GCUT over it. Measured: stacked 20 nm GATE polygons in one column with a gap
of 1, 20, 50, 100, 500 and 2000 nm trip no existing rule, and neither does the
same pair with GCUT drawn over the gap (note 2 still forbids that drawing).
Abutting polygons merge into one and are legal.

Candidate predicate, checked in a scratch deck against the same drawings: on
the merged GATE region, shrink each polygon 1 nm sideways, extend it vertically
across the layout height, and report a column holding two or more GATE
polygons. It reports every gap above, reports the GCUT-over-gap pair, and does
not report the abutting pair, the single cut GATE or a neighbouring column. It
reports nothing on any of the 212 cells of each pinned library (zero
vertically stacked GATE pairs, measured with the Python API). What is
**not** decided by the DRM: a polygon offset sideways by less than its own
width still shares part of a column, so whether that is "the same column" is
a reading to ratify (`GATE.W.1` and `GATE.S.1` already flag such offsets).

**`ACTIVE.AUX.3`** -- "A notch in ACTIVE along vertical axis is not allowed".
Fig. 3.5.4(b) draws the illegal notch as a rectangular slot cut into a
vertical ACTIVE edge, so the slot opens sideways and its end wall is a
vertical edge. The text alone is ambiguous about orientation, and the
pinned cells settle it: of the 212 cells per library, 33 ACTIVE polygons
(identical in all three libraries) have a slot whose end wall is a
*horizontal* edge (a notch cut into a horizontal edge), while none has a
slot whose end wall is a vertical edge. Reading the rule as forbidding the
horizontal-edge slot would make shipped DRM-clean cells fail it.
Measured on generated drawings: a slot cut into a vertical edge of a 100 x 162
nm ACTIVE (20 nm deep, 54 nm up from the bottom) trips `ACTIVE.S.1` when it is
26 nm tall or less, and `ACTIVE.W.2` for every height except 27 nm (the strip
left above the slot is then not a multiple of 27 nm, so that rule reports the
strip, not the notch); a 27 nm slot trips nothing at all. A 30 nm slot trips
only `ACTIVE.W.2` at depths of 5, 20 and 60 nm. L- and vertical-finger
U-shapes whose steps are multiples of 27 nm trip nothing.

Candidate predicate: a merged ACTIVE polygon with two consecutive reflex
corners joined by a vertical edge. On the generated drawings it flags exactly
the slots cut into a vertical edge, including those `ACTIVE.S.1` already
reports, and not the L, T or vertical-finger U shapes. **Not decided by the
DRM:** how deep or wide a slot must be to count as a "notch" rather than the
gap between two horizontal fingers. The predicate above flags any size, so a
wide C-shaped ACTIVE would be reported; whether that is intended needs
ratifying.

**Follow-up acceptance criteria for an implementation** (not done here): add
`GATE.AUX.2` and `ACTIVE.AUX.3` to the deck and `RULES`, with a failing and a
boundary-passing fixture each, covering the cases above; keep the 212-cell
shipped-library regression clean without extending
`SHIPPED_CELL_DEVIATIONS`; update `--expect-rule-categories` and the counts
in this document in the same change.

### ACTIVE.LUP.1 evidence

`ACTIVE.LUP.1` stays in the not-implemented list; this section records why,
from the pinned `asap7_drm_201207a.pdf` (page 32, Table 3.5.2): "Maximum
distance, to prevent latch-up, between ACTIVE forming a MOS device and ACTIVE
forming a bulk/substrate contact within the same WELL/substrate", operator
`<=`, value `30 um`. The 30 um inherited from the manifest is confirmed.
Nothing here changes the deck, the rule categories or the
`--expect-rule-categories` count.

What the DRM states, and what a predicate would need that it does not:

| Needed for a predicate | DRM says | Verdict |
| --- | --- | --- |
| MOS ACTIVE | "ACTIVE forming a MOS device" | no layer; ACTIVE crossed by GATE is the natural reading |
| Tap ACTIVE | "ACTIVE forming a bulk/substrate contact" | no tap layer or marker; the class has to be inferred from select polarity vs. well type |
| Well / substrate | WELL is the N-well (Table 2.1.1, page 11); "substrate" is everything outside it | usable: inside one WELL polygon, or outside every WELL |
| Distance metric | `<= 30 um` only | **information deficit**: edge-to-edge Euclidean, Manhattan, Chebyshev or centre-to-centre all fit the text and disagree on diagonal pairs |
| Connectivity | none stated | **information deficit**: whether the tap must be wired to a supply (net connectivity, as `ACTIVE.S.2A`) or only drawn is not said |

`tests/helpers/asap7_drc_fixtures.py` generates one isolated layout per
experiment (`latchup_experiments()`), so no other case can supply a tap, and
`tests/test_drc_asap7_deck.py` classifies the *written* layout with a
reference predicate (`latchup_reference()`) under each candidate metric:

- eligible MOS-to-tap pairs for an NMOS (`PSELECT` tap outside WELL) and a
  PMOS (`NSELECT` tap in the same WELL), at 5 um and exactly at 30 um;
- ineligible controls: a tap 1 dbu (0.25 nm) past 30 um, an ordinary
  active-to-active neighbour (another MOS), a same-polarity (wrong-class)
  tap, a tap of the right class in the wrong well, and a PMOS whose tap sits
  in a different WELL;
- diagonal pairs at 21 um / 22 um in both axes (edge-to-edge 29.7 um / 31.1
  um Euclidean, 42 um / 44 um Manhattan, 21 um / 22 um Chebyshev): the
  verdict flips with the metric, which is the information deficit above made
  concrete.

Follow-up acceptance criteria if the missing definitions are established
(a separately reviewed change; none is met today):

1. A source (DRM erratum, foundry confirmation or the pinned cells'
   behaviour) fixes the metric and whether the tap needs net connectivity.
2. The deck classifies MOS ACTIVE (GATE-crossed) and tap ACTIVE (select
   polarity vs. WELL) with the bounded 30 um predicate, and `ACTIVE.LUP.1`
   moves from the gap list to `RULES` with a fail and a boundary pass fixture.
3. The pinned shipped-cell regression stays clean, or any new deviation is
   added to `SHIPPED_CELL_DEVIATIONS` with explicit cell/rule/DRM evidence;
   single standard cells carry no tap, so the check needs the placed-row
   context (`TAPCELL_WITH_FILLER`) rather than a per-cell run.

### Markers on preset PDN geometry (`V4.M4.EN.1`, `V4.M5.EN.2`, `M5.AUX.1`)

On a block routed by `klt place-and-route` with `power.preset: "asap7sc7p5t"`,
some markers of these three rules can come from the PDN, not the router or
the cells. Attribute a marker to the PDN only after it lands on matching
`SPECIALNETS` geometry in the routed DEF; the rule id alone does not say where
a marker came from. The preset's M2–M5 via stack uses the tech LEF's wide
`V4` bar, which has zero `M4` enclosure, so `V4` cuts on the M5 straps can
miss the 11 nm opposite-side enclosure (`V4.M4.EN.1`, `V4.M5.EN.2`). The
request has no control for this; [#6909](https://github.com/2AMLogic/klayout-tools/issues/6909)
tracks the repair. For `M5.AUX.1`, check whether the marker sits on an M5
strap edge in the routed DEF's `SPECIALNETS`. Strap edges move with the
snapped core origin. In the committed
`tests/fixtures/place_and_route_drcfill/routed.def` (1000 units per µm, first
`ROW` at x = 1026 nm), both 216 nm M5 stripes have edges 6 nm off the 24 nm
grid: 1230/1446 nm (centre 1338) and 1758/1974 nm (centre 1866). To move the
straps, replace `power.preset` with its explicit `power.straps` and
`power.connects` (the two forms are mutually exclusive) and adjust the M5
entry's `power.straps[].offset_um`. The deck still reports every such marker;
nothing here is a waiver. Measurements and the recipe are under
[Platform PDN presets](place-and-route.md#platform-pdn-presets-powerpreset-issue-2123)
in the `klt place-and-route` guide.

### Shipped standard cells

The pinned shipped cells are the acceptance gate for every rule the deck
implements (FEOL/MOL and BEOL). The gate does not mean every DRM rule is
implemented: the rules under "Not implemented" above stay with their own
issues, and the gate follows `RULE_IDS` as they are at each commit.

`tests/test_drc_asap7_deck.py` runs the deck on all 212 cells of each pinned
library (`asap7sc7p5t_28_R`, `_L` and `_SL`), each cell abutted between two
`INVx1` cells as in a placed row. Row-only cells such as `FILLERxp5` and
`TAPCELL_WITH_FILLER` carry 54 nm WELL/select slivers that are legal only
abutted, so checking cells in isolation would report width violations that a
placed row does not have. Every layout is written to a temporary directory;
the pinned `.gds.gz` files are only read. The PDK tests skip with a reason
when `pdks/lambdapdk` is not fetched (`scripts/fetch-pdks.sh`) or a pinned
library GDS is missing, and the deck tests skip when the `klayout` binary is
missing. CI's `asap7-drc-deck` job does not fetch the PDK, so there these
tests skip and run only where the PDK is fetched.

The gate has two parts, run for each library:

1. **Full corpus, exact deviations.** Every cell is placed. The set of
   `(cell, rule)` pairs that violate must equal
   `asap7_rules.SHIPPED_CELL_DEVIATIONS` (derived from
   `SHIPPED_CELL_DEVIATION_RECORDS`). A new violation, a different rule on a
   listed cell, or a listed deviation that goes away all fail the test. The
   report's `coverage.rule_categories` must equal `RULE_IDS` as a set, so a
   rule that is added, renamed or dropped cannot be missed.
2. **Clean run through the CLI.** A temporary layout holds every cell except
   the documented deviating cells below, and nothing else is left out. The
   test runs

   ```bash
   klt drc <cells.gds> --engine klayout \
       --deck-file src/klayout_tools/decks/asap7.drc \
       --expect-rule-categories 272 --format json
   ```

   and requires exit 0, `status: "clean"`, no violations, a satisfied
   coverage assertion, and `coverage.rule_categories` equal to `RULE_IDS`.
   The count passed to `--expect-rule-categories` comes from `len(RULE_IDS)`.

**Retained deviations.** These ten cells violate `SDT.ACTIVE.AUX.2` as the
DRM states it. They are the same in all three libraries (names drop the
`_ASAP7_75t_<VT>` suffix, and a `$VAR<n>` layout variant of a cell folds into
its base name; see "Layout variants" after the table). Table 3.8.1 says SDT
horizontal edges (SDT not interacting with SRAMDRC) must coincide with ACTIVE
horizontal edges, and Fig. 3.8.1(d) marks an SDT edge that is not on an ACTIVE
edge as illegal.
The rule is not loosened and the deck does not waive anything. Each deviation
is an exact `(cell, rule)` entry, never a rule-wide or cell-wide waiver.
Leaving a cell out of the clean run does not hide its other rules, because
the full-corpus run still requires that cell to violate only the listed
rule:

| Cell | Rule | DRM citation | Libraries | Rationale | Handling |
| --- | --- | --- | --- | --- | --- |
| `AO33x2` | `SDT.ACTIVE.AUX.2` | Table 3.8.1, Fig. 3.8.1(d) | R, L, SL | SDT drawn 81 nm tall over a 54 nm ACTIVE: the SDT top edge is not on an ACTIVE horizontal edge | kept as stated; expected exactly; left out of the clean run |
| `BUFx2` | `SDT.ACTIVE.AUX.2` | Table 3.8.1, Fig. 3.8.1(d) | R, L, SL | SDT drawn 81 nm tall over a 54 nm ACTIVE: the SDT top edge is not on an ACTIVE horizontal edge | kept as stated; expected exactly; left out of the clean run |
| `BUFx4` | `SDT.ACTIVE.AUX.2` | Table 3.8.1, Fig. 3.8.1(d) | R, L, SL | SDT drawn 81 nm tall over a 54 nm ACTIVE: the SDT top edge is not on an ACTIVE horizontal edge | kept as stated; expected exactly; left out of the clean run |
| `BUFx4f` | `SDT.ACTIVE.AUX.2` | Table 3.8.1, Fig. 3.8.1(d) | R, L, SL | SDT drawn 81 nm tall over a 54 nm ACTIVE: the SDT top edge is not on an ACTIVE horizontal edge | kept as stated; expected exactly; left out of the clean run |
| `CKINVDCx9p33` | `SDT.ACTIVE.AUX.2` | Table 3.8.1, Fig. 3.8.1(d) | R, L, SL | SDT drawn 81 nm tall over a 54 nm ACTIVE: the SDT top edge is not on an ACTIVE horizontal edge | kept as stated; expected exactly; left out of the clean run |
| `ICGx2p67DC` | `SDT.ACTIVE.AUX.2` | Table 3.8.1, Fig. 3.8.1(d) | R, L, SL | SDT drawn 81 nm tall over a 54 nm ACTIVE: the SDT top edge is not on an ACTIVE horizontal edge | kept as stated; expected exactly; left out of the clean run |
| `ICGx4DC` | `SDT.ACTIVE.AUX.2` | Table 3.8.1, Fig. 3.8.1(d) | R, L, SL | SDT drawn 81 nm tall over a 54 nm ACTIVE: the SDT top edge is not on an ACTIVE horizontal edge | kept as stated; expected exactly; left out of the clean run |
| `ICGx5p33DC` | `SDT.ACTIVE.AUX.2` | Table 3.8.1, Fig. 3.8.1(d) | R, L, SL | SDT drawn 81 nm tall over a 54 nm ACTIVE: the SDT top edge is not on an ACTIVE horizontal edge | kept as stated; expected exactly; left out of the clean run |
| `ICGx6p67DC` | `SDT.ACTIVE.AUX.2` | Table 3.8.1, Fig. 3.8.1(d) | R, L, SL | SDT drawn 81 nm tall over a 54 nm ACTIVE: the SDT top edge is not on an ACTIVE horizontal edge | kept as stated; expected exactly; left out of the clean run |
| `OAI22xp33` | `SDT.ACTIVE.AUX.2` | Table 3.8.1, Fig. 3.8.1(d) | R, L, SL | SDT drawn 81 nm tall over a 54 nm ACTIVE: the SDT top edge is not on an ACTIVE horizontal edge | kept as stated; expected exactly; left out of the clean run |

**Layout variants (`$VAR<n>`).** A placed block can also carry layout variants
of these cells, named `<cell>_ASAP7_75t_<VT>$VAR<n>`. Fold a variant into its
base cell before matching a marker's `source_cell` against the table: strip
`$VAR<n>`, then the suffix. `BUFx4_ASAP7_75t_R$VAR1` is `BUFx4`, which is
listed; `INVx1_ASAP7_75t_R$VAR1` is `INVx1`, which is not, so it stays
unclassified. The table names library cells only and never variants, because
a variant's name depends on the layout being checked.

**Gate coverage, measured.** On lambdapdk v0.2.17 each of the three pinned GDS
files holds 212 cells, all of them top cells, and none has a `$` in its name
(read with KLayout 0.30.13). The gate places those cells by their library
names, so it never places a `$VAR` variant and does not check that a variant's
shapes equal its base cell's; the fold is a naming rule. A `$VAR` name in
`source_cell` is a cell of the layout under check, since the pinned library
holds none; what created it was not traced here.

### Per-rule fixtures

`tests/helpers/asap7_drc_fixtures.py` generates, for every rule id, at
least one failing layout that trips that id and one passing layout drawn at
the threshold boundary (one 0.25 nm dbu away from the failing one; where
the threshold is a Euclidean distance with no point on the 0.25 nm grid,
the two cases straddle it by one dbu). The via-enclosure cases live in
`tests/helpers/asap7_drc_enclosure_fixtures.py`. All cases share one GDS, one
5.376 um slot each (a multiple of the M4-M7 grids, so the absolute-grid
rules see the same coordinates in every slot), written to a temp
directory, so one
`klayout` run checks them all. CI runs them in the `asap7-drc-deck` job of
`.github/workflows/ci.yml`, which installs the `klayout` binary the `test`
job does not have. A case expects exactly `{rule}` (fail) or
nothing (pass), except where the DRM makes two rules inseparable; those
cases list the extra ids and say why, for example:

- a WELL area under 5832 nm^2 is also under the 108 x 54 nm minimum widths
  (DRM 3.2, note 1);
- a GCUT within 4 nm of the channel shortens the cut gate's extension past
  ACTIVE (`GATE.ACTIVE.EX.1`);
- SDT edges lie on ACTIVE edges and SDT lies inside LISD, so a short SDT also
  breaks `SDT.ACTIVE.OV.1`, `SDT.LISD.OV.2` and `ACTIVE.W.1`, and, being
  27 nm less one dbu, is no whole multiple of 27 nm either (`ACTIVE.W.2`,
  `SDT.W.3`);
- an SDT drawn to ACTIVE's height is off-multiple exactly when ACTIVE is, so
  an `SDT.W.3` failure also trips `ACTIVE.W.2`;
- an M4-M7 width or spacing one dbu below its minimum puts an edge off the
  `AUX.1` grid, and the W.2 maximum (20 x W.1) is itself an even multiple
  that `W.3` forbids.
- LIG.SDT.S.8 is only separable from `LIG.LISD.S.6` where SDT sticks out of
  its LISD, which is `SDT.LISD.AUX.4` (see "Net-aware spacing").
- a V1 / V2 that sticks out of the metal above it is outside that metal
  (`V1.AUX.1`, `V2.AUX.1`) and has no enclosure there (`V1.M2.EN.2`,
  `V2.M3.EN.2`; see "Upper-metal end caps").

## Limitation: whole-layout, flattened

Each rule is checked against the **whole layout**, flattened per top cell
(via `Cell.begin_shapes_rec`). By default every top cell is checked
independently and the `cell` field reports the top cell a violation was
found under; pass `--top <cell>` (issue #554) to scope the run to a single
named top cell instead — see "Usage" above.

Flattening the geometry does not, however, mean the report is blind to
hierarchy: see "Per-instance attribution" below for how each violation is
additionally mapped back to the originating placed instance.

## Per-instance attribution (`source_cell` / `source_path`)

For a hierarchical, machine-generated layout — an OpenROAD place-and-route
run with hundreds of placed standard cells, say — knowing only that a
violation is "somewhere under the top cell" is rarely actionable. After
checking the flattened geometry, `klt drc` looks for the **innermost placed
instance that owns the violation** and reports:

- `source_cell` — the cell-definition name of that instance (e.g.
  `"sky130_fd_sc_hd__inv_2"`).
- `source_path` — the chain of cell names from the top cell's direct child
  down to `source_cell`, inclusive (e.g. `["block_a",
  "sky130_fd_sc_hd__inv_2"]`).

**A placement owns a violation when it drew part of it** (issue #9548): a
shape on one of the layers the rule measures — the checked layer, a derived
layer's inputs, the `other_layer` of a two-layer rule — touches the
violation's `bbox`. For a clipped-operand enclosure, each `clip` layer and
the polygons from `select[0]` contribute geometry. The marker in `select[1]`
selects those polygons. The instance search is limited to placements whose
bounding boxes touch the marker, and containment is applied to owners only:

- Among the instances whose own bounding box fully contains the `bbox`, the
  innermost one (deepest instance path; smallest bbox, then lexicographic
  path as a deterministic tie-break) **that owns a source shape of the
  marker** is named. An instance that drew none of it is skipped, however
  well its bbox fits: a child whose bbox spans a gap, or a sibling
  container that a stray marker landed in.
- That instance gives way to a deeper one that owns **all** of the marker's
  source shapes, and when no containing instance owns any of the marker,
  that single owner is named on its own. A marker on a *derived* polygon can
  leave the bbox of the instance that drew it: sky130's
  `poly.endcap.diff.1` probe zones reach 0.13 um past the diffusion, so a
  macro's endcap marker can hang outside the macro and inside a guard-ring
  container around the core. It is the macro's own marker, and it is now
  filed under the macro.
- A source shape drawn elsewhere — a top-level wire over a macro's via —
  means no instance owns all of the marker, and the containing instance
  stays the answer, as before.

The test is per bounding box and per rule layer: a shape that merely abuts
the `bbox` on a layer the rule measures counts as its placement's own, so a
neighbour that does draw there is not skipped (see "Known limit —
straddling markers" under [Waivers](#waivers)).

Both are `null` when no placement is named: the marker's source shapes are
drawn in the checked cell itself (top-level routing/geometry), or they lie
under more than one of its direct child placements and no containing
instance drew any of them (a spacing or enclosure violation *between* two
adjacent placements belongs to neither, so the top `cell` remains the only
honest attribution), or nothing on the rule's layers touches the `bbox`. No
bounding-box fallback is applied: a marker is never filed under an instance
that drew none of it. A cell placed more than once is **not conflated**: each
placement's violations fall inside only that placement's world bounding box,
so they attribute to the correct occurrence — the shared
`source_cell`/`source_path` name the reused definition, while the distinct
`bbox` locates the specific placement.

**Clipped-operand spacing (`edge_length_space`, `operand_separation`) follows
both measured edges.** Each edge must be traceable to the drawn layer
boundaries that form it, including boundaries created by clipping. The
engine names the deepest placement containing the sources of both edges.
Both fields are `null` when the sources cannot be established or their
placements share no ancestor below the checked cell.

For the SG13G2 N+ Activ well checks, an implant mask can touch the marker
without clipping Activ. The owner is the deepest placement
containing all potential sources at the marker, including Activ, NWell and
the implant masks. If their only common ancestor is the checked cell, both
ownership fields are `null` and a cell-scoped waiver leaves the finding visible.

**Grid markers (`check: "ongrid"`) are attributed by geometry, not by
bounding box** (issue #6447). `ongrid` runs on the *merged* layer, so when a
top-level shape overlaps a child on the same layer, the union gains
T-vertices on the child's boundary — and a marker there can sit inside a
child that drew nothing off-grid. For a native (non-derived) physical-layer
`ongrid` marker, `klt drc` instead looks at the source shapes on the rule's
layer at that exact point, in the checked cell's coordinates (so an
off-grid *placement* offset counts, and a clean cell moved off-grid by its
transform is the owner of the edges it contributes). Each offending axis
needs a source edge through the point at that coordinate — a horizontal
edge supplies Y, a vertical edge supplies X. The marker is attributed to a
child only when that evidence names **exactly one placement** (placements
are told apart by transform, not by cell name):

- `source_cell`/`source_path` are `null` for a marker owed to top-level
  geometry, so a waiver for the clean child cannot hide it;
- they are also `null` when an offending axis has no source edge,
  when two placements both supply an edge there (overlapping or
  duplicated placements, or an edge from one placement crossing a
  coordinate from another), or when a diagonal edge passes through the point
  — the owner is then unproven, and no bounding-box fallback is applied;
- otherwise they carry the owning placement's cell and instance path as
  usual, including for a child's own corners and for a T-vertex where the
  child's edge supplies the offending coordinate.

**On `--engine klayout`, these fields say where a marker landed, not who
drew it.** An RDB item carries no source shapes, so its marker gets the
containment rule alone: the innermost placed instance whose bounding box
contains it, whether or not that instance drew anything the rule measures.
An overlapping instance — a via over a pin is the common case — therefore
takes a stock cell's own marker (issue #11092): the cell is unmodified and
reproduces the marker alone, yet the marker is filed under the neighbour.
`klt signoff`'s foundry-cell exceptions cover such a marker by a
**bare-cell match** against the excepted cell's own report. Signoff places
the bare marker in the checked block and compares the rule, bounding box
and polygon when reported
([signoff.md](signoff.md), "Foundry-cell DRC exceptions").

Attribution determines the owner of a detected marker at its reported
coordinates.

These two fields are **purely additive** to the JSON contract — the existing
`cell` field keeps its meaning (the top cell) and the sort key is unchanged
— so neither rule bumped `drc`'s `schema_version`. The ownership rule
changes only the *value* of the two existing fields, and only for markers
that were filed under an instance which drew none of them; what that can
change in a report on upgrade is stated in
[`docs/json-contract.md`](../json-contract.md).

### Re-deriving a deck rule natively over a routed GDS (issue #7715)

To attribute an `--engine klayout` marker you may rebuild the deck rule with
native `klayout.db` primitives over the layout. On a GDS written by the
DEF→GDS merge, **mind the shape properties**: each routed wire carries its
DEF net name as a GDS shape property (`net_property_name`, default `1`; see
[`place-and-route.md`](place-and-route.md), "What fixed it"), while library
cell and via-cell shapes carry none. Merged semantics merges only shapes with
equal properties, so a wire that ends inside a via pad stays a separate
polygon, its end edge survives inside the pad, and a native check reports
edge pairs the packaged deck does not.

Whether a `Region` sees the properties depends on how it is built:

- `kdb.Region(cell.shapes(layer_index))` **keeps** them — read the file with
  `LoadLayoutOptions.properties_enabled = False` (or otherwise ignore the
  properties) before rebuilding a rule this way.
- `kdb.Region(cell.begin_shapes_rec(layer_index))` ignores properties by
  default. If the reader retained the properties, call `enable_properties()`
  on the iterator before constructing the region, or on the new region before
  evaluating it. Both calls reproduced one violation and two merged M4 polygons
  on KLayout 0.30.12, 0.30.13 and 0.30.14. The curated engine uses the default
  construction.

Do not drop the properties in a shared reader: `klt extract --def-net-names`
needs them.

Minimal repro, one top cell (`tests/test_gds_net_property_native_checks.py`
pins every number): a 24 × 24 nm V4 cut at the origin; an M4 pad
`(-11, 0, 35, 24)` nm, i.e. 11 nm wider than the cut left and right and
0 nm above and below; an M4 wire `(-100, 0, 24, 24)` nm that runs over the
cut and ends at its right edge, inside the pad. The rule is the deck's
`two_side_enclosure_violation(v4, m4, 11.nm)`, rebuilt as
`vert(m4).enclosing_check(vert(v4), 11, projection)` and its `horz` twin
(`via.interacting(….second_edges())`, AND-ed). A wire running *away* from the
cut (`(24, 0, 200, 24)`) is a different edge configuration and does not
reproduce it.

| wire | read with properties | `Region(cell.shapes(…))`: violations | merged M4 polygons | `Region(cell.begin_shapes_rec(…))`: violations |
|---|---|---:|---:|---:|
| no property | either | 0 | 1 | 0 |
| property `1` | yes | **1** | 2 | 0 |
| property `1` | no (`properties_enabled = False`) | 0 | 1 | 0 |

**What was measured.** The table above on the `klayout` module 0.30.13 and
0.30.14 (identical numbers). Only the `Edges.enclosing_check` rebuild was
re-measured; the reporter additionally saw `Region.grid_check` report the
vertices of every wire–pad T-junction (the deck's `ongrid` does not), which
was *not* re-measured here. **No claim is made for any other native
primitive.**

**`klt drc`'s own engines are not affected** — measured on this layout, tagged
vs. untagged:

- The curated engine (`--engine curated`) reads with properties enabled
  (`load_layout`) but builds every `Region` with `begin_shapes_rec`, so a
  synthetic M4-encloses-V4 11 nm rule returns identical `violations` and
  `rule_counts` for the tagged and the untagged file. Its one
  `LayoutToNetlist` rule (`check: "net_space"`, sg13cmos5l `nwell.space.2`)
  was measured too, with a Metal1 wire that bridges two NWell taps and ends
  inside both Metal1 pads: tagged or untagged, the wells read as one net and
  the rule is clean, while with no wire it flags both sides (so the rule is
  live on that geometry).
- The packaged `asap7.drc` (`--engine klayout`, standalone KLayout 0.30.12)
  reports no `V4.M4.EN.1` marker for either file.

If a future change makes either engine property-sensitive, file a separate
issue rather than changing `load_layout`.

## Abutment context (`--tile`, issue #4226)

`klt drc` judges each top cell on its own, so a tileable leaf (filler, rail
segment) whose conductor is cut at the cell boundary reports e.g.
`met5.width.1` against the segment's short dimension although the placed,
flattened result is clean. `--tile <cols>x<rows>` (request field `tile`;
curated engine only) checks each top cell as the **centre of a `cols x rows`
array of itself** at its abutment pitch: the `prBoundary` (`235/4`) bbox when
the cell draws one, else the cell bbox. Counts must be positive odd integers.

- Only markers overlapping the centre instance are reported (a marker that
  merely touches its edge, or lies wholly in a neighbour, is dropped), so the
  array's edge instances raise no findings of their own. Reported markers keep
  the original `cell` name and coordinates; `source_cell`/`source_path` are as
  in an untiled run.
- A genuinely narrow cell (narrower than the rule across the full pitch) still
  fails; a boundary-cut one no longer does.
- The report gains `tile: {"columns": C, "rows": R}`; it is absent without the
  flag, and every other field is byte-identical to an untiled run.
- `1x1` is the untiled check. An empty cell, or one with a zero-size pitch, is
  checked untiled. Whole-region rules (density, area) see the array's
  extent, not the cell's; only markers overlapping the centre instance count.
- Refused (exit `1`) with `--engine klayout`, `--engine both` and `--check`
  (`--check --rerun` replays the report's recorded `tile`), and, other than
  `1x1`, when a `mask_split` rule is selected (see "Two-mask check kinds").

## Waivers

`--waivers <file>` (request field `waivers_file`, issue #3483; curated engine
only — `--engine klayout` with `--waivers` is an application error, exit `1`)
records "these markers are accepted, and why" without hiding them. It exists
for macros assembled from a PDK standard-cell library, which inherit whatever
the library cells themselves report under the curated deck.

The file is reviewed data, not an inline flag:

```json
{"waivers": [
  {"cell": "gf180mcu_fd_sc_mcu7t5v0__endcap",
   "rule": "nplus.space.pcomp.1",
   "justification": "library tap geometry; foundry-clean (see #3484)"}
]}
```

- `cell` is matched exactly against a violation's `source_cell` (see
  "Per-instance attribution"); a marker with `source_cell: null` is never
  waived.
- `rule` is an exact rule id or a case-sensitive shell-style glob, the same
  matcher as `--rules`.
- `justification` is required. All three keys are required and non-blank,
  unknown keys are rejected, and there is deliberately **no cell-wide blanket
  waiver** — it would hide real violations in that cell.

A violation is waived iff its `source_cell` equals a waiver's `cell` **and**
its `rule` matches. Waived markers leave `violations`, `violation_count`,
`rule_counts`, `metrics.drc__error__count` and `status` (all waived →
`clean`, exit `0`) and appear in full under the top-level `waived` array —
the `violations[]` entry shape plus `waiver_justification` — alongside:

| Field | Type | Description |
| ----- | ---- | ----------- |
| `waived_count` | integer | `len(waived)`. |
| `waived_rule_counts` | object\<string, int\> | Per-rule-id waived counts, keys sorted. |
| `waived` | array\<object\> | The waived markers. |
| `unused_waivers` | array\<object\> | Waivers that matched no marker (informational, not an error), so stale waivers are visible. |

See also `source_cell_rollup` below, which counts waived markers per cell.

All four fields, and `provenance.waivers` (`{"file", "content_hash"}`), are
absent without `--waivers`, so a default report is unchanged and
`schema_version` is not bumped. `--check` re-hashes the waiver file along
with the input and deck; `--check --rerun` replays the waiver file the
committed report recorded (`--waivers` itself cannot be combined with
`--check`, like `--rules`).

`--max-violations` (issue #8215) composes with `--waivers`: the cap applies
to the post-waiver `violations` list only, so `violation_count` and
`rule_counts` are post-waiver and `waived_count`, `waived_rule_counts`,
`waived` and `source_cell_rollup` are exactly an uncapped run's. `waived[]`
is **not** capped — one full entry per waived marker.
`--max-violations-per-rule` (issue #12294) composes the same way: a rule's
quota is filled from its post-waiver markers only.

**The PDK's own `nfet_10v0_asym` PCell (issues #4949, #5719).**
The PDK's stock `nfet_10v0_asym` reports 16 markers under the curated gf180mcu
deck, all 16x `comp.enclosing.contact.1` with `source_cell: nfet_10v0_asym`.
This result **is** cross-checked against the foundry runset now that it can
run (the native deck needs KLayout >= 0.30.9; verified against a standalone
0.30.12): the runset reports `CO.4 : COMP overlap of contact. : 0.07µm` x16 on
the same 16 markers. It is a real finding, not a transcription artefact — the
foundry deck flags the foundry PCell's own geometry — so the curated deck is
deliberately not loosened. Since issue #8839, `klt gen --pdk-pcell
gf180mcu_klayoutapi/nfet_10v0_asym` **no longer reproduces it**: that command
writes klt's substitute for the cell, whose drain COMP encloses its contacts
and reports no `comp.enclosing.contact.1` at any W
([gf180mcu 10 V drain-extended devices](gen.md#gf180mcu-10-v-drain-extended-devices)).
To reproduce the stock markers, draw the PDK's own routine without the
substitute — `klayout_api_cells.draw_fet.draw_nfet_10v0_asym(layout, l, w)`
into a layout you keep a reference to — and run `klt drc` on that. A waiver
here accepts a finding the foundry runset itself reports,
which is a materially different thing from waiving a transcription artefact,
and the justification must say so:

```json
{"waivers": [
  {"cell": "nfet_10v0_asym", "rule": "comp.enclosing.contact.1",
   "justification": "confirmed by the native deck (CO.4 x16, issues #4949/#5719); accepted knowingly"}
]}
```

(The 17th marker this section used to list — 1x `comp.width.mv.1` on the
PCell's 0.22 um `MVSD`-marked drain stripe — was a curated-deck false
positive: the official `DF.1a_MV` clips `MVSD`/`MVPSD`-marked drains out and
reports nothing there. Fixed by issue #5719's MVSD/MVPSD exemption, which
restores curated/native agreement on the PCell.)

The same PCell also draws geometry the pinned native runset reports as
`DF.6_MV` x2 and `PL.4_MV` x2, along the edges where it clips COMP and Poly2
at `MVSD`. The curated deck skips COMP touching `MVSD`/`MVPSD` in those rules
(issue #12046) and reports neither; later upstream runset revisions drop them
too.

**Known limit — straddling markers.** A marker whose bbox spans two instances
inside a block (a filler abutting a tap cell, say) carries the *container's*
`source_cell`, so it is waived under that cell, which is why waivers are
rule-scoped. Telling a cell's own geometry from its neighbour's per marker is
not implemented. Since issue #9548 the container is named only when its own
subtree drew, on the rule's layers, at the marker: a marker that merely
*lands* inside an instance — a macro's endcap marker hanging into a guard-ring
container, say — is never waived under it, and a marker no instance owns is
never waived at all. A container that drew nothing there, such as the cell
holding the parent's own wiring, therefore matches no waiver for a macro's
markers: they are waived under the macro's own cell or a cell below it.

**Known limit — cell-definition-name keyed.** A waiver names a cell
*definition*, never a placed instance: `cell` is compared with `source_cell`
alone, and no instance-scoped key exists — `source_path` is not consulted,
and it is a chain of definition names too (issue #9572). On a composed
stream that leaves two things a waiver cannot say:

- **Only this placement.** Placements of one definition are waived together:
  where one `diff_pair` definition is placed more than once in the stream, a
  waiver on it accepts the matching markers under every placement.
- **Every block carrying this name.** One entry does not reach the
  same-named cells of several blocks, either: blocks never share a definition
  on a `klt gen-compose` stream, which copies each block's tree as its own
  copy. A cell *below* a block's top cell — a macro's own sub-cell such as
  `route__ROUTE`, or a generator's `<cell_name>__core` when two blocks share
  a `cell_name` — is kept by the first block carrying it in
  `placement.order` and written with KLayout's native `$n` suffix in each
  later one (`route__ROUTE$1`, `route__ROUTE$2`, …). The response's
  `warnings[]` reports a colliding requested `blocks[].placed_cell_name`, but
  not this rename. A bare name therefore reaches only the block that kept it,
  and which block that is changes with the order.

A block's own top cell is never in that class. It is placed as
`<block_id>__<cell_name>`, or under a requested `blocks[].placed_cell_name`;
the name actually written is echoed as `blocks[].placed_cell_name` in the
compose response, and that is the name to waive. A waiver keyed on the
top-cell name `klt gen` wrote (`mos_array_0` by default) matches nothing and
is listed in `unused_waivers`.

A waiver file is thus pinned to one composition of its input. After
recomposing, re-check every waiver that names a composed-stream cell, taking
the name from `violations[].source_cell` of a run made without `--waivers`.
`unused_waivers` lists a waiver that matched no marker, which is how a waiver
naming a definition the new composition no longer writes becomes visible. It
does not catch a bare sub-cell name that has passed to a different block
carrying markers on the rule: the waiver accepts *those* and is not listed.

**Are library cells expected to be DRC-clean under the curated deck?** Not
necessarily. The curated deck is a transcription of the open rule manual, not
the foundry signoff deck, and in places it is more conservative. The known
case is gf180mcu `endcap`/`filltie` cells, which report
`nplus.space.pcomp.1` and `pplus.enclosing.comp.1` on their own p-tap COMP;
that is tracked as a deck over-approximation in #3484. Until a deck fix lands,
waive such residual library markers with a justified, rule-scoped waiver
rather than post-processing the JSON.

## Database units (dbu)

Each deck's `DrcRule` thresholds are authored in database units against a
fixed **nominal dbu** (currently `0.001` µm — 1 nm per unit — for both
`sky130` and `gf180mcu`; see each deck's `NOMINAL_DBU_UM` constant in
`src/klayout_tools/decks/`). A GDSII/OASIS stream's own `Layout.dbu` is not
required to match that nominal value — foundry PCell libraries, GDS written
by other tools, and older flows commonly use a different dbu (5 nm, 10 nm,
etc.), and that is an ordinary input, not an edge case.

`klt drc` handles this automatically: before running any check, every
threshold is rescaled by `nominal_dbu_um / <the input file's own dbu>`, so
the same physical geometry produces the identical `status` /
`violation_count` / `violations[]` regardless of the input stream's database
unit. You do not need to pre-convert or normalize a layout's dbu before
running `klt drc` against it. The `dbu_um` field in the JSON output (below)
simply echoes the input layout's own database unit for reference — bounding
boxes and polygon coordinates in `violations[]` are reported in that same
(input) database unit, not the deck's nominal one.

## JSON schema (the contract)

**JSON is the API.** Human-readable text output is a courtesy; the JSON
schema below is the stable contract. Per the project's rules, **breaking
(renaming, removing, or retyping) a field is a breaking change**, and rule
`id` values are part of that contract — a rule id is never renumbered or
repurposed once shipped. New fields may be added without breaking the
contract, so consumers should ignore unknown fields. See
[`docs/json-contract.md`](../json-contract.md) for the envelope shared across
all `klt` commands (`schema_version`, error shape, exit codes).

```json
{
  "schema_version": 3,
  "file": { "path": "design.gds", "scope": "repo" },
  "deck": "sky130",
  "dbu_um": 0.001,
  "status": "clean",
  "violation_count": 0,
  "rule_counts": {},
  "metrics": { "drc__error__count": 0 },
  "violations": [],
  "coverage": {
    "schema_version": 1,
    "known": true,
    "checked": ["poly.space.1", "poly.width.1"],
    "skipped": [
      {"id": "metal1.space.1", "reason": "absent_input_layer"},
      {"id": "metal1.width.1", "reason": "absent_input_layer"}
    ],
    "inapplicable": [],
    "unknown": [],
    "deck_layers": ["22/0", "30/0", "33/0", "34/0"],
    "layers_checked": ["22/0", "30/0"],
    "rules_checked": ["poly.space.1", "poly.width.1"],
    "layers_in_stream_without_rules": ["46/0", "75/0"],
    "rules_skipped": ["metal1.width.1", "metal1.space.1"],
    "voltage_domain_warnings": [],
    "deck_scope": ["7.13 Metaln"],
    "nothing_checked": false,
    "nothing_checked_reasons": []
  },
  "provenance": {
    "klt_version": "0.4.2",
    "klayout_version": "0.29.8",
    "klayout_version_mismatch": false,
    "pdk": null,
    "deck": { "name": "sky130", "content_hash": "sha256:<hex>", "released": true },
    "input": { "content_hash": "sha256:<hex>", "role": "layout" }
  }
}
```

A `"clean"` `status` with a non-empty `coverage.layers_in_stream_without_rules`
means "clean, and here is exactly what was not looked at" — geometry drawn
entirely on layers the selected deck has no rules for reports `"clean"` (the
engine correctly found no violations among the rules it *could* run), but
`coverage` is what lets a consumer distinguish that from a genuinely
fully-checked pass. See "Coverage" above for why this is common, not an edge
case: both shipped decks cover a deliberate layer subset of their PDK.

On a run with findings:

```json
{
  "schema_version": 3,
  "file": { "path": "design.gds", "scope": "repo" },
  "deck": "sky130",
  "dbu_um": 0.001,
  "status": "violations",
  "violation_count": 1,
  "rule_counts": { "poly.width.1": 1 },
  "metrics": { "drc__error__count": 1 },
  "violations": [
    {
      "rule": "poly.width.1",
      "description": "minimum poly width",
      "check": "width",
      "layer": "poly.drawing",
      "cell": "TOP",
      "source_cell": "sky130_fd_sc_hd__inv_2",
      "source_path": ["sky130_fd_sc_hd__inv_2"],
      "bbox": { "left": 0, "bottom": 0, "right": 100, "top": 2000 },
      "polygon": [[0, 0], [0, 2000], [100, 2000], [100, 0]]
    }
  ],
  "coverage": {
    "schema_version": 1,
    "known": true,
    "checked": ["poly.space.1", "poly.width.1"],
    "skipped": [
      {"id": "metal1.space.1", "reason": "absent_input_layer"},
      {"id": "metal1.width.1", "reason": "absent_input_layer"}
    ],
    "inapplicable": [],
    "unknown": [],
    "deck_layers": ["65/20", "66/20", "66/44", "68/20"],
    "layers_checked": ["65/20", "66/20", "66/44"],
    "rules_checked": ["licon.width.1", "m1.width.1", "poly.width.1"],
    "layers_in_stream_without_rules": [],
    "rules_skipped": [],
    "voltage_domain_warnings": [],
    "deck_scope": ["licon", "m1", "poly"],
    "nothing_checked": false,
    "nothing_checked_reasons": []
  }
}
```

### Top-level fields

| Field             | Type                     | Description                                                             |
| ----------------- | ------------------------ | ------------------------------------------------------------------------ |
| `schema_version`  | integer                  | Version of this command's JSON shape (`3`; per-command).       |
| `file`            | object                   | The input layout this run read and hashed, as the committable `{"path", "scope"}` envelope (issue #2659, `schema_version` 3 — it was the raw input path string through `schema_version` 2): `scope: "repo"` with a repo-relative POSIX `path` when the layout lives inside the repo the invocation resolved, `{"path": null, "scope": "external"}` when it does not. The producing host's absolute path is never echoed. This is the field `provenance.input.content_hash` covers, so it is also the one a consumer re-hashes to verify that hash against the artifact rather than against another claim — `klt signoff --manifest`'s `input_verified` gate resolves `scope: "repo"` against the repo root of the *evidence file's* own location, which is what lets a committed `klt drc` envelope be re-verified from any clone instead of only on the machine that wrote it. Same shape `klt sim`'s `netlist` and `klt pex`'s `layout` carry (issue #1261); see [`docs/json-contract.md`](../json-contract.md)'s "Path fields: envelope vs. plain string". |
| `deck`            | string                   | `--engine curated`: the deck name used (`"sky130"` or `"gf180mcu"`). `--engine klayout`: the resolved/given deck script's own path (no separate short name exists for an arbitrary PDK-native script) -- since issue #8493 written as the `"$PDK_ROOT/<relative>"` token when the script sits inside the resolved PDK root (`--pdk-root`, `$PDK_ROOT`, or the install the deck was found in), so a committed report does not move with the PDK's mount point; `native_deck.deck_file` follows the same rule, and a script outside the root (a `--deck-file` elsewhere) stays absolute. Same field type, no `schema_version` bump; `--check` places the token again ("--check"). With `--portable-paths` (issue #8986) an absolute path is instead written as `klayout_tools/decks/<name>` for a deck packaged with klt, a repo-relative path for a deck inside the layout's repository, or the basename -- still a string, read exactly as before. |
| `top`             | string                   | Present only when `--top` named the cell to check (issue #7000): the exact requested top-cell name, recorded verbatim — including on a single-top stream — so `klt drc --check --rerun` replays the recorded scope for either engine. Absent on an unscoped run, so a default run's report is unchanged; a report without it reruns with the engine's default scope (see "Full mode (`--rerun`)" below). |
| `engine`          | string                   | Present only for `--engine klayout` (always `"klayout"`) — purely additive; the curated engine's own output carries no `engine` key at all, unchanged since it was the sole engine until issue #565. |
| `deck_execution`  | object                   | `--engine klayout` with the packaged `asap7.drc` only (issue #12088): `{"mode", "requested_mode", "flat_rules"?, "fallback_reason"?}` — whether the deck ran `flat` or `hierarchical`, and which rules stayed flat. See "ASAP7 deck" → "Hierarchical execution". |
| `engine_deck_errors` | object                | Present only on an `--engine klayout` run that tolerated a failed deck run via `--allow-deck-errors` (issue #1941): `{"exit_status": <int>, "error_lines": [<klayout's own `ERROR` lines>]}`. Omitted entirely otherwise (including on every run that predates the flag being passed), so an ordinary payload is unchanged. Its presence means the deck may have aborted part-way through and the `status`/`violation_count` below cover only the rules that ran before the abort — see "Engine" → `"klayout"`. |
| `dbu_um`          | number (float)           | The input layout's database unit in micrometres, same semantics as `klt layers`. See "Database units (dbu)" above — rule thresholds are rescaled to this value automatically, so it need not match any deck's nominal dbu. |
| `status`          | `"clean"` \| `"clean_partial"` \| `"violations"` \| `"not_checked"` \| `"coverage_unknown"` | Derived by the common rollup table in [`../coverage-contract.md`](../coverage-contract.md), never by a per-verb mapping (issue #2110). `"clean_partial"` is the curated engine's partial row: every rule that ran passed, and a rule the deck asked for did not run (exit `0`, but **not** this verb's unconditional success — see "`coverage.skipped` vs. `coverage.inapplicable`" below). Never `"error"` — a failed run does not emit this envelope at all (see Exit codes). |
| `violation_count` | integer                  | `len(violations)`, or the true total when `violations_truncated`.        |
| `rule_counts`     | object\<string, int\>    | Per-rule-id violation counts; keys sorted for determinism.               |
| `metrics`         | object                   | Declared-namespace re-keying of `violation_count` (issue #1847). See below. |
| `violations_truncated`, `violations_serialized` | boolean, integer | Present only on a `--max-violations N` run (either engine: issue #4464 for `--engine klayout`, #8215 for `--engine curated`) where more than `N` violations were found — after waivers, on the curated engine: `violations` holds the first `N` in the report's sort order, `violations_serialized` is its length. Also present on a `--max-violations-per-rule N` run that omitted markers, where `violations` holds the first `N` of each rule. Absent otherwise. |
| `max_violations_per_rule` | integer | Present only on a `--max-violations-per-rule N` run that omitted markers (issue #12294), always `N` — what `--check --rerun` replays, since `violations_serialized` need not equal it. Absent otherwise. |
| `repeat` | object | Native stability for `--repeat N` (under `reports.native` with `--engine both`, issues #8141 and #10170): `{"requested": N, "stable": <bool>, "distinct_marker_sets": <int>, "runs": [{"violation_count", "marker_set_sha256"}, …]}` — whether the deck's marker set was the same in every one of the `N` fresh KLayout processes (`stable` is `distinct_marker_sets == 1`). Everything else in the report is run 1's, unchanged, so `status` and the exit code never follow this block. Absent without the flag. See "Engine" → `"klayout"` → "Pinning the KLayout application" → "Reproducibility". |
| `violations`      | array\<object\>          | One entry per violating geometry, see below.                             |
| `coverage`        | object                   | What was actually checked vs. what's present in the input stream, see below. |
| `waived_count`, `waived_rule_counts`, `waived`, `unused_waivers` | integer, object\<string, int\>, array\<object\>, array\<object\> | Present only on a `--waivers` run (issue #3483): the markers a reviewed waiver file moved out of `violations`, with their justification; see "Waivers". Absent otherwise, so a default run's report is byte-identical. |
| `source_cell_rollup` | array\<object\> | Issue #4520. Sorted `{source_cell, rule, count, waived_count}` rows (`source_cell: null` last = unattributed): kept markers in `count`, waived ones in `waived_count`. Curated engine only: `--engine klayout` never emits it, even when its findings carry `source_cell`/`source_path` (and `--waivers` is refused there). On the curated engine, present only when some finding has a `source_cell` or on a `--waivers` run; absent for a flat layout, so a default report is unchanged. |
| `runset_correspondence` | array\<object\> | Issue #4520. For each rule that produced a finding and carries a note (sg13g2 `nwell.enclosing.pactiv.1`, whose NW.c runset counterpart measures against `NWell_Nsram` -- NWell outside the 25/0 SRAM marker -- while this deck measures against plain NWell; its `SVaricap` carve-out *is* modelled (issue #5442, see Coverage); sg13cmos5l `nwell.space.2`, `nwell.enclosing.pactiv*.1`, `nwell.space.nactiv.1`; the NW.c/NW.d rules `nwell.enclosing.pactiv.1` and `nwell.space.nactiv.1` note that the runset exempts NWell inside SRAM marker layer 25/0 via `NWell_Nsram`, while NW.c1 does not): `{rule, implemented_by_pdk_runset, runset_file, pdk_revision, note}`. `pdk_revision` is the PDK commit the deck was read against (the `ihp-sg13cmos5l` commit for sg13cmos5l, the ihp-sg13g2 v0.3.0 commit for sg13g2). The PDK's NWell table (`5_1_nwell.drc`) runs only NW.b, NW.b1, NW.f1, NW.f1.digibnd; NW.c/c1/d live in the optional `sg13cmos5l_maximal.drc`. Absent when no noted rule fired. |
| `rule_selection`  | object                   | Present only on a `--rules` run (issue #2768): `{"selectors", "selected", "omitted", "deck_rule_count", "subset"}`, relative to the full registered deck — see "Rule listing and selection" above. Absent otherwise, so a default run's report is unchanged. |
| `portable_paths` | boolean | Present only on a `--portable-paths` / `request.portable_paths: true` run (issue #8986), always `true`: the report's host paths were rewritten to a committable form -- `environment.klayout_binary` is the binary's basename, `deck` a packaged-deck reference, a repo-relative path or a basename (the other string-typed path fields likewise), and every other absolute path a `{"path", "scope"}` envelope or `"$PDK_ROOT/<relative>"` token (see "Pinning the KLayout application"). It is also what tells `klt drc --check --rerun` to rewrite its own fresh report the same way before diffing. Absent otherwise, so a default run's report is byte-identical. On a `--backend batch` report (issue #9007) the rewrite is applied on the caller, so `environment.remote.batch_root` is that envelope too. |
| `provenance`      | object                   | Shared reproducibility block (`klt_version`, `klayout_version`, `pdk`, `deck`, `input`) defined once in [`docs/json-contract.md`](../json-contract.md). `pdk` (issue #1901) is `{"name": ..., "source": ..., "version": ...}` when `--pdk` and/or `--pdk-root` was given (resolved via the same lookup `klt pdk find`/`klt sta`/`klt extract` use — this holds for both `--engine curated` and `--engine klayout`, in addition to `--engine klayout`'s own separate use of `--pdk`/`--pdk-root` to resolve the native deck script when `--deck-file` is omitted), else `null`; an unresolvable `--pdk`/`--pdk-root` fails the run the same as any other application error (exit 1), it does not silently fall back to `null`. `deck` pins the selected rule deck by name and `sha256:` content hash, plus a `released` tri-state signal (issue #1193) for whether that exact hash ships in any released `klayout-tools` version — `false` (non-fatal) flags a report generated against an unreleased/dev-edited deck, `null` when the answer can't be determined (e.g. the generated deck history table is missing); `input` pins the input layout file (`path`) by `sha256:` content hash. A deck hash is stable only per package version; to re-run under a previously pinned deck see [`deck.md`](deck.md#reproducing-a-run-under-a-pinned-deck). A `--waivers` run additionally carries `waivers` (issue #3483): `{"file", "content_hash"}` pinning the waiver file by `sha256:` hash. When `--engine klayout` was run with one or more `--deck-var NAME=VALUE` flags (issue #1302), `deck` additionally carries an `options` key (issue #1306) recording that mapping (e.g. `{"feol": "true"}`), so a committed report records which `--deck-var` configuration produced it — omitted entirely when no `--deck-var` was given. A sky130A `--deck-var feol=true` opt-in (issue #9294) records the *effective* set the same way, the `beol`/`offgrid` values klt defaulted included (`{"beol": "true", "offgrid": "true", "feol": "true"}`), beside the sibling deck's own `name`. `klt drc` additionally carries `klayout_version_mismatch` (issue #1490, `true`\|`false`): whether the resolved `klayout_version` differs from the version this `klayout-tools` build/commit was tested against (`klt version --format json`'s `klayout_version_expected`) — see [`../json-contract.md`](../json-contract.md)'s "Pinning the KLayout engine version". `klayout_version_mismatch: true` is informational: the rule evaluation and the verdict are not changed by it, but report details that depend on the engine build (the deck content hash, `rules_skipped`, category counts) may differ from a run on the tested version. Re-run on the tested version (`klt version`) to reproduce a report exactly. `klayout_version` names the engine that actually ran (issue #5660): for `--engine klayout` it is the standalone application's own `-v` version — probed once per run even without `--min-klayout-version`, `null` when unresolvable and no floor was declared — and the pip wheel's version is recorded beside it as the additive `klayout_module_version`; for `--engine curated` it remains `klayout.__version__` (the wheel is the engine there). |

### `metrics` object

Introduced by issue #1847, adopting `klayout_tools.metrics`'s declared
metric namespace registry (issue #247 — see
[`../design/metric-namespace.md`](../design/metric-namespace.md) and
[`../json-contract.md`](../json-contract.md)'s "Declared metric namespace"
section) into `klt drc`'s own top-level payload, beyond the registry's
initial `klt layout-metrics` pilot. **Purely additive**: a re-keying of
`violation_count` under its declared, METRICS2.1-style hierarchical name —
it never replaces or changes `violation_count`/`rule_counts`, which stay
exactly as documented above. Always present, including in the clean,
zero-violation case (where `drc__error__count` is `0`).

| Key                  | Source field       | Description                                    |
| --------------------- | ------------------- | ------------------------------------------------- |
| `drc__error__count`   | `violation_count`   | Total DRC violation count; `aggregator: "sum"`, `higher_is_better: false`, `critical: true` in the registry. |

### `violations[]` entries

| Field         | Type                | Description                                                                 |
| ------------- | ------------------- | ----------------------------------------------------------------------------- |
| `rule`        | string               | Stable rule id (e.g. `"poly.width.1"`) — never renumbered once shipped.       |
| `description` | string               | Human-readable rule description.                                              |
| `check`       | string               | The check kind (`"width"`, `"space"`, `"enclosing"`, `"net_space"`, etc.). For `"enclosing"`/`"enclosed"`, `check` does not distinguish a marginal-distance violation from a zero-overlap escape violation — both are reported under the same `check` string; see "`\"enclosing\"`/`\"enclosed\"` also catch zero-overlap escapes" above. |
| `layer`       | string               | The deck's own layer name (e.g. sky130's `"poly.drawing"` or gf180mcu's `"Poly2"`) if the deck names the layer, else `"<layer>/<datatype>"`. |
| `cell`        | string               | Name of the top cell the violation was found under. (The check is flattened per top cell — see "Limitation: whole-layout, flattened" — so this is always a top cell, never a sub-instance.) |
| `source_cell` | string \| null       | Cell-definition name of the placed instance that *owns* this violation: the innermost one whose bounding box fully contains its `bbox` **and** that drew a shape the rule measures there, or the deeper instance under which all of its source shapes lie (curated engine, issue #9548) — the originating standard cell for a hierarchical, machine-generated layout. `null` when no placement is named: top-level geometry, or source shapes under more than one placement with no containing instance that drew any of them. For a native physical-layer `ongrid` marker the owner is the one placement whose own source edges supply the offending coordinate, else `null`. `--engine klayout`: the innermost containing instance, with no ownership test. See "Per-instance attribution" below. |
| `source_path` | array\<string\> \| null | The instance chain from the top cell's direct child down to `source_cell` (inclusive), e.g. `["block_a", "sky130_fd_sc_hd__inv_2"]`; a single-element list for a directly-placed leaf. `null` exactly when `source_cell` is `null`. |
| `bbox`        | object (dbu ints)    | `{"left", "bottom", "right", "top"}`, in database units.                     |
| `placement_count` | integer \| null | `--engine klayout` only, and only on a violation whose `cell` is not the top cell: the number of placements of the marker under the top cell. `null` when not determined. See "Child-cell markers" under `--engine klayout`. |
| `top_bbox`    | object (dbu ints) \| null | Same presence as `placement_count`: `bbox` in top-cell coordinates under the first placement. |
| `polygon`     | array\<[x,y]\> \| null | Vertices in database units, or `null` if the check produced a degenerate edge pair that could not be converted to a polygon. A two-dimensional edge-pair marker lists its outline vertices in perimeter order. Connect the last vertex to the first to close the ring. Parallel edges form a quadrilateral. At a chamfer or where the measured edges double back, the outline can be a triangle with an intermediate collinear point omitted. The starting vertex and winding are unspecified. A marker whose hull is zero-area — every vertex collinear on the failing edge, which a total-deficit edge pair produces (e.g. an `enclosing` violation where the enclosed edge is exactly coincident with the enclosing edge, zero extension) — is reported as a 2-point segment `[min, max]` spanning the failing edge's full extent, not as the self-touching quad the hull literally is. |
| `cycle_shapes` | array\<object\>, optional | The shapes of an unsplittable group; present on `mask_split` violations only. See "Two-mask check kinds" above. |

`violations` is sorted by
`(rule, cell, bbox.left, bbox.bottom, bbox.right, bbox.top)` so repeated runs
against the same input produce identical, diff-clean output. The full bbox is
part of the key (not just the lower-left corner) so violations sharing a corner
are still totally ordered — output stays canonical across platforms and KLayout
builds regardless of the engine's internal shape-enumeration order.

### `coverage`

The [common v1 coverage fields](../coverage-contract.md) accompany the
verb-specific fields below. DRC reports moved to envelope `schema_version: 2`
because external `rules_checked` now denotes proven checks, not declared
categories (issue #2659 took the envelope to `3` for an unrelated reason —
`file`'s retype above; the `coverage` block itself is unchanged by it). Known zero curated work becomes `not_checked` (exit 4);
unknown external execution becomes `coverage_unknown` (exit 4). Actual
violations take precedence. Partial curated work is `clean_partial` (exit 0,
issue #2110) — see "`coverage.skipped` vs. `coverage.inapplicable`" below
for which skipped rules make a run partial and which do not.

| Field                             | Type            | Description                                                                 |
| ---------------------------------- | --------------- | ----------------------------------------------------------------------------- |
| `deck_layers`                      | array\<string\> | Every `"<layer>/<datatype>"` the selected deck's rules reference — a static property of the deck, independent of the input stream. Sorted ascending by `(layer, datatype)`. |
| `layers_checked`                   | array\<string\> | The subset of `deck_layers` actually present in this stream (i.e. found via `Layout.find_layer(...)`), matching what the per-rule check loop actually ran against. Sorted ascending by `(layer, datatype)`. |
| `rules_checked`                    | array\<string\> | The complement of `rules_skipped` (issue #1996): rule ids that actually ran against real geometry. `--engine curated`: `rules_checked` and `rules_skipped` partition the deck — every rule is in exactly one. `--engine klayout`: only rule IDs with actual findings; declarations are retained separately as `rule_categories` and join `rules_checked` only under a satisfied `coverage_assertion` (together with any names a passed negative control proved, issue #8979). Sorted alphabetically. |
| `layers_in_stream_without_rules`   | array\<string\> | `"<layer>/<datatype>"` pairs present in the input stream that no active rule in the selected deck references at all — the load-bearing field: turns `"clean"` into "clean, and here is exactly what was not looked at." Sorted ascending by `(layer, datatype)`. |
| `drm_rule_ids`                     | object          | Curated engine only (issue #11142). `{"<deck rule id>": "<official rule id>"}` for every id in `rules_checked`, `rules_skipped` and `inapplicable`, taken from the rule's `provenance.rule_id` (`"esd.width.1": "ESD.1"`), so it can be read against `unmodeled_rules`, which uses the official names. Ids without provenance are omitted; several deck ids may share one official id (`GR.2` is one rule per layer). Keys are sorted. Informational: does not change `status`, violations or the exit code. Additive. |
| `rules_skipped`                    | array\<string\> | Rule ids silently skipped because a layer they read was absent from this stream — `layer`/`other_layer`, or a required `derived_layer` input (see "Sized/derived-layer rules" above for the modes with optional inputs). Sorted alphabetically. |
| `voltage_domain_warnings`          | array\<object\> | `{"marker": "<layer>/<datatype>", "description": string}` — see below. Sorted by marker `(layer, datatype)`. |
| `implant_warnings` | array of objects, optional | On SG13G2 and SG13CMOS5L, names each selected cell with gate-crossed source/drain Activ inside NWell that lacks both drawn implants. Inspect pSD (14/0) and nSD (7/0) before relying on the well checks. Each entry gives `cell` and `description`. This advisory leaves the DRC violation count unchanged. |
| `unchecked_rules`                  | array\<object\> | `{"rule": string, "layer": "<layer>/<datatype>", "description": string}` — foundry rules the deck knows about but cannot evaluate (issue #3012; `sg13cmos5l`'s net-aware `NW.b1` was the first, now checked by `net_space`, #3572, so that deck's map is currently empty; sg13g2 still lists its own net-aware `NW.b1` whenever NWell is drawn, an id that is also in the deck-static `unmodeled_rules`, #9998), listed only when the rule's layer is in the stream, so a `clean` is not read as covering them. Purely informational: does not change `status`. Sorted by rule id. Additive; `[]` for decks that declare none. |
| `isolation_only_rules`             | array\<object\> | `{"rule": string, "layer": "<layer>/<datatype>", "reason": "isolation_only", "description": string}` — `--engine klayout` with the packaged `asap7.drc` only (issue #4029): boundary-sensitive rules (`FIN.W.2`, `GATE.S.3`, `NSELECT.W.1`, `PSELECT.W.1`, `WELL.W.1`) whose layer is in the stream. `klt drc` judges the top cell in free space, so a shape ending at the cell outline can trip them for a cell built to be abutted; see "Checking abutment-designed cells". Describes the check, not the outcome: listed on `clean` and `violations` runs alike, and purely informational (does not change `status`, violations or the exit code). Sorted by rule id; `[]` for any other deck or a byte-different deck file. Additive. |
| `marker_blind_layers_in_stream`    | array\<string\> | Area-marker pairs present in scope for which the curated deck has incomplete rule coverage. In sky130, no rule reads the five latch-up and ESD markers `81/6` `areaid.sf`, `81/7` `areaid.sl`, `81/8` `areaid.sr`, `81/14` `areaid.ld` and `81/19` `areaid.ed`. The core marker `81/2` `areaid.ce` can change a verdict. `mcon.width.1` checks ordinary non-ring contacts outside the core, and the `li.5`, `licon.7` and `m1.5` adjacent-enclosure rules subtract the core from their cut operands. Other core-specific rules are unmodeled, so `81/2` can appear in both this list and `layers_checked`. Sorted as strings, with `[]` when none are present. The deck-wide list is `klt deck rules`’ `marker_blind_layers` (issues #3815, #10385). |
| `deck_scope`                       | array\<string\> | Every distinct DRM section / official rule-id prefix the selected deck's rules claim to implement — a static property of the deck, independent of the input stream (issue #566). Sorted alphabetically. |
| `unmodeled_rules`                  | array\<string\> | Published foundry rule ids the selected deck knowingly does **not** transcribe (issue #3031) — a static property of the deck. For sky130 this includes the published W11 `hvntm` rows `hvntm.6b`, `hvntm.7` and `hvntm.10`, the enclosure refinements and the thick-oxide/marker-layer width and spacing rules (`UNMODELED_RULES` in `decks/sky130_unmodeled.py` is the authoritative list; it is not an exhaustive inventory of the published rule tables, see `coverage.unmodeled_rules` below); sg13g2: the `Pad.*` and `LU.*` ids (issues #3854, #12495), the BEOL `V1.b1`–`V4.b1`, `V1.c1`–`V4.c1`, `M2.c`–`M5.c`, `M2.c1`–`M5.c1`, `M1.d`–`M5.d`, `M1.e`–`M5.e` and `M1.f`–`M5.f` ids (issue #9209) the Metal1 endcap `M1.c1` (issue #9224), and the Passiv `Pas.*`, seal-ring `Seal.*`, metal-slit `Slt.*`, antenna `Ant.*`, ThickGateOxide `TGO.*`, 3.3 V gate-length `Gat.a3`/`Gat.a4`, net-aware well `NW.b1`, top-metal `TM1.c`/`TM1.d`/`TM2.bR`/`TM2.c`/`TM2.d` and filler `AFil.*`/`GFil.*`/`TM1Fil.*`/`TM2Fil.*` ids (issue #9998), and the transistor rules `Act.c`, `Cnt.f`, `Cnt.j`, `Gat.c`, `Gat.f`, `pSD.i`, `pSD.i1`, `pSD.j` and `pSD.j1` (issues #10705, #10737) -- a partial list, see `unmodeled_rules_partial`; sg13cmos5l: those same nine plus `M1.c1`, `M1.d`, `Act.d`, `OffGrid.Metal1` and `Sal.b` (issues #10705, #10737, #11846), also partial; gf180mcu: `MT30.*`, `MT.2b`/`MT.3`/`MT.4`, `MSLOT.*`, the Metal1–5 wide-metal `M1.2b`–`M5.2b` and via narrow-line end-of-line `V1.3c`/`V1.4b` and `V2`–`V4` equivalents (issue #3968; the conditional side overlap `Vn.3d`/`Vn.4c` left the list with issue #10348 and the contact `CO.5a`/`CO.5b`/`CO.6a`/`CO.6b` with issue #11309), the DRM 9.2 bond-pad guideline ids `PAD.1`, `PAD.2`, `PAD.5`–`PAD.20` (issue #4001; only 9.1's `PAD.4` is evaluated), and the untranscribed `ESD.*`/`GR.*` remainder (issues #3796, #3792, #11142) and `MDN.*`/`MDP.*` LDMOS remainder (issue #4569); plus, since issue #10165, every other id the native runset emits that no rule transcribes -- the 3.3V `DF.*_LV`/`NW.*_LV`/`PL.*_LV` remainders, the `NP.*`/`PP.*`/`SB.*` context splits, the device decks (`MIM.*`/`MIMTM.*`, `NAT.*`, `MC.*`, `DN.*`, `LPW.*`, `BJT.*`, the `O.*`/`Y.*`/`S.*` marker-scoped rules), antenna `ANT.*`, dummy fill (`DCF.*`, `DPF.*`, `DE.*`, `DM<n>.*`), density (`M1.4`–`M5.4`, `PL.8`, `DCF.1b`/`DCF.1d`), `MSLOT<n>.*` and the `<layer>_ACUTE`/`<layer>_OFFGRID` ids without an ongrid rule (687 ids in all; `MIMTM.10` left the list with issue #11665, `PRES.*` and `LRES.*` with issue #11191). `--engine klayout` with the packaged `asap7.drc`: the ids under "Not implemented" in the ASAP7 deck section; any other deck script gets `[]`. See below. Sorted alphabetically; empty for a deck that declares none. |
| `unmodeled_notes`                  | array\<object\> | `{"topic": string, "rules": array<string>, "description": string}` — one plain-language sentence per group of unmodeled rules the deck declares (issue #8663), so a reader of a `clean` verdict need not look up a rule id. `rules` is the sorted subset of `unmodeled_rules` the note covers; it is `[]` for a family without a published rule id, whose note is then its only disclosure. Such a note also records the deck's decision (issue #10385): `disposition` (string), `reason` (string), `missing` (array\<string\>, the inputs that would reopen it) and `markers` (array\<string\>, `"<layer>/<datatype>"`). Curated sky130 only, four notes: `implant_enclosure_overlap` says the deck does not check nsdm/psdm enclosure of diffusion and tap, overlap of the implants with them, or implant area (`n/psdm.5a`/`5b`/`6`/`7`/`8` and the area rules `n/psdm.10a`/`10b`); `latchup_tap_distance` and `guard_ring_esd` say it checks no latch-up tap-distance rule and no guard-ring or ESD layout rule. `esd_nwell_tap_enclosure` describes the published, unchecked `hvntm.7`. A statement about the deck, not about any shape: it is emitted whether or not the stream draws diffusion, tap, either implant or any marker. The key is **absent** (not `[]`) for every other deck and for `--engine klayout`, whose reports are unchanged. Purely informational: does not change `status`, violations or the exit code. See "`coverage.unmodeled_notes`" below. Additive. |
| `unmodeled_rules_partial`         | boolean          | `true` on a deck whose `unmodeled_rules` is a **partial** list: other rule ids that the PDK's runset defines, and that the deck neither checks nor lists, are not named (issue #10737). Curated `sg13g2` and `sg13cmos5l` only. A statement about the deck, not about any input: it is emitted whether or not the stream draws anything, and it quotes no count. The key is **absent** for every other deck and for `--engine klayout`, whose reports are not described as partial. Purely informational: does not change `status`, violations or the exit code. See "`coverage.unmodeled_rules`" below. Additive. |
| `approximated_rules`               | array\<object\> | `{"rule": string, "class": string, "description": string}` — one entry per approximation a **checked** rule declares (`DrcRule.approximations`, issue #5805; gf180mcu's four `comp.tap_distance.*` rules are the first, disclosing the deck's D1 whole-polygon selection — a count of 0 is not the DRM `DF.13`/`DF.14` universal form — and D3 non-complement voltage selection). Describes the rule's fidelity, not the outcome: disclosed on `clean` and `violations` runs alike, so it is populated on exactly the zero-violation runs the caveat matters for. Skipped/inapplicable rules contribute nothing. The key is **absent** (not `[]`) when no checked rule declares any, so decks without approximations emit an unchanged `coverage` block. Purely informational: does not change `status`, violations or the exit code. Sorted by rule id, declaration order within a rule. Additive. Curated engine only. |
| `variant_rules`                    | array\<object\>                  | Curated engine only (issue #10758); **absent** unless the resolved PDK variant rebound deck rules. `{"rule": string, "layer": "<layer>/<datatype>", "threshold_um": number, "source_rule": string}` — one entry per rebound rule, sorted by rule id: the layer and threshold the run used and the official rule id the deck cites for it. Today gf180mcu's `MT.1`/`MT.2a`: on `Metal4` (`46/0`) for `gf180mcuB`, `Metal5` (`81/0`) for `gf180mcuC`/`gf180mcuD` and `MetalTop` (`53/0`) for `gf180mcuE`/`gf180mcuF` (issue #10794). Present whether or not the layer was drawn: it describes the deck, not the stream. Purely informational: does not change `status`, violations or the exit code. See "Variant-bound rules" below. Additive. |
| `unbound_variant_rules`            | array\<object\>                  | Curated engine only (issue #10794); **absent** unless the deck has variant-dependent rules and the run rebound none of them. A `variant_rules` entry — the rule's static `layer` and `threshold_um`, the `source_rule` — plus `"reason"` (`variant_unknown`: no PDK was resolved, so `provenance.pdk` is `null`; `variant_unbound`: the deck binds nothing for the resolved variant) and `"description"`, the deck's own statement of what was therefore not checked. Present whether or not the layer was drawn, so a drawn `MetalTop` graded at the static 6K values is covered too. Today gf180mcu with no `--pdk`/`--pdk-root`, or resolved to `gf180mcuA`. Purely informational: does not change `status`, violations or the exit code. See "Variant-bound rules" below. Additive. |
| `rule_categories`                  | array\<string\> | KLayout engine only: declared RDB categories, never execution proof. |
| `nothing_checked`                  | boolean         | Whether this run checked *nothing at all*, so its `status` says nothing about the layout — the shared convention in [`../json-contract.md`](../json-contract.md). See below. |
| `nothing_checked_reasons`          | array\<string\> | Why, using the shared reason codes. Empty exactly when `nothing_checked` is `false`. |

`layers_checked` and `layers_in_stream_without_rules` share one per-layer
presence test, and what counts as "in the stream" depends on `--top`:

- **`--top` omitted:** presence is the input stream's own layer table, not
  shape counts. A layer-table entry with zero shapes still counts as "in the
  stream", matching `Layout.find_layer(...)`'s own semantics.
- **`--top <cell>` (curated engine):** presence is shapes in the selected
  hierarchy. A layer counts only if it carries at least one shape (text labels
  included) in that cell or any of its descendants. A layer that is in the
  stream's layer table but empty across that hierarchy, such as one drawn only
  in a sibling top cell, is absent from both fields. Each rule uses the
  selected hierarchy to determine applicability. For example, a contact in
  that hierarchy can violate its enclosure rule when the enclosing metal
  appears only in a sibling cell.

#### `coverage.skipped` vs. `coverage.inapplicable`

Issue #2110 (Phase 2 of #1988) settles which of the curated engine's skipped
rules are a *coverage gap* and which are simply not applicable to the stream
it was given. Both stay listed in the verb-specific `rules_skipped` field —
the classification is additive to it, not a replacement — and both are
absent-input-layer skips as far as the engine's own per-rule loop is
concerned. The common block splits them by a single, auditable question:

> **had the rule run with that layer empty, could it have reported a
> violation?**

| Answer | Common field | `reason` | Effect on the rollup |
| --- | --- | --- | --- |
| No — the check is a provable no-op | `inapplicable` | `no_applicable_geometry` | None. Inapplicable work never makes an otherwise complete run partial, so a small block that draws four of a PDK deck's seventeen layers still earns an unconditional `clean`. |
| Yes — the skip hides a possible finding | `skipped` | `absent_input_layer` | The run is `clean_partial` (exit 0) and is **not** an unconditional success; `klt signoff` refuses to count it as a passing check and reports `partial_coverage`. |

A rule the caller deliberately left out of a `--rules` subset (issue #2768)
never reaches this question: it is always `skipped` with reason
`not_selected`, whatever its layers — see "Rule listing and selection"
above.

A rule whose layer *is* drawn can still be inapplicable, and that case is also
decided directly rather than through the absent-layer question: when the
rule's own checked region comes out empty anyway, it reports `reason:
"inapplicable_empty_checked_region"` under `inapplicable`, with the same "no
effect on the rollup" consequence as `no_applicable_geometry`. The following
checks grade coverage on the region they measure, across the evaluated top
cells.

- a `"comp_coverage"` rule whose marker exemption exempts every checked
  polygon (issue #3587 — see that check kind's section above), and the
  equivalent empty voltage-selected region for `"tap_distance"` (#3607).
- a rule whose `layer_selection` selects away all of its layer's geometry in
  every top cell (issue #5435 — see "`layer_selection` decides coverage"
  above), or whose `scope_other` zone selects no secondary polygon in any
  evaluated top cell (#11285).
- an SG13G2 N+ NWell rule whose implant masks or voltage domain leave no
  applicable N+ Activ alongside NWell in any evaluated top cell (#12205).
- a clipped-operand rule whose input layers are present but whose intersection
  is empty in every selected top cell (issue #11358).

The distinction from `no_applicable_geometry` is the actionable part: the
layer is present, so the geometry this stream *does* draw on it may be the
business of a sibling rule family the deck has not transcribed (sg13g2's
`CntB.*`, for the contact case) rather than of nothing at all.

One skipped rule is not an absent-layer skip at all (issue #2642), so it is
classified directly rather than through that question: an `"ongrid"` rule
whose published manufacturing grid this stream's own database unit cannot
express exactly reports `reason: "grid_not_representable"` under `skipped`,
with the same `clean_partial` effect. Its layer *is* drawn and off-grid
geometry *can* exist there — the engine simply has no integral grid to
measure it with (see the check kind's own section above). Tested after the
vacuity question, so a rule whose layer is also absent stays `inapplicable`:
with no geometry at all, the absent layer is the more informative reason.

A third kind of skipped record is not a deck rule at all (issue #10032): a
*family* of foundry rules the deck does not transcribe, recorded when the
stream draws the geometry that family governs. Its `reason` is
`unmodeled_rule_family`, its `id` names the family
(`drc.unmodeled_family:["hvi"]`), `count` is the number of untranscribed
rules, and `missing` says what is unchecked and how to check it — see
"Geometry-scoped unmodeled rule families" below.

Every check kind this engine dispatches measures drawn geometry and reports
nothing when the geometry it measures is empty: `width`/`space`/`notch`/
`isolated` find no edge pair, `area`'s `Region.with_area(..., inverse=True)`
returns no polygon, `density` tiles an empty bounding box, and the two-layer
kinds (`separation`/`enclosing`/`enclosed`/`overlap`) — including issue
#318's "escaped the enclosing region" term, computed with
`Region.interacting` — are empty whenever *either* region is. A curated
enclosure rule constrains a drawn pair; with one side of that pair never
drawn, the stream contains no instance of what the rule constrains.

`antenna` is the documented exception, and the reason the split is per check
kind rather than a blanket "an absent layer is inapplicable" rule: the
antenna primitive treats a nonempty antenna region whose protection region
has *zero* area as an undefined (infinite) ratio and reports it as a
violation. Skipping such a rule therefore converts a finding into a clean
verdict, which is exactly the false pass this epic exists to close — so it
is reported as a skipped request, and the run is `clean_partial`.

No shipped deck authors an `antenna` rule today (see "`area`/`density`/
`antenna`" above), so in practice the only `skipped` records against those
decks are a `--rules` subset's `not_selected` entries and — for sky130,
since issue #10032 — an unmodeled rule family the stream's geometry makes
applicable. Every other skip is inapplicable and leaves the run
`clean`/`violations` exactly as before. That is the point: the adapter does
not manufacture a partial verdict for work no invocation ever asked for.

#### `coverage.nothing_checked`

Common coverage v1 requires `nothing_checked == (known && checked == [])`.
The curated engine retains the reasons `deck_has_no_rules` and
`all_rules_skipped`; both now produce `not_checked`/4 rather than `clean`/0.
Missing input layers are named per rule in `skipped` with reason
`absent_input_layer`. Rules that execute and find no violations still count
as checked. Partial coverage is not zero coverage.

The external KLayout engine reports `known=false`, an explicit unknown
execution record and `nothing_checked=false`. The legacy
`deck_reported_no_rules` reason remains readable in old reports but is no
longer emitted: categories alone never establish execution coverage.
`klt signoff` refuses both known-zero and unknown coverage. Changing deck
enable flags does not provide the missing execution instrumentation.

#### `coverage.voltage_domain_warnings`

A second, narrower trust gap `layers_in_stream_without_rules` alone does not
surface: some PDKs draw two gate-oxide/voltage domains on the same wafer,
selected by a marker layer — e.g. gf180mcu's `Dualgate` (55/0) selects its
5V/6V thick-oxide domain, whose DRM publishes a second, materially different
(30–60% larger) column of DRC thresholds. Where a curated deck encodes only
the default (3.3V) column and never reads the marker, geometry drawn
*inside* it is checked against the wrong thresholds — and, because that
geometry sits on an ordinary checked layer (e.g. `Comp`), it shows up in
`coverage.layers_checked`, not `layers_in_stream_without_rules`: a `"clean"`
status with no other signal that anything is off.

Whenever a deck-registered marker (today gf180mcu's `Dualgate` 55/0,
sg13g2's `ThickGateOx` 44/0, and — as of issue #1369 — sky130's `hvi`
75/20) is
present in the input stream *and* its geometry geometrically interacts with
geometry an **unscoped rule actually checked on this run**, one entry is
added, naming the marker and the concrete consequence:

```json
{
  "marker": "55/0",
  "description": "Dualgate (55/0) marks gf180mcu's 5V/6V thick-oxide voltage domain. This curated deck models it for the DF.1a/DF.3a COMP width/space rules, the PL.4/PL.5a/PL.5b/DF.6 gate Poly2/COMP rules (issue #12046), the Dualgate DV.2/DV.5 width/space rules (issue #3791), (issue #1111) MOS device recognition/model binding (nfet_06v0/pfet_06v0 under --pdk) and (issue #8351) the ppolyf_u_{1k,2k,3k}_6p0 poly-resistor selection; the other Dualgate DV rules and _MV columns are listed in coverage.unmodeled_rules, and every other DRC rule still applies the 3.3V/_LV thresholds regardless of Dualgate's presence (e.g. PL.1 Poly2 width 0.18 vs. 0.20 um). The DF.13/DF.14 tap-distance rules read it as the MV (15 um) selector (comp.tap_distance.{nwell,psub}.mv.1)."
}
```

"Unscoped" is evaluated **per rule**, not per deck (issue #1110), because a
marker can be partially modelled — as gf180mcu's `Dualgate` now is. Two
classes of rule are excluded from the gate:

- a rule whose `derived_layer` reads the marker itself (the
  `comp.width.1`/`comp.width.mv.1` and `comp.space.1`/`comp.space.mv.1`
  pairs — see "Voltage-domain rule pairs" above): it applied the *right*
  column, so the geometry it checked is not evidence of a gap;
- a rule skipped on this run (`coverage.rules_skipped`): it applied no
  threshold at all, right or wrong;
- a rule whose source DRM section publishes a **single** value column, so no
  second column exists for it to have misread (issue #2369 — gf180mcu's ten
  `nplus.*`/`pplus.*` implant rules, whose "7.8 Nplus"/"7.9 Pplus" tables
  carry one `LAYOUT RULE` value per row and whose upstream executable
  `rule_decks/{nplus,pplus}.drc` condition on neither `dualgate` nor
  `v5_xtor`; and, since issue #5719, `comp.width.moscap.1`, whose `DF.1c`
  publishes a single 1 um value conditioned on nothing but the MOS-capacitor
  marker). This is opt-in per rule (`DrcRule.voltage_independent`), not a
  default: every rule transcribed from a multi-column section still counts
  as unscoped.

So the `Dualgate`-inside `Comp` stripe from issue #552 now produces a
`comp.width.mv.1` violation and **no** warning, while the same stripe with a
contact on it still warns — `comp.enclosing.contact.1` (`CO.4`) does not
read that marker. A marker shape that never overlaps any unscoped checked
geometry
(e.g. one drawn only over a device this deck already scopes to it correctly,
such as a `Dualgate`-narrowed ESD diode) likewise produces no entry —
avoiding a warning with nothing behind it. Always a list, empty for a deck
that registers no such marker, or a layout that draws none of it overlapping
unscoped checked geometry. sky130's curated deck registers `hvi` (75/20) as
of issue #1369 — unlike gf180mcu's partially-modelled `Dualgate`, only one rule
in that deck reads `hvi` (`nwell.enclosed.hvi.1`, issue #3031), so an `hvi`
shape overlapping any other checked geometry warns (e.g. `diff.width.1` checks `difftap.1`'s 0.15 µm where the DRM's
medium-voltage column, `difftap.14`, requires 0.29 µm). Since issue #10032 an
`hvi` shape over checked `diff`/`tap` also moves the verdict to
`clean_partial` — see "Geometry-scoped unmodeled rule families" below. The
warning itself stays advisory and is emitted on `violations` runs too.

**What this field does and does not guarantee**: it flags that the checked
thresholds may be the wrong column for geometry the *remaining, unscoped*
rules checked. It does **not** correct `status`/`violations` against the real
5V/6V (`_MV`) thresholds for those rules — only the two `Comp` width/space
pairs are voltage-scoped today (issue #1110); the rest of the DRM's `_MV`
column is not transcribed. Treat a non-empty `voltage_domain_warnings` as
"re-check this geometry against the PDK's own tooling for the marked
domain," not as a corrected verdict. The converse also holds and is the
point of the per-rule gate: an *empty* `voltage_domain_warnings` on a layout
that draws the marker means every rule that touched marked geometry read the
marker, not that the marker was ignored quietly.

#### Variant-bound rules (`coverage.variant_rules`, `coverage.unbound_variant_rules`)

A curated rule table is static, but a rule can depend on which PDK variant
was built (issue #10758). gf180mcu's `MT.1`/`MT.2a` (`metaltop.width.1`/
`metaltop.space.1`) govern the stack's **top metal**, and the DRM publishes
two values each, selected by the MetalTop thickness option: 0.36/0.38 µm at
6K and 0.44/0.46 µm at 9K/11K. The top metal is a different drawing layer per
stack, and no named variant selects 6K (issue #10794):

| Variant | Stack | `metal_top` | Top metal the foundry deck measures |
|---|---|---|---|
| `gf180mcuA` | 3LM | 30K | `Metal3` (`42/0`), by `MT30.*` — unmodeled |
| `gf180mcuB` | 4LM | 11K | `Metal4` (`46/0`) |
| `gf180mcuC` | 5LM | 9K | `Metal5` (`81/0`) |
| `gf180mcuD` | 5LM | 11K | `Metal5` (`81/0`) |
| `gf180mcuE` | 6LM | 9K | `MetalTop` (`53/0`) |
| `gf180mcuF` | 6LM | 9K | `MetalTop` (`53/0`) |

The static deck carries the 6K values on `MetalTop` (`53/0`), a layer only
6LM draws. The foundry deck measures the top metal's drawn and dummy shapes
together (`46/0` with `46/4`, for example); this deck measures only the drawn
datatype-0 layer, so a dummy shape too close to top metal passes here.
Until issue #10758 the curated deck graded `Metal5` only by
`metal5.width.1`/`metal5.space.1` (0.28 µm) and listed both `MT.*` rules as
`no_applicable_geometry`; until #10794 the same held for `Metal4` on
`gf180mcuB`, and a 0.36 µm `MetalTop` route read `clean` on `gf180mcuE`/`F`
where the foundry deck measures 0.44 µm.

When `--pdk` or `--pdk-root` resolves the run to `gf180mcuB` through
`gf180mcuF`, `--engine curated` rebinds the two rules to that variant's top
metal at the 9K/11K values and lists them under `coverage.variant_rules`.
With `--pdk-root` and no `--pdk`, `$PDK` picks the variant; if it is unset,
the lowest gf180mcu variant in the root is taken.

```json
"variant_rules": [
  {"rule": "metaltop.space.1", "layer": "81/0", "threshold_um": 0.46, "source_rule": "MT.2a"},
  {"rule": "metaltop.width.1", "layer": "81/0", "threshold_um": 0.44, "source_rule": "MT.1"}
]
```

Findings carry the rebound rule id on the variant's top-metal layer, with a
description naming that layer and the thickness option. Rule ids, scopes and
the `MT.1`/`MT.2a` provenance are unchanged, so `--rules` selectors, waivers
and the crosscheck keep naming the same rules. The key is present whether or
not the layer was drawn, and **absent** for `gf180mcuA` and whenever no PDK
was resolved: those runs use the static deck exactly as before.

`coverage.unbound_variant_rules` is how such a run says so (issue #10794).
**With neither flag no PDK is resolved**, even when `PDK` and `PDK_ROOT` are
exported: `provenance.pdk` is `null`, the built stack is unknown, and no
layer is checked as a top metal at 9K/11K — a 0.28 µm `Metal5` route still
reads `clean`, and a drawn `MetalTop` is graded at 0.36/0.38 µm. A root whose
lowest variant is `gf180mcuA` resolves to it, and `gf180mcuA`'s top metal
`Metal3` is held by the foundry deck to `MT30.*`, which the deck does not
model. Each variant rule the run left alone is then listed with the layer and
value it kept, and why:

```json
"unbound_variant_rules": [
  {
    "rule": "metaltop.space.1", "layer": "53/0", "threshold_um": 0.38, "source_rule": "MT.2a",
    "reason": "variant_unknown",
    "description": "No PDK variant was resolved, so the top metal of the built stack is unknown: Metal3, Metal4 and Metal5 are not checked against MT.1/MT.2a, and a drawn MetalTop is checked at the static 6K values, which no gf180mcu variant selects."
  },
  {
    "rule": "metaltop.width.1", "layer": "53/0", "threshold_um": 0.36, "source_rule": "MT.1",
    "reason": "variant_unknown",
    "description": "No PDK variant was resolved, so the top metal of the built stack is unknown: Metal3, Metal4 and Metal5 are not checked against MT.1/MT.2a, and a drawn MetalTop is checked at the static 6K values, which no gf180mcu variant selects."
  }
]
```

`reason` is `variant_unbound` instead when a PDK was resolved and the deck
binds nothing for it, as for `gf180mcuA`. The key is present whether or not
`MetalTop` was drawn — it describes the deck, not the stream — and absent
for every bound variant, for a deck without variant-dependent rules, and for
`--engine klayout`. The text form prints it as one `warning:` line:

```text
warning: No PDK variant was resolved, so the top metal of the built stack is unknown: Metal3, Metal4 and Metal5 are not checked against MT.1/MT.2a, and a drawn MetalTop is checked at the static 6K values, which no gf180mcu variant selects. (rules: metaltop.space.1, metaltop.width.1; see coverage.unbound_variant_rules)
```

`provenance.deck.content_hash` is computed from the deck's source files (the
rebind module among them), not from the variant, so it is the same with and
without the rebind; `coverage.variant_rules` is what tells the two apart.
Neither key changes `status`, `violations` or the exit code. `MT.2b`, `MT.3`,
`MT.4` and the `MT30.*` rules stay in `coverage.unmodeled_rules`.

#### `coverage.unmodeled_rules`

`deck_scope` says what a deck claims; `unmodeled_rules` says what it knowingly
leaves out, so a `clean` verdict is not read as full coverage of the foundry
runset (issue #3031). For sky130 these are:

- the wide-metal spacing exceptions (`m1.3ab`, `m2.3ab`, `m3.3ab`, `m4.5ab`),
  which need a wide-metal predicate `DrcRule` does not have; the deck checks
  only each metal's ordinary minimum spacing;
- the width, spacing and overlap rules on the thick-oxide and marker layers
  (`hvi.1`, `hvi.2a`, `hvntm.1`, `hvntm.2`, `hvtp.1`, `hvtp.2`, `hvtr.1`,
  `hvtr.2`, `hvtr.2_a`, `pad.2`, `rdl.1`, `rdl.2`; issue #3802). The deck
  gives those layers only ongrid/angle rules, so geometry on them is not
  checked for width or spacing.

A layout can therefore pass `klt drc --deck sky130` and still fail the runset
on these rules. The inventory also lists `via.5a`, `m2.5`, `via2.5` and
`via3.5`, even though the deck runs their `enclosing_adjacent` checks.
Thick-oxide (`hvi`) and MiM (`capm`/`cap2m`) geometry is the
exception since issue #10032: it reports `clean_partial` — see
"Geometry-scoped unmodeled rule families" below. The field is purely additive
and deck-static (identical across inputs); re-check those rules with the
PDK's own `sky130A_mr.drc` before signoff.

**`unmodeled_rules` is not an exhaustive inventory of the published rule
tables.** For sky130, every id the open KLayout runsets emit is either
checked by the deck (under that id or another) or in this list. A
published row that no open runset emits is listed only by hand. Examples
are the resistor rows `rpm.1h` and `rpm.1i`, and the W11 `hvntm` rows
(issue #10997): `hvntm.6b`, p+ tap to `hvntm` spacing along the
diff-butting edge (0.000 µm); `hvntm.7`, the ESD tap enclosure described
below; and `hvntm.10`, `hvntm` must overlap `hvi`. Every published `hvntm`
row is checked or listed. In general, though, a published id that is
neither an open runset output id nor in this list has undetermined
coverage. For example, `x.1b` is in neither (on `poly`, the runset emits
`poly_OFFGRID`), yet the deck checks it on `poly` with `poly.ongrid.1`,
which cites `x.1b`. The PDK design-rule manual is the complete rule
set.

**The curated sky130 deck checks no latch-up or ESD layout rule.**
The open KLayout runsets omit these checks. The published W11 periphery
table does give one ESD tap enclosure rule, `hvntm.7`. It appears in
`unmodeled_rules`, and the `esd_nwell_tap_enclosure` note describes the
geometry it covers. The `latchup_tap_distance` and `guard_ring_esd` notes
record the remaining gaps and missing sources.
See [`coverage.unmodeled_notes`](#coverageunmodeled_notes) below.
When any of the five latch-up or ESD area-marker layers are present in scope,
`coverage.marker_blind_layers_in_stream` lists their pairs. Use the
PDK design-rule manual and the foundry signoff flow for those checks;
[`klt tap-distance`](tap-distance.md) measures a tap distance against a bound
you supply.

For gf180mcu the field lists the `ESD.*`/`GR.*` rules in the deck's
`UNTRANSCRIBED_RULES` (issue #3792); like sky130's it is informational and a
violation-free run stays `clean`.

For sg13g2 the list is the runset's pad rules (`Pad.a1`, `Pad.aR`, `Pad.bR`,
`Pad.d`, `Pad.dR`, `Pad.d1R`, `Pad.gR`, `Pad.jR`, `Pad.kR`; the `*R` ids are
recommended-only) and latch-up rules (`LU.a`, `LU.c`, `LU.c1`, `LU.d`,
`LU.d1`; gated by `$latchUpRules`) from `sg13g2_maximal.drc` (issue #3854),
plus the sixth latch-up rule, `LU.b`, which that runset does not define (issue
#12495). `LU.b` is the only rule of the main deck's `feol/7_2_latchup.drc`
table, run outside the precheck subset: N+Activ inside PWell may be at most
20 um from a pSD-PWell tie. A `clean` sg13g2 verdict therefore says nothing
about pads or latch-up. An NFET array whose nearest substrate tie is 25 um
away reads `clean`, as it does inside a tie ring, and both reports name `LU.b`.
[`klt tap-distance`](tap-distance.md) can measure that distance. For a layout
that draws no `nSD:block` (7/21), `PWell:block` (46/21) or `DigiSub` (60/0),
`--subject '1/0 - 14/0 - 31/0'` with `--taps '1/0 & 14/0 - 31/0'` and
`--max-distance-um 20` selects the runset's N+Activ and ties. It applies the
limit to every point of the N+Activ, where the runset passes a whole polygon
that the grown ties touch. ESD structures
are not in this list because the runset has no ESD rule id to name: the deck
also has no ESD device class (protection diodes and clamps extract as nothing;
see `device_classes` in `klt deck info --deck sg13g2`), so a clean verdict says
nothing about them either.

sg13g2 also discloses 31 BEOL ids the curated deck does not transcribe (issue
#9209; layout rules rev. 0.4, sections 5.16–5.20): via-array spacing
`V1.b1`–`V4.b1` (arrays with more than 3 rows and more than 3 columns require
0.29 um spacing in at least one direction and the ordinary `V*.b` minimum of
0.22 um in the other, with `via*.space.1` checking only the 0.22 um minimum),
lower-metal via endcap enclosure `V1.c1`–`V4.c1`, upper-metal via enclosure
`M2.c`–`M5.c` and its endcap `M2.c1`–`M5.c1` (the curated zero-margin
landing check `metal{n}.enclosing.via{n-1}.1` allows margins below the foundry's
0.005 um enclosure and 0.05 um endcap margins), minimum metal area
`M1.d`–`M5.d`, and wide-line spacing `M1.e`–`M5.e` and `M1.f`–`M5.f`
(`metal*.space.1` checks only `M*.b`'s plain minimum). A 5 x 5 array of
0.19 um Via1 cuts on a 0.45 um pitch in both directions, or two lines 0.23 um
apart where one is wider than 0.39 um over more than 1 um, therefore reads
`clean`. The same ids are reported whichever layers the stream draws, and
`klt deck info` and `klt deck rules` publish the same list.

sg13g2 also names `M1.c1`, the 0.05 um Metal1 *endcap* enclosure of Cont from
`sg13g2_maximal.drc` (issue #9224; IHP-Open-PDK v0.3.0, `sg13g2_tech_default.json`
`M1_c1`). The foundry rule is side-specific: a contact at a Metal1 corner must
treat at least one of its sides as an endcap, and the zero `M1.c` applies to the
others, so it cannot be transcribed as a uniform enclosure check without
flagging the straight-edge contact the runset allows. The deck's
`metal1.enclosing.cont.1` is that zero-margin containment only, so a 0.16 um Cont
flush with two adjacent Metal1 edges reads `clean` and the report names the
endcap check it was not measured against.

The sg13g2 disclosures also cover the rule families selected in issue #9998
from the IHP layout rules (rev. 0.4). These include the Passiv rules
`Pas.a`–`Pas.c` (5.27); the seal-ring rules (6.10 — `Seal.a_*`, `Seal.b_*` and
`Seal.f.*`, one per EdgeSeal layer: Activ, pSD, Metal1–Metal5, TopMetal1,
TopMetal2; `Seal.c`–`Seal.c3`, `Seal.d.*`, `Seal.e`, `Seal.k`–`Seal.n`); metal
slits `Slt.a.M1`–`Slt.i_TM2` (7.3); antenna `Ant.a`–`Ant.i`, including the
per-metal `Ant.b_<metal>`/`Ant.e_<metal>` and per-via `Ant.d_<via>`/
`Ant.f_<via>` ratios (7.1); ThickGateOxide `TGO.a`–`TGO.f` (5.7) and the 3.3 V
gate lengths `Gat.a3`/`Gat.a4` (5.8); the net-aware well spacing `NW.b1`
(5.1); top-metal density `TM1.c`/`TM1.d`/`TM2.c`/`TM2.d` and the
recommended-only wide-line `TM2.bR` (5.22, 5.25); and the Activ, GatPoly,
TopMetal1 and TopMetal2 filler rules `AFil.*`, `GFil.*`, `TM1Fil.*`,
`TM2Fil.*` (5.6, 5.9, 5.23, 5.26). Each id is spelled as the IHP-Open-PDK
v0.3.0 runsets emit it, per-layer and per-metal suffixes included, and the
registry (`decks/sg13g2_unmodeled_families.py`) records which runset defines
each family and which of the PDK's own switches gates it: the precheck subset,
recommended-only, `$fillerRules`, the unverified "extra" runset
(`sg13g2_maximal.drc`), or the antenna deck, which the PDK's `run_drc.py`
runs only with `--antenna`.

Both IHP decks disclose nine transistor rules that `sg13g2_maximal.drc` and
`sg13cmos5l_maximal.drc` define and neither curated deck checks. Issue #10705
named `Act.c`, the 0.23 um drain/source extension of Activ past the gate;
`Cnt.f`, the 0.11 um space from a Cont on Activ to GatPoly; and `pSD.i` and
`pSD.j`, the 0.30 um pSD enclosure of a PFET gate and pSD space to an NFET gate
outside ThickGateOx. Issue #10737 added five more that had been neither checked
nor listed: `Gat.c`, the 0.18 um GatPoly end cap over Activ; `Gat.f`, which
allows no 45 or 90 degree angle for GatPoly on Activ; `Cnt.j`, no Cont on
GatPoly over Activ; and `pSD.i1` and `pSD.j1`, the 0.40 um pSD enclosure of a
PFET gate and pSD space to an NFET gate inside ThickGateOx. A 1 x 1 um Activ
crossed by a gate that leaves 0.10 um of drain/source on one side, or by one
that overhangs it by only 0.02 um, therefore reads `clean` on both decks, and
the report names `Act.c` or `Gat.c`. With `LU.b`, `coverage.unmodeled_rules`
holds 240 ids on every sg13g2 report. Other foundry rules, including Metal1 density
(`M1.j`) and Metal1 filler width (`M1Fil.a1`), remain outside this list.

For sg13cmos5l the list is those nine plus `M1.c1` (0.05 um Metal1 endcap
enclosure of Cont), `M1.d` (0.09 um2 minimum Metal1 area) and, since issue
#11846, `Act.d` (0.122 um2 minimum Activ area), `OffGrid.Metal1` (Metal1
vertices on the 5 nm grid) and `Sal.b` (0.42 um SalBlock space or notch),
fourteen ids in all. The curated sg13cmos5l deck has no rule on SalBlock 28/0,
so a stream that draws only that layer still reads `not_checked`.

**Neither IHP list is complete, and each report says so (issue #10737).** Each
runset defines many more rule ids than its curated deck checks or lists. The
comparison is by id only, so a rule the deck checks under a different id would
still count as missing; for that reason the report says "partial" and quotes no
number. Every `klt drc` report from these two decks carries
`coverage.unmodeled_rules_partial: true`, so a reader of the JSON alone can
tell the list is not complete, and the text form follows its
`foundry rule(s) not enforced by this deck` line with:

```text
warning: this list of unenforced rules is partial: other rule ids this deck does not check are not listed (see coverage.unmodeled_rules_partial)
```

The field is deck-static and informational: `status`, the violations and the
exit code are unchanged. sky130 and gf180mcu carry no such field and print no
such warning, and neither does `--engine klayout`. `klt deck info` and
`klt deck rules` publish the same `unmodeled_rules` lists without the partial
statement. Run the PDK's own runset before signoff.

`NW.b1` requires 1.80 um between NWells on different nets. The foundry
runset uses connectivity to distinguish the wells, even when they have no
text labels. The curated sg13g2 deck checks only geometric well spacing
(`nwell.space.1`, 0.62 um). It always lists `NW.b1` in `unmodeled_rules`
and also lists it in `coverage.unchecked_rules` when the layout draws NWell.
The sg13cmos5l deck uses the engine's `net_space` check for its own `NW.b1`.

Inside a closed EdgeSeal ring (39/0), a 3 x 3 um Passiv opening centered in
a 5 x 5 um TopMetal2 plate has only 1.00 um of enclosure. The foundry check
requires 2.10 um there (`Pas.c`). The curated deck reports that layout, a
40 x 40 um Metal1 plate with no slit (`Slt.c.M1`), and a 0.15 um GatPoly gate
over Activ inside ThickGateOx (`Gat.a3`, 0.45 um) as `clean` with zero
violations. Each report lists the omitted rules. The deck still enforces 68
rules and retains its `content_hash`, verdicts, exit codes and report schema.

`--engine klayout` fills the field too, but only when the `--deck-file` is
byte-identical (sha256) to the packaged `asap7.drc`: it then lists every id
under "Not implemented" in the ASAP7 deck section. An edited copy or any other
deck script yields `[]` (the engine has no deck identity beyond content).
`status` and the exit code are unchanged.

gf180mcu (issue #3796) lists the thick-MetalTop `MT30.*` (30 kÅ option),
wide-metal/die-level `MT.2b`/`MT.3`/`MT.4`, and metal-slotting `MSLOT.1`–`MSLOT.8`
rules (DRM 7.15, 7.16, 14.6.3), plus (issue #3968) Metal1–5 wide-metal spacing
`M1.2b`–`M5.2b` (DRM `Mn.2b`) and the via narrow-line end-of-line rules
`V1.3c`/`V1.4b` and `V2`–`V4` equivalents; the conditional via side overlap
`Vn.3d`/`Vn.4c` is transcribed since issue #10348 and the contact rules
`CO.5a`/`CO.5b`/`CO.6a`/`CO.6b` since issue #11309. The curated deck has no PDK-variant selection
beyond the `MT.1`/`MT.2a` top-metal rebind of issues #10758 and #10794, and
models only standard-thickness MetalTop (`MT.1`/`MT.2a`), so `0 violations`
on e.g. `--pdk gf180mcuA` (30K) does not cover them — a run the report then
flags in `coverage.unbound_variant_rules`. The same list is reported
by `klt deck info` and `klt deck rules` (`unmodeled_rules`, kept apart from the
enforced `rules`), and `klt drc`'s text output prints a one-line warning when it
is non-empty.

Since issue #10165 the gf180mcu list is complete: every rule id the PDK's own
runset (`rule_decks/*.rb`, open_pdks `f6eeac7d`) can emit on the 5LM stack is
either cited in a rule's `provenance`, credited through an alias
(`M1.1`–`M5.2a` and `V1.1`–`V4.2a` to the `Mn.*`/`Vn.*` rules, `NW.2a_LV` and
`PL.1_LV` to the rules citing their DRM ids) or listed -- 687 ids, among them
the `DF.9`, `DF.18`, `PP.9`, `DCF.1b`, `PL.8` and `M1.4`–`M5.4` that the
native deck reports on generated cells the curated deck reads `clean`
(`PRES.*` and `LRES.*` left the list with issue #11191).
`tests/fixtures/gf180mcu_native_rule_ids.txt` is the checked-in
snapshot of those ids and `tests/test_drc_gf180mcu_unmodeled_vs_native.py`
fails on an id in none of the three sets.

#### `coverage.unmodeled_notes`

`unmodeled_rules` lists ids, and `klt drc`'s text output abbreviates that list
after eight of them, so a `clean` verdict gives no hint that a whole family of
checks is absent. A deck can therefore declare a **note** per family. The
curated sky130 deck declares four. The first (issue #8663) is there because
the deck checks only the implant layers' own angle, ongrid, space and width
rules:

```json
"unmodeled_notes": [
  {
    "topic": "implant_enclosure_overlap",
    "rules": ["n/psdm.10a", "n/psdm.10b", "n/psdm.5a", "n/psdm.5b",
              "n/psdm.6", "n/psdm.7", "n/psdm.8"],
    "description": "The curated sky130 deck does not check nsdm/psdm implant enclosure of diffusion and tap, overlap of the implants with them, or implant area. A clean verdict says nothing about whether diffusion or tap has implant over it."
  }
]
```

`n/psdm.5a`, `5b`, `6`, `7` and `8` are the enclosure/overlap rules;
`n/psdm.10a` and `10b` are implant **area** rules. All seven stay in
`unmodeled_rules`.

The note describes what the deck can check for any input. A single 2 × 2 µm box
on diffusion (`65/20`) or tap (`65/44`) with no `nsdm`/`psdm` drawn reports
`clean` with zero violations, and carries this note; so does a layout that does
draw the implants. It asserts nothing about whether a particular shape
violates a foundry rule, and it does not identify under-enclosed shapes.

In the text form, each note prints as one `warning:` line after the
`foundry rule(s) not enforced by this deck` line, with its rule ids:

```text
warning: The curated sky130 deck does not check nsdm/psdm implant enclosure of diffusion and tap, overlap of the implants with them, or implant area. A clean verdict says nothing about whether diffusion or tap has implant over it. (rules: n/psdm.10a, n/psdm.10b, n/psdm.5a, n/psdm.5b, n/psdm.6, n/psdm.7, n/psdm.8; see coverage.unmodeled_notes)
```

The key is absent for decks that declare no note (sg13g2, sg13cmos5l,
gf180mcu) and for `--engine klayout`, so their reports gain no sky130
wording. `status`, `violations`, `rule_counts` and the exit code are unchanged.
The note's `rules` must stay a subset of the deck's `UNMODELED_RULES`, so when a
rule is implemented the note has to be revisited.

##### Latch-up and ESD coverage (issue #10385)

**`esd_nwell_tap_enclosure`** lists `hvntm.7` as published and unchecked.
Within `areaid.ed`, W10 defines `ESD_nwell_tap` as an n+ tap coincident with
its n-well, both abutted by n+ diffusion on every edge. W11 marks row 7 with
use code `P`. For a qualifying tap inside `hvi` in the periphery outside
`areaid.ce` (81/2), `hvntm` must enclose the tap by at least 0.000 µm.
Coincident edges pass. Any part protruding outside `hvntm` fails.
A tap wholly within `areaid.ce` is outside the scope of this row.
[W10 device class table](https://github.com/fossi-foundation/skywater-pdk/blob/56e133c2c87ced478c3a7299f6b31d133cf99701/docs/rules/layers/table-c3-device-lvs-other.csv#L12),
[W11 use-code legend](https://github.com/fossi-foundation/skywater-pdk/blob/9039be3779b9d27bae1aa20a29c6543b354067c0/docs/rules/periphery/periphery.csv#L62),
[W11 periphery table](https://github.com/fossi-foundation/skywater-pdk/blob/9039be3779b9d27bae1aa20a29c6543b354067c0/docs/rules/periphery/periphery.csv#L1356).

The tap-distance note and the note about the remaining guard-ring and ESD
criteria have empty `rules` arrays. Each records what sources are missing.

```json
{
  "topic": "latchup_tap_distance",
  "rules": [],
  "disposition": "deferred",
  "markers": ["81/14"],
  "missing": ["reference_geometry", "distance_metric", "boundary_inequality"],
  "description": "The curated sky130 deck checks no latch-up tap-distance rule. A clean verdict says nothing about how far diffusion is from a tap, and areaid.ld (81/14) changes no result.",
  "reason": "Deferred. The published layer table documents a 6 um tap-to-diffusion rule that is not checked inside areaid.ld, but no open source gives that rule's reference geometry, distance metric or boundary inequality. Magic's tech file, the only executable open check, applies 15 um throughout the layout in its full DRC variant and ignores the marker, so transcribing it alone would report nothing for diffusion between 6 and 15 um from a tap outside areaid.ld. Use klt tap-distance to measure against a bound you supply."
}
```

| Field | Meaning |
| ----- | ------- |
| `disposition` | `"deferred"`: the open sources describe the rule but leave out something a check needs. `"blocked_on_source"`: the required source for the remaining checks is unavailable. These are the values currently emitted. |
| `reason` | The grounds, in plain language. |
| `missing` | The inputs that would reopen the decision. |
| `markers` | The area-marker pairs for this class. All are in `marker_blind_layers`. The DRC field `coverage.marker_blind_layers_in_stream` reports layer presence. An OASIS stream can declare a layer with zero shapes. |

**`latchup_tap_distance` — deferred.** The sky130 design-rule manual is not
open. What is open, read at open_pdks `f6eeac7d` and at the
`fossi-foundation/skywater-pdk` documentation:

- Magic's full DRC variant checks three rules (its labels `LU.2`, `LU.2.1`, `LU.3`,
  not published ids): n-diffusion must lie inside a reach grown from a
  contacted p-tap, on the substrate or inside a deep n-well, and p-diffusion
  inside a reach grown from a contacted n-tap in its n-well. Each reach is
  grown in fixed steps totalling 14.915 um and clipped to its well region
  after every step.
- The published layer table documents a tighter rule and its waiver:
  `areaid.ld` (81/14) marks where the "6um tap to diff rule will not be
  checked". Magic's own comment agrees: "to check 15um distance to taps
  (otherwise 6um is used)".

Nothing published gives the 6 um rule's **reference geometry** (tap edge,
contact edge or contact centre), its **distance metric**, or whether a subject
exactly at the limit passes (its **boundary inequality**). Magic cannot stand
in for it: its full DRC variant ignores the marker and applies 15 um everywhere, so
a transcription of that check alone would report nothing for diffusion between
6 and 15 um from a tap outside `areaid.ld`, which the published rule forbids.
A 6 um limit chosen here would be a guess at those three details. The deck
ships neither; the three `missing` entries are the open question against the
manual.

**`guard_ring_esd` — blocked on source.** `markers` is `81/6`, `81/7`, `81/8`
and `81/19` (`areaid.sf`, `areaid.sl`, `areaid.sr`, `areaid.ed`). The open
documentation defines twelve latch-up device classes, several "within a double
tap guardrings", and names three criteria (`NPNWLU` 0.23 um, `XNWESD` 0.04 um,
`XNWPTS` 0.06 um), but gives no ring width, contact pitch or clearance and no
rule that applies those criteria; the exemptions `areaid.ed` refers to and the
latch-up run the periphery rules defer to are not published either. `missing`
names the outstanding inputs: the latch-up and ESD sections of the design-rule
manual, and that latch-up run. A marker drawn in the stream establishes
neither guard-ring construction nor ESD compliance.

In the text form a note without rule ids says so in place of the id list:

```text
warning: The curated sky130 deck checks no latch-up tap-distance rule. A clean verdict says nothing about how far diffusion is from a tap, and areaid.ld (81/14) changes no result. (no rule id is published; see coverage.unmodeled_notes)
```

#### Geometry-scoped unmodeled rule families (sky130 `hvi`, `capm`, `cap2m`)

`unmodeled_rules` and `unmodeled_notes` are deck-static: the same ids and the
same sentences appear whether or not the stream draws anything they govern,
and neither changes `status`. That let a sky130 layout whose only devices were
5 V thick-oxide FETs inside `hvi` (75/20), or met3/met4 MiM capacitors
(`capm` 89/44 over `met3`, `capm2` 97/44 over `met4`), report `clean`: the deck
checks that geometry against the 1.8 V column and its five plain-layer MiM
rules per level, and nothing in the verdict said the rules that govern it
were absent (issue #10032).

Since issue #10032 the curated sky130 deck declares those three families with
the geometry that makes each applicable (`decks/unmodeled_families.py`). A
family applies to a run when both hold:

- its marker layer has positive-area overlap, in a checked top cell, with a
  context layer —
  `hvi` over `diff` (65/20) or `tap` (65/44), the official `difftap` union;
  `capm` over `met3` (70/20); `cap2m` over `met4` (71/20);
- a rule in `rules_checked` measured that context layer.

Each applicable family is one `coverage.skipped` record, so a run with
checked work and zero findings is `clean_partial` (exit 0), never `clean`, and
`klt signoff` grades it `partial_coverage`:

```json
{
  "id": "drc.unmodeled_family:[\"capm\"]",
  "reason": "unmodeled_rule_family",
  "count": 10,
  "missing": ["A capm (89/44) plate lies over met3: capm.1, capm.2a, capm.3, capm.4 and capm.5 from sky130A_mr.drc are transcribed. The distinct met2/via2 variants of capm.3, capm.4 and capm.5 from sky130A.lydrc are among the missing checks. Check them with the PDK's own decks (open_pdks f6eeac7d): klt drc --engine klayout --pdk sky130A --deck-var feol=true runs sky130A_mr.drc, which declares 3 of the 10 listed ids (capm.11, capm.2b, capm.2b_a) and not the other 7. 7 of them exist only in sky130A.lydrc's FEOL block, which ships disabled (FEOL = false, a constant no --deck-var reaches): run klt drc --engine klayout --pdk sky130A --deck-define FEOL=true to launch that deck with the block on. See docs/cli/drc.md, 'Geometry-scoped unmodeled rule families'. Not transcribed: capm.10, capm.11, capm.2b, capm.2b_a, capm.3 (sky130A.lydrc), capm.4 (sky130A.lydrc), capm.5 (sky130A.lydrc), capm.6, capm.7, capm.8."]
}
```

`id` is the stable identity of the family, `count` the number of untranscribed
rules, and `missing` what is unchecked and how to check it. In the text form
each record prints under `skipped requested rules` with its `missing` line
beneath it.

What does **not** move the verdict:

- **The deck-wide inventory alone.** A 2 × 2 µm diffusion square with no
  marker is still `clean`, with the full deck-wide `unmodeled_rules` list.
- **A marker with no positive-area overlap with its context geometry.**
  Edge or corner contact alone does not add a family record. Ordinary rule
  findings (such as inadequate MiM enclosure) may still be reported.
- **Geometry outside the checked hierarchy.** Under `--top <cell>`, a marker
  drawn only in a sibling top cell is out of scope, because that run checks
  the named cell alone. Without `--top` every top cell is checked, so the same
  marker is in scope.
- **A `--rules` subset that never measured the context layer.** The family is
  not recorded; the omitted rules already are, as `not_selected`.

Findings keep their precedence. An undersize MiM plate reports `violations`
(exit 3) on `capm.width.1`, and the family record is still in
`coverage.skipped`. `klt layout-plan execute`'s route fallback and well-tie
repair accept a finding-free layout whose only skipped work is these families
(the gap belongs to the deck, not to the candidate route); every other
non-`clean` report is rejected there as before.

A family's rules are read from the deck's live `UNMODELED_RULES` — `hvi`: the
`hvi.`, `hvdifftap.`, `hvpoly.` and `hv.` prefixes plus `hvnwel.9` and
`hvnwell.8` (30 rules); `capm` and `cap2m`: their own prefixes (10 and 4) — so a
rule that is transcribed leaves its family by itself. In the MiM inventory,
`cap2m.3` is the untranscribed compound enclosure check, while the plain
`cap2m.3_a` and via4 separation `cap2m.5` are transcribed.
For `capm.3`, `capm.4` and `capm.5`, the maintained native deck's met3/via3
checks are transcribed and the legacy deck's met2/via2 variants are omitted;
the inventory qualifies those three entries with `(sky130A.lydrc)`. The other
thick-oxide markers (`hvtp`, `hvtr`, `hvntm`, `uhvi`, `vhvi`) keep their deck-static
disclosure only.

**Checking the missing rules.** Each family's `missing` text says which
PDK-native route runs which of its ids, derived from a table of what each deck
declares (`decks/unmodeled_families.py`, issue #11721). The two decks are not
interchangeable, and neither covers everything:

- `klt drc --engine klayout --pdk sky130A --deck-var feol=true` runs the
  maintained `sky130A_mr.drc` with its front-end rules on (issue #9294, see
  "FEOL checks on sky130A" above). It declares the whole `cap2m` family,
  `hvi.1`/`hvi.2a` and `capm.2b`/`capm.2b_a`/`capm.11` — and **not** the other
  28 `hvi` ids or the other 7 `capm` ids. A layout that violates one of those
  passes this route with zero findings.
- The rest exist only in `sky130A.lydrc`'s `FEOL` block, which ships disabled
  (`FEOL = false`, a Ruby constant: no `--deck-var` reaches it, and the flag is
  recorded with no effect). Run that deck with the block on —
  `klt drc --engine klayout --pdk sky130A --deck-define FEOL=true`, see
  "Overriding a deck constant" above — which declares `hvi.2`/`hvi.4`,
  `hvdifftap.*`, `hvpoly.*`, `hv.diff.*`, `hv.poly.*` (but not `hv.poly.6`),
  `hv.nwell.1`, `hvnwel.9`, `hvnwell.8`, `capm.6`–`capm.8`/`capm.10` and the
  met2/via2 variants of `capm.3`–`capm.5`.
- `hv.poly.6` is declared by neither deck in open_pdks `f6eeac7d`: its only
  line in `sky130A.lydrc` is commented out, so no `klt drc` route checks it.

Checked 2026-12-20 against open_pdks `f6eeac7d` (the deck's own pin, KLayout
0.30.12); `tests/test_drc_sky130_unmodeled_route.py` holds the table to the
families' rules, and to the deck sources where sky130A is installed.

A native run reports `coverage_unknown` (exit 4) unless you vouch for the rule
categories it must run, so pair it with `--expect-rule-categories-file` and a
manifest derived from `--list-rule-categories` under the same `--deck-var` and
`--deck-define` set (see "Rule listing and selection" above). On the pinned
install the empty-layout listing declares 381 categories under
`--deck-define FEOL=true` against 145 under the default deck.

#### `coverage.deck_scope`

`layers_in_stream_without_rules` answers a **per-layer** question — "what
geometry did I draw that the deck ignored entirely" — but cannot answer a
**per-rule** one: a layer can report as `"checked"` because one unrelated
rule references it, even though the specific DRM rule/section a caller
actually cares about was never evaluated. `deck_scope` closes that gap with a
coarser, section-level statement of intent: every distinct DRM section (e.g.
gf180mcu's `"7.5 Comp"`, `"10.4.2 MIM Option B"`) or official rule-id prefix
(e.g. sky130's `"li"`, `"m1"`, whose source `sky130.lydrc`/`sky130A_mr.drc`
has no numbered-section structure to cite) the selected deck's rules claim to
implement, populated per rule via
[`DrcRule.scope`](../../src/klayout_tools/decks/__init__.py) and aggregated
here deduplicated and sorted. A caller building a signoff gate on top of
`klt drc` can diff `coverage.deck_scope` against the DRM's own table of
contents to see which chapters this curated deck does not attempt at all —
something no per-layer field can express, since one layer (e.g. gf180mcu's
`Metal4`) can be referenced by rules spanning several different DRM sections.

**A `scope` token is not a layer name.** It names an upstream DRM section or
rule-id family — the layer a rule applies to is carried separately by
`DrcRule.layer` / `coverage.deck_layers`. The offgrid rules across the three
curated decks are the worked example: sky130's two offgrid rules declare
`scope="x"` (its `sky130.lydrc` OFFGRID block emits `x.1b`/`x.2c` rule ids),
gf180mcu's declare `"OFFGRID"` (its `<layer>_OFFGRID` ids), and sg13g2's
`cont.ongrid.1` declares `"Offgrid"` (upstream `cont_drw_Offgrid`, from
`rule_decks/geometry/3_1_offgrid.drc`) — none names the layer being gridded
(sg13g2's rule runs on `Cont.drawing`), and `"Cnt"` there would wrongly claim
the `Cnt.a`-`Cnt.d` section from `feol/5_14_cont.drc`, which the deck does
not implement (issue #5723).

`deck_scope` is purely additive (see
[`docs/json-contract.md`](../json-contract.md)): the existing
`layers_in_stream_without_rules` field is unchanged, byte-identical output
for any input that predates this field. `deck_scope` is a static property of
the deck (like `deck_layers`), not filtered by what a given run's input
stream actually contains — running the same deck against two different
layouts reports the same `deck_scope`. A rule with no `scope` set (the
`DrcRule` default, `""`) contributes nothing to this list; a deck where every
rule leaves `scope` unset (none of the two shipped decks today) reports an
empty `deck_scope` rather than raising.

Worked example: on the `gf180mcu` deck, `coverage.deck_scope` includes
`"7.4 Nwell"` and `"7.5 Comp"`, but the MIM Option-A rule set and the
`LVPWELL`/`DNWELL`-keyed `BJT.1`/`BJT.2` rules — both called out as *not*
covered in "Coverage" above — contribute no entry at all, since no curated
rule references them. A caller asserting "this deck claims the Nwell
chapter" checks `"7.4 Nwell" in coverage.deck_scope`, distinct from (and a
strictly coarser question than) "did this run actually check any Nwell
geometry" (`coverage.layers_checked`).

## Rule provenance and the golden-pair manifest

Issue #747 (piloting `docs/design/deck-compiler-proposal.md` §5/§6) adds two
things, originally scoped to the 37 width/space `DrcRule` entries across
`sky130.py` (11) and `gf180mcu.py` (26) as a pilot slice. **Issue #904 (Epic
#711 Phase 3a) widens gf180mcu's own coverage to all of its `DrcRule`
entries** (adding `enclosing`/`separation`, its only two remaining check
kinds) — sky130's own scope stays at its original 11-rule width/space pilot,
a deliberate, unscoped-by-#904 decision (see `tests/golden_deck/README.md`'s
"Why width/space only for sky130, but full coverage for gf180mcu"):

### `DrcRule.provenance`

A machine-readable, **per-rule** citation of the exact upstream source a
rule's threshold/geometry was transcribed from —
[`RuleProvenance`](../../src/klayout_tools/decks/__init__.py): `source_repo`
(`"owner/repo"`), `source_path` (the exact file within that repo — a live
`.lydrc`/`.drc` script for sky130, a DRM CSV table for gf180mcu),
`rule_id` (the *official* upstream rule id, e.g. `"poly.1a"`, `"DF.1a"` —
distinct from this deck's own dotted `DrcRule.id`), and `commit` (the
upstream commit/tag the value was verified against, when pinned).

**Distinct from the existing [`DrcRule.scope`](../../src/klayout_tools/decks/__init__.py)
field** (issue #566, see "`coverage.deck_scope`" above): `scope` is
coarser and deck-level-aggregated — a DRM section number or rule-id-family
prefix *shared by every rule* transcribed from it, rolled up into
`coverage.deck_scope` so a caller can diff "what sections does this deck
claim" against the DRM's own table of contents. `provenance` is **per-rule
and exact** — the one specific file and official rule id *this individual
rule* came from, with no deck-wide aggregation. Many rules sharing one
`scope` value each carry a different `provenance.rule_id` (e.g. gf180mcu's
`metal1.width.1`/`metal2.width.1`/`metal3.width.1`/`metal4.width.1`/
`metal5.width.1` all
share `scope="7.13 Metaln"` but each cites the DRM's own `"Mn.1"` row for
their own metal level). `provenance` is not (yet) surfaced in `klt drc`'s
JSON output — it lives on `DrcRule` itself, queryable by a caller that
imports `klayout_tools.decks` directly (e.g. a coverage-audit script), the
same way `scope` was before `coverage.deck_scope` aggregated it.

As of issue #747, `provenance` was populated only for the 37 piloted
width/space rules. As of issue #904, it is populated for **all** of
gf180mcu's `DrcRule` entries (42 then, 44 as of issue #1110, 46 as of issue
#1688, 56 as of issue #2369) — sky130's own remaining `enclosing`/`separation`
rules still leave it `None` (the default), an unpopulated field, not a
claim that no provenance exists (the prose citation in each rule's own
inline comment remains the record for those rules, exactly as before this
field existed). sky130's five `met{1..5}.area.1` rules (issue #1955) each
carry a populated `provenance` citing their own `sky130A_mr.drc` rule id
(`m1.6`/`m2.6`/`m3.6`/`m4.4a`/`m5.4`), its five
`met{1..5}.holes_area.1` rules (issue #1976) likewise cite `m1.7`/`m2.7`/
`m3.7`/`m4.7`/`m5.7`, and issue #2321's `tap.width.1` cites the same
`difftap.1` source id `diff.width.1` already carries (both halve the same
compound rule), issue #2594's `licon1.width.1`/`mcon.width.1` cite
`licon.1` and `ct.1_a`/`ct.1_b`, and every one of the 77 `OFFGRID`-group rules
(38 `ongrid` + 39 `angle`, issues #2642 and #10366) cites its own `x.1b`/`x.3a`/`x.2`/`x.2c` source id,
and issue #3031's `nwell.enclosed.hvi.1` cites `nwell.9`, and issue #2934's six `npc`/`nsdm`/`psdm` width and spacing rules cite `npc.1`/`npc.2`/`nsdm.1`/`psdm.1`/`n/psdm.1`, and #3316's four
`enclosing_adjacent` rules cite `via.5a`/`m2.5`/`via2.5`/`via3.5`,
and issue #5251's six enclosure rules cite `licon.5`/`licon.8`/`via.4a`/`via2.4`/`via3.4`/`via4.4`,
and #9037's `tap.enclosed.nwell.1` cites `difftap.10`,
and #10366's three `enclosing_adjacent` rules cite `li.5`/`licon.7`/`m1.5`,
and #10367's resistor rules cite `rpm.3` and `rpm.7`,
and #11358's six resistor rules cite `rpm.4`/`.5`/`.8` and `licon.2b`/`.2c`/`.2d`,
and #11397's `licon.enclosed.npc.1` cites `licon.15`,
so 155 of its 168 rules are covered.

### The golden-pair manifest (`tests/golden_deck/`)

A declarative, rule-id-keyed fixture manifest — one `"violate"` and one
`"clean"` tiny-layout spec per piloted rule,
`tests/golden_deck/<deck>/manifest.json` (`sky130`/`gf180mcu`) — formalising
the informal `_violation`/`_clean` test-function pairs `tests/test_drc.py`
already carried for some of these rules into a single, coverage-checked
artifact (`tests/test_golden_deck.py` asserts every piloted rule has both).
Regenerated deterministically from each rule's own `layer`/`other_layer`/
`threshold_dbu` via `tests/golden_deck/generate_golden_deck.py` — see
`tests/golden_deck/README.md` for the manifest schema, the regeneration
workflow, and the sky130 native-deck (`--engine klayout`) cross-check
results this issue ran against a real `sky130A.lydrc`. gf180mcu's
golden-pair-vs-native-deck cross-check tier itself remains sky130-only
(deferred as of issue #904), but its original premise is stale
(corrected 2026-11-16, issue #5720): the claim that gf180mcu's native *DRC*
deck "has no single runnable file" no longer holds — since issue #4002 the
PDK ships one family main script, `tech/drc/gf180mcu.drc`, which
`klt drc --engine klayout|both --pdk <variant>` resolves
(`native_deck.kind: pdk_main_script`), and a live `--engine both` run on
`gf180mcuA` has since driven both engines to completion on the same layout
(issue #5720; its curated-vs-native comparison is `drc_crosscheck`'s, not
this manifest tier's). The tier deferral now reflects only that nobody has
wired the manifest fixtures through the native engine for gf180mcu —
even though its golden-pair manifest covers all 44 of its `DrcRule` entries
(issue #904, extended by #1110) — the manifest and coverage/curated-engine tiers are complete
for gf180mcu, only the native-DRC-deck cross-check tier is sky130-only.
gf180mcu's *LVS* device-extraction rules are cross-checked against a real,
directly-runnable native deck instead — a DRC/LVS split, not a contradiction
— see [`docs/cli/extract.md`](extract.md)'s "gf180mcu native-deck LVS
device-extraction cross-check" section.

## `--check` / `--rerun`

A `klt drc --format json` report is often committed as evidence alongside a
design (e.g. as a `klt signoff` manifest citation), but nothing previously
let a consumer *verify* that a committed report still reproduces against the
current input/deck/tool version without hand-rolling a normalize-and-diff
(issue #1106). `klt drc --check <report.json>` closes that gap:

```
klt drc --check design.drc.json                  # cheap mode (default)
klt drc --check design.drc.json --rerun           # full mode
```

`--check` takes no `--deck`/`--top`/`--engine`: the deck and engine are
always read from `<report.json>` itself, and so is the input path unless you
pass the positional `<file>` (below). `-o/--output`, `--portable-paths`,
`--waivers`, `--tile`, `--rules` and `--deck-define` are clean exit-1 errors
(the report's own recorded values are replayed — for a native run, the
`-rd` globals in `provenance.deck.options` and the `--deck-define` overrides
in `provenance.deck.defines.changes`, re-derived from the installed deck;
issue #11721). The honoured overrides are the positional
`<file>` (input), `--deck-file` (deck; a `$PDK_ROOT/` token in it is placed
first, against `--pdk-root` alone when given, else the host's own roots —
issue #11018), `--pdk-root` in either mode (it places
a recorded `$PDK_ROOT/` deck token first, below) and — full mode only — `--pdk`
(PDK selection, below).

**Deck resolution order (issue #5709)**, shared by `--check`, `--check
--rerun` and both sides of an `--engine both` report: (1) `--deck-file
<path>`, which wins for a `klayout`-engine report only, and only when it
names an existing file — a `$PDK_ROOT/` token is placed first as described
above, and one no root can place is a `--deck-file` naming no file. On a
curated single-engine report `--check
--deck-file` is a clean exit-1 error (issue #6070), the same as `--rerun`;
the curated side of an `--engine both` report keeps resolving its recorded
deck *name* and ignores the flag; (2) the report's recorded `deck` -- a deck name for
`--engine curated`, the producing host's script path for `--engine klayout` --
when it exists; (3) for `--engine klayout`, `provenance.deck.name` looked up as
a plain basename among the decks packaged with klt (`asap7.drc`). Resolution
never decides a verdict: the resolved bytes are still compared to the recorded
`content_hash`, so a changed deck is `[DRIFTED]` with its real hash. When none
of the three resolves -- or `--deck-file` names no existing file, in which
case the diagnostic names the override as the thing looked for -- the deck
check stays failed (`match: false`, `status:
"drifted"`, exit 3) and carries an additive `deck_not_found` key (`recorded`,
`resolved`, `name`, `packaged_dir`, `hint`); `--rerun` raises an exit-1 error
instead. Pass `--deck-file` to verify a vendor runset that has no packaged
counterpart. `--rerun` on a curated report rejects `--deck-file`.

**Placing a `$PDK_ROOT/` deck token (issue #8493).** A `klayout`-engine
report written since #8493 records `deck` (and `native_deck.deck_file`) as
`"$PDK_ROOT/<relative>"` when the script sat inside the resolved PDK root, so
step (2) first places that token on the verifying host, in order: against the
`--pdk-root` this invocation passes; then against the install `klt pdk find`
resolves for the variant the report's own `provenance.pdk.name` records
(`$PDK_ROOT`, then the store search); then against the host's `$PDK_ROOT` and
the store install of the variant the token's path names -- the first segment
that names one, which on a version-manager store
(`$PDK_ROOT/ciel/sky130/versions/<rev>/sky130A/...`; issue #9543) is not
the first of all. The first placement that exists is hashed, and the check
carries it as an additive `resolved` key so a mismatch names the file that
was actually read.
A token no root can place is the `deck_not_found` case above with `recorded`
holding the token; reports written before #8493 carry the producing host's
absolute path and keep verifying exactly as before (a `--rerun` of one reports
the two rewritten leaves as drift, since the fresh report writes the token).

**A portable report verifies in both modes (issue #8986).** A report written
with `--portable-paths` carries `portable_paths: true` and its `deck` as
`klayout_tools/decks/<name>` (a deck packaged with klt), a repo-relative path,
or a basename. Cheap mode resolves a packaged deck through step (3) on any
install; a repo-relative deck is looked up from the current working directory
like any relative path, so run from the repository root or pass `--deck-file`.
Both modes resolve a `negative_control.file` or `provenance.waivers.file`
envelope against this report's own repository, exactly as `file`. Cheap mode
re-hashes the waivers file it resolves, and reports one it cannot place as
drift on `provenance.waivers.content_hash`; full mode refuses an envelope
with `scope: "external"` by name (no path was recorded to replay) rather
than rerunning without the recorded control or waivers. Full mode also
rewrites its own fresh report the same way before diffing, so the rewritten
fields are compared like with like instead of reported as drift for differing
in form.

**A missing input is named, not a bare `actual: null` (issue #6466).** When
the report's echoed `file` (or the positional `<file>` override) resolves to a
concrete path that names no existing file, the `provenance.input.content_hash`
check stays failed (`match: false`, `actual: null`, `status: "drifted"`, exit
3 -- all unchanged) and gains the additive `input_not_found` key `klt lvs
--check` attaches (`path`, `resolved`, `found_relative_to_report`,
`resolved_against`, `hint`); `--format text` prints `input not found:
<resolved>`. A relative bare-string `file` still anchors to the current working
directory, so a file found only beside the report is reported through
`found_relative_to_report` and never silently used. A `scope: "repo"` `file`
whose report sits outside every checkout names a path no checkout could join
it to (issue #10218): nothing was looked for, so `resolved` is the recorded
path, `resolved_against` is `null`, and the `hint` says to run `--check` on a
report kept inside the checkout. The key is absent when the
file exists (including when its bytes moved), and when the echoed `file` names
no path at all (`scope: "external"`/`"absent"`, or no field). It applies to
each `reports.curated.`/`reports.native.` side of an `--engine both` report.
The `provenance.waivers.content_hash` line carries no such block.

**Both modes resolve the committed report's `file` field from *this*
checkout (issue #2659).** Since `schema_version` 3 that field is the
`{path, scope}` envelope, and a `scope: "repo"` entry is joined to the repo
root discovered from **the committed report's own directory** — not from the
current working directory — so a report committed beside its input verifies
from any clone and from any cwd, which is the same resolution `klt signoff`'s
`input_verified` gate applies to the same shape. A `scope:
"external"`/`"absent"` entry names no path by construction (the absolute
path is deliberately never emitted): cheap mode reports it as the
unverifiable `actual: null` an absent field gets, and `--rerun` as the same
clean "no `'file'` field to rerun" error. A report predating #2659, whose
`file` is a bare path string, keeps resolving exactly as it always did —
verbatim if absolute, against the current working directory if relative.
**Outside every checkout** (a source export, a tarball, a copied directory)
a `scope: "repo"` entry has a path but no root to join it to, and the two
modes say so differently (issue #11361). Cheap mode reports it as the
missing input described above (issue #10218). `--rerun` exits `1` with the
usual error envelope: `cannot resolve the input '<path>' recorded by
committed report <report>: the recorded path is repo-scoped (scope: "repo")
and resolves against the checkout containing the report, but no git checkout
contains the report's directory (<dir>); run --rerun on a report kept inside
the checkout`. It never reports the entry as a missing `'file'` field, which
is reserved for an entry that names no path. Do not reach for the positional
`<file>` here: outside a checkout the fresh run records that input as
`external`, so the rerun ends in `status: "drifted"` on `file.path`
(`'<path>'` vs `null`) and `file.scope` (`repo` vs `external`) instead of
`match`. The remedy is the one the message names: keep the report inside the
checkout, where `--rerun` is unchanged.

**Explicit input (issue #2699).** When the report cannot locate its own
input — a `scope: "external"` run, or a grading clone laid out differently
from the producing one — supply the input yourself alongside `--check`:
`klt drc design.gds --check design.drc.json [--rerun]` (the positional
`<file>`). The explicit input **always overrides** the report's recorded
one (not only when that one is unresolvable), the same rule on `klt drc`,
`klt extract` and `klt lvs`; its hash is compared against the report's
recorded `provenance.input.content_hash` (the deck hash is unaffected), so a file that disagrees reports
`status: "drifted"` rather than being silently accepted. A relative path
resolves against the current directory. Without it nothing changes: the
`file`/`layout` field is resolved exactly as described above, and an
external-scope report still reports `actual: null` / the clean "no field to
rerun" error.

### Cheap mode (default)

Re-hashes the input layout stream and the deck named in the committed
report's own `provenance` block (reusing
`klayout_tools._provenance.sha256_file`, never reimplementing hashing) and
compares each against the `sha256:`-prefixed digest the report already
recorded — **no DRC engine re-run**. Response shape:

```json
{
  "schema_version": 1,
  "mode": "check",
  "report": "design.drc.json",
  "status": "match",
  "checks": [
    {
      "field": "provenance.input.content_hash",
      "expected": "sha256:<hex>",
      "actual": "sha256:<hex>",
      "match": true
    },
    {
      "field": "provenance.deck.content_hash",
      "expected": "sha256:<hex>",
      "actual": "sha256:<hex>",
      "match": true
    }
  ]
}
```

`status` is `"match"` only when every `checks[]` entry's `match` is `true`.
A report with no recorded hash to compare against (e.g. one produced before
issue #331 added `provenance.input`) always renders that check
`match: false` — a missing baseline is never treated as a pass (mirrors
`klt signoff`'s `_grade_evidence()` "never a false pass" discipline).

### Full mode (`--rerun`)

Actually re-runs the DRC deck the committed report names (the curated engine
via `run_drc`, or `run_drc_klayout_engine` when the report's own `engine`
field is `"klayout"`) and diffs the fresh report against the committed one,
field by field. `provenance.klt_version`/`provenance.klayout_version`/
`provenance.pdk.version` are excluded from the diff — these legitimately
vary between two runs of identical inputs on different tool
installs/PDK snapshots; so (issue #5660) are an `--engine klayout` report's
`environment.klayout_binary` (a host-local path) and
`provenance.klayout_module_version` (the pip wheel), which a report committed
before that change never carried — and likewise (issue #8141) its
`environment.klayout_binary_sha256` and its `repeat` block: the digest for
the same reason (a report committed before it never carried one), and
`repeat` because a replay is a single run that never writes one — and
(issue #8133) its `provenance.klayout_binary_source`, because how the re-run
*selected* the same executable (`flag`/`env`/`path`) is not evidence either.
A build difference still surfaces through the diffed violations. Every other
field (including `status`, `violation_count`, `violations`, and the hashes
cheap mode also checks) is load-bearing. `provenance.klayout_version_mismatch` (issue #1490) is
deliberately **not** excluded: unlike the raw version strings, whether the
mismatch itself changed between the committed run and a fresh rerun is
informative on its own (a `false` → `true` transition means the fresh
report used a different engine than the one that produced the committed
baseline), so it is reported as ordinary drift like any other field --
**except across the issue #5660 boundary**. That change redefined the flag's
input for `--engine klayout`: before it, the pip wheel was compared against
the version this build was tested with; after it, the standalone binary is. On
a host where the two disagree (the case #5660 exists for) a pre-#5660 report
says `true` and a fresh run says `false` with nothing in the evidence changed,
so the two values are not comparable. When the committed report carries the
flag but predates `provenance.klayout_module_version` (which the fresh
`--engine klayout` report always writes), the flag is reported in
`not_compared` -- with the committed value, whether or not the two happen to
agree -- instead of as drift, and a report committed before that change
re-runs as `match`. Between two post-#5660 reports, and for `--engine curated`
(where the wheel is the engine and the definition never moved), the flag is
compared exactly as described above. A
committed `--engine klayout` report carrying `engine_deck_errors` (issue
#1941) is re-run with the same `--allow-deck-errors` tolerance the original
invocation used, so verifying such a report diffs it — including any change
in the tolerated `exit_status`/`error_lines` — rather than failing outright.
**A provenance field the fresh run does not emit is not drift (issue
#5866).** A committed report may carry `provenance` keys `klt drc` never
writes — spliced in by a downstream wrapper (e.g. a `gds_sha256` digest
added after `klt` wrote the report), or emitted by a different version of
the tool. Such a key is reported in an additive, optional `not_compared`
list (emitted only when non-empty, so every existing payload is unchanged)
and affects neither `status` nor the exit code: only a field both reports
actually carry can drift. The rule is provenance-only and
one-directional — a verdict-bearing key missing from the fresh report
(`violation_count`, `violations`, `coverage`, …) still drifts, a key the
*fresh* report grew still drifts, and a fresh report missing its entire
`provenance` block still drifts. The carve-out covers scalar keys only: a
committed `provenance` *sub-block* (a dict or list — e.g. a
`regeneration` claim the fresh run declined to adopt) absent from the
fresh report is one absent verdict-bearing structure and still drifts.
The `provenance.regeneration` subtree (`klt signoff --attest`'s
caller-supplied claim) is excluded from the carve-out entirely: its
`hash_kind` leaf is written only when it differs from the default
(`bytes`), so absence there encodes a default *value*, not an
unproducible field — any leaf disagreement inside a declined claim still
drifts (the explicit `--hash-kind` cross-check of issue #5572).
`--format text` lists the skipped fields
in a `not compared:` block, so a non-zero exit always means "something
that could be compared did not match".
Response shape:

```json
{
  "schema_version": 1,
  "mode": "rerun",
  "report": "design.drc.json",
  "status": "drifted",
  "drift": [
    { "field": "status", "committed": "clean", "fresh": "violations" },
    { "field": "violation_count", "committed": 0, "fresh": 1 }
  ],
  "not_compared": [
    { "field": "provenance.gds_sha256", "committed": "sha256:<hex>" },
    { "field": "provenance.klayout_version_mismatch", "committed": true }
  ],
  "fresh": { "...": "the freshly produced klt drc report, full shape" }
}
```

`status` is `"match"` only when `drift` is empty. `fresh` embeds the
complete report `--rerun` just produced, so a consumer can inspect the
current state without a second invocation.

**PDK selection on the rerun (issue #6986).** A fresh run resolves
`provenance.pdk` when `--pdk`/`--pdk-root` is given; `--rerun` used to
rebuild its request with no PDK selection at all, so a report produced
*with* a resolved PDK always drifted `provenance.pdk` with
`fresh: null` — the sole drift entry even when every verdict-bearing field
agreed. The rerun now resolves the PDK for its fresh run with this
priority: the rerun invocation's own `--pdk`/`--pdk-root` flags first, then
the variant name the committed report itself recorded
(`provenance.pdk.name`) — with `--pdk-root`, `$PDK_ROOT` and the standard
search locations handled by the same resolver a fresh run uses. `$PDK` is
deliberately not a tier: a fresh run never resolves a PDK from `$PDK`
alone (`provenance.pdk` stays `null`), so honouring it on the rerun would
drift or fail a report that reproduces exactly. So the round trip closes:

```
# produce with the PDK resolved ...
klt drc design.gds --deck gf180mcu --pdk gf180mcuD --pdk-root ~/pdks \
    --format json > design.drc.json
# ... and re-verify in full mode with the same flags (exit 0, "match")
klt drc --check design.drc.json --rerun \
    --pdk gf180mcuD --pdk-root ~/pdks --format json
```

A rerun with no flags still re-resolves the recorded variant when the
install is discoverable (`$PDK_ROOT`/standard search locations), whatever
`$PDK` is set to; that install places the report's `$PDK_ROOT/` deck token
(issue #8493), and a run first given `--pdk-root` recovers from the token the
very root it was written against, so the replay writes the same token -- a
relocated PDK verifies with `PDK_ROOT` pointing at its new location, or with
`--pdk-root`. Two rules
keep the replay honest: a report produced with `provenance.pdk: null`
re-runs with no PDK at all — even on a host with `$PDK` set, it stays
`null` exactly as it was produced — and an explicit selection that
resolves to nothing, or names the *other* installed variant of the family,
behaves exactly as on a fresh run: the former is the normal exit-1 error,
the latter drifts on `provenance.pdk.name` (exit 3). Cheap mode
(`--check` without `--rerun`) never resolves a PDK; it stays hash-only.

A scoped run's report records the requested cell as a top-level `top`
string (issue #7000), and `--rerun` replays it for either engine: a report
committed with `--top <cell>` re-checks exactly that cell, so coverage
fields and verdict compare like-for-like even on a stream with
heterogeneous tops. An unscoped run omits the field. **Legacy replay**: a
report committed before #7000 records no `top`, so its rerun uses the
engine's existing default — every top cell for the curated engine (a
per-cell report on a multi-top stream legitimately drifts in its coverage
fields and violation list, the drift this issue was filed for), and the
single-top requirement for `--engine klayout` (a multi-top stream fails
with the standard error envelope, exit `1`). Regenerating the report is
what acquires the recorded name; there is deliberately no `--top` override
on `--check --rerun`, because the replay's scope must be the report's own
recorded evidence, not the re-runner's independent memory of it.

**Violation cap on the rerun (issue #8226).** A report recorded with
`--max-violations N` where the cap bit carries `violations_truncated: true`
and `violations_serialized: N`, on either engine; `--rerun` replays
`violations_serialized` as the fresh run's cap, so an unchanged layout and
deck re-verify as `match` (exit `0`), `N = 0` (summary-only) included.
Before, the replay ran uncapped and every truncated report drifted on
`violations`, `violations_truncated` and `violations_serialized` alone
(exit `3`). A report without the pair — an uncapped run, or one whose cap
was at or above its own count, which is byte-identical to uncapped — still
replays uncapped. Real drift is not masked: a changed total
(`violation_count`, `rule_counts`) even when the first `N` markers are
identical, a total that falls to `N` or below (so the fresh report drops the
truncation fields), and a moved, renamed or re-celled serialized marker all
report `drifted` (exit `3`). A half-present or mistyped pair
(`violations_truncated` not the boolean `true`, or `violations_serialized`
missing, a boolean, not an integer, or negative) fails with the standard
error envelope (exit `1`) rather than replaying uncapped. The cap and the
recorded negative control below replay together; the control run is never
capped. `--max-violations` itself is rejected alongside `--check`, cheap or
`--rerun` (exit `1`): the replay's cap must be the report's own recorded
evidence, the same rule as `--rules`, `--waivers` and `--tile`.

**Per-rule cap on the rerun (issue #12294).** A report that carries
`max_violations_per_rule: N` was capped per rule, so `--rerun` replays `N` as
the fresh run's per-rule cap and ignores `violations_serialized` as a cap (it
is the list's length, not `N`); the two lengths are still compared like any
other field. It must accompany `violations_truncated: true` and a valid
`violations_serialized`, and be a non-negative integer, else the rerun fails
with the standard error envelope (exit `1`). `--max-violations-per-rule` is
rejected alongside `--check`, like `--max-violations`.

**Negative control on the rerun (issue #8217).** A report recorded with
`--negative-control` replays that control first, exactly as a fresh run
does, for either engine: `--rerun` reads `negative_control.file` and
`expected_categories` from the committed report and runs the same deck over
the control before the real layout, so the fresh report carries its own
`negative_control` block and the two compare like-for-like. The curated
engine used to drop the control on replay, so the fresh `negative_control`
was `null` and every controlled report drifted on that field alone (exit
`3`) -- the only way to make full mode pass was to record the report
*without* the control, the opposite of what the flag is for. The file is
resolved **as recorded**: a path given relative on the original run anchors
to the current working directory, so re-verify from the directory the report
was produced in (the same rule `--check` applies to a relative `file`). Two
failure modes are reported as errors, never as a silent `match`: a control
that no longer produces a recorded category (a deck change that stopped
dispatching the rule) fails the rerun with the original run's ``negative
control ... failed on the same deck`` message (exit `1`), and a control file
absent on the checking host fails with an error naming that file as the
recorded negative control (exit `1`) rather than a generic mismatch.

### `--check` on an `--engine both` (crosscheck) report

A committed `klt drc --engine both` envelope (`mode: "crosscheck"`) carries no
top-level `provenance`; each engine's report is nested at `reports.curated` /
`reports.native`. Cheap `--check` understands that shape (issue #4986): it
runs the same hash checks over each embedded report, and `checks[].field`
names carry the engine prefix, e.g. `reports.curated.provenance.input
.content_hash`, `reports.native.provenance.deck.content_hash`, plus the
`...deck.tree.content_hash` and `...waivers.content_hash` fields where the
embedded report recorded them. The positional `<file>` override applies to
both sides (and is needed when the embedded `file` is `scope: "external"`). When `reports.native` is `null` (`comparison.state:
"engine_failed"`/`"native_unavailable"`), only the curated side is checked
and the absent native side never counts as drift. Only input/deck provenance
hashes are verified, not the `comparison` block. `checks[].field` is a
free-form string, so the response `schema_version` is unchanged.

`--rerun` supports single-engine reports only: `klt drc --check <crosscheck
report> --rerun` fails with the standard error envelope (exit `1`) rather than
diffing the wrong shape.

### Exit codes for `--check` / `--rerun`

Both modes reuse the same 0/3 split a normal run uses: `0` when `status` is
`"match"`, `3` when it is `"drifted"` (see "Exit codes" below). A missing or
unparseable `<report.json>` exits `1` with a clean error message, same as
any other application-level failure.

## Cross-validation against magic (independent oracle)

This deck's verdicts are cross-checked against **magic**, a separate geometry
engine with its own independently transcribed open_pdks sky130/gf180mcu rule
decks — issue #2014, pairing #1 of tracking issue #2007. Both engines read the
same GDS bytes; `tests/test_drc_magic_oracle.py` asserts they agree on a clean
corpus cell and on a seeded 0.09 µm met1 spacing violation (same rule, same
place). It is real-binary-gated and skips without `magic` installed;
`.github/workflows/magic-oracle.yml` runs it for real on demand.

What that does **not** prove is as important as what it does: `klt`'s deck is
a curated subset (see "Coverage" above), so the claim is one-directional —
everything `klt drc` flags, magic flags too. `coverage` stays the contract for
what was never checked. See
[`docs/design/magic-oracle.md`](../design/magic-oracle.md) for the full
methodology, the measured results, and the declared shared surface.

## Exit codes

Known zero or unknown execution returns the completed report on stdout with
exit `4`; real violations retain exit `3`. Every code below `1` is assigned
by the common rollup table in
[`../coverage-contract.md`](../coverage-contract.md) (issue #2110), so
`klt drc`, `klt eval`'s DRC gate and `klt signoff` cannot disagree about
what a given report's outcome is.

| Code | Meaning                                                     |
| ---- | ------------------------------------------------------------ |
| `0`  | At least one curated rule ran, with no violations — `status: "clean"`, or `"clean_partial"` when a rule that could have found something did not run (issue #2110; a real result, but not an unconditional pass — see "`coverage.skipped` vs. `coverage.inapplicable`"). Under `--check`: the committed report still holds (`status: "match"`). |
| `1`  | Failed to run — bad file, unknown `--deck`, `--top` names a cell absent from the stream, an empty or unmatched `--rules` token or an unsupported `--rules`/`--list-rules` combination (issue #2768), or engine error (for `--engine klayout`, that includes a deck run `klayout` itself reported an error for: a non-zero exit status or an `ERROR` line in its output, even when a report file was written — issue #1941, opt out with `--allow-deck-errors`; and a deck script that shells out to a command missing from `PATH`, refused before the deck runs — issue #2333, opt out with `--allow-missing-host-tools`). Under `--check`: a missing/unparseable committed report. |
| `2`  | Usage error (missing argument, bad `--format` value, or combining any two of `<file>`, `--check` and `--list-rules`) — from argparse. |
| `3`  | Ran successfully, violations found. Under `--check`: drifted (`status: "drifted"`) — see "`--check` / `--rerun`" above. |

`2` is deliberately **not** reused for "violations found" even though some
DRC tools use a 2-way error/warning split on that code: `2` is already
spoken for by argparse in every other `klt` subcommand, and a script
depending on `klt drc`'s exit code must be able to tell "you typed something
wrong" apart from "the deck ran and found problems" apart from "the tool
itself failed."

**Gate on `status`, not the exit code.** These codes are additive — a
future release may add a new one above `3` — and the exit code is only a
shortcut derived from the payload's own `status` field, which is
authoritative. See [`docs/json-contract.md`](../json-contract.md#exit-codes)'s
"Exit codes" section.

On error (exit 1), a concise message is written to **stderr** and nothing is
written to stdout. No Python traceback is printed — including for an unknown
`--deck` name.

- `--format text` (default): a plain-text line prefixed `klt drc:`.
- `--format json`: the documented JSON error envelope (see
  [`docs/json-contract.md`](../json-contract.md)):

  ```json
  { "schema_version": 1, "error": { "command": "drc", "message": "unknown deck 'nope' (available: gf180mcu, sky130)" } }
  ```

Note that exit code `3` is a per-command extension of the shared exit-code
table: unlike `0`/`1`/`2`, it is specific to `klt drc` and means the deck ran
successfully and the documented success payload *is* on stdout.

## Worked example

See `examples/drc/`: `generate.py` builds `example.gds` (a poly bar
narrower than the minimum width, and a diff shape under-enclosing a licon1
contact — two seeded violations — plus one clean, wide met1 shape), and
`example.drc.json` is the expected output of:

```
klt drc examples/drc/example.gds --deck sky130 --format json
```

minus its `provenance` block, whose `klt_version`/`klayout_version` are
environment-dependent and therefore deliberately kept out of the committed
fixture (the block's own shape is covered by `docs/json-contract.md` and
`tests/test_drc.py::test_json_contract` instead).

Regenerate **both** files with the one script — never by redirecting `klt
drc --format json` into the fixture, which keeps `provenance` and fails the
drift guard `tests/test_drc.py::test_example_gds_matches_committed_json`:

```
uv run python3 examples/drc/generate.py
```

It writes `example.gds` byte-reproducibly (GDS2 wall-clock write timestamps
suppressed) and `example.drc.json` with `provenance` stripped, so a
regeneration on an unchanged tree leaves `git status` clean —
`tests/test_drc.py::test_example_generator_reproduces_committed_fixtures`
guards exactly that.

#### Machine-readable failure codes

A second opinion that *could not run* is distinguishable from bad input
without parsing prose (issue #3076). With `--format json` the error envelope
carries `error.code` (exit stays `1`, so no contract break):

| `error.code` | Meaning |
| ------------ | ------- |
| `klayout_unavailable` | the standalone `klayout` binary is missing or could not be launched |
| `klayout_version_too_old` | the detected version is below `--min-klayout-version` |
| `negative_control_failed` | see "Negative control" |
| `klayout_deck_aborted` | The native deck aborted part-way (issue #5091). For a sequential run, `error.abort` names the last started `deck` and its `deck_file` when logged. For a parallel run, `decks` lists explicitly failed workers and `deck` names a sole failure. The Ruby `message`, offending `symbol` and `location` are included when available. When the GF180 3LM `mslot1` deck aborts on `metal4_drawn`, `error.abort.hint` points to the [deck selectors and their coverage](#gf180-3lm-deck-selection). `error.decks_executed` lists observed starts. |
| `klayout_crashed` | KLayout died by signal before writing a report file (issue #11340). The evidence is a negative exit status or a complete `ERROR: Signal number: N` line in KLayout's output. `error.message` names the signal, keeps KLayout's output and says a rerun may succeed and that a lower deck thread count is worth trying. See [Engine crash: `klayout_crashed` and the deck's thread count](#engine-crash-klayout_crashed-and-the-decks-thread-count). |

Any other failure carries no code — a report that is missing without a
signal, a timeout, an unparseable report. Exit `1` is deliberate: an exit-0
"could not run" is what a CI script could mistake for clean.

The same codes reach the envelope when the failure is raised by a
`--check --rerun` replay (issue #8220): a rerun re-runs the deck, so any
coded failure a fresh run can raise — a recorded negative control that no
longer flags, a crash, say — surfaces with the same `error.code` and the
same exit `1`, and an uncoded one (a missing report without a signal, an
unresolvable deck) still carries no `code` key.

#### Engine crash: `klayout_crashed` and the deck's thread count

**A klayout that dies by signal before writing a report is its own coded
failure (issue #11340).** Two forms count: POSIX reports death by signal as
a negative exit status (`-11`), and klayout's own crash handler instead
prints `ERROR: Signal number: 11` with a backtrace and exits `0`. With no
report file either way, `klt drc --engine klayout` exits `1` with
`error.code` `klayout_crashed`; `error.message` names the signal (`klayout
crashed (SIGSEGV) before producing a report file`) and quotes klayout's
output, so the backtrace stays available. The code is what a script branches
on: before it, an engine crash was an uncoded error a caller could not tell
from a deck that failed before its own `report(...)` without parsing prose.
A missing report with no signal keeps that uncoded error and gets neither
the code nor the guidance below.

The message says what is worth trying, and no more than that:

- **A rerun.** The crash can be intermittent: the run behind #11340 failed
  under host load and the identical invocation succeeded on an immediate
  retry, as it had on an unloaded host before. `klt drc` has no automatic
  retry, and `--repeat N` is not one — any run that raises fails the whole
  invocation — so a caller that wants the loop keys on the code.
- **A lower thread count for the deck.** That run's backtrace ended in a
  worker thread of a deep-mode boolean operation, which is why the thread
  count is a lever worth trying. That is an inference from the backtrace,
  not a confirmed cause: klt does not diagnose the crash.

The thread count is the deck script's to set, through KLayout's DRC
`threads(n)`, so the lever reaches a run only as a `--deck-var` the deck
actually reads — and the global's name belongs to the deck. In the pinned
installs checked for #11340 (open_pdks `f6eeac7`):

| Deck | How it sets the thread count | A `--deck-var` that reaches it |
| ---- | ---------------------------- | ------------------------------ |
| sky130A `sky130A_mr.drc` | `$thr ? threads($thr) : threads(4)` | `--deck-var thr=1` |
| sky130A `sky130A.lydrc` | `threads(4)`, hardcoded; reads no global | none — the count changes only in an edited copy of the deck |
| gf180mcu `gf180mcu.drc` | `threads(opts.threads)`, default `max` | `--deck-var threads=1` |

So `--deck-var threads=1` is **not** a universal fallback: it reaches the
gf180mcu deck and is ignored by both sky130A decks, the default one because
it reads no global at all. `klt pdk decks` lists the `-rd` globals each
installed deck's scripts mention — a static scan and a heuristic, not a Ruby
parser — which is how to find the name. klt records the `--deck-var` set as
`provenance.deck.options` and does not check that the deck read a given one,
so it never claims the count changed; the deck's own output, and whether the
crash repeats, are the evidence.

A crash that leaves a report file is judged by the deck-abort rule above
(`klayout_deck_aborted`, or a tolerated partial report under
`--allow-deck-errors`). The error includes the exit status and quotes any
signal diagnostic KLayout printed. Under `--engine both`, a native crash
that leaves no report appears as `comparison.state` `engine_failed` with
the crash message. `--list-rule-categories` and a `--negative-control`
fixture run keep the crash code on their error envelopes.

#### Deck tree identity

`provenance.deck.content_hash` pins the entry script. When that script pulls
in other files — through literal `require`/`require_relative`/`load`, through
KLayout's own `# %include` preprocessor lines, or through a `__dir__`-relative
directory glob it loads (below) — the report also carries an additive
`provenance.deck.tree`:
`{"file_count", "content_hash", "release"}` — a sha256 over the sorted
(relative path, file hash) pairs of the entry script plus every reachable
include, and `git describe --tags --always --dirty` of the deck's
checkout (`null` if not a git checkout). Single-file decks omit the field.
Computed include paths are not followed. `klt drc --check` re-hashes the tree
and reports `provenance.deck.tree.content_hash` drift. Additive, so
`schema_version` is unchanged (`docs/json-contract.md`: optional fields are
additive).

`# %include` matters because it is how a PDK's native deck is usually built:
a thin driver script plus a directory of rule files, so essentially every
rule lives in an included file (the IHP sg13g2 deck splices in 38 of them).
Each include resolves relative to the file it appears in, and both forms are
followed recursively. `provenance.deck.content_hash` keeps its meaning —
the entry script alone — so a rule-file edit under a `%include` deck shows up
as `provenance.deck.tree.content_hash` drift and nowhere else. Reports
written before `%include` was followed carry no `tree` block for such a deck,
and `--check` keeps comparing only their entry hash until they are
regenerated.

One `%include` form is deliberately not followed: a path built by KLayout's
`$(...)` expression interpolation (`# %include $("rule_decks")/a.drc`). The
path only exists once KLayout evaluates the expression, which a static scan
cannot do, so such a file is left out of `file_count` and the tree hash
rather than guessed at — an edit to it is not drift `--check` can see. The
same already holds for a computed Ruby `require "#{dir}/x"`.

A directory glob is followed in one shape only: `Dir[...]` or `Dir.glob(...)`
over `File.join(__dir__, ...)` of string literals — braces expanded as Ruby
expands them — whose matches the script then `load`s or `require`s inside the
`each` block over them (or over the variable the glob was assigned to). That
is how the gf180mcu runset loads its rules, so no rule file is ever named by
a string literal:

```ruby
deck_paths = Dir[File.join(__dir__, 'rule_decks', '*.{rb}')]
deck_paths.each { |p| load p }
```

`File.dirname(__FILE__)` is accepted as the anchor, and so are `Dir.glob(...)`,
a `do ... end` block and `require` in place of `load`.

Other glob spellings are still not followed, and for them `file_count` is a
lower bound that `provenance.deck.tree` does not flag: a bare literal pattern
(`Dir['rule_decks/*.rb']`, which Ruby resolves against the host's working
directory rather than the deck's own), a pattern with an interpolated or
non-literal segment, and a glob whose matches the script does not load.

A gf180mcu report committed before the glob form was followed carries a
`tree` hashed over 6 files — the entry script and its five helpers, none of
the files under `rule_decks/`. `klt drc --check` re-hashes that tree over the
rule files too, so the hash differs and the report shows
`provenance.deck.tree.content_hash` drift once, even with no rule file edited,
until it is regenerated.

#### Negative control

`--negative-control LAYOUT` (request field `negative_control`) runs the same
deck, with the same options, against a layout you know violates it, before
the real run. What the fixture run inherits from the real run's `top` and
`deck_vars` is described below. Zero violations — or a missing
`--negative-control-categories` entry — fails the run with `error.code`
`negative_control_failed` (exit `1`), because a deck that flags nothing on
known-bad input may not have executed.
On success the report carries `negative_control`:
`{"file", "status": "passed", "violation_count", "rules_found",
"expected_categories"}`, plus `"top"` and `"deck_vars"` when the fixture ran
with its own value of either (below).

A passed control is also the execution evidence the exact-set assertion
(`--expect-rule-categories-file`) accepts for a name the layout under test
did not declare — how a deck that declares a category only when it fires
reaches `clean` (issue #8979; see
[decks that declare a category only on a finding](#finding-only-decks)). On
its own a control never changes coverage: a zero-finding native run with a
control and no assertion is still `coverage_unknown` (exit `4`), because
the caller picks which categories the control must fire.

`--top` scopes the layout under test, not the fixture (issue #8218). When the
fixture does not have that cell and has exactly one top cell of its own, both
engines check it on that cell — so one generic known-bad fixture can be
reused for every block — and the block records the cell actually checked as
`"top": "<cell>"`. The key is absent when `--top` is not given or the fixture
has that cell, so those reports are unchanged. A fixture with several top
cells, or none, still fails, now as `negative control '<LAYOUT>': top cell
not found in stream: <TOP>`; that `negative control '<LAYOUT>': ` prefix is
applied to every other error of the fixture run too, with its `error.code`
kept — only `negative_control_failed`, which already names the fixture, goes
without it. The cell is resolved from the recorded `top` and the fixture file
alone, so a replay of the control resolves the same `top` with no extra
recorded input.

**Deck vars (issue #11765).** The fixture run receives every `--deck-var`
(request field `deck_vars`) exactly as the real run does, except the one you
name as the top-cell variable. `--top` and its fallback never rewrite a deck
var by themselves, because `klt` passes deck vars through as opaque
`-rd` pairs and each deck picks its own names. So a deck that reads the top
cell from such a global (`source($input, $topcell)`) fails on a differently
named fixture:

```
klt drc: negative control 'ctl.gds': ... Cell name BLOCK not found in input layout
```

Name that variable with `--negative-control-top-var` (request field
`negative_control_top_var`), and keep the real layout's value in `deck_vars`:

```bash
klt drc block.gds --engine klayout --deck-file deck.drc --top BLOCK \
    --deck-var topcell=BLOCK \
    --negative-control ctl.gds --negative-control-top-var topcell
```

```json
{
  "file": "block.gds",
  "engine": "klayout",
  "deck_file": "deck.drc",
  "top": "BLOCK",
  "deck_vars": { "topcell": "BLOCK" },
  "negative_control": "ctl.gds",
  "negative_control_top_var": "topcell"
}
```

The deck checks `block.gds` with `topcell=BLOCK` and `ctl.gds`, whose only top
cell is `NEGCTL`, with `topcell=NEGCTL`; the block records
`"deck_vars": {"topcell": "NEGCTL"}`. The fixture's cell is picked by the
`top` rule above: it keeps the real run's value when the fixture has that
cell (no `"deck_vars"` in the block), and otherwise takes the fixture's sole
top cell. This works with or without `--top`. Only the named variable changes,
so the fixture runs under the real run's rule selection. The name must be one
of the run's deck vars and its value a cell of the layout under test, so a
rule switch such as `feol=true` is refused (exit `1`). `--check --rerun` reads
the variable back from `negative_control.deck_vars`.

The curated engine (`--deck`, issue #4320) takes no deck vars and otherwise
behaves identically: the fixture
is checked first with the same `--deck`, `--rules` and `--pdk*` options, and
the block has the same shape. `--waivers` is **not** applied to the fixture
run, so a waiver cannot hide the control's violations. Without the flag the
report carries no `negative_control` block.

`--check --rerun` replays the recorded control for either engine (issue
#8217) -- `negative_control.file`, resolved as recorded (a relative path
anchors to the current working directory), and `expected_categories` -- so a
controlled report re-verifies as `match` instead of drifting on a fresh
`negative_control: null`. A control that no longer fires, or whose file is
absent on the checking host, fails the rerun (exit `1`) rather than passing
silently. See "Full mode (`--rerun`)".

With `--expect-rule-categories-file` in the same `--engine klayout` run, the
fixture's findings are held to that manifest: a name in `rules_found` that
the manifest does not name fails the run (exit `1`) before the real layout
is run, because a rule the deck declares only when it fires is invisible on
a layout that passes it (issue #8982). See "Opt-in rule-category set
assertion".

## Seal-ring coverage

`klt drc` decks carry **no seal-ring or scribe rules** (the `seal` mentions
above are carve-outs only). Seal-ring conformance is checked by
`klt ring-check --pdk` (sg13g2 only; sky130 and gf180mcu report
`not_checked`): see [`ring-check.md`](ring-check.md#pdk-seal-ring-mode------pdk-sg13g2sky130gf180mcu).
