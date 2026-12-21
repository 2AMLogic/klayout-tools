"""Resolve include paths in a netlist the way ngspice does, and relocate a
rewritten netlist copy (issue #10229).

:class:`IncludeSearchPath` is ngspice's rule for a relative ``.include``,
shared by the off-host stager (:mod:`klayout_tools.sim_staging`) and by
:func:`absolutize_closure`, so a local, a gated and a staged run of one
request load the same files. The rest of the module is the executing
corner's own netlist-body work: ``$VAR``/``~`` expansion (issue #2926) and
the ``.include`` re-pointing a deck copy written elsewhere needs.
"""

from __future__ import annotations

import os
import re

_PDK_ROOT_VAR = re.compile(r"\$(?:\{PDK_ROOT\}|PDK_ROOT(?![a-zA-Z0-9_]))")

_NETLIST_INCLUDE_RE = re.compile(
    r"^(?P<lead>\s*\.inc(?:lude)?\s+)(?P<target>\"[^\"]*\"|'[^']*'|\S+)(?P<tail>.*)$",
    re.IGNORECASE,
)


def _split_include_target(match: re.Match[str]) -> tuple[str, str]:
    """Return ``(quote, target)`` for an ``_NETLIST_INCLUDE_RE`` match."""
    raw = match.group("target")
    quote = raw[0] if raw[0] in "\"'" else ""
    return quote, (raw[1:-1] if quote else raw)


class IncludeSearchPath:
    """ngspice's include search, as klt reproduces it (issue #10229).

    Measured on ngspice-46 and ngspice-47 (``inp_read`` and
    ``inp_pathresolve_at``): the engine keeps a ``sourcepath`` list -- the
    directory of every file it has read so far, in first-appearance order,
    the top-level deck's first -- and resolves a relative ``.include``/
    ``.inc``/``.lib`` target by trying the working directory, then each
    list entry in order, loading the first file that exists. A file's
    directory joins the list when the file is read: an included file as its
    directive is met (so the order is the deck's textual, depth-first read
    order, and a directory met through an earlier sibling include is
    searched too), a ``.lib`` file when its section is expanded after the
    deck. The carrying file's own directory is one entry of that list, not
    a priority: the directory read first wins.

    ``klt sim`` starts the engine with its working directory and its
    top-level deck (the generated ``corner.cir``) in a klt-owned directory
    that holds no netlist file, so for a request netlist the list starts at
    the netlist's own directory.
    """

    def __init__(self) -> None:
        self.dirs: list[str] = []

    def visit(self, path: str) -> None:
        """The file ``path`` is being read: its directory joins the list."""
        directory = os.path.dirname(os.path.abspath(path))
        if directory not in self.dirs:
            self.dirs.append(directory)

    def resolve(self, target: str, origin: str) -> str:
        """Absolute path of the include ``target`` carried by ``origin``: an
        absolute or ``~`` target as itself; a relative one by the order
        above, over the list and then ``origin``'s own directory (reached
        only when ``origin`` was not :meth:`visit`ed). With no such file,
        the path beside ``origin`` is returned, so a caller's "does not
        resolve" error names the place a user expects the file."""
        expanded = os.path.expanduser(target)
        if os.path.isabs(expanded):
            return os.path.abspath(expanded)
        own = os.path.dirname(os.path.abspath(origin))
        candidates = [
            os.path.abspath(os.path.join(directory, expanded))
            for directory in (*self.dirs, own)
        ]
        for candidate in candidates:
            if os.path.isfile(candidate):
                return candidate
        return candidates[-1]


def _unset_include_diagnostic(
    netlist_path: str, number: int, target: str, expanded: str
) -> dict[str, str]:
    unset = sorted(set(re.findall(r"\$\{?(\w+)\}?", expanded)))
    return {
        "severity": "error",
        "code": "missing_include",
        "message": (
            f"{netlist_path} line {number}: .include target "
            f"{target!r} names environment variable(s) "
            f"{', '.join(unset) or '?'} that are not set on this "
            "host, so ngspice cannot load it"
        ),
    }


