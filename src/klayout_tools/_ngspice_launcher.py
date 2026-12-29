"""What runs when a located ``ngspice`` is executed (issue #11664).

``engine_build.binary_sha256`` is the digest of the file the resolved path
names, and on many hosts that file is a small launcher script that ``exec``s
the simulator from a versioned directory. The digest then identifies the
launcher, not the build, and stays put across rebuilds of the binary behind
it. :func:`what_runs` says which of the two the file is and, for a launcher
whose ``exec`` target it can read with certainty, names that target.

The standalone batch capture includes this module as source. Keep its
dependencies in the standard library, and keep it free of annotations and of
``from __future__`` imports: pasted behind another module in the capture
program, a second ``__future__`` line is a syntax error.
"""

import os
import re
import shlex

#: Bytes of a candidate launcher read. A longer script is not one whose
#: ``exec`` klt can vouch for; its target is reported unknown.
LAUNCHER_SOURCE_MAX = 65536

#: ``exec`` hops followed (``ngspice`` -> versioned launcher -> binary)
#: before the target is reported unknown.
_LAUNCHER_CHAIN_MAX = 8

_SHEBANG = b"#!"

#: Interpreters whose ``exec`` is the POSIX builtin and whose word syntax the
#: reader below accepts. Anything else -- zsh, python, a shell klt cannot
#: name -- leaves the target unknown rather than guessed.
_SHELLS = frozenset({"ash", "bash", "dash", "ksh", "mksh", "sh"})

#: ``set`` options, and the interpreter options of a ``#!`` line, that cannot
#: end the shell before its ``exec``: noglob, xtrace, verbose, allexport,
#: hashall. ``-e`` and ``-u`` can (a failed ``export`` of a readonly variable,
#: an unset positional in ``exec ... "$1"``), and so can ``-n`` and ``-t``.
_SAFE_FLAGS = frozenset("afxhv")

#: Options of ``env`` followed by a program word: each takes no word after it.
#: Any other option is refused, since ``-S`` splits the one word after it and
#: ``-C`` takes a directory, either of which moves the program to a word this
#: reader would not look at.
_ENV_OPTIONS = frozenset({"-", "--", "-i", "--ignore-environment"})

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

#: A shell operator. Only ``;`` is accepted, as a separator between simple
#: commands; ``&&``, ``||``, ``|``, ``&``, a group, a redirection or a
#: subshell makes what runs depend on something this reader does not model.
_OPERATOR = re.compile(r"[();<>|&]+")

#: Characters the shell expands or removes in a program word, so a target
#: holding one is not the literal path it appears to be.
_UNSAFE = re.compile(r"[$`\\*?\[\]{}~\"']")

#: An expansion in the value of an assignment: ``${X:?msg}`` ends the shell,
#: a backtick runs something, and a plain ``$X`` is read as none of klt's
#: business. A value without either names no expansion at all.
_EXPANSION = re.compile(r"[$`]")

#: Characters that end a word, so a ``#`` after one starts a comment.
_WORD_END = " \t;|&()<>"


def what_runs(path):
    """``(kind, chain)`` for the executable ``path`` names. Never raises.

    ``kind`` is ``"binary"`` when the kernel executes the file itself,
    ``"launcher"`` when it is a ``#!`` script standing in front of another
    program, and ``None`` when the file cannot be read. ``chain`` is every
    file the launcher's ``exec``\\ s, in order, so its last entry is the
    file that ends up running once every ``exec`` is one :func:`exec_target`
    can read -- a path that need not exist or be readable, so a digest of
    it can still be ``None``. ``()`` for a binary, ``None`` for a launcher
    whose target cannot be read.
    """
    current, chain, seen = path, [], set()
    for _ in range(_LAUNCHER_CHAIN_MAX):
        try:
            with open(current, "rb") as handle:
                source = handle.read(LAUNCHER_SOURCE_MAX + 1)
        except OSError:
            if not chain:
                return None, None
            return "launcher", tuple(chain)
        if not source.startswith(_SHEBANG):
            return ("binary", ()) if not chain else ("launcher", tuple(chain))
        target = exec_target(source)
        if target is None or target in seen:
            return "launcher", None
        seen.add(target)
        chain.append(target)
        current = target
    return "launcher", None


def exec_target(source):
    """The absolute path the launcher script ``source`` (bytes) ``exec``s, or
    ``None``: ``source`` is not a ``#!`` script, its interpreter is not a
    POSIX shell or is given an option that can end the shell, it is longer
    than :data:`LAUNCHER_SOURCE_MAX`, or what it runs cannot be read with
    certainty.

    A script is read with certainty when every line is a plain assignment,
    an ``export``, ``set`` or ``unset``, or ``exec`` -- at most one in the
    file -- of an absolute literal path (optionally through ``env``), the
    commands separated only by ``;``. Each assignment is harmless to the
    target: the kernel runs the literal path whatever the variables hold.
    Anything else -- a conditional, a variable, a ``PATH`` lookup, a
    second ``exec``, a sourced file, a continuation -- is refused.
    """
    if not source.startswith(_SHEBANG):
        return None
    lines = source.decode("utf-8", "replace").split("\n")
    if _interpreter(lines[0][2:]) is None:
        return None
    if len(source) > LAUNCHER_SOURCE_MAX:
        return None
    target = None
    for line in lines[1:]:
        ok, found = _read_line(line)
        if not ok:
            return None
        if found is not None:
            if target is not None:
                return None
            target = found
    return target


