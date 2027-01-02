# `/repo:release` Reference

Deep reference for per-project release policy seams, version-source declarations, and multi-source/ecosystem apply details used by `commands/repo/release.md`.

## Extension points — per-project release policy

Projects customize `/repo:release` without forking it via **one** repo-root file: **`.repo/release-policy.md`**. Advisory reminders ("bump the protocol version when the API changes") stay in `CLAUDE.md`; `.repo/release-policy.md` holds procedural steps bound to named phase boundaries (**seams**) and optional `## version-source` data.

### Phase 0 policy validation

```bash
POLICY_FILE=".repo/release-policy.md"
KNOWN_SEAMS="pre-flight pre-changelog-style pre-apply pre-push post-push pre-github-release post-summary"
AUGMENT_ONLY="post-push post-summary"
if [ ! -f "$POLICY_FILE" ]; then
  echo "(no $POLICY_FILE — running with built-in phases only)"
else
  echo "Project release policy: $POLICY_FILE"
  grep -E '^##[[:space:]]+seam:[[:space:]]*' "$POLICY_FILE" | while IFS= read -r header; do
    name="$(printf '%s' "$header" | sed -E 's/^##[[:space:]]+seam:[[:space:]]*//; s/[[:space:]]*\(replace\)[[:space:]]*$//; s/[[:space:]]+$//')"
    mode="augment"; printf '%s' "$header" | grep -Eq '\(replace\)[[:space:]]*$' && mode="replace"
    case " $KNOWN_SEAMS " in
      *" $name "*) case " $AUGMENT_ONLY " in
        *" $name "*) [ "$mode" = replace ] && echo "  WARNING: seam '$name' is augment-only — '(replace)' ignored" || echo "  bound: $name (augment)" ;;
        *) echo "  bound: $name ($mode)" ;;
      esac ;;
      *) echo "  WARNING: unknown seam '$name' — will NOT run" ;;
    esac
  done
fi

VS_READ="" ; VS_BUMP=""
if [ -f "$POLICY_FILE" ] && grep -Eq '^##[[:space:]]+version-source[[:space:]]*$' "$POLICY_FILE"; then
  VS_BODY="$(awk '/^##[[:space:]]+version-source[[:space:]]*$/{f=1;next} /^##[[:space:]]/{f=0} f' "$POLICY_FILE")"
  VS_READ="$(printf '%s\n' "$VS_BODY" | sed -nE 's/^-[[:space:]]*read:[[:space:]]*`(.*)`[[:space:]]*$/\1/p' | head -1)"
  VS_BUMP="$(printf '%s\n' "$VS_BODY" | sed -nE 's/^-[[:space:]]*bump:[[:space:]]*`(.*)`[[:space:]]*$/\1/p' | head -1)"
  if [ -n "$VS_READ" ] && [ -n "$VS_BUMP" ]; then echo "version-source declared (VERSION_TOOL='declared-policy')"
  else echo "  WARNING: '## version-source' incomplete/unparsed — expected '- read: \`…\`' and '- bump: \`…\`'"; fi
fi
```

### Seam format & semantics

Each seam is an H2 heading `## seam: <name>` (optionally suffixed `(replace)`). Non-seam prose is ignored.

- **Augment (default):** policy steps run *in addition to* the phase's built-in action at that boundary.
- **`(replace)`:** policy steps stand in for the phase's default action (ignored with a warning on augment-only seams `post-push` and `post-summary`).

| Seam | Fires | Augment (default) | `(replace)` |
|---|---|---|---|
| `pre-flight` | start of Phase 1 | run policy steps, then built-in pre-flight checks | policy steps become the pre-flight gate; skip built-in checks |
| `pre-changelog-style` | before Phase 4 drafts | run policy steps (e.g. house style), then default draft + `## Unreleased` fold | policy steps produce the entry (and own folding `## Unreleased`) |
| `pre-apply` | before Phase 5 applies | run policy steps (e.g. extra manifests), then bump + commit + tag | policy steps perform bump/commit/tag; skip default apply dispatch |
| `pre-push` | before Phase 6 `git push` | run policy steps (final gate), then push | policy steps perform the push; skip default `git push` |
| `post-push` | after push succeeds | run policy steps | **augment-only** (`(replace)` ignored with warning) |
| `pre-github-release` | before `gh release create` | run policy steps (e.g. wait for publish workflows), then create Release | policy steps create/skip Release; skip default `gh release create` |
| `post-summary` | after Phase 7 summary | run policy steps (e.g. deploy docs/notify) | **augment-only** (`(replace)` ignored with warning) |

