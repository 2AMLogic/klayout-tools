"""Named sources of a ``klt synthesize`` request that its top never used
(issue #10945).

``hierarchy -check -top`` removes every module the requested top cannot
reach. A named source whose modules all go that way is in neither the netlist
nor the report, yet it changes the mapping of the modules that stay, and
nothing said it was unused. The Yosys log of the run already holds the
evidence, so this module reads it and no engine is run a second time:

- each ``read_verilog`` front-end section names the file it read and, line by
  line, the module it generated for it (``Generating RTLIL representation for
  module``) or, under ``-defer``, stored as an AST (``Storing AST
  representation for module``);
- the ``hierarchy`` pass names each module it removed (``Removing unused
  module``) and each one it derived for the top's own elaboration (``Executing
  AST frontend in derive mode``).

A source is unused when it defined at least one module and every one of them
was removed and none was derived. The derive lines are what keep a
parameterised module in use: once ``hierarchy`` has derived the
``$paramod`` specialisations an instance needs, it removes the unspecialised
definition too, by name.

**What the diagnostic can establish.** A claim rests on removal lines, so it
fails silent: a log without front-end sections and a ``hierarchy`` pass
claims nothing. In particular a source whose only modules are blackboxes --
an empty module is one -- is never listed, because ``hierarchy`` keeps those
without logging a removal. A module can only reach another file through the
preprocessor, so a candidate that any other named source pulls in through
`` `include `` (followed transitively through the headers it names) is left
out; when an `` `include `` names its target through a macro, the graph
cannot be read and nothing is claimed. An ``sv2v`` run reads one converted
file, so nothing is attributed to the named sources at all.

``synthesize.py`` imports this module; this one imports none of it.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from typing import Any

from . import env_provenance
from .synthesize_script import _script_path_text

_FRONTEND_SECTION = re.compile(r"^\d+\. Executing .+ frontend: (?P<path>.+)$")
_NUMBERED_LINE = re.compile(r"^\d+(?:\.\d+)*\. ")
_GENERATED_MODULE = re.compile(
    r"^Generating RTLIL representation for module `\\(?P<name>[^']+)'\.$"
)
_STORED_MODULE = re.compile(
    r"^Storing AST representation for module `\$abstract\\(?P<name>[^']+)'\.$"
)
_REMOVED_MODULE = re.compile(
    r"^Removing unused module `(?:\$abstract)?\\(?P<name>[^']+)'\.$"
)
_DERIVED_MODULE = re.compile(
    r"^\d+(?:\.\d+)*\. Executing AST frontend in derive mode using "
    r"pre-parsed AST for module `\\(?P<name>[^']+)'\.$"
)
_HIERARCHY_PASS = re.compile(r"^\d+(?:\.\d+)*\. Executing HIERARCHY pass")
_INCLUDE_DIRECTIVE = re.compile(r"`include\s+(?P<target>\S+)")

_REQUEST_SCOPE = "request"


def unused_source_indices(
    log: str, sources: list[str], *, repo_root: str | None = None
) -> list[int]:
    """Indices into ``sources`` of the files the elaboration in ``log`` left
    nothing of, in request order.

    ``sources`` are the resolved paths the request named; a front-end section
    matches one when it spells the file absolutely or as :func:`synthesize_
    script._script_path_text` wrote it for ``repo_root``. ``[]`` for fewer
    than two sources (the top comes from the only one) and whenever the log
    establishes nothing.
    """
    if len(sources) < 2:
        return []
    declared = _declared_modules(log, sources, repo_root)
    removed, derived = _elaboration(log)
    candidates = [
        index
        for index in sorted(declared)
        if declared[index] <= removed and not declared[index] & derived
    ]
    if not candidates:
        return []
    readers = _include_closure(
        sources[index] for index in range(len(sources)) if index not in candidates
    )
    if readers is None:
        return []
    return [
        index for index in candidates if os.path.realpath(sources[index]) not in readers
    ]


def unused_sources(
    log: str,
    declared: list[str],
    sources: list[str],
    *,
    read: list[str],
    repo_root: str | None,
    out_root: str | None,
) -> list[dict[str, Any]]:
    """The report's ``sources_unused`` entries (issue #10945): each unused
    source as the request spelled it when that is a relative path -- a
    ``{path, scope: "request"}`` envelope resolved from the request file's
    directory -- and otherwise as the usual :func:`env_provenance
    .repo_relative_path` envelope of ``sources[i]``, so no host path is
    recorded. ``declared`` and ``sources`` are the request's entries and
    their resolved paths, position by position.

    ``read`` is what the script handed Yosys. Unless it is ``sources``
    themselves -- an ``sv2v`` run reads one converted file -- no module can
    be attributed to a named source and the list is empty.
    """
    if read != sources:
        return []
    indices = unused_source_indices(log, sources, repo_root=repo_root)
    return [_entry(declared[index], sources[index], out_root) for index in indices]


def _entry(spelling: str, path: str, out_root: str | None) -> dict[str, Any]:
    if not os.path.isabs(spelling):
        return {"path": spelling, "scope": _REQUEST_SCOPE}
    return env_provenance.repo_relative_path(path, repo_root=out_root)


def _declared_modules(
    log: str, sources: list[str], repo_root: str | None
) -> dict[int, set[str]]:
    """For each source index, the module names generated or stored while a
    front-end section naming that source was running.

    A section runs from its header, ``N. Executing <front end> frontend:
    <path>``, to the next numbered pass line.
    """
    spellings: dict[str, list[int]] = {}
    for index, source in enumerate(sources):
        for text in dict.fromkeys(
            (source, _script_path_text(source, repo_root=repo_root))
        ):
            spellings.setdefault(text, []).append(index)
    declared: dict[int, set[str]] = {}
    reading: list[int] = []
    for line in log.splitlines():
        if _NUMBERED_LINE.match(line):
            section = _FRONTEND_SECTION.match(line)
            reading = spellings.get(section["path"], []) if section else []
            continue
        module = _GENERATED_MODULE.match(line) or _STORED_MODULE.match(line)
        if module:
            for index in reading:
                declared.setdefault(index, set()).add(module["name"])
    return declared


def _elaboration(log: str) -> tuple[set[str], set[str]]:
    """``(removed, derived)`` module names of the ``hierarchy`` pass.

    Under ``-defer`` the removed names carry an ``$abstract\\`` prefix, for a
    module that was derived as much as for one that never was, which is why
    the derived set decides. A derive counts only once the pass has begun:
    ``chparam`` derives too, and a module it derives for a parameter override
    may still be unused.
    """
    removed: set[str] = set()
    derived: set[str] = set()
    in_hierarchy = False
    for line in log.splitlines():
        in_hierarchy = in_hierarchy or bool(_HIERARCHY_PASS.match(line))
        removed_match = _REMOVED_MODULE.match(line)
        if removed_match:
            removed.add(removed_match["name"])
        derived_match = _DERIVED_MODULE.match(line)
        if derived_match and in_hierarchy:
            derived.add(derived_match["name"])
    return removed, derived


def _include_closure(roots: Iterable[str]) -> set[str] | None:
    """Real paths of every file the ``roots`` read through `` `include ``,
    headers included; ``None`` when a directive names its target through a
    macro, so the graph cannot be read.

    A target is looked up beside the file that includes it, the first place
    Yosys looks. One that resolves nowhere sits under a false `` `ifdef `` --
    a reached include that is missing fails the run -- and is ignored.
    """
    reached: set[str] = set()
    pending = list(roots)
    while pending:
        path = pending.pop()
        identity = os.path.realpath(path)
        if identity in reached:
            continue
        reached.add(identity)
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError:
            continue
        for directive in _INCLUDE_DIRECTIVE.finditer(text):
            target = _literal_include(directive["target"])
            if target is None:
                return None
            included = os.path.join(os.path.dirname(path), target)
            if os.path.isfile(included):
                pending.append(included)
    return reached


def _literal_include(argument: str) -> str | None:
    """The file name of an `` `include "name" `` or `` `include <name>``, or
    ``None`` for any other argument."""
    if len(argument) >= 2 and argument[0] == argument[-1] and argument[0] in '"<':
        return argument[1:-1]
    return None
