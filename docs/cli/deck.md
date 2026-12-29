# `klt deck`

Identify klayout-tools' built-in DRC/LVS rule decks (`sky130`, `gf180mcu`,
`sg13g2`): report the content hash *this* build ships for a deck (`hash`),
look up which release shipped a given revision (`resolve`, by content hash
or by `(name, version)`, against klayout-tools' own generated release
history, issue #623), report this install's own deck content hash,
structural device-class coverage, and release status directly, with no
input layout needed (`info`, issue #1209), list the rule values a deck
enforces (`rules`, issue #2308), list the drawn-layer predicate set each
of a deck's device classes is recognised by (`devices`, issue #2365), or
compare two deck revisions rule by rule (`diff`, issue #5680).

```
klt deck hash    --deck <name>                              [--format text|json]
klt deck resolve --content-hash <sha256:hex> [--deck <name>] [--format text|json]
klt deck resolve --deck <name> --version <X.Y.Z>            [--format text|json]
klt deck info    [--deck <name>]                             [--format text|json]
klt deck rules   --deck <name> [--rule <id>]                 [--format text|json]
klt deck devices --deck <name> [--class <name>]              [--format text|json]
klt deck path    --deck asap7                                [--format text|json]
klt deck diff    --from <a.json|installed> --to <b.json|installed>
                                                 [--deck <name>] [--format text|json]
```

The verbs are complements: `hash` answers "which deck revision will this
build use?" (issue #1202), `resolve` answers "which release shipped that
revision?" (issue #623), `info` answers "what does this install
actually recognise, right now, with no input layout at all?" (issue #1209),
`rules` answers "what numbers does this deck actually enforce?" (issue
#2308) — the pre-layout question `klt drc`, which needs a stream, cannot
answer — `devices` answers "what must a layout **draw** for one of those
device classes to be recognised?" (issue #2365), and `diff` answers "which
rules changed between two revisions, and in which direction?" (issue
#5680).

## `klt deck hash`

Report the `provenance.deck.content_hash` this build resolves for a built-in
deck — with **no layout file and no check run** (issue #1202).

```
klt deck hash --deck sky130 [--format text|json]
```

The content hash, not the package version, is what pins a run's rule set. But
obtaining it used to require *running a check*, and therefore having some
layout around to run it against: gating on the deck before doing any work
meant a throwaway `klt drc` used as a version probe, and was impossible
outright for a consumer with no layout handy (a CI preflight, a container
smoke test). This answers the same question directly, in one cheap call.

The value is computed by the same code path a real run records
(`klayout_tools._provenance`'s deck block), so it cannot drift from what
`klt drc --deck sky130 <layout>` would report in its
`provenance.deck.content_hash`.

The named pin covers the primary module and the sibling sources declared in
its literal `DRC_RULE_SOURCES` tuple. Add a sibling there when moving curated
rules out of the primary module. The contract describes the digest and the
`sg13g2` and `sky130` pin migration. [Deck provenance](../json-contract.md)

The pin identifies the *checked* rule set. An `unmodeled_rules` or
`unchecked_rules` disclosure list that a deck sources from a sibling not named
in `DRC_RULE_SOURCES` is not guaranteed to be covered, so it can change while
`content_hash` stays the same (the contract's "Coverage disclosures" note).

This excerpt from `klt deck hash --deck sky130 --format json` uses
`sha256:...` for this build's deck hash.

```json
{
  "schema_version": 1,
  "deck": "sky130",
  "content_hash": "sha256:..."
}
```

- `deck` / `content_hash` — the deck name and its `sha256:`-prefixed content
  hash, named exactly as `provenance.deck` names them so a consumer comparing
  against a committed report compares like with like.
- `released` — the full response includes the same tri-state signal as
  `provenance.deck.released`. It is `true` when the generated release-history
  table records the hash, `false` when the table has no matching entry, and
  `null` when the table is missing or malformed. The hash is computed
  independently of the table. See [`../json-contract.md`](../json-contract.md).

An unknown deck name is a clean error (exit 1) through the standard envelope,
and names what is available:

```json
{
  "schema_version": 1,
  "error": {
    "command": "deck hash",
    "message": "unknown deck 'nope' (available: gf180mcu, sg13g2, sky130)"
  }
}
```

This is a question about **this build**, not about release history — pair it
with `klt deck resolve --content-hash <hash>` below to turn the answer into
the release that shipped it, and with [`klt version`](version.md) to identify
the tool build itself.

## `klt deck resolve`

Answers "which klayout-tools git tag/PyPI version shipped *this exact* deck
revision" — the tool-level piece that lets a committed report's pinned
`provenance.deck.content_hash` ([`docs/json-contract.md`](../json-contract.md))
be turned back into "what do I install to reproduce this", without
hand-bisecting this repo's own git history when more than one `klt` build is
installed locally.

**`klt --version` alone does not guarantee two installs run the same rule
set** — the version string identifies the *tool* build, not the DRC/LVS deck
content it ships with a rebuild of that same version (e.g. a local editable
install with an uncommitted deck edit). To confirm two runs actually used
byte-identical rules, compare their `content_hash` — from each run's `klt
drc`/`klt extract` JSON output, or straight from `klt deck hash --deck
<name>` above with nothing to run it against — then use `klt deck resolve
--content-hash <hash>` on the differing hash to identify which release (if
any) each install corresponds to. (Since issue #1202, `klt --version` does at
least distinguish a release from a post-tag build of the same version: see
[`version.md`](version.md).)

- `--content-hash sha256:<hex>` — resolve a deck content hash, e.g. as
  reported by `klt drc --deck sky130`'s `provenance.deck.content_hash`.
  Optionally narrow with `--deck` if the hash happens to collide across deck
  names (never observed in practice, but not structurally impossible).
- `--deck <name> --version <X.Y.Z>` — resolve a deck name + klayout-tools
  package version directly (both required together).

Exactly one query shape per invocation: give either `--content-hash` (with
an optional `--deck` narrower), or `--deck` **and** `--version` together.
Neither, or only one of `--deck`/`--version`, is a documented error (exit 1).

**This same lookup now also runs automatically, at generation time** (issue
#1193): every command that emits a shared `provenance.deck` block
(`klt drc`, `klt extract`, `klt lvs`, and others) includes a `released`
field alongside `content_hash` — `false` when the deck in use is not one
`klt deck resolve` can name a release for, `null` when the table itself
can't be checked. See `docs/json-contract.md`'s "Shared `provenance` block"
section. Running `klt deck resolve --content-hash <hash>` by hand is still
useful to find out *which* release a hash belongs to once `released: true`
confirms one exists.

**Both `klt deck resolve` and `provenance.deck` require a hash you already
have in hand** — normally obtained by running some verb against an actual
input layout first and reading `provenance.deck.content_hash` out of its
JSON report. `klt deck info` (below) closes that gap: it reports this
*install's own* deck hash and structural device-class coverage directly,
with no input layout needed at all — see issue #1209, where two
`klayout-tools==0.2.0` installs (PyPI vs. a from-source checkout) shipped
different `gf180mcu` deck content silently, because nothing surfaced the
difference short of a live extraction diff.

## Resolve-only, not fetch-or-build

`klt deck resolve` looks the query up in a **generated table** — it never
clones, checks out, or builds a historical klayout-tools revision in-process.
Once you have the reported `git_tag`/`package_version`, reproduce against it
yourself:

```bash
pip install "klayout-tools==0.1.0"
# or:
git checkout v0.1.0 && pip install -e .
```

This is a deliberate scope limit (issue #623's "Suggested capability"): an
in-process fetch-and-build mechanism would need the invoking environment to
already have (or fetch) the full klayout-tools git history — which
reintroduces, just automated, the exact friction this command exists to
remove for a PyPI/wheel install that has no such history available at all.

## Reproducing a run under a pinned deck

**A deck `content_hash` is stable only for a fixed `klayout-tools` package
version.** Any release may change a built-in deck's bytes (rules are added or
adjusted), and therefore its hash; there is no cross-release stability
guarantee, and `klt drc` has no option to select a previous deck revision
(that was rejected in #623 — see above). To re-run an old flow with the deck
held constant, pin the **version**, not just the hash:

1. Resolve the pinned hash to the release that shipped it:

   ```bash
   klt deck resolve --content-hash sha256:<pinned> --format json
   # -> "package_version": "X.Y.Z"
   ```

2. Run the verb from that release in a throwaway environment (works without a
   writable tool environment):

   ```bash
   uvx --from "klayout-tools==X.Y.Z" klt drc layout.gds --engine curated --deck sky130 --format json
   ```

3. Confirm `provenance.deck.content_hash` in that report equals the pinned
   hash (or compare against `uvx --from "klayout-tools==X.Y.Z" klt deck hash
   --deck sky130`).

If `klt deck resolve` exits 1 (the hash is unreleased, a dev-edited deck, or
predates the table), no release can reproduce it — re-review and re-pin the
coverage disclosure against the new deck rather than guessing a version.
A recording that came from an unreleased build (`provenance.klt_version` is
`X.Y.Z.devN+g<sha>`) still names its producing build: its
`provenance.klt_reinstall_spec` re-obtains that build, the deck that
produced the hash included, straight from the commit
([`version.md`](version.md#reproducing-a-recorded-pin-issue-3985);
[`lvs.md`](lvs.md#a-verdict-that-flipped-after-a-toolchain-bump-issue-10304)).
Releases note every change to a built-in deck's hash in `CHANGELOG.md` with
the literal phrase `deck hash changes` (search for it).

## `klt deck resolve` output

```json
{
  "schema_version": 1,
  "query": {
    "content_hash": "sha256:3bf7dada5e1dc46d36411c6149a227599f41580edfeb78c00060b5756424f3d3",
    "deck": null,
    "version": null
  },
  "deck": "sky130",
  "content_hash": "sha256:3bf7dada5e1dc46d36411c6149a227599f41580edfeb78c00060b5756424f3d3",
  "git_tag": "v0.2.0",
  "git_commit": "c8e4f8cd77a563cc6f612877f48c1148a556b25c",
  "package_version": "0.2.0"
}
```

- `query` — echoes exactly what was given (`content_hash`/`deck`/`version`,
  each `null` when not part of the query), so a caller doesn't have to keep
  its own request around to interpret the result.
- `deck` / `content_hash` — the matched deck name and its exact
  `sha256:`-prefixed content hash (the same shape and computation as
  `provenance.deck.content_hash`).
- `git_tag` / `git_commit` — the klayout-tools release that shipped this
  exact deck revision.
- `package_version` — the PyPI version string for that same release (i.e.
  `pip install klayout-tools==<package_version>`).

**When more than one release shipped byte-identical deck content** (the deck
simply didn't change between two releases), resolving by `--content-hash`
reports the **newest** matching release — so resolving the
currently-installed build's own deck hash always reports back that same
currently-running version, never a stale earlier release that happened to
ship the same bytes first. Resolving by `--deck`/`--version` is always an
exact, unambiguous lookup regardless.

### Not found

A hash that predates the table's start, was never released, or a
`--deck`/`--version` combination that never shipped, is a clean error (exit
1) via the standard error envelope — never a silent empty/null result:

```json
{
  "schema_version": 1,
  "error": {
    "command": "deck resolve",
    "message": "no known release ships deck 'sky130' at version '99.0.0' (known deck history covers v0.1.0..v0.2.0; known decks: gf180mcu, sky130)"
  }
}
```

## `klt deck path`

Print the absolute path of a deck's **standalone KLayout DRC-DSL script**
(issue #3789), so an installed `klt` (wheel / `uv tool`) can pass it to
`klt drc --engine klayout --deck-file` without a source checkout:

```
klt drc layout.gds --engine klayout \
    --deck-file "$(klt deck path --deck asap7)"
```

Text output is the bare path. JSON:

```json
{
  "schema_version": 1,
  "deck": "asap7",
  "path": "/abs/.../klayout_tools/decks/asap7.drc",
  "content_hash": "sha256:..."
}
```

`content_hash` is the hash of the `.drc` script itself (not the extraction
module `klt deck hash` / `info` report), so a consumer can pin what it
passes to `--deck-file`. Only `asap7` ships such a script today; a
registered Python rule-table deck (e.g. `sky130`) and an unknown name each
exit 1 with an error.

## `klt deck info`

```
klt deck info                # every registered deck
klt deck info --deck gf180mcu # one deck only
```

The example uses a placeholder hash and shows selected device classes.

```json
{
  "schema_version": 1,
  "decks": [
    {
      "deck": "gf180mcu",
      "content_hash": "sha256:...",
      "device_classes": [
        "nfet", "pfet", "bjt", "cap_mim_2f0_m4m5_noshield",
        "cap_nmos_03v3", "cap_pmos_03v3", "resistor", "diode_nd2ps_06v0",
        "diode_pd2nw_06v0"
      ],
      "provides": ["curated_drc", "extraction"],
      "enforced_rule_count": 164,
      "released": false,
      "release": null,
      "unmodeled_rules": ["CO.9", "MSLOT.1", "MT.2b", "MT30.1a"]
    }
  ]
}
```

- `deck` — the deck name.
- `content_hash` — this install's own `sha256:`-prefixed deck source hash
  (the same computation and shape as `provenance.deck.content_hash`). For a
  deck whose `provides` includes `curated_drc` (sky130, gf180mcu, sg13g2,
  sg13cmos5l) the hash covers the primary module and its declared
  DRC rule sources — it is the identical value `klt deck hash` and
  `klt deck rules` report, and `deck info` alone is therefore sufficient
  for a provenance citation (issue #5843); no second command is needed.
  Only `asap7` ships a second, separate artifact, reported as `drc_deck`
  below.
- `device_classes` — the device-class roles this deck is *structurally
  capable* of recognising (`ExtractionDeck.device_classes`) — independent of
  whether a given layout actually contains any device of that class. This is
  the field that would have caught issue #1209 directly: comparing this
  list's contents (not just its `content_hash`) is what distinguishes a deck
  that recognises `diode_nd2ps_06v0`/`diode_pd2nw_06v0` from one that
  predates diode support entirely. It says what the deck **can find**; it
  does not say what a layout must **draw** for one to be found — that is
  [`klt deck devices`](#klt-deck-devices) below.
- `provides` — which capabilities the deck supplies (issue #3783), any of
  `curated_drc` (runnable by `klt drc --deck` and `klt deck rules`),
  `klayout_drc` (a shipped KLayout DRC script, run with `klt drc --engine
  klayout --deck-file`) and `extraction`. `asap7` reports
  `["extraction", "klayout_drc"]`: it has no curated DRC rule table, so
  `klt drc --deck asap7` and `klt deck rules --deck asap7` exit 1 (never a
  false `clean`) and point at the KLayout-script route. The field is
  additive; `schema_version` stays 1.
- `enforced_rule_count` — how many rules the deck's curated DRC rule table
  enforces (issue #5843), the same count as the `rules:` header of
  [`klt deck rules`](#klt-deck-rules). `null` — present, never omitted and
  never `0` — for a deck with no curated rule table (`asap7`), so "a rule
  table that enforces nothing" stays distinct from "no rule table at all"
  (`provides` carries the same distinction). Additive; `schema_version`
  stays 1.
- `released` / `release` — the same tri-state signal as
  `provenance.deck.released` (`true`/`false`/`null`; see above), plus, when
  `true`, the `{git_tag, git_commit, package_version}` of the release that
  shipped this exact hash (the same shape `klt deck resolve` returns).

- `unmodeled_rules` — official foundry rule ids the deck knowingly does **not**
  transcribe (issue #3796), the same static list `klt drc` reports as
  `coverage.unmodeled_rules`; `[]` for a deck that declares none. Sky130
  qualifies the legacy MiM checks `capm.3`–`capm.5` with `(sky130A.lydrc)`
  because their met2/via2 definitions differ from the transcribed met3/via3
  checks in `sky130A_mr.drc`. It also lists the published W11 `hvntm` rows
  `hvntm.6b`, `hvntm.7` and `hvntm.10`, which neither open KLayout runset
  emits (issue #10997). The list is not an exhaustive inventory of the
  published rule tables. For gf180mcu
  this is the thick-MetalTop `MT30.*`, `MT.2b`/`MT.3`/`MT.4` and `MSLOT.*`
  families, plus the Metal1–5 wide-metal `M1.2b`–`M5.2b` and the via
  narrow-line end-of-line `Vn.3c`/`Vn.4b` ids (issue #3968) (the example
  above is abbreviated; the conditional via side overlap `Vn.3d`/`Vn.4c` is
  enforced since issue #10348 and the contact `CO.5a`/`CO.5b`/`CO.6a`/`CO.6b`
  since issue #11309). A clean `klt drc` result covers only the
  modeled rules, not full native-runset coverage. Additive and optional for
  consumers.

- `drc_deck` — present only for a deck that ships a standalone KLayout DRC
  deck file (today `asap7`, `asap7.drc`); omitted, never `null`, for the
  others (issue #3826). It is a different artifact from the deck module that
  `content_hash` hashes, so it carries its own identity:
  `{path_kind, content_hash, released, release}` with the same meaning as the
  top-level fields of those names. `path_kind` is `"packaged"` (the file
  inside this install). `content_hash` is the value
  `provenance.deck.content_hash` reports for a DRC run of that deck, so
  `klt deck resolve --content-hash` resolves it. Additive: `schema_version`
  stays `1`. In text output the two artifacts print on separate lines
  labelled `extraction deck` / `drc deck`.

Omitting `--deck` reports every registered deck in one call — useful for a
"what does this install actually ship" sanity check right after `pip
install klayout-tools` (or a from-source build), before running any
extraction at all. An unrecognised `--deck` name is a clean error (exit 1),
matching `klt extract`'s own "unknown deck" message.

## `klt deck rules`

Report the **numbers a deck enforces** — every registered rule's id,
description, check kind, drawn layers, and distance threshold in micrometres
— with **no layout file and no check run** (issue #2308).

```
klt deck rules --deck sky130                          # every rule in the deck
klt deck rules --deck sky130 --rule poly.width.1      # one rule, by exact id
klt deck rules --deck sky130 --format json
```

`klt drc` reports *violations* and therefore needs a stream; `klt deck info`
reports a deck's identity and device coverage but not its rule table. Neither
answers the pre-layout question — area budgeting, device pitch, whether a
proposed segmentation is drawable at all — that has to be settled *before* any
GDS exists. Answering it used to mean transcribing a constant out of a deck
comment by hand, producing a copy that silently stops tracking the deck the
moment the deck moves, and a citation ("0.15 µm, `poly.1a`") that no reviewer
could re-check mechanically.

This excerpt from `klt deck rules --deck sky130 --rule poly.width.1 --format json`
uses `sha256:...` for this build's deck hash.

```json
{
  "schema_version": 1,
  "deck": "sky130",
  "content_hash": "sha256:...",
  "nominal_dbu_um": 0.001,
  "rules": [
    {
      "id": "poly.width.1",
      "description": "minimum poly width",
      "check": "width",
      "layers": ["poly.drawing"],
      "scope": "poly",
      "value_um": 0.15,
      "value_dbu": 150,
      "limits": {},
      "provenance": {
        "source_repo": "fossi-foundation/open-pdks",
        "source_path": "sky130/klayout/sky130.lydrc",
        "rule_id": "poly.1a",
        "commit": "f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7"
      }
    }
  ]
}
```

- `content_hash` — this install's own deck source hash, the same value
  `klt deck info`/`provenance.deck.content_hash` report. Cite it alongside a
  constant and the citation becomes re-checkable: the next PDK bump changes
  the hash, so a stale transcription is detectable instead of invisible.
- `nominal_dbu_um` — the deck's `NOMINAL_DBU_UM`, the factor `value_dbu` was
  converted by.
- `id` — **this deck's** rule id (`poly.width.1`), following klt's own
  `<layer>.<check>.<n>` convention. The *upstream PDK's* rule number
  (`poly.1a`, `DF.6_LV`) is reported separately as `provenance.rule_id` — the
  two namespaces are deliberately distinct (see
  [`drc.md`](drc.md)'s note that rule ids are a stable public contract).
- `value_um` / `value_dbu` — the rule's distance threshold, in micrometres and
  in the deck's nominal database units. Both are `null` for the check kinds
  that do not use a distance threshold (`area`, `density`, `antenna`,
  `ongrid`, `angle`) rather
  than reporting the unused `0` those rules author as a placeholder — "this
  rule publishes no distance" is a machine-readable answer, not a fabricated
  `0.0`.
- `limits` — the kind-specific numerics for exactly those kinds:
  `area_min_um2`/`area_max_um2`, `density_window_um`/`density_min`/
  `density_max`, `antenna_ratio_max`, `grid_um` (`ongrid`),
  `angle_limit_deg` (`angle`), or `orientation_step_deg` (`edge_orientation`).
  Always present; `{}` for a plain
  distance check, whose one number is `value_um`. Unset bounds are `null`.
  `grid_um` is already a physical micrometre distance on the rule (a
  manufacturing grid, not a deck-nominal-dbu count), so unlike every other
  entry here it is reported unconverted.
- **Rules a deck never transcribed are not listed here.** gf180mcu's `ESD.*` /
  `GR.*` / `EF.*` rules (scopes `ESD`, `GR`, `EF`; issues #3792, #4316) appear
  when transcribed; the
  upstream ids it does not transcribe (`ESD.3b`, `GR.1`, ...) are reported by
  `klt drc` in `coverage.unmodeled_rules`, which is informational and does not
  change `status` (see [`drc.md`](drc.md)).
- `layers` — the drawn layer name(s) the rule reads, in `layer`/`other_layer`
  order (`"poly.drawing"`; the raw `"<layer>/<datatype>"` pair when the deck
  publishes no name for it).
- `layer_refs` — parallel to `layers` (same length and order): one
  `{"name": str | null, "layer": int, "datatype": int}` per entry, so a rule's
  layers map to stream layer/datatype pairs from CLI JSON alone. `name` is
  `null` when the deck publishes none (the `layers` entry is then the raw
  `"<layer>/<datatype>"` string). Additive: `layers` is unchanged, so no
  `schema_version` bump.
- `marker_blind_layers` (top-level) lists area-marker pairs with incomplete
  rule coverage. In sky130, the five latch-up and ESD markers (`81/6`, `81/7`,
  `81/8`, `81/14`, `81/19`) affect no curated rule. The core marker
  `areaid.ce` (`81/2`) limits the ordinary mcon size check (`mcon.width.1`)
  to contacts outside the core. Other core-specific rules remain unmodeled.
  The list covers the whole deck even with `--rule` and is empty for a deck
  that declares none. `klt drc` reports the pairs present in scope in
  `coverage.marker_blind_layers_in_stream` (issues #3815, #10385).
- `layer_table` (top-level) — every `{"name", "layer", "datatype"}` the deck
  names, sorted by `(layer, datatype)`; pinned by the report's `content_hash`.
  sky130 names its latch-up / ESD area markers as the published layer table
  does (issue #10385): `areaid.sf` 81/6, `areaid.sl` 81/7, `areaid.sr` 81/8,
  `areaid.ld` 81/14, `areaid.ed` 81/19. Look one up by its numeric pair: the
  published table also spells the seal-ring row (81/1, not named here)
  `areaid.sl`.
- `ambiguous_names` (top-level) — `[{"name", "pairs": [{"layer", "datatype"}]}]`
  for each name the deck gives to more than one pair (those pairs also appear
  individually in `layer_table`); `[]` when every name is unique.
- `unresolved` (top-level) — `[{"layer", "datatype", "rules": [id, ...]}]` for
  each pair the reported rules read that has no deck name (their `layer_refs`
  entries carry `name: null`), so nothing is silently dropped.
- `scope` — the DRM section or rule-id family this rule implements
  (`coverage.deck_scope`'s per-rule source), or `null` when unscoped.
- `provenance` — the rule's structured upstream citation, or `null` when the
  rule carries no structured provenance yet (its inline comment in the deck
  module remains the only record). `commit` is `""` when the deck pins no
  upstream commit for that citation.

Rules are reported in the deck's own declaration order (stable, not sorted —
it groups rules by layer the way the deck module itself reads).

An unknown `--deck` is a clean error (exit 1) through the standard envelope,
matching `klt deck info`'s. So is an unknown `--rule` id — deliberately an
error rather than an empty `rules` list, since a silent empty result reads as
"this deck has no such constraint", a materially different claim from "you
asked for a rule id that does not exist":

```json
{
  "schema_version": 1,
  "error": {
    "command": "deck rules",
    "message": "deck 'sky130' has no rule with id 'CO.7' (61 rules registered; run `klt deck rules --deck sky130` to list them)"
  }
}
```

Note the deck tables are klt's own curated transcriptions, not the PDK's
executable deck — coverage is the set of rules klt implements, not the full
DRM. `provenance` is what ties each value back to the upstream source it came
from; `klt drc`'s `coverage.deck_scope` answers the complementary "what
sections does this deck claim" question.

`klt deck rules` also carries a top-level `unmodeled_rules` array (issue #3796):
the official foundry rule ids the deck does not enforce, kept apart from the
enforced `rules` list and not narrowed by `--rule`. Text output ends with a
`NOT ENFORCED by this deck` line when it is non-empty. This disclosure list
can change while the report's top-level `content_hash` stays the same (see
the note under `klt deck hash`).

## `klt deck devices`

Report **what a layout has to draw** for each of an extraction deck's device
classes to be recognised — its device-recognition marker layer plus every
per-terminal `requires`/`excludes` predicate, with layer/datatype numbers —
with **no layout file and no extraction run** (issue #2365).

```
klt deck devices --deck gf180mcu                              # every class
klt deck devices --deck gf180mcu --class diode_pd2nw_06v0     # one class
klt deck devices --deck gf180mcu --format json
```

`klt deck info`'s `device_classes` says a deck *can* recognise a
`diode_pd2nw_06v0`. It does not say that doing so requires a `diode_mk`
(115/5) marker over the junction **and** `Pplus` (31/0) + `Dualgate` (55/0)
over its anode — and a layout missing any single member of that set extracts
as `device_count: 0`, which reads exactly like "this layout legitimately
contains no diodes". Before this command the only way to find out which
member was missing was to read `decks/gf180mcu.py`'s `DiodeDevice` entry
field by field, which two separate passes on a real design had to do
(2AMLogic/gf180-drone-fc, its issues #24 and #37).

```json
{
  "schema_version": 1,
  "deck": "gf180mcu",
  "content_hash": "sha256:95c2eb91…",
  "device_classes": [
    {
      "name": "diode_pd2nw_06v0",
      "kind": "diode",
      "marker": { "layer": 115, "datatype": 5, "name": "diode_mk" },
      "marker_expression": null,
      "marker_gated": true,
      "predicate_gated": true,
      "terminals": [
        {
          "name": "anode",
          "layer": { "layer": 22, "datatype": 0, "name": "Comp" },
          "requires": [
            { "layer": 31, "datatype": 0, "name": "Pplus" },
            { "layer": 55, "datatype": 0, "name": "Dualgate" }
          ],
          "excludes": [ { "layer": 12, "datatype": 0, "name": "DNWELL" } ],
          "relation": null
        },
        {
          "name": "cathode",
          "layer": { "layer": 21, "datatype": 0, "name": "Nwell" },
          "requires": [],
          "excludes": [ { "layer": 12, "datatype": 0, "name": "DNWELL" } ],
          "relation": null
        }
      ],
      "required_layers": [ … ],
      "excluded_layers": [ … ],
      "provenance": {
        "source_repo": "google/globalfoundries-pdk-libs-gf180mcu_fd_pv",
        "source_path": "libs.tech/klayout/lvs/rule_decks/diode_extraction.lvs",
        "rule_id": "gf180mcu_fd_pr__diode_pd2nw_06v0",
        "commit": "f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7"
      }
    }
  ]
}
```

- `deck` / `content_hash` — the deck name as given, and this install's own
  deck source hash (the same value `klt deck info`/`klt deck rules`/
  `provenance.deck.content_hash` report). Cite it alongside a transcribed
  layer number and the citation stays re-checkable on the next PDK bump.
- `name` — the `devices[].class` label this class extracts as (the same
  strings `klt deck info`'s `device_classes` lists).
- `kind` — the recognition family: `mos`, `bipolar`, `capacitor`,
  `mom_capacitor`, `mos_capacitor`, `resistor`, `diode`.
- `marker` — the class's device-recognition marker layer, or `null` for a
  markerless (drawn-geometry-only) class or one whose marker is derived.
- `marker_text` — present for CMOS5L’s text-labelled MOS capacitors. Draw this
  string (case-insensitive) on the marker layer at the gate.
- `marker_expression` — `null` unless the marker is a derived `LayerExpr`
  (issue #2860; today only `BipolarDevice.marker` accepts one, and no
  built-in deck uses it). Then it is `{op, name, operands}`: `op` is `"and"`
  or `"not"` (first operand minus the rest), `name` is the derived layer's
  label or `null`, and each operand is a layer object or another node of the
  same shape. Its leaves are folded into `required_layers` (leaves under an
  even number of `"not"` subtractions) and `excluded_layers` (an odd
  number), and `marker_gated` is `true`.
- `marker_gated` / `predicate_gated` — booleans, so "which classes need
  something beyond their own conductor/diffusion geometry" is answerable by
  filtering rather than by reading prose. **Marker- and predicate-gated
  classes are the minority**, which is exactly what makes them expensive:
  every other family a deck recognises is driven off drawn geometry alone,
  so nothing about a layout suggests one family has a prerequisite the
  others do not. `predicate_gated` is `true` when any terminal declares a
  non-empty `requires` — note this is honestly `true` for `pfet` (a PMOS is
  not recognised outside `nwell`) and `false` for `nfet`.
- `terminals` — one entry per recognised terminal:
  `{name, layer, requires, excludes, relation}`. `layer` is `null` for a
  terminal formed by the substrate rather than by a drawn mask (gf180mcu's
  `diode_nd2ps_06v0` anode). Every layer in `requires` must **also** cover
  the region; every layer in `excludes` is subtracted from it. A bipolar
  entry that declares the optional four-terminal `substrate` layer (issue
  #2862) reports a fourth `substrate` terminal after `collector`; entries
  that leave it `None` — every deck shipped today — report the
  three-terminal shape only. A split-terminal resistor (`anode_marker`, issue
  #4312: gf180mcu's `efuse`) likewise reports a third `anode` terminal, on
  that marker layer, after `body` and `terminal`, so the marker appears in
  `required_layers`. `relation` (issue #2863) is `null` for a
  terminal defined by those static layer sets alone — every terminal of
  every shipped class today — and otherwise
  `{"source": <terminal>, "op": "interacting", "extents": <bool>}`: the
  terminal is only the part of its layer that interacts with the same
  device's already-resolved `source` terminal (with `extents: true`, the
  part whose own bounding box does — how a base ring surrounding its
  emitter is attributed to that one device). Bipolar classes only; see
  `TerminalRelation` in `decks/extraction.py`.
- `required_layers` / `excluded_layers` — the flattened union in
  first-mention order (marker first, then each terminal's own layer and its
  `requires`). `required_layers` is the "what am I missing?" list — every
  one of these has to be drawn over the same geometry, and missing any one
  of them fails identically and silently.
- `topology` — `resistor` entries only (issue #2679): how the `body`
  terminal's layer relates to the `marker`. `"overlap"` (the default, and
  every resistor class except the sg13g2/sg13cmos5l poly resistors) means the marker is drawn *on* the
  body conductor and the resistor is their overlap, narrowed by `requires`/
  `excludes`. `"abutting_heads"` (sg13g2's and sg13cmos5l's `rsil`/`rppd`/`rhigh`) means the
  marker layer *is* the resistive body — `requires`/`excludes` narrow the
  marker region — and the `body` layer is only the contact heads: it must
  touch that body in two separate head regions (abutting with zero overlap,
  as IHP's own PCells draw it, or the two ends of a continuous bar the
  marker covers). A body with a missing head, or a gap to one, is not a
  resistor.
- `provenance` — the entry's structured upstream PDK-LVS citation, or `null`
  when it carries none yet (the same shape `klt deck rules` reports).
- Every layer is `{"layer": <int>, "datatype": <int>, "name": <str|null>}` —
  the raw GDS numbering a layout is drawn in, plus the deck's published name
  for the pair when it publishes one (`null`, never a fabricated name, when
  it does not).

`klt extract` reports the same fact from the other end: a junction-diode
region that matches every predicate of a class except one or more members of
this set now produces a `warnings[]` entry naming what is missing, instead of
a silent `device_count: 0` — see
[`extract.md`](extract.md)'s "Marker-gated and predicate-gated device
classes" section.

An unknown `--deck` is a clean error (exit 1) through the standard envelope.
So is an unknown `--class` — deliberately an error rather than an empty
`device_classes` list, since a silent empty result reads as "that class has no
drawn-layer requirements", a materially different claim from "you asked for a
class this deck does not declare":

```json
{
  "schema_version": 1,
  "error": {
    "command": "deck devices",
    "message": "deck 'gf180mcu' declares no device class named 'diode_pw2nd' (declared: nfet, pfet, bjt, …; run `klt deck devices --deck gf180mcu` to list them)"
  }
}
```

## `klt deck diff`

Compare two saved `klt deck rules --format json` reports rule by rule —
the offline answer to the question every pin bump of
`provenance.deck.content_hash` raises: **which rules changed, and in which
direction — added, removed, or re-thresholded?** (issue #5680). That
direction decides whether a new DRC violation means "the layout was always
wrong and the old deck did not check it" or "the deck changed its mind" —
two findings with opposite responses, which a bare hash mismatch cannot
distinguish.

```
klt deck diff --from <a.json> --to <b.json>            [--deck <name>] [--format text|json]
klt deck diff --from <a.json> --to installed           [--format text|json]
```

Each side is a **path to a saved report**, or the literal `installed` for
this build's own rule table — so the common check needs one install, not
two:

```bash
# save the old release's rule table, then diff it against this build
uvx --from "klayout-tools==0.6.0" klt deck rules --deck gf180mcu --format json > a.json
klt deck diff --from a.json --to installed --format json
echo $?   # 0 = identical, 3 = different: a CI pin-bump gate is a bare exit-code check
```

Like every deck verb this is resolve-only: it never fetches, checks out or
installs the other revision (see
[Resolve-only, not fetch-or-build](#resolve-only-not-fetch-or-build)) —
save the other side's report with `uvx` yourself. No network access and no
git history are required at runtime; the comparison is a pure function of
the two reports.

Rules are matched by `id`, never by array position: the rule table is in
deck declaration order (not sorted), so reordering a deck module is not a
change, and a textual `diff` of two reports is order-sensitive noise.

### Report categories

| Category | Meaning |
|----------|---------|
| `added` | rule ids present only on the `--to` side, in either `rules` or `unmodeled_rules` |
| `removed` | ids present only on the `--from` side |
| `changed` | ids enforced on both sides; per id, **only the fields that actually moved**, each with its `from`/`to` value. Every per-rule field `deck rules` emits is compared: `description`, `check`, `layers`, `layer_refs`, `scope`, `value_um`, `value_dbu`, `limits`, `provenance` |
| `enforcement_changed` | ids that moved between `rules` and `unmodeled_rules` in either direction (`from`/`to`: `enforced`/`unmodeled`). This is its own category deliberately: a rule the deck *stopped* enforcing must not read as `removed` — that would be indistinguishable from a deletion — and a rule it *started* enforcing must not read as `added`. It is the coverage-change signal: "the deck changed its mind" vs "was never checked" |
| `deck_level_changed` | envelope-level fields that moved: `nominal_dbu_um` (it rescales every `value_dbu`), `marker_blind_layers`, `layer_table`, `ambiguous_names`, `unresolved` |
| `not_comparable` | fields present on only one side — the expected hazard for a cross-revision tool, since a newer release may carry envelope or per-rule fields an older report predates. Listed (envelope fields, and per-rule `{id, field}` entries), **never** read as a rule change |

Every category key is always present (an empty list/dict when empty), so
"no differences" can be told apart from "never compared". `identity`
records each side's `deck`, `content_hash` and `schema_version`; when both
sides carry the same `content_hash`, `identity.same_revision` is `true` —
reported explicitly rather than left to be inferred from an empty diff.
`summary` carries the per-category counts plus the enforced and unmodeled
rule counts on each side (the coverage denominator's meaning follows
`klt deck info`/`klt drc` coverage: enforced rules of the deck).

```json
{
  "schema_version": 1,
  "status": "different",
  "identity": {
    "from": {"deck": "sky130", "content_hash": "sha256:…", "schema_version": 1},
    "to": {"deck": "sky130", "content_hash": "sha256:…", "schema_version": 1},
    "same_revision": false
  },
  "summary": {
    "added": 1, "removed": 0, "changed": 2, "enforcement_changed": 1,
    "deck_level_changed": 0, "not_comparable": 0,
    "rules_enforced": {"from": 153, "to": 154},
    "unmodeled_rules": {"from": 347, "to": 346},
    "identical": false
  },
  "added": ["poly.width.2"],
  "removed": [],
  "changed": [
    {"id": "poly.width.1", "fields": {"value_um": {"from": 0.15, "to": 0.3}}}
  ],
  "enforcement_changed": [
    {"id": "poly.space.1", "from": "enforced", "to": "unmodeled"}
  ],
  "deck_level_changed": {},
  "not_comparable": {"envelope_fields": [], "rule_fields": []}
}
```

### Identity guards and exit codes

- The two sides' `deck` fields must match: comparing `sky130` to `gf180mcu`
  is a clean error (exit 1, standard envelope), not a diff reporting every
  rule as changed.
- An unreadable path, invalid JSON, or an input that is not a `deck rules`
  report is exit 1 with the offending side named in `error.message`.
- An `installed` side takes its deck name from `--deck` when given, else
  from the other side's own `deck` field — so the one-install recipe above
  needs no flag. Only `--from installed --to installed` (a trivially empty
  diff) needs `--deck` to say which deck.

| Exit | Meaning |
|------|---------|
| `0` | identical — every category empty |
| `3` | different — any category non-empty, `not_comparable` included; the report is still on stdout (the `klt drc` verdict-exit precedent, [docs/json-contract.md](../json-contract.md#exit-codes)) |
| `1` | application error — deck mismatch, unreadable/invalid input, unknown deck for an `installed` side |

`status` is the verdict of record (`"identical"`/`"different"`); the exit
code is the shortcut.

## The generated history table

`src/klayout_tools/decks/_history.json` is a lookup table — one entry per
`(deck, release)` pair, covering every `v*` git tag — mapping
`{deck, content_hash, git_tag, git_commit, package_version}`. It is
**generated, never hand-maintained**: `scripts/generate_deck_history.py`
walks this repo's git tags and hashes the sources declared at each tag.
Releases through v0.9.2 used the primary module alone. Recording one
entry per release (not only when a deck's hash changes) is what makes both
query shapes exact:

- `--deck`/`--version` is a direct dict lookup for any real release — no
  "nearest earlier version" fallback logic at query time.
- `--content-hash` picking the *newest* match (see above) reports the
  currently-running version even when the deck hasn't changed recently.

### Regenerating

Run this once a release has been tagged and pushed (the tag must already
exist in git for the generator to see it), then commit the regenerated file
in a follow-up commit:

```bash
python scripts/generate_deck_history.py
git add src/klayout_tools/decks/_history.json
git commit -m "chore(decks): regenerate deck history table for vX.Y.Z"
```

The release build itself does not wait for that commit: `publish.yml`
regenerates the table for the tag into `$RUNNER_TEMP`
(`--output`, issue #5005) and `hatch_build.py` force-includes it as the
packaged `decks/_history.json`, so a published wheel always carries a row for
its own tag — with the tag's commit, never a placeholder. The committed copy
on `main` may therefore lag behind `git tag` until a follow-up PR like the
one above; `tests/test_deck_history.py` accepts that lag (the table's tags
are a prefix of `git tag`).

Idempotent — re-running it against unchanged tag history reproduces
byte-identical output, so it is safe to run speculatively. A standalone
`<name>.drc` deck file at a tag gets its own entry marked
`"artifact": "drc_deck"` (issue #3826), so a DRC run's
`provenance.deck.released` is `true` for a released `.drc` hash; the
`--deck`/`--version` lookup still returns the deck module's entry. The
already-published `0.7.0` wheel's own history table predates this, so its
`.drc` hash reports `released: false` there.

Coverage is **released** revisions only: an unreleased dev checkout's deck
hash will not resolve until it has shipped in a tagged release — expected,
per the not-found shape above, not a bug.
