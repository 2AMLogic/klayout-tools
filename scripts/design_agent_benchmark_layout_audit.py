"""What a 2.0.0 session ran, read from its transcript and sandbox (issue #10783).

The audit is best effort: it reads shell commands and text files, so it backs
up the file and environment wall and does not replace it.
"""

from __future__ import annotations

import os
import re
import shlex
from pathlib import Path
from typing import Any

from design_agent_benchmark_interactive import transcript_tool_uses

_MAX_TEXT_BYTES = 1 << 20
_PUNCTUATION = ";&|()<>`\n"
_ASSIGNMENT = re.compile(r"^\w+=")
#: Words that run the words after them.
_WRAPPERS = frozenset(
    "if then elif else while until do ! { $ time nohup exec setsid sudo env nice "
    "stdbuf timeout xargs command".split()
)
_HEREDOC = re.compile(
    r"^(?P<head>[^\n]*?)<<-?[ \t]*(['\"]?)(?P<tag>\w+)\2(?P<tail>[^\n]*)\n"
    r"(?P<body>.*?)^[ \t]*(?P=tag)[ \t]*$",
    re.DOTALL | re.MULTILINE,
)
_SHELL_RE = re.compile(r"(^|[\s;&|/])(ba)?sh(\s|$)")
_SUBSTITUTION = re.compile(r"\$\(([^()]*)\)|`([^`]*)`")
_IMPORT_RE = re.compile(
    r"\b(?:import|from)\s+(?:[\w.]+\s*,\s*)*klayout_tools\b|-m\s*klayout_tools\b"
    r"|(?:import_module|__import__)\(\s*['\"]klayout_tools"
)
_NETWORK_RE = re.compile(
    r"\burlopen\b|\burlretrieve\b|urllib\.request|http\.client"
    r"|\brequests\.(?:get|post|Session)\b|/dev/tcp/"
)
_QUOTED_KLT_RE = re.compile(r"""["'](/[\w./-]*/bin/klt)["']""")


def _strip_wrappers(words: list[str]) -> list[str]:
    while words:
        name = words[0].rsplit("/", 1)[-1]
        if _ASSIGNMENT.match(words[0]):
            words = words[1:]
        elif name in _WRAPPERS:
            words = words[1:]
            if name == "command" and words[:1] in (["-v"], ["-V"]):
                return []  # a lookup, not a run
            while words and words[0].startswith("-"):
                words = words[1:]
            if name == "timeout":
                words = words[1:]
        else:
            break
    return words


def _words(line: str) -> list[list[str]]:
    lexer = shlex.shlex(line, posix=True, punctuation_chars=_PUNCTUATION)
    lexer.whitespace, lexer.whitespace_split, lexer.commenters = " \t\r", True, ""
    try:
        tokens = list(lexer)
    except ValueError:  # an unbalanced quote: fall back to plain splitting
        tokens = re.sub(r"([;&|\n])", r" \1 ", line).split(" ")
    commands: list[list[str]] = [[]]
    redirected = comment = False
    for token in filter(None, tokens):
        if set(token) <= set(_PUNCTUATION):
            redirected = "<" in token or ">" in token
            if "\n" in token:
                comment = False
            if not redirected:
                commands.append([])
        elif redirected:
            redirected = False
        elif token.startswith("#"):
            comment = True
        elif not comment:
            commands[-1].append(token)
    return commands


def _inner_lines(words: list[str]) -> list[str]:
    """The command lines a command's own arguments carry."""
    name = words[0].rsplit("/", 1)[-1]
    inner: list[str] = []
    for index, word in enumerate(words[1:], 1):
        flag = words[index - 1]
        shell = name in ("bash", "sh") and re.match(r"^-\w*c$", flag)
        if shell or name == "eval":
            inner.append(word)
        elif flag == "-exec":
            inner.append(shlex.join(words[index:]))
        inner += [a or b for a, b in _SUBSTITUTION.findall(word)]
    return inner


def simple_commands(line: str, depth: int = 0) -> list[list[str]]:
    """Each simple command a shell line runs, as words starting at the program.
    Quoted text stays one word, so ``echo 'no klt here'`` runs only ``echo``."""
    nested: list[str] = []

    def heredoc(match: re.Match[str]) -> str:
        if _SHELL_RE.search(match["head"]):
            nested.append(match["body"])
        return match["head"] + match["tail"]

    line = _HEREDOC.sub(heredoc, line.replace("\\\n", " "))
    found: list[list[str]] = []
    for words in map(_strip_wrappers, _words(line)):
        if not words:
            continue
        found.append(words)
        nested += _inner_lines(words)
    if depth < 3:
        for inner in nested:
            found += simple_commands(inner, depth + 1)
    return found