def _interpreter(shebang):
    """The basename of the shell a ``#!`` line names -- ``sh`` for
    ``#!/bin/sh``, ``bash`` for ``#!/usr/bin/env -S bash -x`` -- or ``None``
    when the line does not parse, names a program that is not one of
    :data:`_SHELLS`, or gives the shell anything but safe options: ``env``
    is skipped with its options and assignments, since the kernel hands it
    the rest of the line."""
    try:
        words = shlex.split(shebang, comments=False)
    except ValueError:
        return None
    index = 1 if words and os.path.basename(words[0]) == "env" else 0
    while index < len(words) and (
        words[index].startswith("-") or _plain_assignment(words[index])
    ):
        index += 1
    if index >= len(words) or os.path.basename(words[index]) not in _SHELLS:
        return None
    for word in words[index + 1 :]:
        if not word.startswith("-") or not _safe_flags(word):
            return None
    return os.path.basename(words[index])


def _strip_comment(line):
    """``line`` up to its comment: an unquoted ``#`` that starts a word. A
    ``#`` inside a word (``/opt/x#y``) or inside quotes is a literal, as it
    is to the shell, which is not how a tokenizer left to itself reads it."""
    quote = ""
    word = False
    index = 0
    while index < len(line):
        char = line[index]
        if char == "\\" and quote != "'":
            word = True
            index += 2
            continue
        if quote:
            if char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
            word = True
        elif char == "#" and not word:
            return line[:index]
        elif char in _WORD_END:
            word = False
        else:
            word = True
        index += 1
    return line


def _read_line(line):
    """``(ok, target)`` for one launcher line: ``(True, path)`` names its
    ``exec`` target, ``(True, None)`` is a line that runs nothing this
    reader must know, ``(False, None)`` one it cannot vouch for."""
    line = _strip_comment(line)
    if line.rstrip("\r").endswith("\\"):
        return False, None
    try:
        lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        lexer.commenters = ""
        tokens = list(lexer)
    except ValueError:
        return False, None
    target = None
    commands = _commands(tokens)
    if commands is None:
        return False, None
    for command in commands:
        ok, found = _read_command(command)
        if not ok:
            return False, None
        if found is not None:
            if target is not None:
                return False, None
            target = found
    return True, target


def _commands(tokens):
    """``tokens`` split into simple commands at ``;``; ``None`` when any other
    operator appears, which ends the read."""
    commands, current = [], []
    for token in tokens:
        if token == ";":
            commands.append(current)
            current = []
        elif _OPERATOR.fullmatch(token):
            return None
        else:
            current.append(token)
    commands.append(current)
    return commands


def _read_command(words):
    """``(ok, target)`` for one simple command: assignments, ``export``,
    ``set``, ``unset`` and ``exec`` pass; every other word runs something
    this reader cannot see."""
    index = 0
    while index < len(words) and _plain_assignment(words[index]):
        index += 1
    if index == len(words):
        return True, None
    head, rest = words[index], words[index + 1 :]
    if head == "exec":
        return _exec_target(rest)
    if head == "export":
        plain = all(
            word.startswith("-") or _NAME.fullmatch(word) or _plain_assignment(word)
            for word in rest
        )
        return plain, None
    if head == "set":
        return all(_safe_flags(word) or word == "--" for word in rest), None
    return head == "unset", None


def _plain_assignment(word):
    """``word`` is ``NAME=value`` whose value names no shell expansion."""
    name, equals, value = word.partition("=")
    return (
        bool(equals)
        and _NAME.fullmatch(name) is not None
        and not _EXPANSION.search(value)
    )


def _safe_flags(word):
    """``word`` is ``-``, or ``+`` options, or ``-`` options that cannot end
    the shell (issue #11664): anything else ``set`` may turn on is refused."""
    if word == "-" or word == "--" or word.startswith("+"):
        return True
    return word.startswith("-") and set(word[1:]) <= _SAFE_FLAGS


def _exec_target(words):
    """``(ok, target)`` for the words after ``exec``: ``(True, path)`` for an
    absolute literal path (``env`` and its options and assignments
    skipped), ``(True, None)`` for a bare ``exec``, which replaces nothing,
    ``(False, None)`` when the program named is not a path the kernel
    receives as written -- bare ``env`` included, which runs a program --
    or an argument could end the shell first (``${X:?msg}``)."""
    index = 0
    if words[:1] == ["env"]:
        index = 1
        while index < len(words) and (
            words[index] in _ENV_OPTIONS or _plain_assignment(words[index])
        ):
            index += 1
        if index >= len(words):
            return False, None
    if index >= len(words):
        return True, None
    word = words[index]
    if any("${" in later for later in words[index + 1 :]):
        return False, None
    literal = word.startswith("/") and not _UNSAFE.search(word)
    return (True, word) if literal else (False, None)
