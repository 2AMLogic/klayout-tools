# `klt evidence`

The writer side of the `evidence-record/1` convention defined in
[`../design/sim-evidence-discipline-spike.md`](../design/sim-evidence-discipline-spike.md)
(issue #4044). `klt sim` / `klt pex` stay stateless; this verb consumes a
**finished** report, so it works the same for `--backend batch` runs.

```
klt evidence record REPORT --request REQUEST.json --block B --scope S
    [--subset-reason R] [--supersedes PATH ...] [--root DIR]
    [--extensions FILE.json] [--input PATH ...] [--format text|json]
```

## What it writes

Under `<root>/evidence/sim/<block>/<scope>/`:

- `<id>.json` — the wrapper, where `<id>` is `<YYYYMMDD>-<HHMMSS>-<short-sha>`
  (UTC time; 7-char git short SHA of `--root`'s `HEAD`).
- `<id>.d/<corner>/corner.cir` and `log` — per-corner deck and engine log,
  copied from `corners[].artifacts.deck` / `.log`.

Wrapper fields: `schema`, `recorded_at`, `block`, `scope`, `request_path`
(repo-relative), `request_sha256`, `subset_reason`, `pdk_pin`
(`name`, `expected_deck_content_hash`, from `result.provenance`),
`extraction_pin` (pex reports only), `supersedes`, `git`
(`commit`, `dirty_inputs`, `inputs`), `environment`
(`env_provenance.environment_provenance()`), `artifacts`, `extensions`
(opaque `--extensions` object) and `result` — the report, unmodified.

> **Deliberate deviation from #4044:** the issue asks for `result` as
> "byte-identical embedded JSON". The wrapper embeds the report as a parsed
> object, so `result` is *equal when parsed*, not byte-for-byte identical to the
> report file (key order and whitespace may differ). No value is altered.

## Guarantees

- **Never overwrites** — an existing record exits 1 with
  `error.code: "record_exists"`; there is no `--force`.
- **Git required** — a `--root` that is not a git work tree with a commit is
  `error.code: "not_a_git_repo"`. `dirty_inputs` is true when the request
  (or any `--input`) is modified, staged or untracked.
- **Honest snapshot** — if any corner lacks `artifacts.deck` (the report was
  run without `options.keep_artifacts`), `artifacts.netlist_snapshot` is
  `{"status": "unavailable", "reason": ...}`; the source netlist is never
  substituted. A report written with `klt sim --portable-paths`
  ([#10968](https://github.com/2AMLogic/klayout-tools/issues/10968)) names
  its artifacts directory in `outdir` and writes `artifacts.deck` / `.log`
  relative to it: the writer joins `outdir.path` onto the root of the
  checkout containing `--request` (`scope: "repo"`; `--root` only when the
  request is in no checkout), as the producer measured it, before opening
  them. When the report withheld the
  directory (`scope: "external"`), those paths cannot be placed, and the
  snapshot is `unavailable` with a reason saying so. For a merged report,
  an individual corner's `outdir` supplies the base for that corner.
- **No leaks** — wrapper metadata (everything but `result`) is scanned with
  the `klt env-provenance` rules; a hit exits 1 with
  `error.code: "provenance_leak"` and writes nothing.

## Output

`--format json`: `{schema_version: 1, status: "recorded", record_id,
record_path, git_commit, dirty_inputs, netlist_snapshot, supersedes}`.
Errors use the standard envelope (`docs/json-contract.md`); exit codes are
`0` written, `1` error, `2` usage.

The schema, id format and `validate_record_shape()` live in
`klayout_tools.evidence_record`, shared with the record linter (#4043).

## `klt evidence lint`

The sweep half (issue #4043, survey gap G1): audits every record under
`<root>/evidence/sim/` so chip repos no longer fork their own
`evidence_lint.py`. Toolchain-free and CI-runnable.

```
klt evidence lint [ROOT] [--base REF] [--schema FILE.json]
    [--no-append-only] [--format text|json]
```

| Check | Finding codes |
|---|---|
| Shape (`validate_record_shape`), filename is a record id | `record_unreadable`, `record_shape`, `record_id_mismatch` |
| Append-only: `git diff --name-status REF...HEAD` — any status but `A` under the evidence dir (`HEAD` pointer files exempt). `--base` defaults to `origin/main` | `append_only_violation` |
| Supersession: targets exist, share `<block>/<scope>`, no forks, no cycles, a second record for a scope must supersede; `HEAD` file names an unsuperseded record | `supersedes_missing_target`, `supersedes_scope_mismatch`, `supersession_fork`, `supersession_cycle`, `supersedes_omitted`, `head_mismatch` |
| Sidecar: files named by `artifacts.corners[]` exist; an optional `deck_sha256` / `log_sha256` must match | `sidecar_missing`, `sidecar_hash_mismatch` |
| Verdict: `result.status` is re-derived from the embedded corners with `klt sim`'s own grading rule (`sim.grade_corners`); pex records are not re-derived | `verdict_mismatch` |
| Repo schema (`--schema`) | `schema_violation` |

`--schema FILE.json` is flat and declarative (no code hooks):

```json
{"required_fields": {"rate": "string"},
 "extension_keys": ["rate", "lane"],
 "corner_id_pattern": "^(tt|ss|ff)_\\d+v\\d+_\\d+C$"}
```

`required_fields` names extra top-level wrapper fields and their JSON type;
`extension_keys` restricts the keys of `extensions`; `corner_id_pattern` is
searched against every `result.corners[].corner_id`. Without `--schema` only
the built-in checks run.

Output (`--format json`): `{schema_version: 1, status: "clean"|"findings",
records_checked, base, findings: [{code, record, message}]}`. Exit `0` clean,
`1` findings, or an error envelope (`not_a_git_repo`, `bad_base`,
`bad_schema`), `2` usage. A non-git `--root` needs `--no-append-only`.

**Not covered (follow-up):** `mismatch_lint`-style Monte Carlo evidence
directories keyed by their own SHA-256 manifest are covered only to the extent
they are `evidence-record/1` sidecars (the `*_sha256` check above); a dedicated
manifest check is a follow-up to be filed at `loom:triage`.

## `klt evidence claims`

The document half (issue #5273): checks the READMEs, specs and signoff
summaries that *cite* evidence records, so chips share one checker instead of
each growing a `check_claim_drift.py`. Toolchain-free, fail-closed, no network.

```
klt evidence claims [ROOT] --docs GLOB... [--registry FILE.json] [--format text|json]
```

`--docs` globs are relative to `ROOT` (`**` allowed). A glob that matches no
file is an error (`no_docs`), never a silent pass; so is an unreadable
document, registry or record (`bad_input`).

| Check | Finding code |
|---|---|
| A cited record path (`evidence/sim/<block>/<scope>/<id>.json`, or a mapped legacy path) does not exist | `cited_record_missing` |
| A cited `.md` record has no `.json` twin | `cited_twin_missing` |
| A cited record is not the current head of its chain (same supersession model as `evidence lint`, including the `HEAD` file); the message names the newer record(s) | `cited_record_superseded` |
| A registry row's literal disagrees with the value it points at | `claim_mismatch` |
| A registry row's literal is absent from its document(s) | `claim_literal_not_in_doc` |
| A registry row's pointer, corner or `agg` cannot be resolved, or its `doc` is not in `--docs` | `claim_unresolved` |

### Historical marker

A deliberate citation of an old record is allowed under
`<!-- klt:historical -->`. The marker governs its own paragraph (the run of
non-blank lines around it); placed on the line directly under a Markdown
heading, it governs that whole section, up to the next heading of the same or
higher level.

### Registry (`--registry`)

```json
{
  "claims": [
    {"doc": "README.md", "literal": "1.23",
     "record": "evidence/sim/blk/full/20260201-000000-bbbbbbb.json",
     "pointer": "/gain", "corner": "tt", "agg": "min",
     "decimals": 2, "scale": 1}
  ],
  "mapping": {
    "records": [
      {"path": "records/a.md", "chain": "blk/full"},
      {"path": "records/b.md", "chain": "blk/full", "supersedes": ["records/a.md"]}
    ]
  }
}
```

- `literal`, `record`, `pointer` (RFC 6901 JSON pointer) are required; `doc`
  limits where the literal must appear (default: any `--docs` file).
  Array indexes are plain digits without a leading zero (`/0`, never `/01`
  or `/-1`); the empty pointer cites the whole record, a lone `/` the
  empty-string key.
- `corner` selects the `result.corners[]` entry with that `corner_id` and makes
  `pointer` relative to it; without it the pointer is relative to the record.
- A pointer to a list needs `agg` (`min`|`max`). Numbers are multiplied by
  `scale` (default 1) and rendered with `decimals` places (default: `%g`);
  non-numbers compare as `str()`. A `.md` record resolves to its `.json` twin.
- `mapping.records` lists **legacy** records (plain `records/<id>.md` + `.json`
  twin, predating `evidence-record/1`). Each names its `chain` and the paths it
  `supersedes`; citations of those paths get the exists/twin/superseded checks.
  Unknown keys anywhere in the registry are rejected.

Output (`--format json`): `{schema_version: 1, status: "clean"|"findings",
docs_checked, citations_checked, claims_checked, findings: [{code, doc, record,
message}]}`. Exit `0` clean, `1` findings or an error envelope, `2` usage.


## `klt evidence render`

Fills count/census tables in docs from records (issue #5274), so they stop
being hand-edited on every new append-only record.

```
klt evidence render [ROOT] --docs GLOB... --spec FILE.json [--check]
    [--format text|json]
```

Marked blocks in any `--docs` file (globs relative to `ROOT`):

```
<!-- klt:table id=NAME -->
...generated markdown pipe table...
<!-- /klt:table -->
```

The body between the markers is replaced; text outside blocks is
byte-identical (CRLF docs keep CRLF). The spec is JSON, one entry per `id`:

```json
{"census": {
  "columns": [{"header": "Corner"},
              {"header": "Runs", "format": "int"},
              {"header": "Margin", "format": "{:.2f}"}],
  "rows": [["tt",
            {"record": "evidence/sim/a/full/x.json", "pointer": "/result/n"},
            {"record": "evidence/sim/a/full/x.json", "pointer": "/result/m"}]]}}
```

A cell is a literal string/number or `{record, pointer}`: `record` is a JSON
file relative to `ROOT` (it must stay inside `ROOT`; for legacy `.md` records
point at the `.json` twin) and `pointer` an RFC 6901 JSON pointer -- array
indexes are plain digits without a leading zero (`/0`, never `/01` or `/-1`),
the empty pointer renders the whole record, a lone `/` the empty-string key.
Column `format` is `str` (default), `int`, or `{:.Nf}`. `|` in cell text is escaped.

Idempotent. `--check` writes nothing and exits 1 naming each stale
`doc#id`. Output (`--format json`): `{schema_version: 1, status:
"clean"|"updated"|"stale", check, docs: [{doc, blocks: [{id, status}]}],
stale, updated}`.

Fail-closed (error envelope, exit 1, **nothing written**): a block `id` with
no spec entry, a spec `id` with no block in any doc, an unclosed, stray or
duplicate block, a missing record, a pointer that does not resolve, a format
mismatch, an unreadable doc/spec, or a `--docs` glob matching no file. Exit
`2` is usage. Legacy `.md`-record mapping is deferred to the shared loader of
#5273 (`claims`); this verb reads JSON directly.

## `klt evidence canonicalize`

Emits a `klt` report reduced to **exactly** the fields that verb's
`--check <report> --rerun` compares (issue #5541), so a repo committing a
report as regenerable evidence can commit *this* and diff the whole file,
instead of hand-maintaining a copy of an exclusion list that grows and
nests on every release.

```
klt evidence canonicalize REPORT --kind KIND [--format json|text]
```

- `REPORT` is a `--format json` report, or `-` to read stdin.
- `--kind` is the verb that produced it — `drc`, `lvs`, `erc`, `extract`,
  `synthesize`, `place-and-route`, `equiv` (the verbs with a `--rerun`
  mode). A report carries no field naming its own verb, so the kind is
  required rather than sniffed.
- `--format` defaults to **`json`** here, unlike every other verb: the
  output *is* the document, following the
  [`json-contract.md`](../json-contract.md) precedent "A success payload
  that is itself an input document". `--format text` prints a one-line
  summary instead.

What it removes is the two-piece view `--rerun` builds: the kind's by-path
exclusion set (run-scoped artifact paths, machine-local provenance — the
full shared list is `docs/json-contract.md` "Run-specific fields") and, for
the kinds that have one, the kind's canonicalizer (bookkeeping keys dropped
by name *at every depth* — `run_id`, `script_path`, `blackbox_path`,
`engine_logs`, `elapsed_s`, … — plus `extract`'s `net_id` strip and
anonymous-`$N` net renaming). For LVS reports with `provenance.input.role`
set to `layout`, anonymous device handles in `device.parameter_tolerated`,
`device.parameter_excluded` and `device.parameter_tile_matched` entries become
the JSON object `{"anonymous": true}`
(issue #8736). The view sorts these disclosures by their remaining content
within each category and retains duplicates. The same handles in
`layout_structural_id` of `net_correspondence[]` and `mismatches[].net` take a
name derived from the device's wiring, `$anon<terminal@layout_id+…>`, and
each list is sorted again (issue #10819; the spelling is defined under "Full
mode (`--rerun`)" in [lvs.md](lvs.md), including what it cannot tell apart).
Names such as `$01` and `$２` and explicit SPICE netlist names such as `\$17`
remain strings. Verdict-bearing fields are untouched. A canonical LVS file
committed before this spelling, from a report with such handles in
`layout_structural_id`, differs from today's output although the report did
not change: regenerate it once when upgrading.

For `lvs` and `extract`, the issue #11715 `warnings[]` entry for a
`label_layers` override whose conductor the layout never draws is removed
from both views: it postdates every report that carries such an override,
and whether it fires is fixed by the layout digest, the `label_layers` echo
and the deck, which stay in the comparison. Every other `warnings[]` entry
is compared as before.

For `extract`, `nets_omitted: false` (issue #12481) is left out of the view
and `nets_omitted: true` stays, so a report that predates the key and a
fresh one compare equal. In an `--omit-nets` report `nets[]` is empty,
so the anonymous names to rename are read from `devices[].nets`.

The `extract` view also sorts `single_terminal_nets[]` by the renamed nets,
and renames a `--safe-spice-names` alias only where the renaming rule gives
it to that net, keeping a `_dup<n>` collision suffix. A canonical extract
file committed before this (#12490) can differ from today's output although
the report did not change, if it lists several single-terminal nets, or has
an anonymous net with a collision suffix or with `--parasitics` leg nets
under `--safe-spice-names`, or a cell spelled like such a net's alias
(`n_2`): regenerate it once when upgrading. `--rerun` is not affected,
because it canonicalizes both reports itself.

Guarantees:

- **Relationship with `--rerun` (one-directional).** If two canonical
  views of the same kind compare equal, that kind's `--rerun` reports no
  drift between the two reports. The converse does not hold — `--rerun`'s
  comparison is directional and pair-dependent, while the canonical view is
  the static exclusion set plus per-report normalization alone — so a
  whole-file diff of canonical views is the *stricter* check. The three
  exceptions are documented below: committed-only provenance, DRC's version
  boundary, and the `lvs`/`equiv`/`place-and-route` caveat.
- **One definition.** `src/klayout_tools/evidence_canonicalize.py` is the
  single place a kind is paired with its exclusion set and canonicalizer,
  and every verb's own `--rerun` assembles its payload through it — so a key
  added to a verb's exclusion set reaches this view with no second edit, and
  the two cannot drift apart.
- **Byte-stable and idempotent.** Keys are emitted in sorted order at every
  depth, so the bytes are a function of content alone (two reports whose
  keys were serialized in a different order canonicalize identically), and
  canonicalizing canonical output returns the same bytes.
- `provenance.pdk.ambiguous_sources` (issue #2564 — present only when the
  resolving machine carries more than one PDK store holding the variant) is
  removed for every kind, as is the rest of the machine/tool-build
  provenance.

**Committed-only provenance (#5866).** `--rerun` reports a scalar leaf
under `provenance` that the *committed* report carries and the fresh run
does not as `not_compared`, not drift — a downstream wrapper may splice in
`gds_sha256`, or a different klt build wrote fields this run does not. Each
canonical view keeps the field on the report that carries it, so the two
documents differ while `--rerun` reports `match`. In the other direction —
a leaf the *fresh* report grew and the committed one never had — the same
two canonical views differ and `--rerun` reports `drifted`, except for the
handful of fields the `lvs`/`equiv`/`place-and-route` caveat below names;
whole-file equality cannot express that directionality. Diffing two canonical views
flags committed-only provenance that `--rerun` tolerates: compare documents
that both came from `klt evidence canonicalize`, not a hand-edited report.

**DRC version boundary (#5660).** `provenance.klayout_version_mismatch` is
computed from a different input on each side of #5660, so across that
boundary `klt drc --check … --rerun` drops the flag from the fresh view
(the committed value lands in `not_compared`) and reports `match` — while
each canonical view keeps its own report's flag, so the two canonical
documents differ.

**`lvs`, `equiv` and `place-and-route` caveat.** `klt lvs --check … --rerun`
additionally tolerates fields the *committed* report never carried (issues #1952/#2692 —
e.g. an `options` key a newer build added), and so does `klt equiv --check …
--rerun` for the `coverage` block and `provenance.input.source_hashes` a
report committed before #11252 lacks, and for the
`provenance.input.aux_hashes` one committed before #12330 lacks.
`klt place-and-route --check … --rerun` does so for the
`macros[].lib_content_hashes` a report committed before #12660 lacks. That
tolerance is a property of the *pair* of reports and cannot be expressed on
one, so the canonical `lvs`, `equiv` and `place-and-route` views apply only the
static exclusion set. Consequence: two
canonical views produced by the same build compare exactly, but across a
build that added such a key `--rerun` tolerates the addition and a
whole-file diff of two canonical views does not.

Not covered: `klt signoff --check` (one mode, its own two-stage strip) and
`klt sim` / `klt pex` (no `--rerun` view to mirror).

Committing and checking a canonical report:

```sh
klt drc block.gds --deck sky130 --format json -o drc.json
klt evidence canonicalize drc.json --kind drc > evidence/drc.canonical.json
# later, in CI:
klt drc block.gds --deck sky130 --format json -o fresh.json
klt evidence canonicalize fresh.json --kind drc | diff - evidence/drc.canonical.json
```

Exit `0` and the document on stdout; `1` with the shared error envelope on
stderr (and stdout empty) for a missing, unparseable, or non-object report,
or one whose field shapes the kind's canonicalizer cannot read (e.g. a
report that is not shaped like an `extract` report under `--kind extract`);
`2` for usage errors, including an unknown `--kind`.
