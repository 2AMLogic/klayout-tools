# Sudo policy helpers and transaction

These fences support `/repo:sudo` and the read-only posture check in
`/repo:host-optimize`. Follow the calling command for confirmation and
guard requirements.

## Managed file contents

A canonical file is exactly these three lines. A legacy file is the first and
the last. The header is this text on every install surface, whatever name the
command goes by there.

```
# Installed by /repo:sudo (2AMLogic/repo) — see .claude/commands/repo/sudo.md
# repo-sudo-owner: <hex-login>
<user> ALL=(ALL) NOPASSWD: ALL
```

Earlier releases wrote the legacy file under three other headers, listed in
`REPO_SUDO_LEGACY_HEADERS` below. A legacy file with one of them and the exact
grant is still this command's own. Its state carries the header's number:
`owned-all-h2` is an ALL grant under the second one. The number is part of the
confirmation token, so the preview shows and the transaction removes exactly
those bytes. Any other first line leaves the file `foreign`.

## Logins an install refuses

`<user>` is written as it is, without quoting or escaping, so a new install
accepts only a login sudoers reads as that one account. It refuses the word
`ALL`, and a login holding whitespace or any of `,` `%` `+` `!` `=` `(` `)`
`:` `\` `#` `"`. sudoers reads these as more than one account, a group, a
netgroup, a user id, a comment, or a different name. `visudo -cf` accepts
many of those rules, and the listing check can pass them, because the rule
still covers the login that was asked for. `.`, `-` and `_` are ordinary.

The refusal applies to install only. Status, the host posture check and removal
still work on such a login, with a note: a rule already installed for it may
grant other accounts, and removing it must stay possible.

One form is not refused. A login spelled like a `User_Alias` that the host's
policy defines is read as that alias. The listing check fails that install
unless the login gets the requested scope some other way.

## Read-only helpers