```markdown
# Release policy — my-project

## seam: pre-github-release

Hold the GitHub Release until publish workflows finish (`gh run watch <run-id>`).
On Antigravity CLI (10s synchronous `run_command` ceiling), launch `gh run watch` with `NotificationTimeoutSeconds` and wait for reactive background task wakeup instead of `sleep` polling.

## seam: post-summary

Deploy the docs site: `gh workflow run deploy-site.yml`.

## seam: pre-push (replace)

`git -c user.name="release-bot" push --atomic origin "$(git symbolic-ref --short HEAD)" "refs/tags/v$NEW"`
```

A `pre-push (replace)` policy performs the whole push, since the default one is skipped: keep the branch and the tag in one `--atomic` push.

### Unknown seams & `/loom:release` migration

Phase 0 validates every `## seam: <name>` against the known set and warns before Phase 1 proceeds if any name is unrecognized or `(replace)` is placed on `post-push`/`post-summary`.

All five seams from Loom's removed `/loom:release` carry over with identical names (`pre-changelog-style`, `pre-push`, `post-push`, `pre-github-release`, `post-summary`); `/repo:release` adds `pre-flight` and `pre-apply`.

### Declaring a version source (`## version-source`)

For versions in arbitrary source constants (e.g., Swift `AppVersion.current`, `CFBundle*`, module `__version__`) that Phase 2 heuristics cannot find:

```markdown
## version-source

- read: `sed -n 's/.*AppVersion\.current = "\(.*\)".*/\1/p' Sources/App/Version.swift`
- bump: `sed -i '' "s/AppVersion\.current = \".*\"/AppVersion\.current = \"${1}\"/" Sources/App/Version.swift`
```

- **Data, not a seam:** no `(replace)` suffix or augment/replace mode.
- **Precedence:** outranks every Phase 2 heuristic (including `scripts/version.sh`, warning if both exist).
- **Asymmetry guard:** Phase 0 warns if only one of `read:` or `bump:` is present.
- **Post-verify:** Phase 5 runs `sh -c "$VS_BUMP" _ "$NEW"` and immediately asserts `sh -c "$VS_READ"` equals `"$NEW"` before committing or tagging.
- **First manual release:** on `[m]` manual, offer to append `## version-source` to `.repo/release-policy.md` once the operator confirms both commands.

## Phase 2 & Phase 5 implementation notes

### Phase 2 version-tool detection

```bash
VERSION_TOOL="" ; WHY=""
if [ -n "$VS_READ" ] && [ -n "$VS_BUMP" ]; then VERSION_TOOL="declared-policy"; WHY=".repo/release-policy.md"
elif [ -x ./scripts/version.sh ]; then VERSION_TOOL="version.sh"; WHY="./scripts/version.sh"
elif command -v cargo-release >/dev/null 2>&1 && [ -f Cargo.toml ]; then VERSION_TOOL="cargo-release"; WHY="cargo-release"
elif command -v cargo-set-version >/dev/null 2>&1 && [ -f Cargo.toml ]; then VERSION_TOOL="cargo-set-version"; WHY="cargo-edit"
elif [ -f Cargo.toml ] && grep -q '^\[workspace\.package\]' Cargo.toml; then VERSION_TOOL="cargo-workspace"; WHY="Cargo workspace"
elif command -v bumpversion >/dev/null 2>&1 && { [ -f .bumpversion.cfg ] || [ -f setup.cfg ]; }; then VERSION_TOOL="bumpversion"; WHY="bumpversion"
elif command -v bump2version >/dev/null 2>&1 && [ -f .bumpversion.cfg ]; then VERSION_TOOL="bump2version"; WHY="bump2version"
elif command -v poetry >/dev/null 2>&1 && [ -f pyproject.toml ] && grep -q '\[tool.poetry\]' pyproject.toml; then VERSION_TOOL="poetry"; WHY="poetry"
elif [ -f pyproject.toml ] && grep -qE '^\[project\]' pyproject.toml && \
     awk '/^\[project\]/{f=1;next} /^\[/{f=0} f' pyproject.toml | grep -qE '^version[[:space:]]*='; then VERSION_TOOL="pyproject"; WHY="PEP 621"
elif command -v npm >/dev/null 2>&1 && [ -f package.json ] && grep -q '"version"' package.json; then VERSION_TOOL="npm"; WHY="npm"
elif [ -f VERSION ]; then VERSION_TOOL="version-file"; WHY="VERSION file"; fi
echo "${VERSION_TOOL:-<none>} — ${WHY:-no tool detected}"
```

