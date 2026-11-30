#!/usr/bin/env bash
# Fetch the LibreLane public test corpora at their pinned commits into a
# gitignored cache, so the test suite can use them as inputs (issue #8207,
# slice 1 of #8206). Nothing from the corpora is committed: two of the three
# carry no repo-level licence file, and together they are ~400 MB on disk
# that is already versioned upstream. docs/design/librelane-corpora.md is the
# inventory: what each corpus holds, its licence, which `klt` checks apply.
#
# The pins live in exactly one place, scripts/librelane-corpora-pins.env,
# which tests/helpers/librelane_corpus.py parses too -- so a test's cache
# check and this fetch can never disagree about what "pinned" means. The
# file is parsed with a read loop restricted to the known key shapes, never
# sourced, and fails closed before anything is fetched.
#
# Layout produced:
#
#   .cache/librelane-corpora/<corpus>/                   shallow checkout at the pin
#   .cache/librelane-corpora/<corpus>/.fetched-commit    the verified HEAD
#
# Each corpus is fetched by its commit SHA (`git fetch --depth 1 <url> <sha>`)
# into a scratch directory beside the cache and moved into place only after
# HEAD is verified to equal the pin, so a failing or interrupted run never
# leaves a half-fetched or unpinned cache behind, and never disturbs a
# complete cache that is already at its pin.
#
# Usage: scripts/fetch-librelane-corpora.sh [--force | --check]
#   (no flag)  fetch every corpus not at its pin; one already at its pin is
#              left alone (idempotent, no network)
#   --force    refetch every corpus even when it is already at its pin
#   --check    fetch nothing: print `<corpus>: present @ <sha>`,
#              `stale @ <sha> (pinned <sha>)` or `missing (pinned <sha>)`
#              for each, and exit 1 unless every corpus is at its pin
#
# Environment knob (optional): KLT_LIBRELANE_CORPORA_DIR=<dir> uses <dir> as
# the cache root instead of <checkout>/.cache/librelane-corpora -- the same
# variable tests/helpers/librelane_corpus.py honours, for a shared or
# read-only checkout.
#
# Exit codes: 0 = every corpus at its pin; 1 = invalid pin file, a fetch that
# could not complete (no network, commit no longer served), or --check finding
# a corpus not at its pin; 2 = usage error.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PIN_FILE="$REPO_ROOT/scripts/librelane-corpora-pins.env"
CACHE_DIR="${KLT_LIBRELANE_CORPORA_DIR:-$REPO_ROOT/.cache/librelane-corpora}"
MARKER=".fetched-commit"
SCRATCH=""

die() {
    echo "error: $*" >&2
    exit 1
}

usage_error() {
    echo "error: unknown argument '$1'" >&2
    echo "usage: $0 [--force | --check]" >&2
    exit 2
}

MODE=fetch
case "${1:-}" in
    "") ;;
    --force) MODE=force ;;
    --check) MODE=check ;;
    -h | --help)
        awk 'NR > 1 && /^#/ { sub(/^#( |$)/, ""); print; next } NR > 1 { exit }' "$0"
        exit 0
        ;;
    *) usage_error "$1" ;;
