#!/usr/bin/env bash
# install-metadata-json.sh — structural reader for .loom/install-metadata.json.
#
# Source this file (do not exec). It defines _parse_metadata_json and nothing
# else: no variables, no side effects.
#
# Three consumers read the same file and must agree on what it says:
#   * defaults/scripts/verify-install.sh (installed into every consumer repo)
#     -- the checksum manifest's file list and managed-link map;
#   * scripts/install/manifest.sh (source checkout only) -- the uninstaller's
#     removal list, the installer's reconciliation check and the stale-entry
#     sweep, through _parse_installed_files / _parse_installed_links;
#   * defaults/scripts/resync-installed.sh -- the linked-mode gate's `mode`,
#     `link_root`, `channel`, numeric `layout_version` and `links` string
#     array (#17125).
# They used to carry a parser each, and the installer's jq-less half was a
# naive scan that truncated on `[`, `]` or an escaped quote inside a path
# (#16787). One parser, in one place, next to the script that ships it.

# Structural JSON parser for .loom/install-metadata.json.
# Usage:
#   _parse_metadata_json files <metadata_path>        -> NUL-delimited paths
#   _parse_metadata_json links <metadata_path>        -> NUL-delimited path\0target\0 pairs
#   _parse_metadata_json field <metadata_path> <key>  -> top-level string value (no trailing newline)
#   _parse_metadata_json number <metadata_path> <key> -> top-level number value (no trailing newline)
#   _parse_metadata_json strings <metadata_path> <key> -> NUL-delimited strings of a top-level string array
#   field and number answer nothing unless the top-level value is of that type.
#
# Uses jq when available, python3 as first fallback, and a recursive-descent
# structural awk JSON parser as last fallback so `generate` works even on a
# bare host without jq or python3 while never truncating on `[`, `]`, `}`, `,`,
# or escaped quotes inside path strings (issue #16677).
_parse_metadata_json() {
    local mode="$1" metadata_path="$2" field_key="${3:-}"
    [[ -f "$metadata_path" ]] || return 0

    if command -v jq &>/dev/null; then
        case "$mode" in
            files)
                jq -j '(.installed_files // [])[] | select(type == "string" and length > 0) | (., "\u0000")' \
                    "$metadata_path" 2>/dev/null || true
                ;;
            links)
                jq -j '(.installed_links // [])[] | select(type == "object" and ((.path // "") | type == "string") and (.path // "") != "") | (.path, "\u0000", (if (.target | type) == "string" then .target else "" end), "\u0000")' \
                    "$metadata_path" 2>/dev/null || true
                ;;
            field)
                jq -j --arg k "$field_key" 'if (.[$k] | type) == "string" then .[$k] else "" end' \
                    "$metadata_path" 2>/dev/null || true
                ;;
            number)
                jq -j --arg k "$field_key" 'if (.[$k] | type) == "number" then .[$k] else "" end' \
                    "$metadata_path" 2>/dev/null || true
                ;;
            strings)
                jq -j --arg k "$field_key" '(.[$k] | select(type == "array") | .[] | select(type == "string" and length > 0)) | (., "\u0000")' \
                    "$metadata_path" 2>/dev/null || true
                ;;
        esac
        return 0
    fi

    if command -v python3 &>/dev/null; then
        python3 - "$mode" "$metadata_path" "$field_key" <<'PY' 2>/dev/null || true
import json, sys

mode, path, key = sys.argv[1], sys.argv[2], sys.argv[3]
try:
    with open(path, "r", encoding="utf-8", errors="surrogateescape") as fh:
        data = json.load(fh)
except Exception:
    sys.exit(0)

if not isinstance(data, dict):
    sys.exit(0)

out = sys.stdout.buffer
def write_bytes(s):
    out.write(s.encode("utf-8", errors="surrogateescape"))

if mode == "files":
    items = data.get("installed_files")
    if isinstance(items, list):
        for item in items:
            if isinstance(item, str) and item:
                write_bytes(item)
                out.write(b"\x00")
