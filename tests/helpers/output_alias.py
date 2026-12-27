"""``-o`` spellings that name the input file (issue #10764).

``klt cut`` and ``klt fill`` promise never to change their input, and the
shared writer follows an output name to the file it denotes: a symbolic link
to its target, ``~`` to the home directory, and a ``file:`` name to the path
after the scheme. These are the spellings that all denote one input file, so
a verb with that promise refuses each of them before the input is read.

A name in other letter case is not among them: it is the input only on a
file system that ignores case, so it has its own tests, skipped elsewhere.
"""

from __future__ import annotations

import os
from pathlib import Path

#: Every spelling of an input file, for :func:`aliased_output`.
ALIAS_KINDS = [
    "same",
    "dot",
    "symlink",
    "hardlink",
    "home",
    "url",
    "url_absolute",
]


def spelled(directory: Path, name: str, kind: str, monkeypatch) -> str:
    """``name`` in ``directory``, spelled the way ``kind`` spells it.

    ``home`` makes ``directory`` the home directory and ``url`` the working
    directory, both through ``monkeypatch``, because that is where their
    spellings are resolved.
    """
    if kind == "home":
        monkeypatch.setenv("HOME", str(directory))
        return "~/" + name
    if kind == "url":
        monkeypatch.chdir(directory)
        return "file:" + name
    if kind == "url_absolute":
        return "file://" + str(directory / name)
    return os.path.join(str(directory), name)


def aliased_output(src: Path, kind: str, monkeypatch) -> str:
    """An ``-o`` name that is the input file ``src``, spelled ``kind``'s way.

    ``symlink`` and ``hardlink`` create ``linked.gds`` beside ``src``.
    """
    if kind == "dot":
        return os.path.join(str(src.parent), ".", src.name)
    if kind in ("symlink", "hardlink"):
        link = src.parent / "linked.gds"
        if kind == "symlink":
            link.symlink_to(src)
        else:
            os.link(src, link)
        return str(link)
    return spelled(src.parent, src.name, kind, monkeypatch)


def tree(root: Path) -> dict[str, bytes | str | None]:
    """Every entry below ``root``, keyed by its path relative to ``root``:
    a file's bytes, a link's target, or a directory's ``None``."""
    entries = {}
    for path in root.rglob("*"):
        key = str(path.relative_to(root))
        if path.is_symlink():
            entries[key] = os.readlink(path)
        elif path.is_file():
            entries[key] = path.read_bytes()
        else:
            entries[key] = None
    return entries
