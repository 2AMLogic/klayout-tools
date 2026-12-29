"""Static deck preflight for the ``klayout`` DRC engine: host-command
scanning (issue #2333), ``-rd`` global scanning (issue #3816) and deck-tree
identity (issue #3076).

Split out of :mod:`klayout_tools.drc_klayout_engine` (file-size ratchet,
issue #8696). The public :func:`scan_deck_globals` and the internal helpers
:func:`_deck_tree_identity`, :func:`_with_deck_tree` and
:func:`_missing_deck_globals_warning` remain importable from
:mod:`klayout_tools.drc_klayout_engine`, which re-exports them.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
from collections.abc import Iterable
from typing import Any

from ._provenance import sha256_file
from .deck_global_defaults import _record_deck_default
from .drc import DrcError
from .drc_deck_define import DerivedDeck, record_defines
from .drc_deck_includes import _deck_script_files
from .pdk_native_drc import gf180_main_path

#: Ruby's shell-out forms, as they appear in a KLayout DRC-DSL driver script
#: (issue #2333). Each alternative captures the *command string* the host
#: shell would run, which :func:`_shell_command_words` then reduces to the
#: executables it names. Backticks and ``%x`` are the literal forms; the rest
#: are the method calls whose first argument is a command line.
_RUBY_SHELL_OUT_RES = (
    # `pmap #{Process.pid} | tail -1`
    re.compile(r"`(?P<cmd>[^`\n]*)`"),
    # %x{...} / %x(...) / %x[...]
    re.compile(r"%x[{(\[](?P<cmd>[^)}\]\n]*)[)}\]]"),
    # system("..."), exec('...'), spawn("..."), IO.popen("..."),
    # Open3.capture3("..."), Open3.popen3('...'), ...
    re.compile(
        r"\b(?:system|exec|spawn|IO\.popen|Open3\.\w+)\s*\(?\s*"
        r"""(?:"(?P<cmd_dq>[^"\n]*)"|'(?P<cmd_sq>[^'\n]*)')"""
    ),
)

#: Words that name no external executable: shell builtins/keywords, plus the
#: redirection/grouping artifacts a naive split can leave behind. Anything
#: here is skipped rather than looked up on PATH.
_SHELL_BUILTIN_WORDS = frozenset(
    {
        ".",
        ":",
        "[",
        "alias",
        "bg",
        "break",
        "case",
        "cd",
        "command",
        "continue",
        "do",
        "done",
        "echo",
        "elif",
        "else",
        "esac",
        "eval",
        "exec",
        "exit",
        "export",
        "false",
        "fg",
        "fi",
        "for",
        "function",
        "if",
        "jobs",
        "local",
        "printf",
        "pwd",
        "read",
        "return",
        "set",
        "shift",
        "source",
        "test",
        "then",
        "time",
        "trap",
        "true",
        "type",
        "ulimit",
        "umask",
        "unalias",
        "unset",
        "until",
        "wait",
        "while",
    }
)

#: A word that could plausibly name an executable: a bare command name or a
#: path to one. Anything else (a redirection fragment, a glob, a quote-mangled
#: token) is skipped -- the preflight only reports what it is sure about.
_COMMAND_WORD_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.+-]*$|^[./~][\w./+-]*$")


def _shell_command_words(command: str) -> list[str]:
    """The executables a shell would run for ``command`` -- the first word of
    each pipeline/list segment (issue #2333).

    Conservative by design: a segment whose command word is Ruby-interpolated
    (``#{...}``), a shell builtin, or anything that does not look like a
    command name at all yields nothing rather than a guess, because every word
    returned here becomes a hard failure when it is missing from PATH.
    """
    words: list[str] = []
    for segment in re.split(r"\|\||&&|[|;\n]", command):
        tokens = segment.strip().lstrip("(").strip().split()
        # Leading `FOO=bar` environment assignments precede the command.
        while tokens and re.fullmatch(r"[A-Za-z_]\w*=.*", tokens[0]):
            tokens.pop(0)
        if not tokens:
            continue
        word = tokens[0]
        # Only a *matched* surrounding quote pair is stripped: a stray
        # apostrophe (Ruby renders names as `foo', so a line quoting two of
        # them pairs the backticks by accident) must keep it and be rejected
        # by `_COMMAND_WORD_RE` below rather than become a bogus lookup.
        if len(word) >= 2 and word[0] == word[-1] and word[0] in "\"'":
            word = word[1:-1]
        if "#{" in word or "$" in word:
            continue
        if word in _SHELL_BUILTIN_WORDS or not _COMMAND_WORD_RE.match(word):
            continue
        words.append(word)
    return words


#: Ruby ``$name`` global reads. A leading letter/underscore excludes the
#: special ``$0``/``$1``/``$!`` forms.
_DECK_GLOBAL_RE = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)")