elif mode == "links":
    items = data.get("installed_links")
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict):
                p = item.get("path")
                t = item.get("target")
                if isinstance(p, str) and p:
                    write_bytes(p)
                    out.write(b"\x00")
                    write_bytes(t if isinstance(t, str) else "")
                    out.write(b"\x00")
elif mode == "field":
    v = data.get(key)
    if isinstance(v, str):
        write_bytes(v)
elif mode == "number":
    v = data.get(key)
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        write_bytes(json.dumps(v))
elif mode == "strings":
    items = data.get(key)
    if isinstance(items, list):
        for item in items:
            if isinstance(item, str) and item:
                write_bytes(item)
                out.write(b"\x00")
PY
        return 0
    fi

    # Pure-awk recursive-descent structural JSON fallback (RFC 8259 string/object/array grammar).
    awk -v mode="$mode" -v field_key="$field_key" '
        function skip_ws() {
            while (pos <= slen) {
                c = substr(src, pos, 1)
                if (c == " " || c == "\t" || c == "\n" || c == "\r") pos++
                else break
            }
        }
        function hexval(ch,    i) {
            i = index("0123456789abcdef", tolower(ch))
            return (i > 0) ? (i - 1) : -1
        }
        function parse_string(    res, ch, esc, h1, h2, h3, h4, cp) {
            if (substr(src, pos, 1) != "\"") { ok = 0; return "" }
            pos++
            res = ""
            while (pos <= slen) {
                ch = substr(src, pos, 1)
                pos++
                if (ch == "\"") return res
                if (ch == "\\") {
                    if (pos > slen) { ok = 0; return "" }
                    esc = substr(src, pos, 1)
                    pos++
                    if (esc == "\"" || esc == "\\" || esc == "/") res = res esc
                    else if (esc == "b") res = res "\b"
                    else if (esc == "f") res = res "\f"
                    else if (esc == "n") res = res "\n"
                    else if (esc == "r") res = res "\r"
                    else if (esc == "t") res = res "\t"
                    else if (esc == "u" && pos + 3 <= slen) {
                        h1 = hexval(substr(src, pos, 1))
                        h2 = hexval(substr(src, pos + 1, 1))
                        h3 = hexval(substr(src, pos + 2, 1))
                        h4 = hexval(substr(src, pos + 3, 1))
                        pos += 4
                        if (h1 >= 0 && h2 >= 0 && h3 >= 0 && h4 >= 0) {
                            cp = ((h1 * 16 + h2) * 16 + h3) * 16 + h4
                            if (cp > 0 && cp < 128) res = res sprintf("%c", cp)
                            else if (cp >= 128 && cp < 2048) {
                                res = res sprintf("%c%c", 192 + int(cp / 64), 128 + (cp % 64))
                            } else if (cp >= 2048) {
                                res = res sprintf("%c%c%c", 224 + int(cp / 4096), 128 + int((cp % 4096) / 64), 128 + (cp % 64))
                            }
                        }
                    } else {
                        res = res esc
                    }
                } else {
                    res = res ch
                }
            }
            ok = 0
            return ""
        }
        function skip_value(    ch) {
            skip_ws()
            if (!ok || pos > slen) { ok = 0; return }
            ch = substr(src, pos, 1)
            if (ch == "\"") {
                parse_string()
            } else if (ch == "{") {
                pos++
                skip_ws()
                if (substr(src, pos, 1) == "}") { pos++; return }
                while (ok && pos <= slen) {
                    skip_ws()
                    parse_string()
                    skip_ws()
                    if (substr(src, pos, 1) != ":") { ok = 0; return }
                    pos++
                    skip_value()
                    skip_ws()
                    ch = substr(src, pos, 1)
                    if (ch == ",") { pos++; continue }
                    if (ch == "}") { pos++; return }
                    ok = 0; return
                }
            } else if (ch == "[") {
                pos++
                skip_ws()
                if (substr(src, pos, 1) == "]") { pos++; return }
                while (ok && pos <= slen) {
                    skip_value()
                    skip_ws()
                    ch = substr(src, pos, 1)
                    if (ch == ",") { pos++; continue }
                    if (ch == "]") { pos++; return }
                    ok = 0; return
                }
            } else {
                while (pos <= slen) {
                    ch = substr(src, pos, 1)
                    if (ch == "," || ch == "}" || ch == "]" || ch == " " || ch == "\t" || ch == "\n" || ch == "\r") break
                    pos++
                }
            }
        }
        function emit_string_array(    ch, s) {
            skip_ws()
            if (substr(src, pos, 1) != "[") { skip_value(); return }
            pos++
            skip_ws()
            if (substr(src, pos, 1) == "]") { pos++; return }
            while (ok && pos <= slen) {
                skip_ws()
                if (substr(src, pos, 1) == "\"") {
                    s = parse_string()
                    if (ok && s != "") printf "%s%c", s, 0
                } else {
                    skip_value()
                }
                skip_ws()
                ch = substr(src, pos, 1)
                if (ch == ",") { pos++; continue }
                if (ch == "]") { pos++; return }
                ok = 0; return
            }
        }
        function parse_number(    start, ch) {
            ch = substr(src, pos, 1)
            if (ch != "-" && (ch < "0" || ch > "9")) return ""
            start = pos
            while (pos <= slen && index("0123456789.eE+-", substr(src, pos, 1)) > 0) pos++
            return substr(src, start, pos - start)
        }
        function emit_link_object(    ch, k, p, t) {
            skip_ws()
            if (substr(src, pos, 1) != "{") { skip_value(); return }
            pos++
            p = ""; t = ""
            skip_ws()
            if (substr(src, pos, 1) == "}") { pos++; return }
            while (ok && pos <= slen) {
                skip_ws()
                k = parse_string()
                skip_ws()
                if (substr(src, pos, 1) != ":") { ok = 0; return }
                pos++
                skip_ws()
                if (k == "path" && substr(src, pos, 1) == "\"") {
                    p = parse_string()
                } else if (k == "target" && substr(src, pos, 1) == "\"") {
                    t = parse_string()
                } else {
                    skip_value()
                }
                skip_ws()
                ch = substr(src, pos, 1)
                if (ch == ",") { pos++; continue }
                if (ch == "}") { pos++; break }
                ok = 0; return
            }
            if (ok && p != "") printf "%s%c%s%c", p, 0, t, 0
        }
        function emit_links_array(    ch) {
            skip_ws()
            if (substr(src, pos, 1) != "[") { skip_value(); return }
            pos++
            skip_ws()
            if (substr(src, pos, 1) == "]") { pos++; return }
            while (ok && pos <= slen) {
                emit_link_object()
                skip_ws()
                ch = substr(src, pos, 1)
                if (ch == ",") { pos++; continue }
                if (ch == "]") { pos++; return }
                ok = 0; return
            }
        }
        { src = src $0 "\n" }
        END {
            slen = length(src)
            pos = 1
            ok = 1
            skip_ws()
            if (substr(src, pos, 1) != "{") exit
            pos++
            skip_ws()
            if (substr(src, pos, 1) == "}") exit
            while (ok && pos <= slen) {
                skip_ws()
                k = parse_string()
                skip_ws()
                if (!ok || substr(src, pos, 1) != ":") exit
                pos++
                skip_ws()
                if (mode == "files" && k == "installed_files") {
                    emit_string_array()
                } else if (mode == "links" && k == "installed_links") {
                    emit_links_array()
                } else if (mode == "strings" && k == field_key) {
                    emit_string_array()
                } else if (mode == "field" && k == field_key && substr(src, pos, 1) == "\"") {
                    v = parse_string()
                    if (ok) printf "%s", v
                    exit
                } else if (mode == "number" && k == field_key) {
                    v = parse_number()
                    if (ok && v != "") printf "%s", v
                    exit
                } else {
                    skip_value()
                }
                skip_ws()
                ch = substr(src, pos, 1)
                if (ch == ",") { pos++; continue }
                if (ch == "}") break
                exit
            }
        }
    ' "$metadata_path" 2>/dev/null || true
}