def _expand_include_line(
    line: str, number: int, netlist_path: str, pdk_root: str | None
) -> tuple[str | None, dict[str, str] | None]:
    """Expand ``$VAR``/``~`` in one line's ``.include`` target.

    Returns ``(rewritten_line, diagnostic)``: ``rewritten_line`` is ``None``
    when the line is left as written (not an include, nothing to expand, or
    an unset variable -- the latter also yields a diagnostic)."""
    match = _NETLIST_INCLUDE_RE.match(line)
    if match is None:
        return None, None
    quote, target = _split_include_target(match)
    if "$" not in target and not target.startswith("~"):
        return None, None
    # Expand other variables from the environment before inserting the pinned
    # root, which may itself contain a literal dollar sign.
    parts = _PDK_ROOT_VAR.split(target) if pdk_root is not None else [target]
    expanded_parts = [os.path.expandvars(part) for part in parts]
    unresolved = "".join(expanded_parts)
    if "$" in unresolved:
        return None, _unset_include_diagnostic(netlist_path, number, target, unresolved)
    expanded = os.path.expanduser((pdk_root or "").join(expanded_parts))
    if not quote and any(ch.isspace() for ch in expanded):
        quote = '"'
    return (
        f"{match.group('lead')}{quote}{expanded}{quote}{match.group('tail')}",
        None,
    )


def absolutize_relative_include(line: str, base: str) -> str:
    """Rewrite a relative ``.include`` target that resolves beside the
    original netlist (``base``) to its absolute path."""
    match = _NETLIST_INCLUDE_RE.match(line)
    if match is None:
        return line
    quote, target = _split_include_target(match)
    if not target or os.path.isabs(target):
        return line
    candidate = os.path.join(base, target)
    if not os.path.isfile(candidate):
        return line
    q = quote or ('"' if any(c.isspace() for c in candidate) else "")
    return f"{match.group('lead')}{q}{candidate}{q}{match.group('tail')}"


class IncludeRelocationError(ValueError):
    """A relative ``.include``/``.inc`` in a netlist's closure resolves to no
    file in any directory ngspice searches, so a rewritten copy of the
    netlist cannot keep the original's meaning from another directory."""


def _relocatable_target(match: re.Match[str]) -> tuple[str, str] | None:
    """``(quote, target)`` when the directive names a plain relative path;
    ``None`` for an absolute path, a ``$VAR``/``~`` target the executing
    corner expands itself (:func:`expand_netlist_includes`), or none at
    all."""
    quote, target = _split_include_target(match)
    if not target or "$" in target or target.startswith("~") or os.path.isabs(target):
        return None
    return quote, target


def _quote(path: str, quote: str) -> str:
    """``path`` in ``quote``'s own quoting; an unquoted path is quoted only
    once it needs it."""
    if not quote and any(char.isspace() for char in path):
        quote = '"'
    return f"{quote}{path}{quote}"


def _read(path: str) -> str:
    with open(path, "rb") as handle:
        return handle.read().decode("utf-8", errors="surrogateescape")