### Cross-source reconciliation (`VERSION` vs `package.json`) & drift gate

- If Phase 2 selects `npm` and a root `VERSION` file also exists, compare `package.json`'s `version` against `VERSION`. If they agree, keep `npm`; if they disagree, stop and confirm with the operator using the latest git tag as the tie-breaker.
- Within-tool drift (`./scripts/version.sh check`, `bumpversion --dry-run --allow-dirty`) runs before reading the version. `uv.lock` is a derived cache refreshed by Phase 5, not an independent source. `declared-policy` names one source so the drift gate is a no-op.

### `cargo-release`, `bumpversion` and `bump2version` apply branches

Phase 5 writes the approved entry to `CHANGELOG.md` before bumping versions. On that edited tree, a full cargo-release reports `uncommitted changes detected, please resolve before release`, and a self-committing bumpversion or bump2version reports `Git working directory is not clean`. Phase 5 therefore owns the release commit and annotated tag for these three tools.

- **Cargo selection and configuration.** Read `workspace_default_members` from `cargo metadata --no-deps --format-version 1`. For each candidate manifest, `cargo release config --manifest-path` supplies its effective TOML configuration, including inherited settings. Skip packages with `release = false`. If a selected package has a `pre-release-hook` or nonempty `pre-release-replacements`, stop before the bump and use the project's release procedure. Running the standalone hook and replacement steps after a bump would give them the bumped version as the previous version. The Cargo arm needs a `python3` on PATH with the standard TOML parser (Python 3.11+). Before bumping, also check workspace `sign-commit` and each selected package's effective `sign-commit` and `sign-tag`. If signing is required or the workspace setting is shadowed, stop and use the project's release procedure.
- **Cargo branch policy.** The version step treats a forbidden branch as a warning. Before running it, Phase 5 checks the current branch against the workspace's effective `allow-branch` policy. It accepts the default policy on a named branch without a `HEAD` component. For a positive list it requires a matching literal branch name or `*`. If the match depends on other patterns or a root package masks the workspace policy, Phase 5 stops and directs the user to the project's release procedure.
- **Tag policy.** Phase 6 pushes the single repository tag `v$NEW`. Before bumping, check each selected Cargo package's effective `tag`, `tag-name` and explicitly configured `tag-prefix`, and both Python tools' effective `tag_name`. An omitted Cargo prefix uses the repository-wide release tag convention. If Cargo disables tags or any explicit naming policy cannot be resolved to `v$NEW`, use the project's release procedure. The Python arms retain the command's explicit tagging choice.
- **Cargo bump and read-back.** `cargo release version "$NEW" --execute --no-confirm` updates the manifests and lockfile. Read the selected packages' top-level versions from fresh Cargo metadata, matching by manifest path because a package ID changes with its version. Each must equal the confirmed version. Include a manifest only when its package version, inherited workspace version, or path dependency requirement changed for a bumped crate. Independent workspace members keep their staged and working copies. If a required manifest also has other changed TOML settings, or a release file was staged during the bump, stop for review. If Cargo created the workspace's first `Cargo.lock`, include it in the release commit when Git's ignore rules permit it.
- **Python bump tools.** `bumpversion <level> --new-version "$NEW" --allow-dirty --no-commit --no-tag` (likewise `bump2version`) updates the configured files. The read-back checks `current_version` in `.bumpversion.cfg`, or in `setup.cfg` when that file is absent. Both LF and CRLF configs are supported. Before bumping, use Python 3 to read the effective configuration with the tool's INI rules (including interpolation in `setup.cfg`). A nonempty `sign_tags` setting or any option in `commit_args` requires the project's release procedure; stop before changing versions. The tool passes each `commit_args` line (`--signoff`, `-S`, `--no-verify`) to its own `git commit`. Phase 5 makes the release commit itself and cannot honor them, so a tag would otherwise lack the configured `Signed-off-by` trailer or signature. In bump2version 1.0.1, even `sign_tags = false` is a nonempty string and requests signing. With `--allow-dirty` alone, the tool's own commit could omit the approved changelog.
- **Commit and tag.** Before any of the three bumps, check the exact local ref `refs/tags/v$NEW`; an existing tag stops the release even if that tag is unreachable from HEAD. Recheck the index and working tree. If any path besides the approved `CHANGELOG.md` has staged, unstaged or nonignored untracked changes, report those paths and stop before running the tool. Commit the changelog (including a newly created one) with the changed Cargo release manifests and lockfile or the Python tool’s tracked config and configured version files. Pass those same paths to `git commit --only` so an unrelated file staged during the bump stays out of the tag. Record the approved changelog’s Git blob ID before running the tool. If the staged changelog differs after the bump, stop before committing. Record the staged tree and compare every release path in the resulting commit with that tree before tagging the exact commit. If a hook changes release notes, version files or lockfiles, list the differing paths, leave the local commit for inspection and stop before tagging or pushing. An unsuccessful read-back or commit stops the release before tagging. Phase 6 pushes the commit and tag together.