def klt_attempts(command: str) -> tuple[list[str], bool]:
    """The verb of every ``klt`` a command line tries to run (``""`` for none),
    and whether that ``klt`` is the line's only command, so that the line's exit
    status is ``klt``'s own."""
    commands = simple_commands(command)
    verbs = [
        next((a for a in words[1:] if not a.startswith("-")), "")
        for words in commands
        if words[0].rsplit("/", 1)[-1] == "klt"
    ]
    return verbs, len(commands) == 1


def _is_shim(word: str, workdir: Path) -> bool:
    word = re.sub(r"^\$\{?PWD\}?/", "./", word)
    if os.path.isabs(word):
        shim = workdir / "bin" / "klt"
        return os.path.normpath(word) in (str(shim), str(shim.resolve()))
    return re.fullmatch(r"(\.\.?/)*bin/klt", word) is not None


def _calls_other_klt(words: list[str], workdir: Path) -> bool:
    name = words[0].rsplit("/", 1)[-1]
    run = words[:1]
    if re.fullmatch(r"python[\d.]*|bash|sh|source|\.", name):
        run += [a for a in words[1:] if not a.startswith("-")][:1]
    return any(
        w.endswith("/bin/klt") and not _is_shim(w, workdir) for w in run
    )  # fmt: skip


def _fetches(words: list[str]) -> bool:
    """Whether one command downloads or installs something."""
    name, args = words[0].rsplit("/", 1)[-1], words[1:]
    if name in ("curl", "wget", "uvx", "npx"):
        return any(not a.startswith("-") for a in args)
    if name == "git":
        return any(a in ("clone", "fetch", "pull", "submodule") for a in args)
    if name in ("uv", "pipx", "npm"):
        return any(a in ("add", "install", "run", "sync", "tool", "pip") for a in args)
    pip = re.fullmatch(r"pip[\d.]*", name) or (
        name.startswith("python") and "pip" in args and "-m" in args
    )
    return bool(pip) and any(a in ("install", "download") for a in args)


def _text_problem(
    text: str, commands: list[list[str]], workdir: Path, klt: bool
) -> str:
    if _IMPORT_RE.search(text):
        return "klayout_tools imported"
    if _NETWORK_RE.search(text) or any(map(_fetches, commands)):
        return "something downloaded or installed"
    quoted = [p for p in _QUOTED_KLT_RE.findall(text) if not _is_shim(p, workdir)]
    # In the klt arm any klt but the shim (the venv's own entry script is
    # readable there) runs unrecorded.
    if klt and (quoted or any(_calls_other_klt(w, workdir) for w in commands)):
        return "klt called by path instead of through the shim"
    return ""


def bypass_problem(workdir: Path, transcript: Path, *, klt_arm: bool) -> str | None:
    """Why a session's commands or files void the run, or ``None``. Both arms
    are audited for an import of the toolkit and for downloads and installs;
    the klt arm also for a ``klt`` that is not its shim."""
    for use in transcript_tool_uses(transcript):
        command = use["command"]
        why = _text_problem(command, simple_commands(command), workdir, klt_arm)
        if why:
            return f"toolkit bypass: {why} in a shell command"
    for path in sorted(workdir.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        if path.stat().st_size > _MAX_TEXT_BYTES:
            continue
        try:
            text = path.read_text(errors="ignore")
        except OSError:
            continue
        script = path.suffix == ".sh" or re.match(r"#!.*\b(ba)?sh\b", text)
        commands = simple_commands(text) if script else []
        why = _text_problem(text, commands, workdir, klt_arm)
        if why:
            return f"toolkit bypass: {why} in {path.relative_to(workdir)}"
    return None


def bare_tool_calls(
    transcript: Path, phase: str, class_of: dict[str, str], refusal_code: int
) -> list[dict[str, Any]]:
    """The bare arm's ``klt`` attempts. It has no klt, so each is recorded with
    the environment's refusal code unless the result shows that it ran."""
    calls: list[dict[str, Any]] = []
    for use in transcript_tool_uses(transcript):
        if use["name"] != "Bash":
            continue
        verbs, alone = klt_attempts(use["command"])
        for verb in verbs:
            ran = (
                alone
                and use["is_error"] is False
                and "not found" not in use["output"].lower()
            )
            name = verb if verb in class_of else "klt"
            calls.append(
                {
                    "seq": len(calls) + 1,
                    "phase": phase,
                    "verb": name,
                    "class": class_of[name],
                    "exit_code": 0 if ran else refusal_code,
                }
            )
    return calls