```bash
# repo-sudo helpers (read-only) — define them in every Bash call that uses them
SUDO=(sudo -k -n)
REPO_SUDO_TRANSACTION=no
REPO_SUDO_HEADER='# Installed by /repo:sudo (2AMLogic/repo) — see .claude/commands/repo/sudo.md'
# What earlier releases wrote on the legacy path, one header per line. h1 is
# the header up to v0.26.9, before the repository moved. h2 and h3 are what
# the Codex form wrote from v0.25.0 on: there the command name in the header
# line was rewritten to "$repo-sudo" inside double quotes, and the shell
# expanded an unset $repo, leaving "-sudo".
REPO_SUDO_LEGACY_OWNER=rjwalters
REPO_SUDO_LEGACY_HEADERS="# Installed by /repo:sudo (${REPO_SUDO_LEGACY_OWNER}/repo) — see .claude/commands/repo/sudo.md
# Installed by -sudo (2AMLogic/repo) — see .claude/commands/repo/sudo.md
# Installed by -sudo (${REPO_SUDO_LEGACY_OWNER}/repo) — see .claude/commands/repo/sudo.md"
REPO_SUDO_DIR=/etc/sudoers.d
REPO_SUDO_NOTHING='nothing managed by /repo:sudo to remove'
REPO_SUDO_SCOPED='/bin/launchctl, /usr/bin/pkill, /usr/sbin/spctl, /usr/bin/renice'
# Reads `sudo -l` output and prints "<verdict> <detail>" for -v scope.
# Listing order is policy order and the LAST matching entry decides, exactly
# as sudo evaluates a command, so an entry is judged by what comes after it.
# sudo matches a rule to a command by file, not by spelling: -v ident (from
# repo_sudo_identity) says which paths are one command (a=b) and which are
# certainly two (a:b). A same-named path it says nothing about may be the
# command, so a later rule for it reads as ambiguous.
REPO_SUDO_AWK='
function rootrunas(spec,    a, n, u, i, term, neg, applies) {
    split(spec, a, / *: */)
    n = split(a[1], u, / *, */)
    for (i = 1; i <= n; i++) {
        term = u[i]
        neg = (term ~ /^!/)
        sub(/^! */, "", term)
        if (term == "ALL" || term == "root" || term ~ /^#0+$/)
            applies = (neg ? 0 : 1)
        else if (term ~ /^[%+]/ || term ~ /^[A-Z][A-Z_0-9]*$/)
            applies = -1
    }
    if (applies && a[2] != "" && a[2] != "ALL") return -1
    return applies
}
function flush(    applies) {
    if (cur == "") return
    nentries++
    sub(/^[[:space:]]+/, "", cur)
    tag = "passwd"
    if (match(cur, /^\([^)]*\)[[:space:]]/)) {
        applies = rootrunas(substr(cur, 2, RLENGTH - 3))
        if (applies) consume(substr(cur, RLENGTH + 1), applies)
    }
    cur = ""
}
function consume(rest, applies,    n, p, i, cmd, neg, value, key, action, at) {
    # A comma escaped inside an argument is not a command separator.
    if (rest ~ /\\,/) { uncertain["*"] = ++order; uncertainLine["*"] = cur; return }
    n = split(rest, p, /,/)
    for (i = 1; i <= n; i++) {
        cmd = p[i]
        sub(/^[[:space:]]+/, "", cmd)
        sub(/[[:space:]]+$/, "", cmd)
        while (match(cmd, /^[A-Z][A-Z_]*:[[:space:]]+/)) {
            key = substr(cmd, 1, RLENGTH)
            sub(/:[[:space:]]*$/, "", key)
            if (key == "NOPASSWD") tag = "passwordless"
            else if (key == "PASSWD") tag = "passwd"
            cmd = substr(cmd, RLENGTH + 1)
        }
        neg = (cmd ~ /^!/)
        sub(/^! */, "", cmd)
        value = (neg ? "denied" : tag)
        action = applies
        if (cmd == "ALL") key = ""
        else if (cmd == "sudoedit" || cmd ~ /^\/[a-zA-Z0-9_\/.+-]*[a-zA-Z0-9_.+-]$/) key = cmd
        else if (match(cmd, /^\/[a-zA-Z0-9_\/.+-]*[a-zA-Z0-9_.+-][[:space:]]+/)) {
            key = substr(cmd, 1, RLENGTH)
            sub(/[[:space:]]+$/, "", key)
            action = -1
        } else key = "*"
        at = ++order
        if (key ~ /^\//) {
            if (key in same) key = same[key]
            named[key] = at
            namedLine[key] = cur
        }
        if (action < 0 || key == "*") {
            uncertain[key] = at
            uncertainLine[key] = cur
        } else {
            last[key] = at
            result[key] = value
            rule[key] = cur
        }
    }
}
function base(path) { sub(/.*\//, "", path); return path }
function outcome(cmd,    key, risk, at, other) {
    key = (last[cmd] > last[""] ? cmd : "")
    risk = "*"
    if (uncertain[""] > uncertain[risk]) risk = ""
    if (uncertain[cmd] > uncertain[risk]) risk = cmd
    at = uncertain[risk]
    detail = uncertainLine[risk]
    if (cmd ~ /^\//) for (other in named) {
        if (other != cmd && named[other] > at && base(other) == base(cmd) && !((cmd, other) in apart)) {
            at = named[other]
            detail = namedLine[other]
        }
    }
    if (at > last[key]) return "ambiguous"
    detail = rule[key]
    return (last[key] ? result[key] : "none")
}
BEGIN {
    nprobe = split(allow, probe, /, /)
    npair = split(ident, pair, " ")
    for (i = 1; i <= npair; i++) {
        if ((j = index(pair[i], "=")) > 0) same[substr(pair[i], 1, j - 1)] = substr(pair[i], j + 1)
        else if ((j = index(pair[i], ":")) > 0) {
            apart[substr(pair[i], 1, j - 1), substr(pair[i], j + 1)] = 1
            apart[substr(pair[i], j + 1), substr(pair[i], 1, j - 1)] = 1
        }
    }
}
/^[[:space:]]*\(/ { flush(); cur = $(0); next }
/^[[:space:]]*$/  { flush(); next }
cur != ""         { cur = cur " " $(0) }
END {
    flush()
    if (scope == "paths") {
        for (i = 1; i <= nprobe; i++) named[probe[i]] = 0
        for (cmd in named) print cmd
        exit
    }
    if (nentries == 0) { print "unknown no entry lines recognised"; exit }
    blanket = outcome("")
    blanketDetail = detail
    if (scope == "all") {
        if (blanket != "passwordless") { print blanket " " blanketDetail; exit }
        for (cmd in last) {
            if (cmd == "" || last[cmd] <= last[""]) continue
            verdict = outcome(cmd)
            if (verdict == "ambiguous") { if (!unsure || last[cmd] < unsure) { unsure = last[cmd]; unsureDetail = detail } }
            else if (verdict != "passwordless" && (!lost || last[cmd] < lost)) { lost = last[cmd]; lostDetail = detail }
        }
        if (lost) { print "overridden " lostDetail; exit }
        if (unsure) { print "ambiguous " unsureDetail; exit }
        for (cmd in uncertain) {
            if (cmd != "" && cmd != "*" && outcome(cmd) == "ambiguous") {
                print "ambiguous " detail; exit
            }
        }
        print "verified " blanketDetail
        exit
    }
    for (i = 1; i <= nprobe; i++) {
        verdict = outcome((probe[i] in same) ? same[probe[i]] : probe[i])
        if (verdict == "passwordless") { allowed++; continue }
        if (missing == "") first = verdict
        else missing = missing ", "
        missing = missing probe[i] " (" verdict ")"
        if (verdict == "ambiguous") missing = missing " " detail
    }
    if (missing != "") print (allowed ? "partial" : first) " " missing
    else if (blanket == "passwordless") print "broader " blanketDetail
    else print "verified"
}'

# repo_sudo_identity <listing> prints the -v ident value for REPO_SUDO_AWK. A
# rule applies to a command when the file names match, the canonical
# directories match and the file is the same one, so /bin/pkill is
# /usr/bin/pkill where /bin is a link to /usr/bin. Two same-named paths are
# one command (a=b) when their directories resolve to the same place, and two
# commands (a:b) when the directories resolve apart and the files differ. A
# pair it cannot settle — a directory that does not resolve, one file reached
# through two directories (sudo versions disagree) — is left out.
repo_sudo_identity() {
    local paths p q dp dq hold seen="" out=""
    paths="$(printf '%s\n' "${1}" | awk -v scope=paths -v allow="$REPO_SUDO_SCOPED" "$REPO_SUDO_AWK")"
    while IFS= read -r p; do
        [ -n "$p" ] || continue
        hold=""
        while IFS= read -r q; do
            [ -n "$q" ] && [ "${q##*/}" = "${p##*/}" ] || continue
            dp="$(cd -P -- "${p%/*}/" 2>/dev/null && pwd -P)" || dp=""
            dq="$(cd -P -- "${q%/*}/" 2>/dev/null && pwd -P)" || dq=""
            if [ -z "$dp" ] || [ -z "$dq" ]; then continue; fi
            if [ "$dp" = "$dq" ]; then hold=" $p=$q"; break; fi
            if [ ! "$p" -ef "$q" ] && { [ -e "$p" ] || [ ! -L "$p" ]; } &&
                { [ -e "$q" ] || [ ! -L "$q" ]; }; then
                hold="$hold $p:$q"
            fi
        done <<< "$seen"
        out="$out$hold"
        seen="$seen$p
"
    done <<< "$paths"
    printf '%s\n' "${out# }"
}

repo_sudo_resolve() {   # sets USER_NAME, LOGIN_HEX, DROPIN (canonical), LEGACY_DROPIN
    USER_NAME="$(id -un)" && repo_sudo_paths
}

repo_sudo_paths() {     # derive both managed paths from the original login
    case "$USER_NAME" in ''|*/*|*[[:cntrl:]]*) return 1 ;; esac
    LOGIN_HEX="$(printf %s "$USER_NAME" | od -An -v -tx1 | tr -d '[:space:]')"
    DROPIN="${REPO_SUDO_DIR}/repo-sudo-${LOGIN_HEX}"
    LEGACY_DROPIN="${REPO_SUDO_DIR}/${USER_NAME}-nopasswd"
    [ -n "$LOGIN_HEX" ]
}

repo_sudo_name_fits() {   # <basename>: the filesystem allows a name this long
    local max
    max="$(getconf NAME_MAX "$REPO_SUDO_DIR" 2>/dev/null || echo 255)"
    [ "$(LC_ALL=C printf '%s' "${1}" | wc -c)" -le "$max" ]
}

# The grant writes $USER_NAME unquoted: is that one literal account to sudoers?
# Only a new grant asks: an existing file must stay readable and removable, so
# repo_sudo_paths and repo_sudo_grant accept any login they already did.
repo_sudo_login_literal() {
    case "$USER_NAME" in
        ALL|*[[:space:]]*|*[,%+!=:\#\"\\\(\)]*) return 1 ;;
    esac
}

repo_sudo_require_literal_login() {   # before an install: say why it is refused
    repo_sudo_login_literal && return 0
    printf "refusing to write: sudoers does not read the login '%s' as one literal account; no policy changed\n" "$USER_NAME" >&2
    return 1
}

repo_sudo_login_note() {   # status and posture inspect anyway, and say so
    repo_sudo_login_literal ||
        printf "note: sudoers does not read the login '%s' as one literal account: no install. A managed file can still be inspected and removed; its rule may cover other accounts.\n" "$USER_NAME"
}

repo_sudo_grant() {   # <all|scoped>: the grant line for the exact login
    case "${1}" in
        all)    printf '%s ALL=(ALL) NOPASSWD: ALL\n' "$USER_NAME" ;;
        scoped) printf '%s ALL=(ALL) NOPASSWD: %s\n' "$USER_NAME" "$REPO_SUDO_SCOPED" ;;
        *)      return 1 ;;
    esac
}

# repo_sudo_body <canonical|legacy> <all|scoped>[-h<N>]: the exact content of
# a managed file. -h<N> selects the Nth earlier header, on the legacy path only.
repo_sudo_body() {
    local header="$REPO_SUDO_HEADER" spec="${2}"
    case "$spec" in
        *-h[1-9])
            [ "${1}" = legacy ] || return 1
            header="$(printf '%s\n' "$REPO_SUDO_LEGACY_HEADERS" | sed -n "${spec##*-h}p")"
            [ -n "$header" ] || return 1
            spec="${spec%-h*}" ;;
    esac
    printf '%s\n' "$header"
    if [ "${1}" = canonical ]; then printf '# repo-sudo-owner: %s\n' "$LOGIN_HEX"; fi
    repo_sudo_grant "$spec"
}

repo_sudo_path() {   # <canonical|legacy>: print that path
    if [ "${1}" = canonical ]; then echo "$DROPIN"; else echo "$LEGACY_DROPIN"; fi
}

# repo_sudo_classify <canonical|legacy> prints one of:
#   absent | owned-all | owned-scoped | foreign | symlink | not-regular |
#   unreadable | unknown
# and, for a legacy file under an earlier header, owned-all-h<N> or
# owned-scoped-h<N>.
repo_sudo_definitions() {
    declare -p REPO_SUDO_HEADER REPO_SUDO_LEGACY_HEADERS REPO_SUDO_DIR REPO_SUDO_NOTHING \
        REPO_SUDO_SCOPED REPO_SUDO_AWK USER_NAME LOGIN_HEX DROPIN LEGACY_DROPIN
    declare -f repo_sudo_paths repo_sudo_pending repo_sudo_path repo_sudo_grant repo_sudo_body repo_sudo_classify_path \
        repo_sudo_classify repo_sudo_same_file repo_sudo_chain repo_sudo_identity \
        repo_sudo_effect repo_sudo_effect_report
}

# Preview checks the lock first. Its holder checks only for unfinished stages.
repo_sudo_pending() {
    local entry
    [ -r "$REPO_SUDO_DIR" ] && [ -x "$REPO_SUDO_DIR" ] || return 1
    if [ "${1:-}" = preview ]; then
        entry="$REPO_SUDO_DIR/.repo-sudo.lock"
        if [ -e "$entry" ] || [ -L "$entry" ]; then echo "$entry"; return 0; fi
    fi
    for entry in "$REPO_SUDO_DIR"/.repo-sudo.txn.???????? "$REPO_SUDO_DIR"/.repo-sudo.cleanup.????????; do
        if [ -e "$entry" ] || [ -L "$entry" ]; then echo "$entry"; break; fi
    done
    return 0
}

repo_sudo_recovery_preview() {
    local pending
    pending="$("${SUDO[@]}" -- /bin/bash -p -c "$(repo_sudo_definitions)
repo_sudo_pending preview")" || { echo "cannot inspect transaction stages" >&2; exit 1; }
    [ -n "$pending" ] || return 0
    echo "Unfinished transaction at $pending. Check its recovery state. Leave policy in place."
    case "$pending" in
        "$REPO_SUDO_DIR"/.repo-sudo.cleanup.*) echo "Finish deleting disposable staging files in $pending." ;;
    esac
    echo "Confirmation token: recover:$LOGIN_HEX:$pending"
    exit 0
}

repo_sudo_classify_path() {
    local path rc spec n=0
    path="$(repo_sudo_path "${1}")"
    if [ ! -x "$REPO_SUDO_DIR" ]; then echo unknown; return; fi
    if [ -L "$path" ]; then echo symlink; return; fi
    if [ ! -e "$path" ]; then echo absent; return; fi
    if [ ! -f "$path" ]; then echo not-regular; return; fi
    for spec in all scoped; do
        cmp -s "$path" <(repo_sudo_body "${1}" "$spec"); rc=$?
        case "$rc" in
            0) echo "owned-$spec"; return ;;
            1) ;;
            *) echo unreadable; return ;;
        esac
    done
    if [ "${1}" = legacy ]; then
        while repo_sudo_body legacy "all-h$((n + 1))" >/dev/null 2>&1; do
            n=$((n + 1))
            for spec in "all-h$n" "scoped-h$n"; do
                if cmp -s "$path" <(repo_sudo_body legacy "$spec"); then echo "owned-$spec"; return; fi
            done
        done
    fi
    echo foreign
}

repo_sudo_classify() {
    if [ "${REPO_SUDO_TRANSACTION:-}" = yes ]; then
        repo_sudo_classify_path "${1}"
    else
        "${SUDO[@]}" -- /bin/bash -p -c "$(repo_sudo_definitions)
repo_sudo_classify_path "\${1}"" repo-sudo "${1}" 2>/dev/null || echo unknown
    fi
}

# repo_sudo_same_file <a> <b>: 0 when both paths name one file, 1 when they
# do not, 2 when that cannot be read. It reads with the same access as the
# files themselves.
repo_sudo_same_file() {
    local rc
    if [ "${REPO_SUDO_TRANSACTION:-}" = yes ]; then
        [ "${1}" -ef "${2}" ]
        return
    fi
    "${SUDO[@]}" -- /bin/bash -p -c '[ "${1}" -ef "${2}" ] || exit 3' repo-sudo "${1}" "${2}" 2>/dev/null; rc=$?
    case "$rc" in 0) return 0 ;; 3) return 1 ;; *) return 2 ;; esac
}

# repo_sudo_chain <path> sets REPO_CHAIN to included | ignored | invalid |
# unknown and REPO_CHAIN_DETAIL to visudo's own words for that file. Exit
# status alone is not consulted: an ignored file leaves `visudo -c` exiting 0.
REPO_CHAIN=""; REPO_CHAIN_DETAIL=""
repo_sudo_chain() {
    local out rc mine line listed same unsettled=""
    REPO_CHAIN_DETAIL=""
    if [ "${REPO_SUDO_TRANSACTION:-}" = yes ]; then
        out="$(LC_ALL=C visudo -c 2>&1)"; rc=$?
    else
        out="$(LC_ALL=C "${SUDO[@]}" visudo -c 2>&1)"; rc=$?
    fi
    if [ "$rc" -ne 0 ] && grep -q '^sudo:' <<< "$out"; then
        REPO_CHAIN=unknown; REPO_CHAIN_DETAIL="$out"; return 0
    fi
    mine="$(printf '%s\n' "$out" | awk -v p="${1}: " 'index($(0), p) == 1')"
    if [ -z "$mine" ]; then
        # visudo names a file the way its @includedir spells the directory:
        # macOS lists /private/etc/sudoers.d/<file> for /etc/sudoers.d/<file>.
        # A same-named line counts only when it is this very file — the same
        # name in another directory is another file.
        while IFS= read -r line; do
            listed="${line%%: *}"
            case "$listed" in /*"/${1##*/}") ;; *) continue ;; esac
            repo_sudo_same_file "$listed" "${1}"; same=$?
            if [ "$same" -eq 0 ]; then mine="$line"; break; fi
            [ "$same" -eq 1 ] || unsettled="$listed"
        done <<< "$out"
        if [ -z "$mine" ] && [ -n "$unsettled" ] && [ "$rc" -eq 0 ]; then
            REPO_CHAIN=unknown
            REPO_CHAIN_DETAIL="cannot read whether $unsettled, which visudo lists, is ${1}"
            return 0
        fi
    fi
    if [ -n "$mine" ]; then REPO_CHAIN_DETAIL="$mine"; else REPO_CHAIN_DETAIL="$out"; fi
    if [ "$rc" -eq 0 ] && [ -n "$mine" ]; then REPO_CHAIN=included
    elif [ "$rc" -eq 0 ]; then REPO_CHAIN=ignored
    else REPO_CHAIN=invalid
    fi
}

# repo_sudo_effect <all|scoped> sets REPO_EFFECT to verified | broader | passwd
# | denied | none | overridden | ambiguous | unknown, and REPO_EFFECT_DETAIL to
# the rule responsible — all from the policy listing, never from a cached
# credential.
REPO_EFFECT=""; REPO_EFFECT_DETAIL=""
repo_sudo_effect() {
    local listing rc line
    REPO_EFFECT_DETAIL=""
    if [ "${REPO_SUDO_TRANSACTION:-}" = yes ]; then
        listing="$(LC_ALL=C sudo -n -l -U "$USER_NAME" 2>&1)"; rc=$?
    else
        listing="$(LC_ALL=C "${SUDO[@]}" -l 2>&1)"; rc=$?
    fi
    if [ "$rc" -ne 0 ]; then
        case "$listing" in
            *"may not run sudo"*|*"is not allowed to run sudo"*) REPO_EFFECT=none; return 0 ;;
        esac
        REPO_EFFECT_DETAIL="$(printf '%s\n' "$listing" | head -1)"
        [ -n "$REPO_EFFECT_DETAIL" ] || REPO_EFFECT_DETAIL="the listing was refused"
        REPO_EFFECT=unknown; return 0
    fi
    line="$(printf '%s\n' "$listing" | awk -v scope="${1}" -v allow="$REPO_SUDO_SCOPED" \
        -v ident="$(repo_sudo_identity "$listing")" "$REPO_SUDO_AWK")"
    REPO_EFFECT="${line%% *}"
    REPO_EFFECT_DETAIL="${line#* }"
    [ "$line" != "${line#* }" ] || REPO_EFFECT_DETAIL=""
}

repo_sudo_effect_report() {   # <all|scoped>: the verdict, with the rule behind it
    repo_sudo_effect "${1}"
    printf '%-7s %s\n' "${1}:" "$REPO_EFFECT"
    case "$REPO_EFFECT" in verified|none) ;; *) [ -z "$REPO_EFFECT_DETAIL" ] || printf '        %s\n' "$REPO_EFFECT_DETAIL" ;; esac
}

# repo_sudo_state_report <canonical|legacy> [show]: the path, its state, and
# whether sudo reads it; "show" also prints the content of an owned file.
repo_sudo_state_report() {
    local path state
    path="$(repo_sudo_path "${1}")"
    state="$(repo_sudo_classify "${1}")"
    [ "${1}" != canonical ] || repo_sudo_login_note
    printf '%-10s %s\n' "${1}" "$path"
    printf '           file:  %s\n' "$state"
    case "$state" in owned-*) ;; *) return 0 ;; esac
    repo_sudo_chain "$path"
    case "$REPO_CHAIN" in
        included) printf '           sudo:  reads it (visudo -c lists it as parsed)\n' ;;
        ignored)  printf '           sudo:  DOES NOT READ IT (visudo -c passes without listing it)\n' ;;
        invalid)  printf '           sudo:  the chain it is in fails validation:\n%s\n' "$REPO_CHAIN_DETAIL" ;;
        unknown)  printf '           sudo:  unknown (the chain could not be read):\n%s\n' "$REPO_CHAIN_DETAIL" ;;
    esac
    if [ "${2:-}" = show ]; then
        printf '           contents:\n'
        repo_sudo_body "${1}" "${state#owned-}" | sed 's/^/             /'
    fi
}
```