#: Globals that are never a caller-tunable deck variable: ``klt`` supplies
#: ``input``/``report`` itself, ``top_cell`` is the optional cell name the
#: PDK decks read under ``if $input``, and the rest are Ruby's own.
_DECK_GLOBAL_IGNORED = frozenset(
    {
        "input", "report", "top_cell",
        "stdout", "stderr", "stdin", "PROGRAM_NAME", "LOAD_PATH",
        "LOADED_FEATURES", "DEBUG", "VERBOSE", "FILENAME", "CHILD_STATUS",
    }
)  # fmt: skip


def scan_deck_globals(
    deck_file: str, extra_ignored: Iterable[str] = (), *, runset_idioms: bool = False
) -> list[dict[str, Any]]:
    """Best-effort static scan of the ``-rd`` globals a KLayout DRC deck
    consumes (issue #3816), following literal Ruby and ``# %include``
    includes as :func:`_deck_script_files` does.

    Returns a name-sorted list of ``{"name", "required_by_caller",
    "default"}``. A global whose first assignment is guarded by ``defined?``
    (block, trailing modifier, or ``||=``) is ``required_by_caller: False``
    with that assignment's literal as ``default``; every other ``$name``
    mentioned outside a comment is ``required_by_caller: True`` with
    ``default: None``. See :data:`_DECK_GLOBAL_IGNORED` for what is skipped.
    ``extra_ignored`` names more; ``runset_idioms`` (LVS runsets, issue #5827)
    adds the ``<helper>?($x)`` and ``$x || '<literal>'`` defaults (DRC: off).

    A heuristic, not a Ruby parser: a missing entry is not proof the deck
    ignores a variable, and an unreadable file contributes nothing.
    """
    defaults: dict[str, str | None] = {}
    seen: set[str] = set()
    for source in _deck_script_files(deck_file):
        try:
            with open(source, encoding="utf-8", errors="replace") as handle:
                lines = handle.read().splitlines()
        except OSError:
            continue
        guarded: str | None = None
        for line in lines:
            if line.lstrip().startswith("#"):
                continue
            guarded = _record_deck_default(
                line, guarded, defaults, runset_idioms=runset_idioms
            )
            seen.update(_DECK_GLOBAL_RE.findall(line))
    ignored = _DECK_GLOBAL_IGNORED | frozenset(extra_ignored)
    names = {n for n in seen | set(defaults) if n not in ignored}
    # A name only ever assigned (never read, never default-guarded) is deck
    # internal state, not an input; but we cannot tell reads from writes
    # line-wise beyond the default forms, so every mentioned name is listed.
    return [
        {
            "name": name,
            "required_by_caller": name not in defaults,
            "default": defaults.get(name),
        }
        for name in sorted(names)
    ]


def _missing_deck_globals_warning(
    deck_file: str, deck_vars: dict[str, str] | None
) -> list[dict[str, Any]]:
    """The ``warnings[]`` entry (issue #3816) for a deck that reads
    ``required_by_caller`` globals while the run supplied none of them.

    Empty list (no warning) when the deck needs none, or when any
    ``--deck-var`` covers a required one. Never affects status/exit code.
    """
    supplied = set(deck_vars or {})
    required = [
        g["name"] for g in scan_deck_globals(deck_file) if g["required_by_caller"]
    ]
    if not required or supplied & set(required):
        return []
    names = ", ".join(required)
    return [
        {
            "category": "deck_globals_not_supplied",
            "count": 1,
            "text": (
                f"deck {os.path.basename(deck_file)} reads -rd global(s) "
                f"[{names}] and no --deck-var supplied any of them; rule "
                "groups gated on them may silently not run (coverage can be "
                "reported as unknown, as in issue #1302). Run `klt pdk decks` "
                "to see each deck's globals and defaults. Static heuristic "
                "scan: a listed global may be harmless."
            ),
        }
    ]


def _scan_deck_host_commands(deck_file: str) -> dict[str, str]:
    """Every host executable the deck script (and every file it includes,
    Ruby-literal, ``# %include`` or a loaded ``Dir`` glob) shells out to,
    mapped to the ``<file>:<line>`` where it was first seen (issue #2333).

    A static, deliberately shallow scan -- see
    :func:`_missing_deck_host_commands` for what that means for the caller.
    """
    found: dict[str, str] = {}
    for source in _deck_script_files(deck_file):
        try:
            with open(source, encoding="utf-8", errors="replace") as handle:
                lines = handle.read().splitlines()
        except OSError:
            continue
        for number, line in enumerate(lines, start=1):
            if line.lstrip().startswith("#"):
                continue
            for pattern in _RUBY_SHELL_OUT_RES:
                for match in pattern.finditer(line):
                    groups = match.groupdict()
                    command = (
                        groups.get("cmd")
                        or groups.get("cmd_dq")
                        or groups.get("cmd_sq")
                        or ""
                    )
                    for word in _shell_command_words(command):
                        found.setdefault(word, f"{source}:{number}")
    return found


