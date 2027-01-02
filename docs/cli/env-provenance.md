# `klt env-provenance`

Environment provenance an evidence record can carry **in public, forever**:
repo-relative paths only, a stable pseudonymous host id, and no login/author
field (issue #1254).

```
klt env-provenance emit [--path LABEL=PATH ...] [--repo-root PATH] [--format text|json]
klt env-provenance scan FILE [FILE ...] [--format text|json]
klt env-provenance lint-envelope FILE [FILE ...] [--allow-prefix PREFIX ...] [--json-stream] [--format text|json]
klt env-provenance check-engine FILE [FILE ...] [--klayout-binary PATH] [--format text|json]
```

`scan`, `lint-envelope` (including `--json-stream`) and `check-engine` read
gzip-compressed files such as `report.json.gz`. Detection uses the gzip
header, so renamed files work too. A damaged gzip stream produces a read
error.

The rule this implements is stated in
[`../design-evidence-tiers.md`](../design-evidence-tiers.md) →
"Provenance hygiene in evidence records"; the record wrapper it is written
into is [`../design/sim-evidence-discipline-spike.md`](../design/sim-evidence-discipline-spike.md).

## Why this is a verb and not a convention note

An evidence record is committed, published, and append-only by design — and
its record id embeds a commit SHA, so a record that leaks cannot be rewritten
later without destroying the verifiability that is the reason it was
published. Whatever a harness writes into a record is therefore permanent.

A 2026-08 disclosure read-audit of the public canary repos found ~3,937
committed records carrying three identifier classes, written **by design** by
each canary's own `sim/harness/report.py`:

```
  - PDK: volare `gf180mcuD`, open_pdks `f6eeac7`
    (/Users/<author>/.volare/gf180mcuD, found via search_root:~/.volare)
  - Host: macOS-26.6.1-arm64-arm-64bit-Mach-O (<hostname>)
```

an absolute home-directory path, the dispatch host's name, and (elsewhere)
the author's login. Each harness had its own independently-drifted copy of
that collection code, so there was nothing to patch once — this verb (and the
importable module behind it) is the one implementation those copies converge
on.

## `emit`

```json
{
  "schema_version": 1,
  "host_id": "host-1f4c8a21",
  "os": { "system": "Darwin", "release": "25.6.0", "machine": "arm64" },
  "python_version": "3.12.11",
  "klt_version": "0.2.0",
  "klayout_version": "0.30.10",
  "paths": {
    "pdk": { "path": null, "scope": "external" },
    "netlist": { "path": "sim/bandgap/bandgap.spice", "scope": "repo" }
  }
}
```

- `host_id` — `host-<8hex>`: a salted SHA-256 of the normalised hostname,
  the same opaque-id *shape* the Loom fleet's lease records use. Two runs on
  one machine correlate; the machine is not named. `host-unknown` when the
  hostname cannot be resolved — never fabricated.
  - **Pseudonymous, not anonymous.** The default salt is a fixed constant, and
    the hostname space is small enough to enumerate, so treat this as "the
    record does not name the host", not "the host cannot be recovered by a
    determined reader". Set `$KLT_HOST_ID_SALT` to a project-held value for
    an id that is also unlinkable across projects; the id is stable for as
    long as that salt (and the hostname) are.
  - Normalisation: lower-cased, trailing FQDN dot dropped, a trailing
    `.local` label dropped — macOS reports `robb-pro` or `Robb-Pro.local`
    for the same machine depending on the network, and an id that flips
    between them is not stable. Other domain labels are kept.
- `os` — `{system, release, machine}`: the kernel/arch identity a reproduction
  attempt needs. Deliberately **not** `platform.platform()`, the string the
  audited harnesses concatenated the hostname onto.
- `python_version`, `klt_version`, `klayout_version` — the tool versions.
  `klt_version` is the build identity (the same value
  `provenance.klt_version` and [`klt version`](version.md) carry), including
  a commit/dirty suffix or `+unknown` when it is not a confirmed release.
- `paths` — one entry per `--path LABEL=PATH`, each `{path, scope}`:

  | `scope` | `path` | Meaning |
  |---|---|---|
  | `repo` | repo-relative POSIX path (the root itself is `"."`) | inside the repo |
  | `external` | `null` | outside the repo — **the absolute path is never emitted** |
  | `absent` | `null` | no path was resolved (distinct from `external`) |

  The repo root is the nearest ancestor holding a `.git` entry (a `.git`
  *file* counts, so a linked git worktree resolves correctly). With no repo
  root at all, every path is `external`: the failure mode is losing detail,
  never leaking it.

**Selecting the repo root: `--repo-root PATH`.** Without it the root is
discovered automatically, and the result depends on the current directory:

- **The current directory is inside a checkout.** That checkout is the root
  for every `--path`. A caller that cannot `cd` into the checkout a record
  belongs to — a long-running driver, a library embedded in another tool, a
  record built for a different checkout — therefore gets that checkout's
  paths back as `external`: safe, but a path that *is* in the repo silently
  loses the detail it should have had.
- **The current directory is inside no checkout.** Each `--path` is scoped
  to the checkout that holds it (the nearest `.git` ancestor of the path's
  own directory). Paths from two checkouts both come back `repo`-scoped,
  each relative to *its own* root, so nothing in the report says which
  checkout a path belongs to. Only a path inside no checkout at all is
  `external`.

`--repo-root` names one checkout explicitly, for both cases, and changes
nothing else: relative `--path` values still resolve from the current
directory (nothing is rebased onto the selected root), and only resolved
paths inside it are `repo`-scoped. From checkout A, recording an input that
lives in sibling checkout B:

```
klt env-provenance emit --repo-root "$B" --path input="$B/design/input" \
    --path other="$A/file" --format json
```

```json
"paths": {
  "input": { "path": "design/input", "scope": "repo" },
  "other": { "path": null, "scope": "external" }
}
```

Neither absolute checkout path appears in the report, and omitting the
option keeps the current discovery unchanged. From Python, pass
`environment_provenance(paths=..., repo_root=...)` — the same switch.

**An external input is pinned by identity, not by location.** The audited
line's real content — *which* PDK, at which version — is already carried by
the shared [`provenance`](../json-contract.md#shared-provenance-block) block's
`pdk` (`{name, source, version}`) and `deck.content_hash`. Where a PDK happens
to be installed on one machine reproduces nothing.

### Refusing to emit

`emit` runs its own finished payload through the same scan `scan` uses, with
this machine's hostname, login, and home directory added as identifiers, and
**exits 1 rather than emitting a payload that carries any of them**. That is
what makes the hygiene rule a mechanism rather than a convention: a future
collection bug fails loudly at write time instead of quietly minting another
permanent record. The error names the leak class; the fix is always at the
source of the value, never a redaction of the record.

Exit codes: `0` emitted, `1` a malformed `--path` (must be `LABEL=PATH`) or a
payload that would have leaked, `2` argparse usage error.

## `scan`

Reports home-directory-shaped absolute paths in files that already exist —
e.g. the `sim/**/records/*.md` a pull request adds:

```
$ klt env-provenance scan sim/bandgap/records/20260820T101500Z-9f2c1a3.md
sim/bandgap/records/20260820T101500Z-9f2c1a3.md:12: home-path: /Users/<author>/.volare/gf180mcuD
leaked: 1 leak(s) in 1 file(s)
```

```json
{
  "schema_version": 1,
  "status": "leaked",
  "leak_count": 1,
  "files": [
    {
      "file": "sim/bandgap/records/20260820T101500Z-9f2c1a3.md",
      "leaks": [{ "kind": "home-path", "match": "/Users/…", "line": 12 }]
    }
  ]
}
```

- Patterns, not machine state: `/Users/<name>/…`, `/home/<name>/…` (including
  a CI runner's `/home/runner/…` — the rule is repo-relative paths, not merely
  non-personal ones), and `C:\Users\<name>\…` in either separator style. A
  `~/`-rooted path is **not** flagged: it names no user. A documentation
  placeholder like `/Users/<author>/…` is not flagged either. Because the scan
  is pattern-based it works on any machine, which is the point — a CI runner
  shares nothing with the machine that wrote the record.
- Each Windows home path produces one finding, even when JSON doubles the
  backslashes. Findings preserve the source spelling and physical line number.
- In plain text, `project\t/home/runner/a.gds` is a relative path through a
  directory named `t`. It stays clean when JSON writes the separator as `\\`.
  An actual tab separates paths, as does its `\t` spelling inside a JSON string.
- The scan recognizes JSON strings at the start of a line, after an array or
  object delimiter, or after a quoted key and colon. Escaped quotes and
  whitespace mark path boundaries even if the record ends mid-string.
  If reading an escape would hide a possible Windows user name, the scan
  keeps the literal path unless the escape introduces another home path.
  For example, it reports `C:/Users\tom\test.gds` even though JSON reads
  both `\t` sequences as tabs. This can also flag a JSON string where a
  newline directly follows `C:/Users`.
- Punctuation such as `,`, `;`, `:`, `=` or a single quote stays part of a path
  unless another home path follows it. The second path is then a separate
  finding.
- `kind` is `home-path` for the above, or `identifier` for a caller-supplied
  identifier (hostname/login/home directory) when calling
  `find_leaks(text, extra_identifiers=[…])` from Python. The CLI passes none,
  so a `scan` verdict never depends on who is running it.
- Findings quote the leaking text — that is what makes them actionable, and
  also why **scan output should not itself be committed** to the repo it
  scanned.

Exit codes: `0` clean, `3` the scan ran fine and found leaks (a successful run
with findings, mirroring [`klt drc`](drc.md)'s exit `3`), `1` a file could not
be read (never a silent "clean"), `2` argparse usage error.

## `lint-envelope` (issue #2224)

Reports **any** absolute host path in a committed JSON envelope, naming the
offending *field*:

```
$ klt env-provenance lint-envelope build/gcd.pnr.json
build/gcd.pnr.json: def_path: /Users/someone/work/.klt/place-and-route/gcd.def
build/gcd.pnr.json: gds_path: /Users/someone/work/.klt/place-and-route/gcd.gds
violations: 2 absolute path(s) in 1 file(s)
for a klt lvs, klt drc or klt place-and-route envelope, re-run with request.portable_paths: true so the writer rewrites absolute host paths to a committable form; otherwise replace each with a repo-relative reference or a content hash (…)
```

```json
{
  "schema_version": 1,
  "status": "violations",
  "finding_count": 2,
  "recommendation": "for a klt lvs, klt drc or klt place-and-route envelope, re-run with request.portable_paths: true …",
  "files": [
    {
      "file": "build/gcd.pnr.json",
      "findings": [{ "field": "def_path", "match": "/Users/…/gcd.def" }]
    }
  ]
}
```

### Why this is not `scan`

The two answer different questions and neither subsumes the other:

| | `scan` | `lint-envelope` |
|---|---|---|
| Question | "does this record **name a person or machine**?" | "does every reference in it **still resolve on another checkout**?" |
| Input | arbitrary text (Markdown records, logs) | JSON only (parsed, not grepped) |
| Matches | home-*shaped* paths + supplied identifiers | **any** absolute path, POSIX or Windows |
| Locates a finding by | line number | dotted field path (`macros.1.lef`) |
| Exit `3` means | a disclosure leak | an unreproducible reference |

`/opt/build/out.def` and `/tmp/run-3/top.gds` name nobody — `scan` is right to
ignore them — and still make a regenerated artifact byte-differ on any other
machine. That is the failure mode behind 2AMLogic/gf180-surge#39, where a
committed corpus-scan artifact embedded `/Users/<user>/…` provenance and
regeneration on another checkout produced different bytes. The dotted field
path matters for the same reason: the remedy is field-specific (retype to
`{path, scope}`, or drop the path in favour of a content hash), so a line
number is not actionable on a one-line JSON document.

### Input: one document per file, or `--json-stream`

Each FILE is parsed as a **single JSON document** by default — that is the
contract, and a file holding several concatenated documents (e.g. one
`json.dumps(...)` printed per record) is rejected as `not valid JSON`
(exit `1`), indistinguishable at this surface from a corrupt file. A
repository whose records are legitimately such a document stream opts in
with `--json-stream` (issue #5887): each FILE is then read as **one or
more whitespace-separated JSON documents**, the lint runs over every
document, and each finding gains an additive 0-based `document` key so the
verdict names where the leak lives:

```json
{
  "schema_version": 1,
  "status": "violations",
  "finding_count": 1,
  "recommendation": "replace each absolute host path with a repo-relative reference …",
  "files": [
    {
      "file": "build/records.json",
      "findings": [
        { "field": "def_path", "match": "/Users/…/a.def", "document": 1 }
      ]
    }
  ]
}
```

`field` stays relative to its own document. Default-mode output has no
`document` key. A truncated or corrupt trailing document, an unparsable
one anywhere in the stream, or an empty/whitespace-only FILE is still
exit `1` — never a silent "clean" verdict. Documents may be bare
strings or numbers, and no separator is required between them
(`{"a":1}{"b":2}` parses as two documents); the mode is a JSON document
stream, not [JSON Lines](https://jsonlines.org/) (no newline rules, no
one-document-per-line requirement).

### Rules

- **Two components minimum.** `/Users/rob/x` and `/opt/build/out.def` are
  findings; a lone `/` or a `/VDD`-style hierarchical net name is not.
- **URLs are excised before scanning.** `https://example.com/cli/drc.md`'s
  path component is not a host filesystem path.
- **`~/…` and `$PDK_ROOT/…` are not flagged.** Neither pins a machine: the
  first names no user, the second is a token resolved at read time (the shape
  [`klt synthesize`](synthesize.md) already writes into generated `.ys`
  scripts).
- **`<placeholder>/…` template roots are not flagged** (issue #2230).
  `<path-to-your-checkout>/infra/aws/provision.sh` is an instruction to the
  reader to substitute their own prefix, not a path that resolves anywhere —
  the same reason `$PDK_ROOT/…` is exempt. The exemption is
  *adjacency-scoped*: only the path rooted at the placeholder is skipped, so
  `copy <your-checkout>/infra/run.sh to /Users/rob/bin/run.sh` still reports
  `/Users/rob/bin/run.sh`. The placeholder body may not contain whitespace,
  so an inequality (`a < b and c > d`) cannot swallow a real path between the
  brackets.
- **A `#/…` URI fragment is not flagged** (issue #2230).
  `02-architecture.json#/blocks/ota_buffer` is a relative document reference
  plus an [RFC 6901](https://www.rfc-editor.org/rfc/rfc6901) JSON Pointer:
  `/blocks/ota_buffer` addresses a node *inside* that document, not a
  directory on the host. Only the fragment is excised — an absolute path on
  the document side of the `#` is still a finding.
- **A single-path field holding a relative path is not flagged** (issue
  #10968). In `../results (rev A)/plots/out.svg` the `/` after `)` looks like
  a root to a text scan. Where a report defines a field as exactly one path, a
  single-line value that does not *start* with `/`, `\` or a drive letter is
  relative as a whole and is skipped: the `path` of any
  `{path, scope: "repo"}` object, and `klt sim`'s `netlist`, `models_lib`,
  `staged_files[]`/`staged_includes[].source_path`, `plots[].path`,
  `measurements[].plot`, `requests[].report`/`expected_report`,
  `corners[].artifacts.*`, `corners[].artifacts.plots[].path` and
  `corners[].passes[].raw`. An absolute value there is still a finding, and
  free text is scanned as before.
- **Mapping keys are scanned too.** A dict *keyed* by an absolute path leaks
  exactly as thoroughly as one valued by it.
- **Remote worker observations** (issues #5133 and #7484). The worker's
  PDK root, simulator path, version banner and diagnostics describe the
  execution host. The linter skips `worker_environment` and
  `fleet.<j>.worker_environment` under the simulation report's
  `environment.remote`, and likewise `shards.<j>.worker_pdk`: a split
  deck-list run (issue #9399) keeps each slice's observed PDK block, whose
  `root` is the worker's, on its shard summary, so the worker's root is
  skipped whether or not the run was sharded. In a PEX report, it recognizes the
  `worker_environment` fields under
  `testbenches.<i>.sides.schematic.environment.remote` and
  `testbenches.<i>.sides.extracted.environment.remote`. Other fields,
  including the client simulator path and the remote work directory, still
  receive the usual absolute-path checks.
- **`--allow-prefix` is explicit, never inferred from the environment.** Pass
  `--allow-prefix /usr/share/pdk` for a genuinely machine-wide install root.
  Reading `$PDK_ROOT` instead would make the verdict depend on the linting
  machine, which is exactly what a reproducibility lint cannot do. Prefixes
  match on a path-component boundary, so `/opt/pdk` admits `/opt/pdk/sky130A/…`
  but not `/opt/pdk-scratch/…`.
- **For a `klt`-produced envelope, the first-choice remedy is
  `request.portable_paths: true`** (issue #5795). `klt lvs`, `klt drc` and
  `klt place-and-route` accept it (issues #3798/#8986/#3820): the *writer* rewrites
  every absolute host path in the returned report to a committable form
  (repo-relative `{path, scope}`, `$PDK_ROOT/…`, or a basename), so the record
  lints clean with no declarations and the lint stays decoupled from every
  verb's schema. For `klt lvs`'s runset engine, repo-relative inputs — including
  a relative `--deck-file` — now keep even the default-mode report clean
  (#5795). For `klt drc --engine klayout`, whose default report records a
  packaged deck's install path and the KLayout binary as host paths,
  `--portable-paths` (the flag, or the request field) is the remedy, and the
  rewritten report still passes `klt drc --check` and `--check --rerun`
  (#8986; see [`drc.md`](drc.md) → "Pinning the KLayout application").
  `--allow-prefix` remains the fallback for a genuinely machine-wide
  install root a committer cannot rewrite.

Exit codes: `0` clean, `3` findings, `1` a file could not be read or is not
valid JSON (never a silent "clean"), `2` argparse usage error.

### Wiring it into a repo's CI

**Wired into this repo's CI since issue #2230** — a step in
`.github/workflows/ci.yml`'s `Lint (ruff)` job runs the lint over every
committed JSON artifact under `examples/`:

```bash
git ls-files 'examples/**/*.json' | xargs -r klt env-provenance lint-envelope
```

Note the **empty allow-list**. When #2224 shipped the lint it found 12
findings across 7 committed example artifacts, which is why no gate existed
at first; #2230 cleared all 12 without a single `--allow-prefix`, and keeping
it that way is the property the gate is protecting. Each class was dispositioned
on its own merits rather than blanket-allowed:

| Artifact | Field(s) | Disposition |
|---|---|---|
| `examples/critical-net-mom-fidelity/phase{1,2a,2b}-*.json` | `file`, `netlist_path` | **Content fixed.** They carried the generating worktree's absolute path (`/Users/<author>/…/worktrees/issue-978/…`) — a real leak of the class this lint exists to catch. Rewritten repo-relative; `generate_and_measure.py`'s `_committable()` keeps a regeneration clean. Bonus: `klt extract --check` on those reports now resolves its input and matches, where before it reported `provenance.input.content_hash: null` on every machine but one. |
| `examples/design-centering/{request,sized-device}.json` | `provenance.pdk.root`, `provenance.deck.path` | **Content fixed (placeholder re-spelled).** These are a hand-built, synthetic `klt size` response; the values were the docs placeholder `/abs/path/…`, which is constant across checkouts but indistinguishable from a real host path. Re-spelled `<abs-path>/…` — same meaning, now self-evidently a placeholder, and exempt by the template-root rule above. |
| `examples/design-pipeline/03-blockspec.json` | `input_ref` | **Lint fixed (false positive).** `02-architecture.json#/blocks/ota_buffer` is a JSON Pointer into another document, never a directory. |
| `examples/sim-batch/matrix-batch.request.json` | `batch.provision_script_path` | **Lint fixed (false positive).** `<path-to-your-2am-checkout>/infra/aws/…` is a template root the reader substitutes into, and the path is on a *remote* batch host besides. |

The gate covers committed **JSON artifacts** only, not prose: the `/abs/path/…`
placeholder this repo's docs use throughout (`docs/cli/techmap.md`,
`docs/cli/synthesize.md`, and others, inside fenced response examples) is
untouched and stays the convention there. Only a value that ships as a
committed `examples/**/*.json` byte needs the `<abs-path>/…` spelling, because
only those bytes are what the gate reads.

The general lesson: reach for a content fix when the value really is this
machine's path, for a lint fix when the value was never a host path at all,
and for `--allow-prefix` only for a genuinely machine-wide install root. A
downstream repo committing flow evidence that cannot clear its history the
way this repo did should gate its *newly-added* records instead:

```bash
git diff --name-only --diff-filter=A origin/main...HEAD -- '*.json' \
  | xargs -r klt env-provenance lint-envelope --allow-prefix "$PDK_ROOT"
```

## `check-engine` (issue #8511)

Compares each committed report's recorded KLayout engine version with the
engine **this environment would use**, so drift under an unchanged
`klayout-tools` pin is detectable from the report itself.
`klayout-tools` declares `klayout>=0.30` — a floor, not a pin
([`design/klayout-engine-version-pin.md`](../design/klayout-engine-version-pin.md))
— so `klayout-tools==X` resolves whichever `klayout` wheel is newest on the
day, and a report's `provenance.klayout_version` is not re-derivable from the
klt pin alone. `provenance.klayout_version_mismatch` does not answer this: it
compares the running engine with the version klt was *tested against*, not
with the version a *report* recorded, and `--rerun` excludes the field as
volatile.

```
$ klt env-provenance check-engine reports/drc.json
reports/drc.json: mismatch (standalone klayout 0.30.14 recorded, 0.30.12 running; pip wheel 0.30.13 recorded, 0.30.14 running (mismatch))
  to reproduce the engine that ran this deck: point --klayout-binary/$KLT_KLAYOUT_BINARY at (or install) a KLayout 0.30.14 application (https://www.klayout.de/build.html); --with klayout== pins the pip wheel, which does not select this engine -- see docs/cli/drc.md, 'Pinning the KLayout application'; the pip wheel differs too: to run klt itself under the recorded wheel: uvx --from "klayout-tools==0.9.1" --with "klayout==0.30.13" klt ...
mismatch: 1 file(s), 1 not matching (running: klayout wheel 0.30.14; standalone klayout 0.30.12 at /usr/bin/klayout)
wheel comparison: mismatch
```

```json
{
  "schema_version": 1,
  "status": "mismatch",
  "wheel_status": "mismatch",
  "environment": {
    "klayout_wheel_version": "0.30.14",
    "klayout_binary": "/usr/bin/klayout",
    "klayout_binary_version": "0.30.12"
  },
  "file_count": 1,
  "files": [
    {
      "file": "reports/drc.json",
      "engine": "binary",
      "recorded": "0.30.14",
      "actual": "0.30.12",
      "status": "mismatch",
      "wheel": { "recorded": "0.30.13", "actual": "0.30.14", "status": "mismatch" },
      "remedy": "to reproduce the engine that ran this deck: point --klayout-binary/…"
    }
  ]
}
```

### Which recorded version is the engine

It depends on the report, and `check-engine` reads the provenance contract
rather than assuming one axis ([`drc.md`](drc.md) → "Engine" → `klayout`,
issue #5660):

| Report | `provenance.klayout_version` | `provenance.klayout_module_version` | Engine comparison | Wheel comparison |
|---|---|---|---|---|
| **Binary-backed** — carries `klayout_module_version` (`klt drc --engine klayout`; `--engine klayout-runset` of `klt lvs`/`klt extract` since #9670) | the standalone application's own `-v` | the pip wheel | recorded `klayout_version` vs the **selected application's** own `-v` | recorded `klayout_module_version` vs the running wheel |
| **Legacy standalone DRC** (including v0.9.2) | the pip wheel | absent | `unrecorded` (exit 3) | recorded `klayout_version` vs the running wheel |
| **Wheel-backed**, including LVS with `engine: "klayout"` | the pip wheel | absent | recorded `klayout_version` vs the **running wheel** | not applicable (`wheel` is `null`: the wheel already *is* the engine comparison) |
| Neither field | — | — | `unrecorded` | — |

`klayout-runset` reports (`klt lvs`, `klt extract`) are binary-backed since issue #9670:
`provenance.klayout_version` is the application the runset ran under (the value
`provenance.runset.klayout_application_version` also records) and the wheel is in
`provenance.klayout_module_version`. A runset report written before #9670 recorded the wheel
in `klayout_version` and carries no `klayout_module_version`, so it is compared as
wheel-backed, as it always was.

The application is selected exactly as `--engine klayout` selects it —
`--klayout-binary PATH`, then `$KLT_KLAYOUT_BINARY`, then `klayout` on `PATH`
— and probed once per invocation, and only when a binary-backed report is in
the batch: a wheel-backed check never needs a `klayout` application installed.
The `-v` probe is the one `--engine klayout` runs, so it honors the same
`$KLT_KLAYOUT_PROBE_TIMEOUT_S` budget (default `15` s, see
[`klt drc`](drc.md); an invalid value falls back to the default with a
warning).

Comparing `klayout_version` with the running wheel on a binary-backed report
gets the wrong answer at both ends. With one report recorded under application
`0.30.14` and wheel `0.30.13`:

| Current application | Current wheel | `status` (exit) | `wheel.status` | What moved |
| --- | --- | --- | --- | --- |
| 0.30.14 | 0.30.13 | `match` (0) | `match` | Nothing — the environment that wrote the report. A wheel comparison would have called it a mismatch. |
| 0.30.14 | 0.30.14 | `match` (0) | `mismatch` | The wheel only; the application matches. |
| 0.30.12 | 0.30.14 | `mismatch` (3) | `mismatch` | Both components. A wheel comparison would have called it a match. |
| 0.30.12 | 0.30.13 | `mismatch` (3) | `match` | The application only — the wheel matches, the engine that ran the deck does not. |

**The exit code follows the engine comparison**; `wheel` is a labelled
compatibility observation (klt's own Python-side processing — reading the
layout, parsing the deck's RDB — runs on the wheel) and never fails the gate on
its own. `--with klayout==Y` pins the wheel axis only; it cannot select the
application a foundry deck runs on.

### Fields

Per file (`files[]`):

- `engine` identifies the comparison target as `"binary"` or `"wheel"`.
  Legacy standalone DRC violation reports and rule-category listings
  identify the binary and record only the Python wheel version. A document with no engine identity or version yields `null`.
- `recorded` / `actual` — the engine versions compared. `actual` is `null`
  when the current engine could not be determined.
- `status` — the engine comparison, and what the exit code follows:
  `match`, `mismatch`, `unrecorded` (the report lacks a usable version for
  the comparison target, including standalone DRC reports that recorded only
  the Python wheel) or `unresolved` (the report records
  a version but the current engine reported none — no `klayout` application
  resolves, or the probe failed).
- `wheel` — `{recorded, actual, status}` for a binary-backed report, `null`
  otherwise. Same four statuses; informational.
- `remedy` — `null` when everything matched. Otherwise it names the axis to
  fix: a wheel mismatch prints the recorded-engine recipe
  `uvx --from "<reinstall_spec>" --with "klayout==<recorded>" klt ...` (the
  build's `reinstall_spec`, or the bare `--with` constraint when the running
  build is not reinstallable — never a fabricated command); an application
  mismatch says to point `--klayout-binary`/`$KLT_KLAYOUT_BINARY` at a
  KLayout `<recorded>` application.

Top level:

- `status` — the worst per-file engine status, ranked `mismatch` >
  `unrecorded` > `unresolved` > `match`.
- `wheel_status` — the same over the binary-backed files' `wheel.status`;
  `null` when the batch has none.
- `environment` — what was compared against: `klayout_wheel_version` (the
  running pip wheel), and `klayout_binary` / `klayout_binary_version` (the
  selected application and its own `-v`; both `null` when nothing was probed).

Exit codes: `0` every file `match`, `3` the check ran and a file was not
(`mismatch`, `unrecorded` or `unresolved` — a gate that passes when nothing
could be compared is not a gate), `1` a file could not be read or is not valid
JSON, or a `--klayout-binary` / `$KLT_KLAYOUT_BINARY` that is not runnable
(the same error `--engine klayout` raises; it never falls back to `PATH`),
`2` argparse usage error.

### Wiring it into a repo's CI

```bash
git ls-files 'reports/**/*.json' | xargs -r klt env-provenance check-engine
```

Run it in the environment that regenerates the reports, after pinning the
engine axis per [`version.md`](version.md#pinning-the-klayout-engine-version):
a binary-backed report also needs the application (`KLT_KLAYOUT_BINARY=…`)
that produced it, or the check reports `unresolved` rather than a match.

**Not covered.** `klt lvs` / `klt extract --engine klayout-runset` reports
record the pip wheel in `provenance.klayout_version` and the application's
version separately in `provenance.runset.klayout_application_version`; for
those `check-engine` is a wheel comparison only. Nothing here compares
`klt_version`, `provenance.pdk`, or a deck hash — that is
[`klt drc --check`](drc.md) and [`klt extract --check`](extract.md).

`check_engine_files()` in `klayout_tools.env_provenance_check_engine` is the
importable form (same payload, no subprocess).

## Using it from a harness

A Python harness should import the module rather than shell out — same
payload, no subprocess:

```python
from klayout_tools.env_provenance import environment_provenance, render_text_lines

env = environment_provenance(paths={"pdk": pdk_root, "netlist": netlist_path})
record_body.extend(render_text_lines(env))  # or embed `env` in the record JSON
```

`render_text_lines()` is a shared courtesy rendering (one line per fact) so
every harness's record reads the same and no harness re-derives — and
re-leaks — the same facts on its own:

```
host: host-1f4c8a21 (Darwin arm64, release 25.6.0)
python: 3.12.11
klt: 0.2.0 (klayout 0.30.10)
path pdk: <outside repo>
path netlist: sim/bandgap/bandgap.spice
```

`env_provenance_walk.common_repo_root(paths, find_repo_root=...)` (issue #5631) picks
one repo root for a verb that records several input paths (the outermost when the
inputs sit in nested repos), so every `{path, scope}` field in one report shares an
anchor; `klt lvs` uses it for `layout` and `reference`.

### Redacting a foreign payload: `scrub_payload` (issue #5828)

A harness that embeds a `klt` response verbatim in a committed record can
redact it with one call instead of hand-rolling a JSON walk:

```python
from klayout_tools.env_provenance import find_absolute_path_fields, scrub_payload

clean = scrub_payload(resp, [("/tmp/run1/work", "<WORK>"), ("/tmp/run1", "<RUN>")])
assert not find_absolute_path_fields(clean)  # same check as `lint-envelope`
```

- `subs` is an ordered `(host_root, tag)` list, applied in order to every string
  **value and mapping key** (list the longest root first when roots nest).
- Roots match on path boundaries: `/tmp/a` rewrites `/tmp/a/x` to `<TAG>/x` but
  leaves `/tmp/ab/x` alone. A trailing `/` on a root is ignored.
- Returns a new structure (tuples become lists); the input is not mutated and
  non-string scalars pass through. Two keys that collapse to the same string
  raise `ValueError` rather than silently dropping a value.
- Nothing is special-cased: remote `worker_environment` observations are
  rewritten if you name their roots, and untouched otherwise.
- To verify the result use **`lint-envelope`** (or `find_absolute_path_fields`),
  not `scan`: `lint-envelope` flags any absolute path including `/tmp/…`,
  `/root/…` and `/var/…`, whereas `scan` matches home-shaped roots only
  (`/home`, `/Users`, `C:\Users`) by design, so a clean `scan` says nothing
  about non-home roots.

A tool-binary field is the everyday case: `klt drc --engine klayout` records
the resolved binary in `environment.klayout_binary` on every run
([`drc.md`](drc.md) → "Pinning the KLayout application"). For a report you
are about to produce, re-run that verb with `--portable-paths` (issue #8986):
the binary is then recorded by basename, with `klayout_binary_sha256` beside
it, and a packaged deck as `klayout_tools/decks/<name>` — clean under an
empty allow-list with nothing to scrub. For a payload that was not written
that way — an older report, a foreign tool's envelope, a
`--list-rule-categories` listing — `scrub_payload` is the fallback, and
`scrub_payload(resp, [("/usr/bin", "<KLAYOUT_BIN_DIR>")])` rewrites
`/usr/bin/klayout` to `<KLAYOUT_BIN_DIR>/klayout` — clean under an empty
allow-list.

Also exported: `opaque_host_id()`, `repo_relative_path()`, `find_repo_root()`,
`find_leaks()`, `scan_files()`, `find_absolute_path_fields()`,
`lint_envelope_files()`, and `render_path_field()` (the same
per-field `{path, scope}` -> text rendering `render_text_lines()` uses
internally, exported so a `--format text` renderer for a *different* command
— e.g. `klt pex`/`klt sim`'s own `layout`/`netlist`/`reference_netlist`/
`request`/`schematic_netlist`/`checkpoint_path` fields, issue #1261 — can
reuse it instead of re-deriving the same three-way rendering) — a harness
that formats its own records can use just the pieces it needs.

For a field a record may not carry at all, the sibling module
`env_provenance_render` adds the optional-field policy on top:
`render_optional_path_field(value)` (issue #8935) hands a `{path, scope}`
object or a non-empty string to `render_path_field()` and returns `None` for
anything else — `None`, an empty string, a wrongly typed value — so the caller
omits the line instead of printing `<unresolved>`, `None`, or a traceback. An
*empty* mapping still renders `<unresolved>`: a field the record carries but
could not resolve is announced, where a missing field is not. `klt report`'s
DRC, LVS and measurements sections render their
`file`/`layout`/`reference`/`netlist` through it.

## Non-goals

- **Existing records are never rewritten.** A record id embeds a commit SHA;
  rewriting a published record breaks the verifiability that is the reason the
  evidence exists. This verb changes what the *writer* produces from now on.
- **Not a secret scanner.** `scan` looks for identifier-shaped paths in
  evidence records. It is not a credential scanner and is not a substitute for
  one.
- **`scan` is not wired into this repo's CI.** It is a tool a repo points at
  its own newly-added records; deciding which paths to gate on (and what to do
  about records that predate the rule) belongs to the repo doing the gating.
  (`lint-envelope` *is* wired in, over `examples/**/*.json` only — see "Wiring
  it into a repo's CI" above. That is a decision this repo made for its own
  tree, not a default the verb imposes on a consumer.)
- **`lint-envelope` does not rewrite anything.** It reports the field; the fix
  (re-run the `klt` verb with `portable_paths: true`, retype to
  `{path, scope}`, or drop the path for a content hash) is a
  per-field contract decision — see
  [`../json-contract.md`](../json-contract.md) → "Path fields: envelope vs. plain string".