def absolutize_closure(
    netlist_path: str, top_text: str, dest_dir: str, *, top_name: str
) -> str:
    """Write ``top_text`` -- a rewrite of the netlist at ``netlist_path``
    that will run from ``dest_dir`` instead of its own directory -- to
    ``dest_dir/top_name`` with every relative ``.include``/``.inc`` of its
    closure, at every nesting level, replaced by the absolute path of the
    file ngspice loads for it (:class:`IncludeSearchPath`, walked in the
    engine's read order). The per-instance mismatch gated copy is the
    caller (issue #10229).

    A closure file that itself carries such a directive is written beside
    the top as a rewritten copy and referenced by that copy; every other
    file is referenced where it lies, and the user's files are never
    written. Absolute, ``$VAR`` and ``~`` targets stay as written. Returns
    ``dest_dir/top_name``. Raises :class:`IncludeRelocationError` for a
    relative target that resolves nowhere (a deck ngspice cannot load
    either) and ``OSError`` for a file that cannot be read or written."""
    netlist_path = os.path.abspath(netlist_path)
    top_path = os.path.join(dest_dir, top_name)
    referenced: dict[str, str] = {os.path.realpath(netlist_path): top_path}
    search = IncludeSearchPath()
    copies = 0

    def rewrite(text: str, path: str) -> str | None:
        nonlocal copies
        search.visit(path)
        out: list[str] = []
        changed = False
        for number, line in enumerate(text.split("\n"), start=1):
            match = _NETLIST_INCLUDE_RE.match(line)
            relocatable = None if match is None else _relocatable_target(match)
            if match is None or relocatable is None:
                out.append(line)
                continue
            quote, target = relocatable
            hit = search.resolve(target, path)
            if not os.path.isfile(hit):
                raise IncludeRelocationError(
                    f"netlist '{path}' line {number}: .include target "
                    f"{target!r} does not resolve to a readable file in any "
                    "directory ngspice searches (" + ", ".join(search.dirs) + ")"
                )
            key = os.path.realpath(hit)
            if key not in referenced:
                # Reserve before recursing: a cycle then points back at the
                # original, which reads exactly as the uncopied deck does.
                referenced[key] = hit
                inner = rewrite(_read(hit), hit)
                if inner is not None:
                    copies += 1
                    copy_path = os.path.join(
                        dest_dir, f"{copies}_{os.path.basename(hit)}"
                    )
                    with open(copy_path, "wb") as handle:
                        handle.write(inner.encode("utf-8", errors="surrogateescape"))
                    referenced[key] = copy_path
            out.append(
                f"{match.group('lead')}{_quote(referenced[key], quote)}"
                f"{match.group('tail')}"
            )
            changed = True
        return "\n".join(out) if changed else None

    rewritten = rewrite(top_text, netlist_path)
    with open(top_path, "wb") as handle:
        text = top_text if rewritten is None else rewritten
        handle.write(text.encode("utf-8", errors="surrogateescape"))
    return top_path


def expand_netlist_includes(
    netlist_path: str, corner_dir: str, pdk_root: str | None = None
) -> tuple[str, list[dict[str, str]]]:
    """Expand ``$VAR``/``~`` in the netlist body's own ``.include``/``.inc``
    targets on the *executing* host (issue #2926).

    ngspice does not expand environment variables in include paths, so a
    ``$PDK_ROOT/...`` include (which off-host backends deliberately leave
    verbatim for the executing host) would otherwise fail to load. Uses the
    same ``os.path.expandvars``/``expanduser`` semantics as
    ``sim_staging`` (an unset variable stays as ``$``). Returns
    ``(netlist_path_to_include, diagnostics)``: the original path unchanged
    when no include needs expanding; otherwise a rewritten copy under
    ``corner_dir`` (relative targets that resolve beside the original
    netlist are made absolute so the copy keeps their meaning). A target
    whose variable is unset is left as written and yields a
    ``missing_include`` diagnostic naming the file, line and variable.
    """
    try:
        with open(netlist_path, encoding="utf-8", errors="surrogateescape") as fh:
            text = fh.read()
    except OSError:
        return netlist_path, []
    if "$" not in text and "~" not in text:
        return netlist_path, []
    out: list[str] = []
    diagnostics: list[dict[str, str]] = []
    changed = False
    for number, line in enumerate(text.split("\n"), start=1):
        rewritten_line, diagnostic = _expand_include_line(
            line, number, netlist_path, pdk_root
        )
        if diagnostic is not None:
            diagnostics.append(diagnostic)
        if rewritten_line is None:
            out.append(line)
            continue
        out.append(rewritten_line)
        changed = True
    if not changed:
        return netlist_path, diagnostics
    # Keep other relative includes meaning what they meant beside the original.
    base = os.path.dirname(os.path.abspath(netlist_path))
    final = [absolutize_relative_include(line, base) for line in out]
    rewritten = os.path.join(corner_dir, "netlist.expanded.cir")
    with open(rewritten, "w", encoding="utf-8", errors="surrogateescape") as fh:
        fh.write("\n".join(final))
    return rewritten, diagnostics