`commands/repo/tests/test-release-selfcommit-arms.sh` runs the published arms against first-release and tracked-changelog fixtures.

#### Phase 5 release functions

```bash
release_check_tag() {
  local ref="refs/tags/v$NEW" rc
  git check-ref-format "$ref" || { echo "ERROR: invalid release tag v$NEW" >&2; return 1; }
  if git show-ref --verify --quiet "$ref"; then
    echo "ERROR: release tag v$NEW already exists. Resolve the tag before bumping." >&2
    return 1
  else
    rc=$?
    [ "$rc" = 1 ] || { echo "ERROR: cannot check release tag v$NEW" >&2; return 1; }
  fi
}
release_commit() (
  local changes release_paths got approved_changelog staged_tree release_head release_path
  local -a paths=()
  release_check_tag || return 1
  changes=$(git status --porcelain=v1 --untracked-files=all --ignore-submodules=none -- ':/' ':(exclude,literal)CHANGELOG.md') || return 1
  if [ -n "$changes" ]; then
    printf 'ERROR: only the approved CHANGELOG.md edit is expected before bumping. Resolve these changes first:\n%s\n' "$changes" >&2
    return 1
  fi
  [ -f CHANGELOG.md ] || { echo "ERROR: the approved CHANGELOG.md is missing" >&2; return 1; }
  approved_changelog=$(git hash-object -- CHANGELOG.md) || return 1
  release_paths=$(mktemp) || return 1
  trap 'rm -f -- "$release_paths"' EXIT
  printf 'CHANGELOG.md\0' > "$release_paths" || return 1
  # The tool-specific bump appends its version paths to this NUL-delimited file.
  got=$("$@") || return 1
  [ "$got" = "$NEW" ] || { echo "ERROR: release bump: version reads '${got:-nothing}', expected '$NEW'" >&2; return 1; }
  git --literal-pathspecs add --pathspec-from-file="$release_paths" --pathspec-file-nul || return 1
  if [ "$(git rev-parse --verify --quiet :CHANGELOG.md)" != "$approved_changelog" ]; then
    echo "ERROR: the bump changed the approved CHANGELOG.md. Review the staged changes before retrying." >&2
    return 1
  fi
  staged_tree=$(git write-tree) || return 1
  while IFS= read -r -d '' release_path; do
    paths+=("$release_path")
  done < "$release_paths"
  git --literal-pathspecs commit --only --pathspec-from-file="$release_paths" --pathspec-file-nul -m "chore: release v$NEW" || return 1
  release_head=$(git rev-parse --verify 'HEAD^{commit}') || return 1
  if ! git --literal-pathspecs diff --exit-code --name-only --no-ext-diff --no-textconv --ignore-submodules=none "$staged_tree" "$release_head" -- "${paths[@]}"; then
    echo "ERROR: release file verification failed. Inspect local commit $release_head before tagging or pushing." >&2
    return 1
  fi
  git tag -a "v$NEW" -m "v$NEW" "$release_head"
)
cargo_bump_versions() {
  # Some systems put an older python3 ahead of one with the standard TOML parser.
  local python
  while IFS= read -r python; do
    "$python" -c 'import tomllib' 2>/dev/null && break
    python=
  done < <(bash -c 'type -aP python3')
  [ -n "$python" ] || { echo "ERROR: cargo-release configuration requires Python 3.11+ on PATH as python3" >&2; return 1; }
  "$python" - "$NEW" "$release_paths" <<'CARGO_PY'
import json
import re
from functools import cache
from pathlib import Path
import subprocess
import sys
import tomllib

def metadata():
    return json.loads(subprocess.check_output(["cargo", "metadata", "--no-deps", "--format-version", "1"]))

def read_manifest(path):
    with path.open("rb") as stream:
        return tomllib.load(stream)

@cache
def release_config(manifest):
    config = subprocess.check_output(["cargo", "release", "config", "--manifest-path", manifest])
    return tomllib.loads(config.decode())

def workspace_setting(meta, key):
    members = [p for p in meta["packages"] if p["id"] in meta["workspace_members"]]
    if len(members) == 1:
        return release_config(members[0]["manifest_path"])[key]
    workspace = (meta["metadata"] or {}).get("release", {})
    if key in workspace:
        return workspace[key]
    # A config dump at a nonvirtual root includes package-level overrides.
    root = str(Path(meta["workspace_root"]) / "Cargo.toml")
    for pkg in members:
        if pkg["manifest_path"] == root and key in (pkg["metadata"] or {}).get("release", {}):
            sys.exit(f"ERROR: the root package shadows the workspace {key} policy. Use the project's release procedure.")
    return release_config(root)[key]

before = metadata()
rules = workspace_setting(before, "allow-branch")
branch = subprocess.check_output(["git", "branch", "--show-current"], text=True).rstrip("\n")
# The version step only warns on a forbidden branch. Require a positive match
# we can prove, and defer complex gitignore patterns to the project's procedure.
if rules == ["*", "!HEAD"]:
    allowed = "HEAD" not in branch.split("/")
else:
    literal_match = re.fullmatch(r"[\w./-]+", branch) and branch in rules
    allowed = not any(rule.startswith("!") for rule in rules) and ("*" in rules or literal_match)
if not branch or not allowed:
    sys.exit(f"ERROR: cannot confirm {branch!r} against cargo-release allow-branch {rules!r}. Use the project's release procedure.")
if workspace_setting(before, "sign-commit"):
    sys.exit("ERROR: cargo-release requires a signed release commit (sign-commit). Use the project's release procedure.")
defaults = set(before["workspace_default_members"])
selected = set()
for package in before["packages"]:
    if package["id"] not in defaults:
        continue
    path = package["manifest_path"]
    config = release_config(path)
    if not config["release"]:
        continue
    if "pre-release-hook" in config or config["pre-release-replacements"]:
        sys.exit(f"ERROR: {path} configures a pre-release hook or replacements. Use the project's release procedure.")
    if config["sign-commit"] or config["sign-tag"]:
        sys.exit(f"ERROR: {path} requires release signing (sign-commit or sign-tag). Use the project's release procedure.")
    # Phase 6 pushes one repository tag. An omitted tag-prefix is Cargo's
    # implicit per-crate default, which this repository-wide release replaces.
    tag_name = config["tag-name"].replace("{{prefix}}", config.get("tag-prefix", ""))
    tag_name = tag_name.replace("{{version}}", sys.argv[1])
    if not config["tag"] or tag_name != "v" + sys.argv[1]:
        sys.exit(f"ERROR: {path} configures incompatible tagging (tag, tag-name or tag-prefix). Use the project's release procedure.")
    selected.add(Path(path))

if not selected:
    sys.exit("ERROR: cargo-release selected no packages")
root = Path(before["workspace_root"])
workspace_manifest = root / "Cargo.toml"
old_versions = {Path(p["manifest_path"]): p["version"] for p in before["packages"]}
originals = {path: read_manifest(path) for path in old_versions.keys() | {workspace_manifest}}
inherited = {p for p, doc in originals.items() if doc.get("package", {}).get("version") == {"workspace": True}}
bump_workspace = bool(selected & inherited)

subprocess.run(["cargo", "release", "version", sys.argv[1], "--execute", "--no-confirm"], check=True, stdout=sys.stderr)
versions = {Path(p["manifest_path"]): p["version"] for p in metadata()["packages"]}
eligible = selected | inherited if bump_workspace else selected
bumped_dirs = {path.parent for path in eligible if versions[path] != old_versions[path]}

def release_fields(doc, path):
    # Remove only version fields cargo-release can rewrite. Keep the rest of
    # the document to detect a draft sharing a manifest with a required bump.
    fields = {}
    def take_version(table, key):
        if isinstance(table.get("version"), str):
            fields[key] = table.pop("version")

    if path.parent in bumped_dirs:
        take_version(doc.get("package", {}), ("package",))
    if path == workspace_manifest and bump_workspace:
        take_version(doc.get("workspace", {}).get("package", {}), ("workspace", "package"))
    scopes = [((), doc), (("workspace",), doc.get("workspace", {}))]
    scopes.extend((("target", target), table) for target, table in doc.get("target", {}).items())
    for prefix, table in scopes:
        for kind in ("dependencies", "dev-dependencies", "build-dependencies"):
            for name, dep in table.get(kind, {}).items():
                if isinstance(dep, dict) and "path" in dep and (path.parent / dep["path"]).resolve() in bumped_dirs:
                    take_version(dep, (*prefix, kind, name))
    return fields

cargo_files = [root / "Cargo.lock"]
for path, original in originals.items():
    updated = read_manifest(path)
    old_fields = release_fields(original, path)
    new_fields = release_fields(updated, path)
    if old_fields == new_fields:
        continue
    if old_fields.keys() != new_fields.keys() or original != updated:
        sys.exit(f"ERROR: {path} has other edits alongside its release changes. Review the manifest before committing.")
    cargo_files.append(path)

index_diff = ["git", "--literal-pathspecs", "diff", "--cached", "--quiet", "HEAD", "--", *cargo_files]
if subprocess.run(index_diff).returncode:
    sys.exit("ERROR: a Cargo release file has staged changes. Review the index before committing.")
with open(sys.argv[2], "ab") as paths:
    subprocess.run(["git", "--literal-pathspecs", "ls-files", "-z", "--cached", "--others",
                    "--exclude-standard", "--", *cargo_files], stdout=paths, check=True)
print(" ".join(sorted({versions[path] for path in selected})))
CARGO_PY
}
bumpversion_bump() {
  python3 - "$NEW" >> "$release_paths" <<'BUMP_PY' || { echo "ERROR: cannot prepare the configured bumpversion release. Use the project's release procedure." >&2; return 1; }
import configparser
import glob
import re
import subprocess
from pathlib import Path
import sys

path = Path(".bumpversion.cfg")
if not path.exists():
    path = Path("setup.cfg")
# Match bump2version 1.0.1 (also used by bumpversion 0.6.0): setup.cfg
# supports interpolation, .bumpversion.cfg is raw, and keys are case-sensitive.
config = configparser.ConfigParser() if path.name == "setup.cfg" else configparser.RawConfigParser()
config.optionxform = str
config.add_section("bumpversion")
with path.open(encoding="utf-8") as stream:
    config.read_file(stream)
# The tool treats a nonempty sign_tags value as truthy, even "false".
if config.get("bumpversion", "sign_tags", fallback=""):
    sys.exit(f"ERROR: {path} configures tag signing (sign_tags).")
# The tool passes each commit_args line to its own git commit (sign-off,
# signing, hook bypass). Phase 5 makes that commit, so the option would be lost.
commit_args = [arg.strip() for arg in config.get("bumpversion", "commit_args", fallback="").splitlines()]
if any(commit_args):
    sys.exit(f"ERROR: {path} configures commit options the release commit cannot honor (commit_args: {' '.join(filter(None, commit_args))}).")
tag_name = config.get("bumpversion", "tag_name", fallback="v{new_version}")
if tag_name.replace("{new_version}", sys.argv[1]) != "v" + sys.argv[1]:
    sys.exit(f"ERROR: {path} configures an incompatible tag_name.")
# Both command names use bump2version's file/glob sections (with optional labels)
# and its older space-separated "files" setting.
files = [path]
files.extend(name for name in config.get("bumpversion", "files", fallback="").split(" ") if name)
for section in config.sections():
    target = re.fullmatch(r"bumpversion:(file|glob)(?:\s*\([^):]+\)?)?:(.+)", section)
    if target:
        kind, filename = target.groups()
        files.extend(glob.glob(filename, recursive=True) if kind == "glob" else [filename])
# The tool opens each file for writing, following symlinks to the version content.
tracked_targets = [Path(filename).resolve() for filename in files]
subprocess.run(["git", "--literal-pathspecs", "ls-files", "-z", "--", *tracked_targets], check=True)
BUMP_PY
  "$VERSION_TOOL" "${1}" --new-version "$NEW" --allow-dirty --no-commit --no-tag >&2 || return 1
  local cfg=.bumpversion.cfg
  [ -f "$cfg" ] || cfg=setup.cfg
  sed -n -e $'s/\r$//' -e '/^[[:space:]]*\[[[:space:]]*bumpversion[[:space:]]*\]/,/^\[/s/^[[:space:]]*current_version[[:space:]]*=[[:space:]]*//p' "$cfg" | head -1
}
```

