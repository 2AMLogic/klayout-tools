# `klt version`

Report which klayout-tools build is running — its version, the git commit it
was built from, and whether that commit is this version's release tag
(issue #1202) — plus the KLayout engine version actually resolved and the
version this build/commit was tested against (issue #1490).

```
klt version [--format text|json] [--require COMMAND[,COMMAND]...] [--require-option QUERY]
klt --version            # same one-line string as `klt version --format text`
```

## The version *is* the identity (issue #2823)

`pyproject.toml` declares only a `base-version` (under `[tool.hatch.version]`)
— the release a checkout is at or working towards. Every wheel and sdist
computes its actual distribution version at build time from that base plus
the git facts of the checkout it was built from
(`src/klayout_tools/_version_scheme.py`, shared by the build and the
runtime):

| Build | Distribution version (`klt --version`, `pip`, `importlib.metadata`) |
|---|---|
| Clean tree exactly at the base's release tag `vX.Y.Z` | `X.Y.Z` |
| Any commit after that release tag | `X.Y.(Z+1).devN+g<12-char sha>` |
| A commit before the base has been tagged (base already bumped for the next release, or the tag is not visible to the build) | `X.Y.Z.devN+g<sha>` |
| Either of the above with uncommitted changes to tracked files | `…+g<sha>.dirty` |
| No recoverable git provenance at all | `X.Y.Z.dev0+unknown` |

`N` is the number of commits since the base's release tag when that tag is
an ancestor of the build commit; otherwise since the nearest tag reachable
from it; otherwise the total number of commits reachable from it. A shallow
clone can therefore report a smaller `N`, never a release.

**Ordering.** `X.Y.Z` < `X.Y.(Z+1).dev1+…` < `X.Y.(Z+1).dev2+…` < `X.Y.(Z+1)`.
A dev build of a not-yet-tagged base, and an unknown build, sort *before*
that base — neither can prove it is at or past it.

**A tagged release reports the bare `X.Y.Z` it always did** — the regression
guard for anything already parsing `klt X.Y.Z`.

### Exact pins (`klayout-tools==X.Y.Z`)

Only a clean build at the release tag carries the bare public version, so a
PEP 440 `==X.Y.Z` specifier can be satisfied by nothing else. Every other
build differs in its *public* version (the `.devN` segment), not merely in
its `+local` segment — which matters, because PEP 440 matching ignores the
local segment: before issue #2823 the wheel metadata of a post-tag build
declared plain `X.Y.Z` and only `klt`'s *output* added `+g<sha>`, so a dev
build already installed as a `uv` tool, or sitting in a resolver cache,
silently satisfied `uvx --from "klayout-tools==X.Y.Z"`. Builds made before
#2823 still behave that way; only builds made after it are fixed.

Dev versions are PEP 440 pre-releases, so a resolver never picks one for an
unpinned or range request unless asked (`--prerelease allow` / `--pre`) or
pinned to it exactly.

### Which artifact is running, and where it came from

The identity is a function of the installed **distribution** only: the
version is in its metadata and the git facts are in the
`klayout_tools/_build_info.py` record built into it. Running one installed
artifact through `uvx`, `uv run --no-project --with …`, or its own `klt`
console script reports the same identity; resolver cache state decides
*which* artifact runs, never what that artifact reports. Two invocations that
report different identities ran two different artifacts.

What standard wheel metadata cannot tell you is the **index or origin** an
artifact was installed from (PyPI, a local `--find-links` directory, a
`git+` URL, a cache). `klt` does not record it. Where that matters, the
installer's own records are the source (`uv pip show`, the `direct_url.json`
PEP 610 file in the installed `.dist-info` directory for URL/VCS installs).

## `klt version --format json`

```json
{
  "schema_version": 1,
  "version": "0.2.1.dev7+g4f1c8a9b2d3e",
  "package_version": "0.2.1.dev7+g4f1c8a9b2d3e",
  "git_commit": "4f1c8a9b2d3e5f60718293a4b5c6d7e8f9a0b1c2",
  "git_tag": null,
  "dirty": false,
  "is_release": false,
  "reinstall_spec": "klayout-tools @ git+https://github.com/2AMLogic/klayout-tools@4f1c8a9b2d3e5f60718293a4b5c6d7e8f9a0b1c2",
  "grading_ruleset_id": "sha256:1a2b3c4d5e6f...",
  "klayout_version": "0.30.12",
  "klayout_version_expected": "0.30.10",
  "commands": [
    {"name": "arith-gen", "summary": "…"},
    {"name": "…", "summary": "…"}
  ]
}
```

- `version` — the identity-bearing version string above, also recorded as
  `provenance.klt_version` in reports.
- `package_version` — the installed distribution version
  (`klayout_tools.__version__`, i.e. `importlib.metadata.version`). For every
  built distribution (wheel, sdist, `git+` install) it **equals `version`**.
  It can differ only for an editable/source install, whose `version` is
  recomputed live from the checkout while its metadata was computed when it
  was installed (`uv sync` rebuilds it when the commit or tags move, not when
  files are merely edited, so typically only `.dirty` differs).

  **Contract change (issue #2823):** `package_version` used to be the static
  base version for *every* build (`0.2.0` on a post-tag build too) and
  equalled `version` only when `is_release` was `true`. It is now whatever
  the distribution itself declares, so a non-release build's
  `package_version` carries the same `.devN+g<sha>` form as `version`. The
  field's definition (`klayout_tools.__version__`) and type are unchanged, so
  `schema_version` stays `1`; a consumer that read `package_version` to
  recover the bare release number should use `is_release`/`git_tag` instead,
  or strip the PEP 440 dev/local segments.
- `git_commit` — the commit the build was made from, or `null` when
  unrecoverable.
- `git_tag` — the tag the build sits exactly on, or `null`. A tag belonging to
  a *different* version is reported here but does not make `is_release` true.
- `dirty` — whether *tracked* files in the tree had uncommitted changes at
  build time (`null` when unknown). Untracked files are deliberately not
  considered (issue #2248): a `git+<sha>` install clones into a scratch
  checkout a package manager can itself litter with bookkeeping files (e.g.
  `uv` writes its own checkout-completion sentinel into the tree before the
  build runs), which previously made a clean, immutable, sha-pinned revision
  misreport as dirty.
- `is_release` — **tri-state**, mirroring `provenance.deck.released`
  (see [`../json-contract.md`](../json-contract.md)): `true` for a confirmed
  release build, `false` for a confirmed non-release build, `null` when the
  question is unanswerable. A consumer gating on "this is a release" must
  require `is_release === true`; `null` is not a weaker `true`.
- `reinstall_spec` (issue #3985) — a spec for `uvx --from` / `pip install` that
  re-obtains this build, or `null` when it cannot be re-obtained. `is_release:
  true` gives `klayout-tools==<version>`; a clean build with a recorded
  `git_commit` gives `klayout-tools @ git+https://github.com/2AMLogic/klayout-tools@<git_commit>`;
  a dirty tree or a build with no recorded commit (`…dev0+unknown`) gives
  `null`, and `klt version` text then prints a `not reinstallable` note to stderr (stdout stays the one-line version).
  Additive; `schema_version` stays `1`.
- `grading_ruleset_id` (issue #2216) — **a `klt` version string alone does
  not identify the grading build.** Three installs can report the exact same
  `version`/`git_commit` yet grade a `klt signoff --manifest`/`--fleet`
  tier-verdict report by different rules — a registry wheel built from a
  release tag, a `pip install git+...@<tag>` snapshot of that same tag, and a
  full-repo checkout that has moved past the tag on `main`. This field is a
  `sha256:`-prefixed content hash of the shipped `signoff*.py` grading
  modules (issue #7434: every module in the package directory whose filename
  matches — the grading rules and the `reason` vocabulary they emit are
  spread across the whole leaf family — with each file's basename mixed into
  the digest before its bytes, so a rename or a content move between leaves
  changes the id too): identical between two installs of byte-identical
  grading code regardless of how each was installed, and different whenever
  the grading logic changes — see [`signoff.md`'s "Identifying the grading
  build"](signoff.md#identifying-the-grading-build) for the full mechanism,
  including `klt signoff --describe-grader`. `null` only if this install's
  `signoff*.py` grading modules cannot be read at all (never fabricated).
- `klayout_version` (issue #1490) — the KLayout engine actually resolved
  into this process (`klayout.__version__`, same value as
  `provenance.klayout_version`), or `null` if unresolvable.
- `klayout_version_expected` (issue #1490) — the `klayout` version this
  build/commit was tested against, or `null` when unresolvable (a build made
  before this field existed, or a checkout with no reachable `uv.lock`). See
  "Pinning the KLayout engine version" below.
- `commands` (issue #7324) — the top-level verbs this install provides, as
  one `{"name", "summary"}` object per verb, sorted by `name` (`summary` is
  the verb's one-line `klt --help` description). A version pin answers
  *which release* is installed; this field answers the other half of a
  toolchain pin check — *is it complete* (a partial/aborted install, a wheel
  built without an optional extra, a locally patched checkout can all be the
  right version yet miss commands). Read it instead of scraping `klt --help`,
  which couples a probe to argparse's formatting and breaks silently toward
  an empty command set on drift:

  ```bash
  klt version --format json | jq -e '.commands[].name | select(. == "drc")'
  ```

  Derived from the live parser's `<command>` choices, so the list cannot
  drift from what `klt <cmd>` actually accepts; a verb hidden from
  `klt --help` (`help=argparse.SUPPRESS`) is hidden here too. Top-level
  verbs only — nested subcommands (`klt pdk find`, `klt deck …`) are not
  listed, and no option is: to ask whether a command path accepts one, use
  `--require-option` (next section but one). Additive; `schema_version`
  stays `1`, and `--format text` still prints only the one-line version
  string.
- `required_commands` (issue #7331) — present **only** when `--require` is
  passed: `{"required": [...], "missing": [...]}`, the requested top-level
  verbs (de-duplicated, input order) and the subset this install does not
  provide. Additive; `schema_version` stays `1`. See "Requiring commands:
  `--require`" below.
- `required_options` (issue #10459) — present **only** when
  `--require-option` is passed: `{"required": [...], "missing": [...]}`, the
  requested `<command path> --<option>` queries (de-duplicated, input order)
  and the subset this install does not accept. Additive; `schema_version`
  stays `1`. See "Requiring an option: `--require-option`" below.

**`version`/`git_commit`/`git_tag`/`dirty`/`is_release` identify the
*install*, not only the commit it came from** — two byte-legitimate installs
of the same pinned `<sha>` can report different values for all five (issue
#2249). That is why a committed report must never be byte-compared against a
fresh re-render; see "These fields describe the install, not only the commit"
under "Gating a build before doing work" below.

Without `--require`/`--require-option`, always exits `0`. Identifying the
running build cannot fail — an unrecoverable identity is reported as
`X.Y.Z.dev0+unknown` with `is_release: null`, never as an error. With either
flag, exits `3` when a required verb, or a required option on its command
path, is missing (next two sections); the report is still emitted.

## Requiring commands: `--require` (issue #7331)

`commands` answers "what does this install provide?"; `--require` turns that
answer into a gate for a consumer that knows which verbs it invokes. A value
is one top-level verb or a comma-separated list, and the flag repeats:

```
klt version --require drc,lvs --require deck --format json
```

The normal payload is emitted as usual, plus one additive field that is
present **only** when `--require` is passed:

```json
"required_commands": {
  "required": ["drc", "lvs", "deck"],
  "missing": []
}
```

`required` is the requested names, de-duplicated and in input order;
`missing` is the subset this install does not provide, in the same order.

A name is looked up in `commands`, so the comparison is against the live
parser's top-level verbs, never against `--help` text. Only a listed
top-level verb satisfies it: a nested subcommand (`pdk find`) and a verb
hidden from `klt --help` both count as missing. **An unknown name is the
signal, not a usage error** — `--require nonesuch` is accepted by the parser
and reported in `missing`, because "this install lacks that verb" is exactly
what the flag exists to report. The one exception is a value that names
nothing at all (empty, or only commas and whitespace): that is a usage error
(exit `2`, no report), since a gate that checks nothing must not pass
silently.

**Exit codes.** `0` when every required name is provided, **`3`** otherwise —
the same "ran fine, the answer is no" convention as `klt pdk cells --supply`
and `klt drc` finding violations, so the documented payload is still on
stdout. On exit `3`, stderr carries one line naming the missing commands
and, when `reinstall_spec` is not `null`, the command that re-obtains the
running build:

```
klt: missing required command(s): nonesuch
klt: this build can be reinstalled with: uvx --from "klayout-tools==X.Y.Z" klt ...
```

That command re-obtains *this* build. It is the fix for a partial or aborted
install — the right version, missing commands; if the build simply predates
the verb, install a release that provides it instead. A build with
`reinstall_spec: null` (dirty tree, no recorded commit) prints no second
line but still exits `3`. `--format text` still prints only the one-line
version string; the gate speaks through stderr and the exit code.

### The two-command pin check

A consumer that pins `klt` chains two existing verbs instead of scraping
`--help` or writing its own preflight:

```bash
klt version --require drc,lvs --format json \
  && klt pdk check --pdk sky130A --expect-version <open_pdks sha> --format json
```

The first fails (exit `3`) unless the install provides every verb the
consumer invokes — and its `is_release`/`git_commit` fields say which build
answered; the second fails unless the PDK install is present, unbroken and at
the pinned revision (exit `4` for broken symlinks, `6` for a version
mismatch — see [`pdk.md`](pdk.md)). `klt version` deliberately reads no pin
file, because every consumer's pin document has its own format and each
extracts its command list to pass as `--require`; and it carries no
PDK-asset flags, because that check already belongs to `klt pdk check`.

## Requiring an option: `--require-option` (issue #10459)

`--require` asks whether this install provides a verb. A script that drives
`klt` often needs the finer question — *does `<verb> <subverb>` accept
`--<option>`?* — because an option a later release added is exactly what it
depends on, and it wants to stop before the expensive step, not after. Ask
the parser:

```
klt version --require-option 'artifact put --name-prefix' --format json
```

The value is one query: the command path (one word per level — a verb, or a
verb and its subcommand) followed by the option under test. Quote it, since
the option starts with a dash; the first word that does is the option, so
neither half needs marking. The flag repeats, and the normal payload is
emitted as usual plus one additive field that is present **only** when the
flag is passed:

```json
"required_options": {
  "required": ["artifact put --name-prefix"],
  "missing": []
}
```

`required` is the requested queries (words single-spaced, de-duplicated, in
input order); `missing` is the subset this install does not accept, in the
same order.

**This is the supported way to feature-detect an option.** Do not compare
version strings: a dev build reports e.g. `0.10.1.dev734+g…`, which sorts
*before* `0.10.1` whether or not it already carries the option, and a host
that installs from git only ever runs dev builds. Do not search `--help`
text either: that rendering is not a contract — re-wrapping, a renamed
metavar or an option hidden from help changes it without the capability
moving, and a caller that guesses wrong either refuses a capable build or
fails after the step it meant to protect.

The answer comes from the live parser, so it cannot drift from what
`klt <command path> --<option>` actually accepts:

- The path is walked one word per `<subcommand>` level; an unknown verb, an
  unknown subcommand, or one hidden from `--help` counts as missing, exactly
  as for `--require`.
- The option is matched **exactly** against the option strings registered on
  that path's parser. An abbreviation (`--name-pref`) does not count, even
  though argparse happens to accept one: it resolves against whatever options
  exist, so a later option can rebind it — name the option. A single-dash
  misspelling (`-name-prefix`) does not count; `klt` rejects it too. An
  option hidden from `--help` does count, since it is accepted.
- Only the path's own options count: `artifact get --prefix` is accepted;
  `artifact put --prefix` and `artifact --name-prefix` are not.

**Exit codes.** `0` when every required option is accepted, **`3`**
otherwise — the same "ran fine, the answer is no" convention as `--require`,
so the documented payload is still on stdout and a script can tell "no"
apart from a broken install (`1`) or a malformed query (`2`). On exit `3`,
stderr carries one line naming the missing options and, when
`reinstall_spec` is not `null`, the command that re-obtains the running
build:

```
klt: missing required option(s): artifact get --name-prefix
klt: this build can be reinstalled with: uvx --from "klayout-tools==X.Y.Z" klt ...
```

That command re-obtains *this* build — the fix for a partial or aborted
install. If the build simply predates the option, install a release that
provides it instead. A missing option and a missing verb (from `--require`
on the same call) each get their own line; the install line prints once.
`--format text` still prints only the one-line version string; the gate
speaks through stderr and the exit code.

**An unknown name is the signal, not a usage error**, as for `--require`. A
query that names nothing checkable is one (exit `2`, no report): an empty
value or one with no `-`-prefixed word (*names no option*), a value that is
only an option (*names no command*), or words after the option (*takes one
option*). A value that itself starts with `-` reaches `klt` only in the `=`
form (`--require-option=--name-prefix`); as a separate word argparse
rejects it first, also with exit `2`.

### Preflight recipe

```bash
klt version --require artifact --require-option 'artifact put --name-prefix' --format json \
  && klt artifact put --name-prefix evidence report.json
```

The first line exits `3` unless the install provides the verb *and* the
option — answered from the parser, before any file is read.

## Reproducing a recorded pin (issue #3985)

A `.devN+g<sha>` version is not published to any index, so
`uvx --from "klayout-tools==<version>"` cannot resolve it. Pin on
**`git_commit`**, not on the version string: record `git_commit` (and
`reinstall_spec`) next to the result, then re-run under the same build with

```
uvx --from "<reinstall_spec>" --with "klayout==<klayout_version>" klt ...
# e.g. uvx --from "klayout-tools @ git+https://github.com/2AMLogic/klayout-tools@<git_commit>" \
#      --with "klayout==0.30.12" klt ...
```

**`reinstall_spec` pins the klt axis only** (issue #5884). The `klayout`
engine axis is pinned by the `--with` flag, and its value is the
**recorded** `klayout_version` — `provenance.klayout_version` from the
report being reproduced, or `klayout_version` from `klt version --format
json` on the build that wrote it — *not* `klayout_version_expected`, which
is the version the commit was tested against, not the one that wrote the
bytes. Omit `--with` and the `klayout>=0.30` floor resolves whatever engine
PyPI serves on the day: a reconstruction that verifies today can silently
stop verifying at the next klayout point release, with no change to the
recording or the code. If the recording carries `klayout_version: null`
(engine unresolvable when it was written), the engine axis cannot be
reconstructed from that recording at all — omit `--with` and accept the
floor.

Caveat: the re-installed build is the same commit, so `git_commit` and the
`+g<sha>` segment match, but `N` is computed from the tags visible to the
clone and may differ from the original build's. Compare `git_commit`, not
`version`. A build with `reinstall_spec: null` (dirty tree or no recorded
commit) cannot be reproduced and should not be used as a pin.

Reports record the same handle: `provenance.klt_git_commit` and
`provenance.klt_reinstall_spec` (issue #4412) equal `git_commit` and
`reinstall_spec` above, so a committed report names a re-obtainable build
without re-running `klt version`. `klt_git_commit` is `null` only when no
commit is recoverable (tarball install, `X.Y.Z.dev0+unknown`) and stays
populated on a dirty tree; `klt_reinstall_spec` is `null` when the tree is
dirty or the commit is unrecoverable.

### Pinning a release tag: use the peeled commit

An annotated release tag (`vX.Y.Z`) is its own git object. `git ls-remote`
lists the **tag-object** sha on the `refs/tags/vX.Y.Z` line and the commit it
points at on the `refs/tags/vX.Y.Z^{}` line:

```
$ git ls-remote origin 'refs/tags/v0.8.0*'
01c67a95a23c…  refs/tags/v0.8.0        # tag object — do not pin this
c572046be644…  refs/tags/v0.8.0^{}     # peeled commit — pin this
```

Pin the **peeled commit** (`git rev-parse vX.Y.Z^{commit}`, or the `^{}` line
above). Pinning the tag-object sha fails:

```
$ uvx --from "git+https://github.com/2AMLogic/klayout-tools@01c67a95a23c…" klt --version
error: Failed to resolve `--with` requirement
  cause: Exact Git revision `01c67a95a23c...` does not match precise commit `c572046be644...`
```

A lightweight tag has no tag object (its sha already is the commit), so
nothing needs peeling.

A `git+…@<commit>` install of a release commit still reports a
`X.Y.(Z+1).devN+g<sha>` version, not `X.Y.Z`: the package manager's scratch
clone carries no tags (see the route table under "These fields describe the
install" below). The release identity is `klayout-tools==X.Y.Z` from PyPI;
use the git pin only to reproduce an exact commit.

**The same `git+…@<sha>` pin can report different `build` blocks depending on
the installer's cache state.** Whether the scratch checkout carries tags
depends on how the package manager obtained it, so one pin has been observed
to yield a dev identity (`0.8.0.devN+g<sha>`, `is_release: false`) from one
cache and the release identity (`0.8.0`, `is_release: true`) from another. Do
not depend on either. For the release identity use the PyPI pin
`klayout-tools==X.Y.Z`, or force a fresh checkout with `uvx --no-cache`
(worded as observed behaviour, not a guarantee). If you commit a `klt signoff`
report generated under such a pin, verify it with `klt signoff --check`,
which excludes the `build` block (see
[`signoff.md`](signoff.md#verifying-a-committed-report---check-issue-2249) and
[`json-contract.md`](../json-contract.md)), not a raw byte diff. Behaviour as
of 2026-11-06; editable installs and PyPI wheels are unaffected.

## How the identity is determined

Two sources, in priority order:

1. **Recorded at build time.** `hatch_build.py` (this repo's hatchling build
   hook) captures the commit/tag/dirty state of the checkout a wheel or sdist
   was built from, plus the distribution version computed from them, and
   writes them into the distribution as `klayout_tools/_build_info.py`. A
   wheel built from an unpacked sdist (which has no `.git`) keeps the sdist's
   version and record rather than probing git again. This is the source that matters for an
   installed wheel, which has no `.git` directory of its own — without a
   build-time record its origin would be unrecoverable, which is exactly why
   `pip install git+…@<sha>` used to be indistinguishable from a release.
2. **Probed live from the checkout.** For an editable/source install the hook
   deliberately records nothing (the working tree moves under the install with
   every commit), so the git state is read from the checkout the package files
   live in and `version` is recomputed with the same scheme, using the
   checkout's own `base-version`. A non-editable install into a `.venv/` that merely sits inside
   some unrelated checkout does *not* inherit that repo's HEAD — the probe
   requires the package directory to contain files git actually tracks.

The **policy** (what counts as a release, which version a build declares)
lives in the package — `src/klayout_tools/build_identity.py` and
`src/klayout_tools/_version_scheme.py` — not in the build hook, which loads
the scheme module by path; build and runtime share one implementation.

`klayout_version_expected` is recorded the same way, from the same
build-time-record-first / live-probe-fallback split, reading the checkout's
`uv.lock` (`klayout`'s pinned entry there is the version this project's own
CI test suite actually ran against for that commit, since CI installs via
`uv sync --locked`) instead of git facts — see
[`../design/klayout-engine-version-pin.md`](../design/klayout-engine-version-pin.md)
for the full mechanism and why a hard `klayout==` pin in `pyproject.toml`
was rejected.

## Pinning the KLayout engine version

Pinning `klayout-tools` — to an exact git commit SHA *or* to a released
version — does not, by itself, pin the `klayout` engine version it resolves —
`pyproject.toml`'s `klayout>=0.30` dependency is an unbounded floor, so the
same pin installed on different days can resolve different `klayout`
versions, and DRC/LVS report internals (deck content hash, `rules_skipped`,
`category_counts`) can shift alongside it even though the verdict itself
does not (issue #1490).

There are two pinning cases with two different targets:

- **Expected** — pin *forward*: install a commit under the engine it was
  *tested against*. The target is `klayout_version_expected` above.
- **Recorded** — reproduce a *specific recording*: re-run under the engine
  that actually wrote its bytes. The target is the recording's own
  `provenance.klayout_version` (or `klayout_version` from `klt version`),
  never `klayout_version_expected`.

In both cases the fix is `uv`'s own dependency override, no
`klt`-specific flag needed. For the expected case, use the install form
matching how the build you are replacing was installed (`reinstall_spec`
above already names it):

```bash
# expected, released install: install under the tested-against engine
uv tool install "klayout-tools==<klt version>" \
  --with klayout==<klayout_version_expected>

# expected, dev/git checkout: install under the tested-against engine
uv tool install "klayout-tools @ git+https://github.com/2AMLogic/klayout-tools@<sha>" \
  --with klayout==<klayout_version_expected>

# recorded: re-run under the engine that wrote the recording
uvx --from "<reinstall_spec>" --with "klayout==<klayout_version>" klt ...
```

The recorded form is the canonical reconstruction recipe — see
"Reproducing a recorded pin" above for its edge cases (`klayout_version:
null`, `reinstall_spec: null`). To check a committed report's recorded engine
against the environment that would re-derive it, rather than against the
tested-against version:
[`klt env-provenance check-engine FILE…`](env-provenance.md#check-engine-issue-8511)
(exit `0` only when every file matches).

`klt drc`/`klt lvs`/`klt extract` reports compare the two fields
automatically — `provenance.klayout_version_mismatch` — with a stderr
warning on drift whose
remedy prints whichever of the two forms matches the running build (issue
#5601); see [`../json-contract.md`](../json-contract.md)'s "Pinning the
KLayout engine version" section.

## Gating a build before doing work

`klt version` answers "which tool build is this?"; [`klt deck hash`](deck.md)
answers "which rule-deck revision will it use?" — the two halves a consumer
committing `klt` output as evidence needs, both without running a check or
having a layout file handy:

```bash
klt version --format json     | jq -e '.is_release == true'
klt deck hash --deck sky130 --format json \
  | jq -e '.content_hash == "sha256:<the hash your evidence was produced against>"'
```

To gate on command presence as well, add `--require drc,lvs` to the first
line (exit `3` on a miss) — see "Requiring commands: `--require`" above for
the two-command pin check it forms with `klt pdk check`. To gate on an
option a command path accepts, add `--require-option 'artifact put
--name-prefix'` — see "Requiring an option: `--require-option`" above for
the supported way to feature-detect an option.

`provenance.klt_version` in a report carries the same build identity as
`version` above (issue #2090) — see
[`../json-contract.md`](../json-contract.md).

### These fields describe the install, not only the commit (issue #2249)

**`version`, `git_commit`, `git_tag`, `dirty` and `is_release` all report the
state of the tree this install was *built from*, at the time it was built.**
Pinning a commit does not pin them: two byte-legitimate installs of the same
`<sha>` can report different values, because the routes differ in what git
facts existed at build time.

| Provisioning route for the same `<sha>` | `version` | `git_commit` | `dirty` |
| --- | --- | --- | --- |
| `uv tool install "klayout-tools @ git+https://github.com/2AMLogic/klayout-tools@<sha>"` | `X.Y.(Z+1).devN+g<sha>` (or `X.Y.Z.devN+g<sha>` if the clone carries no tags) | `<sha>` | `false` — but `true` before issue #2248, from the package manager's own untracked residue in its scratch checkout |
| Clean `git clone`/`git worktree add <sha>` + local `uv build` | `X.Y.(Z+1).devN+g<sha>` | `<sha>` | `false` |
| `pip install` of a source **tarball** of `<sha>` (GitHub `/archive/<sha>.tar.gz`, a vendored copy) | `X.Y.Z.dev0+unknown` | `null` | `null` |

The last row is not a defect and cannot be repaired: the build ran in a tree
with no `.git`, so there were no facts to record (`hatch_build.py` writes
nothing rather than guessing — see "How the identity is determined" above).

Two consequences for a gate script:

- **The byte-canonical route is a `git+…@<sha>` install** (or a clean local
  build of `<sha>`) — the only route that records the commit at all. A gate
  that wants reproducible identity bytes must provision *that* route on every
  machine; a tarball/vendored install of the same commit will report
  `.dev0+unknown` forever.
- **Never byte-compare a committed `klt` report against a fresh re-render to
  detect evidence drift.** The identity fields above are embedded in reports
  (`provenance.klt_version`, and `klt signoff`'s whole `build` block), so that
  comparison fails between two correct installs of the same pinned commit.
  Use the verbs' own `--check` modes instead — they exclude tool identity and
  only tool identity: `klt drc/lvs/extract --check`, `klt
  synthesize/place-and-route REQUEST --check`, and `klt signoff
  --manifest|--fleet M --check REPORT` (see
  [`signoff.md`](signoff.md#verifying-a-committed-report---check-issue-2249)).