## Confirmed transaction

Use after the operator confirms the preview. Run this fence, the helpers,
and `repo_sudo_apply` with the confirmed inputs in one Bash call.

```bash
# repo-sudo transaction — run with the helpers and the confirmed preview token
delete_file() {
    local path="${1}"
    rm -f "$path"
}

backup_file() {
    local kind="${1}" state="${2}" path
    path="$(repo_sudo_path "$kind")"
    case "$state" in owned-*) ;; *) return 0 ;; esac
    if cp -p "$path" "$STAGE/$kind" &&
        cmp -s "$STAGE/$kind" <(repo_sudo_body "$kind" "${state#owned-}"); then
        return 0
    fi
    printf 'could not back up %s; policy unchanged\n' "$path" >&2
    return 1
}

# The record is data. Bind the exact login to the hex in its confirmed preview,
# and derive both destinations inside the configured directory. Function locals
# also bind the file classifiers to that login for the duration of the report.
recovery_steps() {
    local saved="${1}" USER_NAME LOGIN_HEX DROPIN LEGACY_DROPIN mode hex scope canon legacy
    local kind before after current path backup
    [ -d "$saved" ] && [ ! -L "$saved" ] &&
        [ -f "$saved/record" ] && [ ! -L "$saved/record" ] || return 1
    { IFS= read -r USER_NAME && IFS=: read -r mode hex scope canon legacy; } < "$saved/record" || return 1
    repo_sudo_paths && [ "$hex" = "$LOGIN_HEX" ] &&
        cmp -s "$saved/record" <(printf '%s\n' "$USER_NAME" "$mode:$hex:$scope:$canon:$legacy") || return 1
    case "$mode:$scope" in install:all|install:scoped|remove:all|remove:scoped) ;; *) return 1 ;; esac
    for kind in canonical legacy; do
        if [ "$kind" = canonical ]; then before="$canon"; else before="$legacy"; fi
        case "$before" in
            absent|owned-all|owned-scoped|foreign|symlink|not-regular) ;;
            owned-all-h[123]|owned-scoped-h[123]) [ "$kind" = legacy ] || return 1 ;;
            *) return 1 ;;
        esac
        backup="$saved/$kind"
        if [ -e "$backup" ] || [ -L "$backup" ]; then
            [[ "$before" == owned-* ]] && [ -f "$backup" ] && [ ! -L "$backup" ] &&
                cmp -s "$backup" <(repo_sudo_body "$kind" "${before#owned-}") || return 1
        fi
        if [ "$kind:$mode" = canonical:install ]; then
            case "$before" in absent|owned-*) ;; *) return 1 ;; esac
            after="owned-$scope"
        elif [ "${before#owned-}" != "$before" ]; then after=absent
        else continue
        fi
        current="$(repo_sudo_classify_path "$kind")"
        [ "$current" != "$before" ] || continue   # untouched or already restored
        [ "$current" = "$after" ] || return 1
        path="$(repo_sudo_path "$kind")"
        if [ "$before" = absent ]; then
            printf '  remove %s (this run created it)\n' "$path"
        else
            [ -f "$backup" ] || return 1
            printf '  restore %s to %s (cp -p keeps its mode and owner)\n' "$backup" "$path"
        fi
    done
    return 0
}

report_recovery() {
    local saved="${1}" steps
    echo "an earlier transaction did not finish and its saved files are still in $saved. As root:" >&2
    if ! steps="$(recovery_steps "$saved")"; then
        echo "  Cannot verify the recovery record, backups or destinations. Preserve $saved and inspect the original policy manually." >&2
        return 1
    fi
    [ -z "$steps" ] || printf '%s\n' "$steps" >&2
    echo "  run visudo -c and fix what it reports" >&2
    echo "  remove $saved — /repo:sudo changes nothing more while it exists" >&2
}

restore_file() {
    local kind="${1}" before="${2}" path
    path="$(repo_sudo_path "$kind")"
    if [ "$before" = absent ]; then delete_file "$path"
    else
        [ -f "$STAGE/$kind" ] && [ ! -L "$STAGE/$kind" ] &&
            mv -f "$STAGE/$kind" "$path"
    fi
}

rollback() {
    local bad=""
    trap '' HUP INT TERM
    if [ "$CHANGED_LEGACY" = yes ]; then
        restore_file legacy "$LEGACY" || bad="$bad $LEGACY_DROPIN"
    fi
    if [ "$CHANGED_CANON" = yes ]; then
        restore_file canonical "$CANON" || bad="$bad $DROPIN"
    fi
    CHANGED_LEGACY=no CHANGED_CANON=no
    if ! LC_ALL=C visudo -c; then bad="$bad (sudoers chain)"; fi
    if [ -n "$bad" ]; then
        PRESERVE_STAGE=yes
        printf 'ROLLBACK FAILED (%s):%s; saved files are in %s\n' "${1}" "$bad" "$STAGE" >&2
        report_recovery "$STAGE"
    else
        printf 'verification failed (%s) — previous policy restored\n' "${1}" >&2
    fi
    return 1
}

# Renaming the directory commits the verified policy. Even if every file but
# one is deleted, the surviving directory name still means cleanup only.
retire_stage() {
    local retired="$REPO_SUDO_DIR/.repo-sudo.cleanup.${STAGE##*.}"
    # Finish the commit and EXIT cleanup together. A hard stop still leaves
    # the directory under exactly one of its two names.
    trap '' HUP INT TERM
    [ ! -e "$retired" ] && [ ! -L "$retired" ] && mv -f "$STAGE" "$retired" || return 1
    STAGE="$retired"
}

discard_stage() {
    local stage="${1}" file
    [ -d "$stage" ] && [ ! -L "$stage" ] || return 1
    for file in candidate canonical legacy record; do
        delete_file "$stage/$file" || return 1
    done
    rmdir "$stage"
}

cleanup() {
    local rc="${1}"
    trap '' HUP INT TERM
    if [ -n "$STAGE" ] && [ "$PRESERVE_STAGE" != yes ]; then
        # A pre-write failure or completed rollback also has disposable backups.
        if [[ "$STAGE" == "$REPO_SUDO_DIR"/.repo-sudo.txn.* ]] && ! retire_stage; then
            echo "could not retire staging directory $STAGE; inspect it before retrying" >&2
            rc=1
        elif ! discard_stage "$STAGE"; then
            echo "staging cleanup failed at $STAGE; retry to finish cleanup. Leave policy in place." >&2
            rc=1
        fi
    fi
    # One unlink releases the lock, and only while it still carries this
    # process's record.
    if [ "$(readlink "$LOCK" 2>/dev/null)" != "$LOCK_RECORD" ] || ! delete_file "$LOCK"; then
        echo "could not release transaction lock $LOCK" >&2
        rc=1
    fi
    exit "$rc"
}

# The lock is a symbolic link whose target text is the owner record. One
# symlink call publishes the name together with the record, and one unlink
# releases it. A stop at any instant leaves no lock, or a lock that names its
# process: there is no lock without an owner for a later run to wait on.
take_lock() {
    LOCK_RECORD="$(lock_stamp "$$")"
    [ -n "$LOCK_RECORD" ] && [ ! -e "$LOCK" ] && [ ! -L "$LOCK" ] &&
        ln -s -n "$LOCK_RECORD" "$LOCK" 2>/dev/null &&
        [ "$(readlink "$LOCK" 2>/dev/null)" = "$LOCK_RECORD" ]
}

# Mark comparable stamps explicitly. Older owner records used local time.
lock_stamp() {
    local start
    if start="$(LC_ALL=C TZ=UTC0 ps -o lstart= -p "${1}" 2>/dev/null)" && [ -n "$start" ]; then
        printf '%s UTC %s\n' "${1}" "$(sed 's/^ *//; s/ *$//; s/  */ /g' <<< "$start")"
    else
        printf '%s\n' "${1}"
    fi
}

report_lock() {
    local record holder current pending
    local stamp='^[1-9][0-9]* UTC [A-Z][a-z]{2} [A-Z][a-z]{2} [0-9]{1,2} [0-9]{2}:[0-9]{2}:[0-9]{2} [0-9]{4}$'
    if [ ! -e "$LOCK" ] && [ ! -L "$LOCK" ]; then
        echo "cannot create the sudoers transaction lock $LOCK; nothing changed" >&2
        return
    fi
    record="$(readlink "$LOCK" 2>/dev/null)" || record=""
    if [ -L "$LOCK" ] && [ -z "$record" ]; then
        # A link that cannot be read may be a live lock. Never offer removal.
        echo "cannot read the owner record of the lock $LOCK. Ownership is uncertain. Leave the lock and saved files in place and retry." >&2
        return
    fi
    holder="${record%% *}"
    if [[ ! "$holder" =~ ^[1-9][0-9]*$ ]]; then
        # take_lock publishes the record with the name, so this is not a lock
        # that a transaction is still taking or releasing. Waiting cannot
        # clear it: say what to do instead.
        echo "$LOCK carries no owner record, so no transaction holds it; nothing changed" >&2
        echo "As root: inspect $LOCK and remove it, then run this again" >&2
        return
    fi
    if kill -0 "$holder" 2>/dev/null; then
        current="$(lock_stamp "$holder")"
        if [[ ! "$record" =~ $stamp || ! "$current" =~ $stamp ]]; then
            echo "process $holder is running. Ownership of $LOCK is uncertain. Leave the lock and saved files in place and retry." >&2
            return
        fi
        if [ "$current" = "$record" ]; then
            echo "another sudoers transaction is running (process $holder) and holds $LOCK; nothing changed" >&2
            return
        fi
        # Two comparable UTC stamps differ, so this PID has been reused.
    fi
    echo "the lock $LOCK was left by process $holder, which is no longer running; nothing changed" >&2
    pending="$(repo_sudo_pending)" || return 1
    case "$pending" in
        "$REPO_SUDO_DIR"/.repo-sudo.txn.*) report_recovery "$pending" || return 1 ;;
        "$REPO_SUDO_DIR"/.repo-sudo.cleanup.*) echo "Only staging cleanup remains at $pending. Leave policy in place." >&2 ;;
    esac
    echo "Last, as root: remove $LOCK, then run this again" >&2
}

transaction() {
    local CANON LEGACY RETIRED MESSAGE pending
    # Bash 3.2 unwinds function locals before the EXIT trap. Keep the
    # trap state in the dedicated transaction shell.
    LOCK="$REPO_SUDO_DIR/.repo-sudo.lock"
    STAGE="" PRESERVE_STAGE=no
    CHANGED_CANON=no CHANGED_LEGACY=no
    umask 077
    if ! take_lock; then
        report_lock
        return 1
    fi
    trap 'cleanup $?' EXIT
    trap 'if [ "$CHANGED_CANON:$CHANGED_LEGACY" != no:no ]; then rollback "interrupted"; fi; exit 1' HUP INT TERM
    pending="$(repo_sudo_pending)" || exit 1
    case "$pending" in
        "$REPO_SUDO_DIR"/.repo-sudo.txn.*) report_recovery "$pending"; exit 1 ;;
        "$REPO_SUDO_DIR"/.repo-sudo.cleanup.*)
            [ "$CONFIRMED" = "recover:$LOGIN_HEX:$pending" ] || { echo "inspect and confirm cleanup of $pending" >&2; exit 1; }
            discard_stage "$pending" || { echo "staging cleanup failed at $pending" >&2; exit 1; }
            echo "Finished staging cleanup at $pending. Policy unchanged. Preview any new change separately."
            exit 0 ;;
    esac
    CANON="$(repo_sudo_classify canonical)"
    LEGACY="$(repo_sudo_classify legacy)"
    if [ "$CONFIRMED" != "$MODE:$LOGIN_HEX:$SCOPE:$CANON:$LEGACY" ]; then
        echo "the confirmed preview no longer matches; inspect and confirm again" >&2
        exit 1
    fi
    case "$CANON:$LEGACY" in
        *unknown*|*unreadable*) echo "refusing to write without readable inspection" >&2; exit 1 ;;
    esac
    if [ "$MODE" = install ]; then
        case "$CANON" in
            owned-*|absent) ;;
            *) echo "refusing to write: $DROPIN is $CANON" >&2; exit 1 ;;
        esac
    elif [ "${CANON#owned-}" = "$CANON" ] && [ "${LEGACY#owned-}" = "$LEGACY" ]; then
        echo "$REPO_SUDO_NOTHING"
        exit 0
    fi

    STAGE="$(mktemp -d "$REPO_SUDO_DIR/.repo-sudo.txn.XXXXXXXX")" || exit 1
    printf '%s\n' "$USER_NAME" "$CONFIRMED" > "$STAGE/record" || exit 1
    backup_file canonical "$CANON" && backup_file legacy "$LEGACY" || exit 1
    # Read the saved plan back before the first change. At this point neither
    # destination should require an undo step.
    local steps
    if ! steps="$(recovery_steps "$STAGE")" || [ -n "$steps" ]; then
        echo "could not verify the recovery record against the original policy; nothing changed" >&2
        exit 1
    fi

    if [ "$MODE" = install ]; then
        if [ "$CANON" != "owned-$SCOPE" ]; then
            if ! repo_sudo_body canonical "$SCOPE" > "$STAGE/candidate" ||
                ! chmod 440 "$STAGE/candidate" || ! LC_ALL=C visudo -cf "$STAGE/candidate"; then
                echo "candidate sudoers failed validation — nothing installed" >&2
                exit 1
            fi
            CHANGED_CANON=yes
            mv -f "$STAGE/candidate" "$DROPIN" || { rollback "could not write $DROPIN"; exit 1; }
        fi
        repo_sudo_chain "$DROPIN"
        if [ "$REPO_CHAIN" != included ]; then
            rollback "sudo does not read $DROPIN: $REPO_CHAIN; $REPO_CHAIN_DETAIL"
            exit 1
        fi
    elif [ -f "$STAGE/canonical" ]; then
        CHANGED_CANON=yes
        delete_file "$DROPIN" || { rollback "could not remove $DROPIN"; exit 1; }
    fi

    if [ -f "$STAGE/legacy" ]; then
        CHANGED_LEGACY=yes
        delete_file "$LEGACY_DROPIN" || { rollback "could not remove $LEGACY_DROPIN"; exit 1; }
    elif [ "$LEGACY" != absent ]; then
        printf 'left in place (%s): %s\n' "$LEGACY" "$LEGACY_DROPIN"
    fi

    if [ "$MODE" = remove ]; then
        LC_ALL=C visudo -c || { rollback "the sudoers chain failed after removal"; exit 1; }
        retire_stage || { rollback "could not record the verified removal"; exit 1; }
        CHANGED_CANON=no CHANGED_LEGACY=no
        [ ! -f "$STAGE/canonical" ] || printf 'removed: %s\n' "$DROPIN"
        [ ! -f "$STAGE/legacy" ] || printf 'removed: %s\n' "$LEGACY_DROPIN"
        echo "passwordless policy that remains, read from the policy listing:"
        repo_sudo_effect_report all
        repo_sudo_effect_report scoped
        exit 0
    fi

    repo_sudo_chain "$DROPIN"
    if [ "$REPO_CHAIN" != included ]; then
        rollback "the chain no longer lists $DROPIN: $REPO_CHAIN; $REPO_CHAIN_DETAIL"
        exit 1
    fi
    repo_sudo_effect "$SCOPE"
    if [ "$REPO_EFFECT" != verified ]; then
        rollback "the policy listing reads $REPO_EFFECT for passwordless $SCOPE, not verified ($REPO_EFFECT_DETAIL)"
        exit 1
    fi

    if [ "$CHANGED_CANON" = yes ]; then
        MESSAGE=installed
    else
        MESSAGE='already installed and verified'
    fi
    RETIRED="$CHANGED_LEGACY"
    retire_stage || { rollback "could not record the verified install"; exit 1; }
    CHANGED_CANON=no CHANGED_LEGACY=no
    printf '%s: %s (%s)\n' "$MESSAGE" "$DROPIN" "$SCOPE"
    [ "$RETIRED" = no ] || printf 'retired the legacy file %s\n' "$LEGACY_DROPIN"
    exit 0
}

repo_sudo_apply() {
    MODE="${MODE:-install}"
    SCOPE="${SCOPE:-all}"
    case "$MODE" in install|remove) ;; *) echo "MODE must be install or remove" >&2; exit 1 ;; esac
    case "$SCOPE" in all|scoped) ;; *) echo "SCOPE must be all or scoped" >&2; exit 1 ;; esac
    [ -n "${CONFIRMED:-}" ] || { echo "a confirmed preview token is required" >&2; exit 1; }
    repo_sudo_resolve || exit 1
    # Both limits below are on writing a grant. A recovery token writes none.
    if [ "$MODE" = install ] && [[ "$CONFIRMED" != recover:* ]]; then
        repo_sudo_require_literal_login || exit 1
    fi
    # The length limit is on creating the canonical file. A removal works on
    # whichever managed path exists, and a legacy name can fit where it cannot.
    if [ "$MODE" = install ] && [[ "$CONFIRMED" != recover:* ]] && ! repo_sudo_name_fits "${DROPIN##*/}"; then
        echo "refusing to write: the canonical name is too long for a file in $REPO_SUDO_DIR" >&2
        exit 1
    fi

    sudo -- /bin/bash -p -c "$(repo_sudo_definitions)
$(declare -p MODE SCOPE CONFIRMED)
$(declare -f delete_file backup_file recovery_steps report_recovery restore_file rollback retire_stage discard_stage cleanup take_lock \
    lock_stamp report_lock transaction)
REPO_SUDO_TRANSACTION=yes
transaction"
}
```