### `pyproject` PEP 621 apply branch

1. Line-anchored scoping (`(?:(?!^\[)[^\n]*\n)*?`) avoids stopping early on list keys (`classifiers`, `dependencies`, `keywords`) inside `[project]`.
2. Zero substitutions exit with `ERROR: no [project].version found in pyproject.toml`.
3. Quote character (`"` or `'`) is captured and preserved.
4. `uv.lock` is regenerated via `if [ -f uv.lock ] && command -v uv >/dev/null 2>&1; then uv lock; fi` (propagating real `uv lock` errors rather than masking with `|| :`) and staged alongside `pyproject.toml` and `CHANGELOG.md`.

### `npm` apply branch

Phase 5 step 1 edits the tracked `CHANGELOG.md` before the bump, and `npm version` in its default, self-committing mode refuses any dirty tree: it exits 1 with `Git working directory not clean.`, the manifest keeps the old version and no tag is created. The `npm` arm therefore calls `npm_release <level>`, which makes the release commit itself:

1. The function records the Git blob ID of the approved `CHANGELOG.md`. Then `npm version <level> --no-git-tag-version` rewrites `package.json`, plus `package-lock.json` and `npm-shrinkwrap.json` when they exist. In this mode npm does not check the tree, commit or tag. If npm exits non-zero, the function stops before its own staging, commit and tag steps. npm may already have written the new version, and files staged by lifecycle scripts remain in the index. Check `git status` before retrying.
2. The version is read back from `package.json` and must equal `$NEW`, the version the operator confirmed in Phase 3. On a mismatch the function stops with the bumped files uncommitted and no tag.
3. The function stages `CHANGELOG.md` and compares its index entry with the approved blob ID. If a lifecycle script rewrites or removes the notes, the release stops before committing or tagging. Review the changelog and index before retrying. On a match, the function stages `package.json` and each tracked lockfile. A lockfile that `.gitignore` excludes is still rewritten on disk and stays out of the commit.
4. The function records the staged tree and reads the version from its `package.json`. It must equal `$NEW`, even if npm wrote the expected version to disk. Each tracked npm lockfile in the same tree must also carry `$NEW` at the top level and in `packages[""]` when present. A missing, unreadable or stale manifest or tracked lockfile stops the release before committing.
5. The function makes one commit (`chore: release v$NEW`) and compares the changelog, manifest and npm lockfile paths in that commit with the recorded tree. If a commit hook restaged a release file, the command lists the changed paths and stops before tagging or pushing. The local commit remains available for inspection. When the files match, it creates the annotated tag `v$NEW` on the verified commit ID. Phase 6 pushes the branch and tag after confirmation.