esac
[[ $# -le 1 ]] || usage_error "$2"
[[ -f "$PIN_FILE" && -r "$PIN_FILE" ]] || die "$PIN_FILE is not a readable file"

# pin_prefix <corpus>: the key-group prefix of a cache directory name.
pin_prefix() {
    printf 'LIBRELANE_%s\n' "$(printf '%s' "$1" | tr 'a-z-' 'A-Z_')"
}

# pin_field <corpus> <FIELD>: the pinned value, or '' when the key is absent.
pin_field() {
    sed -n "s/^$(pin_prefix "$1")_$2=//p" "$PIN_FILE" | tr -d '\r'
}

# corpus_names: every `<name>_URL` key's corpus, lowercased, in file order.
corpus_names() {
    sed -n 's/^LIBRELANE_\([A-Z0-9_]*\)_URL=.*/\1/p' "$PIN_FILE" | tr 'A-Z_' 'a-z-'
}

# validate_pins: reject anything the two readers would not parse identically.
validate_pins() {
    local key value seen=" " name url commit
    while IFS='=' read -r key value || [[ -n "$key" ]]; do
        key="${key%$'\r'}"
        value="${value%$'\r'}"
        [[ "$key" =~ [^[:space:]] ]] || continue
        [[ "$key" == \#* ]] && continue
        if [[ ! "$key" =~ ^LIBRELANE_[A-Z0-9_]+_(URL|COMMIT|BRANCH)$ ]]; then
            die "$PIN_FILE: unknown key '$key'"
        fi
        [[ -n "$value" ]] || die "$PIN_FILE: empty value for $key"
        case "$seen" in *" $key "*) die "$PIN_FILE: duplicate key $key" ;; esac
        seen="$seen$key "
    done <"$PIN_FILE"
    for name in $(corpus_names); do
        url="$(pin_field "$name" URL)"
        commit="$(pin_field "$name" COMMIT)"
        [[ "$url" =~ ^(https|file):// ]] ||
            die "$PIN_FILE: $(pin_prefix "$name")_URL must be an http(s) or file URL, got '$url'"
        [[ "$commit" =~ ^[0-9a-f]{40}$ ]] ||
            die "$PIN_FILE: $(pin_prefix "$name")_COMMIT must be 40 lower-case hex characters, got '$commit'"
    done
}

# marker_commit <dest>: the commit a cache directory records, or '' when it
# records none (no directory, or one without the marker).
marker_commit() {
    if [[ -f "$1/$MARKER" ]]; then
        head -n1 "$1/$MARKER" | tr -d '\r\n'
    fi
    return 0
}

# fetch_one <name> <url> <commit> <dest> <branch>: fetch the pinned commit
# into a scratch directory beside the cache, verify HEAD equals the pin, then
# move it into place.
fetch_one() {
    local name="$1" url="$2" commit="$3" dest="$4" branch="${5:-}" head
    mkdir -p "$CACHE_DIR"
    SCRATCH="$(mktemp -d "$CACHE_DIR/.tmp-$name.XXXXXX")"
    echo "Fetching $name @ $commit from $url ..."
    if ! { git -C "$SCRATCH" init -q &&
        git -C "$SCRATCH" fetch -q --depth 1 "$url" "$commit"; }; then
        echo "error: failed to fetch $commit from $url (no network, or the commit is no longer served -- re-pin scripts/librelane-corpora-pins.env)" >&2
        return 1
    fi
    git -C "$SCRATCH" checkout -q --detach FETCH_HEAD
    head="$(git -C "$SCRATCH" rev-parse HEAD)"
    if [[ "$head" != "$commit" ]]; then
        echo "error: $name: checked out $head, expected the pinned $commit" >&2
        return 1
    fi
    printf '%s\n' "$commit" >"$SCRATCH/$MARKER"
    rm -rf "$dest"
    mv "$SCRATCH" "$dest"
    SCRATCH=""
    echo "$name: $dest @ $commit (fetched${branch:+; branch $branch})"
}

trap '[ -n "$SCRATCH" ] && rm -rf "$SCRATCH"' EXIT

if [[ "$MODE" != check ]]; then
    command -v git >/dev/null 2>&1 || die "git is required on PATH"
fi
validate_pins
names="$(corpus_names)"
[[ -n "$names" ]] || die "$PIN_FILE pins no corpus (no LIBRELANE_*_URL key)"

not_at_pin=0
for name in $names; do
    url="$(pin_field "$name" URL)"
    commit="$(pin_field "$name" COMMIT)"
    branch="$(pin_field "$name" BRANCH)"
    dest="$CACHE_DIR/$name"
    have="$(marker_commit "$dest")"
    if [[ "$MODE" == check ]]; then
        if [[ -z "$have" ]]; then
            echo "$name: missing (pinned $commit)"
            not_at_pin=1
        elif [[ "$have" != "$commit" ]]; then
            echo "$name: stale @ $have (pinned $commit)"
            not_at_pin=1
        else
            echo "$name: present @ $commit"
        fi
        continue
    fi
    if [[ "$have" == "$commit" && "$MODE" == fetch ]]; then
        echo "$name: $dest @ $commit (already present; use --force to refetch)"
        continue
    fi
    [[ -z "$have" ]] || echo "$name: present at $have; refetching the pinned $commit"
    fetch_one "$name" "$url" "$commit" "$dest" "$branch" || exit 1
done

if [[ "$MODE" == check ]]; then
    exit "$not_at_pin"
fi
echo "Done: $CACHE_DIR ($(du -sh "$CACHE_DIR" | cut -f1))"