## Policy verdicts

`repo_sudo_effect_report` prints one verdict for `all:` and one for `scoped:`.
Each is read from the whole policy listing, whichever file or rule grants it.
`/repo:sudo --status` and the host posture check both report them in these
terms.

- `all: verified` — unrestricted passwordless sudo. No other verdict on
  either line supports that claim.
- `scoped: verified` — launchctl, pkill, spctl and renice are passwordless.
  Other rules can make more commands passwordless.
- `scoped: broader` — those four commands are passwordless, and the
  `NOPASSWD: ALL` rule printed with the verdict grants more than the four.
  How much more is the `all:` line's answer. Beside `all: verified` it is
  everything. Beside `all: overridden` or `all: ambiguous` it is a broad
  grant with an exception: the `all:` line prints the entry that takes a
  command back, or may. That grant is in effect, and it is not unrestricted.
- `all: overridden` — a `NOPASSWD: ALL` rule is in effect except where a
  later entry takes a command back. The verdict prints the first such entry.
- `scoped: partial` — only some of the four are passwordless. The others are
  listed, each with its own verdict.
- `passwd`, `denied`, `none` — that scope is not passwordless: the deciding
  rule asks for a password or denies the command, or no rule applies.
- `ambiguous` — a rule may apply and the listing cannot settle it: a glob,
  arguments, an unsettled path, or a run-as it cannot resolve.