def _missing_deck_host_commands(deck_file: str) -> dict[str, str]:
    """The subset of :func:`_scan_deck_host_commands` that is not on ``PATH``,
    mapped to its first ``<file>:<line>`` citation (issue #2333).

    Both directions of error are accepted on purpose, and both are safe:

    - **False negative** (a shell-out through a computed command string, an
      include this cannot resolve): the run proceeds exactly as it did before
      this check existed, and the deck's own failure is still caught by the
      deck-abort check -- now quoting the ``sh: ...: command not found`` line
      that explains it
      (:func:`~klayout_tools.drc_klayout_abort._klayout_deck_error_detail`).
    - **False positive** (a shell-out on a branch this run would never take):
      the caller is told which utility and which line, and
      ``--allow-missing-host-tools`` runs the deck anyway.

    What is *not* acceptable is guessing: a word that might not be a command
    name is never reported, since every word here fails the run by default.
    """
    import shutil

    return {
        command: where
        for command, where in _scan_deck_host_commands(deck_file).items()
        if shutil.which(command) is None
    }


def _deck_tree_identity(deck_file: str) -> dict[str, Any] | None:
    """Additive identity for a deck that is a *tree* of files (issue #3076).

    ``provenance.deck.content_hash`` pins only the entry script; a vendor
    deck that pulls in sibling files via literal ``require``/``load``,
    KLayout's ``# %include`` or a ``__dir__``-relative ``Dir`` glob it loads
    element-wise (issue #10169) is not pinned by it. Returns ``None`` for a
    single-file deck (its identity is unchanged), else ``{"file_count",
    "content_hash", "release"}`` where ``content_hash`` is a sha256 over the
    sorted ``(relative path, file hash)`` pairs of the entry script plus
    every literal include and followed glob match reachable from it, and
    ``release`` is ``git describe --tags --always --dirty`` of the deck's
    checkout (``None`` when it is not a git checkout or git is unavailable).
    Computed-path includes and every other glob spelling are not followed
    (see :func:`_deck_script_files`).
    """
    deck_file = gf180_main_path(deck_file) or deck_file
    files = _deck_script_files(deck_file)
    if len(files) < 2:
        return None
    root = os.path.commonpath([os.path.dirname(f) for f in files])
    digest = hashlib.sha256()
    for rel, path in sorted((os.path.relpath(f, root), f) for f in files):
        digest.update(f"{rel}\0{sha256_file(path)}\n".encode())
    release: str | None = None
    try:
        described = subprocess.run(
            [
                "git",
                "-C",
                os.path.dirname(os.path.abspath(deck_file)),
                "describe",
                "--tags",
                "--always",
                "--dirty",
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if described.returncode == 0:
            release = described.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        release = None
    return {
        "file_count": len(files),
        "content_hash": f"sha256:{digest.hexdigest()}",
        "release": release,
    }


def _preflight_deck_host_tools(deck_file: str, allow_missing_host_tools: bool) -> None:
    """Raise :class:`DrcError` if the deck script shells out to a command
    this host does not have (issue #2333), naming the command and where it is
    used. A no-op when ``allow_missing_host_tools`` is set.

    Called *before* the ``klayout`` subprocess is launched: the failure it
    prevents is not a rule-checking failure at all, and the error the deck
    itself would produce names something else entirely.
    """
    if allow_missing_host_tools:
        return
    missing = _missing_deck_host_commands(deck_file)
    if missing:
        raise DrcError(_missing_host_commands_message(missing))


def _missing_host_commands_message(missing: dict[str, str]) -> str:
    """The actionable error text for a deck whose host utilities are absent
    (issue #2333), one ``deck requires '<cmd>' (not found on PATH)`` line per
    utility with the ``<file>:<line>`` that shells out to it.

    Phrased so the *first* thing the caller reads is the missing utility --
    the whole point of the preflight is that the failure the deck itself
    produces names something else entirely.
    """
    bullets = "\n".join(
        f"  - deck requires {command!r} (not found on PATH) -- shelled out to "
        f"at {where}"
        for command, where in sorted(missing.items())
    )
    return (
        "the DRC-DSL deck script shells out to a host utility this machine "
        "does not have, so it would abort before reporting rules (typically "
        "with a downstream error naming something else entirely):\n"
        f"{bullets}\n"
        "Install the missing utility (e.g. `pmap` ships with procps on "
        "Linux and has no macOS equivalent), point --deck-file at a driver "
        "that does not need it, or pass --allow-missing-host-tools to run "
        "the deck anyway. See docs/cli/drc.md, 'Engine' -> 'klayout'."
    )


def _with_deck_tree(
    provenance: dict[str, Any],
    deck_file: str,
    native_deck: dict | None = None,
    derived: DerivedDeck | None = None,
) -> dict[str, Any]:
    """Record the included files, any loaded macro and any constant override
    (:mod:`klayout_tools.drc_deck_define`, issue #11721) in the deck identity."""
    tree = _deck_tree_identity(deck_file)
    deck = provenance.get("deck")
    if tree is not None and isinstance(deck, dict):
        deck["tree"] = tree
    if native_deck and "preludes" in native_deck:
        provenance["deck"]["preludes"] = native_deck["preludes"]
    if derived is not None:
        record_defines(provenance, derived)
    return provenance