npm's lifecycle scripts still run during step 1. Files that a `version` script stages (`npm run build && git add -A dist`) are in the index, so they join the release commit. `postversion` runs when `npm version` returns, which is before the release commit and tag exist; with a self-committing `npm version` it ran after them. A project that pushed or published from `postversion` should do that from a `post-push` seam instead, after Phase 6 has pushed with the operator's confirmation. Git makes the commit and the tag, so npm's own settings for them (`sign-git-commit`, `sign-git-tag`, `tag-version-prefix`, `message`) do not apply; git's `commit.gpgSign` and `tag.gpgSign` do. `commands/repo/tests/test-release-npm-commit.sh` runs the published arm against real npm in scratch projects.

### Phase 4 `## Unreleased` coherence check

Before producing the final draft, read captured `## Unreleased` bullets and git-log-derived items together as one release document and flag any **contradictory/superseded** or **near-duplicate** pairs by quoting both verbatim side by side. Report-and-confirm only; stay silent when clean.

### Phase 5 merged-work coverage notes

Matches `FILTER='^(feat|fix|security)(\(|:)'` so `docs: update WORK_LOG` or `build(deps): …` commits stay off the list. Confirm each `UNLOGGED:` item (PR cited under its closed issue `#N` rather than PR `#N`, or non-note-worthy internal refactor) one at a time.