- `unknown` — the listing could not be read. It is never a pass and never a
  failure.

## Host posture check

Run this fence with the read-only helpers in one Bash call. It inspects
both managed drop-in paths and reads the scope from the sudo policy listing.

```bash
# host-optimize sudo posture — needs the /repo:sudo helpers (sudo.md step 1) in this call. Read-only.
if repo_sudo_resolve; then
    repo_sudo_state_report canonical
    repo_sudo_state_report legacy
    repo_sudo_effect_report all
    repo_sudo_effect_report scoped
else
    echo "sudo posture: cannot resolve the login name" >&2
fi
```

Read the `all:` and `scoped:` lines as "Policy verdicts" above defines them,
then grade the finding:

- **info**: `all: verified` — unrestricted passwordless sudo — or
  `scoped: verified` — passwordless for launchctl, pkill, spctl and renice.
  Say which scope, and at which of the two paths the managed file lives.
- **warn**: `all: overridden`, or `scoped: broader` without `all: verified` —
  a broad grant with an exception. A `NOPASSWD: ALL` rule is in effect, and
  the `all:` line prints the entry that takes a command back, or may. Quote
  it. `scoped: broader` beside it means the four scoped commands are still
  passwordless. Report neither unrestricted access nor a grant that is not
  in effect.
- **warn**: the login note is printed and a managed file is `owned-*` — the
  rule was written from a login sudoers does not read as that one account, so
  it may grant other accounts. Report this even beside `verified`, and point to
  `/repo:sudo --remove`.
- **warn**: `scoped: partial` — report the scoped commands that still require
  a password, are denied or could not be verified. If both scopes are
  `passwd` or `none`, report that the listing verifies neither blanket
  access nor the four scoped commands.
- **warn**: a managed file is `owned-all` or `owned-scoped` but marked
  `DOES NOT READ IT` or in a chain that fails validation, or sudo reads it
  and the listing reads `passwd`, `denied` or `none` for its scope — the
  grant is on disk and not in effect (a dotted legacy name, an invalid chain,
  or a later rule taking it back).
- **unknown**: report it as unknown, never as a clean or a missing posture. A
  cold session on a machine with no passwordless rule can read neither
  `/etc/sudoers.d` nor the listing, and that is not evidence of absence.
  `broader`, `overridden` and `ambiguous` print the rule responsible —
  quote it in the finding.