### Phase 6 tag push & retry

- Phase 6 publishes the release branch and the tag in **one atomic push**: `git push --atomic origin "$(git symbolic-ref --short HEAD)" "refs/tags/v$NEW"`. Either ref is updated or neither is. The explicit tag refspec carries lightweight and annotated tags alike, so there is no `--follow-tags` (annotated tags only) and no `ls-remote` probe followed by a second push: run as two pushes, a rejected branch push (`! [rejected] main -> main (fetch first)`) did not stop the tag from landing on a commit the release branch never accepted, and the block still exited 0.
- A refused ref leaves the remote unchanged — a diverged branch keeps the tag unpublished, a tag that already exists on the remote keeps the branch unpublished — and the block exits non-zero, so the Release is never created for a push that did not land. Resolve the rejection and re-run the push.
- `--atomic` needs the remote's `atomic` capability (GitHub advertises it). A remote without it fails the push outright rather than falling back to two pushes. `commands/repo/tests/test-release-push-atomic.sh` runs the published block against a local bare remote.
- `extract_release_notes` uses portable `awk` (not GNU `sed \?` which fails on BSD/macOS) into `NOTES_FILE`, guards `[ ! -s "$NOTES_FILE" ]`, and passes `--notes-file "$NOTES_FILE"` to both initial and retry `gh release create` calls.
- On Antigravity CLI (10s synchronous `run_command` ceiling), use `NotificationTimeoutSeconds` for long CI/publish workflow waits (`gh run watch`) and rely on reactive background task wakeup rather than multi-turn `sleep` polling.
