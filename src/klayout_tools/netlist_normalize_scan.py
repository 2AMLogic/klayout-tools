"""Read-only SPICE reference-netlist scans for ``klt lvs``.

Split out of ``netlist_normalize.py`` (issue #4746) to keep that module under
its per-file size ceiling. This module imports ``netlist_normalize`` only
inside the function that needs it, so the import graph stays acyclic.
"""

from __future__ import annotations

import gzip
import os
import re
import zlib
from collections.abc import Iterator

from ._spice_text import fold_spice_continuations

# KLayout reads a quoted word or a bare name before parsing header arguments.
# In particular, gate(rail) declares GATE with a port (RAIL), while
# "gate(rail)" declares GATE(RAIL).
_QUOTED = r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')"""
_SUBCKT_RE = re.compile(
    rf"^\s*\.subckt\s+({_QUOTED}|[a-zA-Z0-9_.:,!+$/&\\#\[\]|<>]+)\s*(.*)$",
    re.IGNORECASE | re.ASCII,
)
_INCLUDE_LINE_RE = re.compile(r"^(\s*\.(?:include|inc)\s+)(\S.*?)\s*$", re.IGNORECASE)
_QUOTED_TARGET_RE = re.compile(rf"^({_QUOTED})(.*)$")
# KLayout's reader takes ``scheme:`` -- two or more of ``[A-Za-z0-9_.]`` -- as
# a URI (``file:``, ``data:``, ``http:``, ``pipe:``), never a filename. A lone
# letter is a drive and ``-``/``+`` do not start a scheme: those read as paths.
_URI_SCHEME_RE = re.compile(r"[\w.]{2,}:", re.ASCII)
_LIB_ARG = rf"({_QUOTED}|[^\s;*]+)"
_LIB_LINE_RE = re.compile(
    rf"^\s*\.lib\s+{_LIB_ARG}(?:\s+{_LIB_ARG})?\s*(?:[;*].*)?$", re.IGNORECASE
)
_ENDL_RE = re.compile(r"^\s*\.endl(?:\s|$)", re.IGNORECASE)


def spice_name_key(name: str) -> str:
    """KLayout's case-insensitive identifier key (e.g. Maß → MAß, été → ÉTÉ)."""
    if name.isascii():
        return name.upper()
    # The SPICE reader uses KLayout's Unicode case table. Bind the name as
    # data so quotes and backslashes in it are preserved.
    from klayout.tl import ExpressionContext

    context = ExpressionContext()
    context.var("name", name)
    return str(context.eval("upcase(name)"))


def defined_subckt_names(text: str) -> set[str]:
    """The upper-cased name of every ``.subckt`` defined in SPICE ``text``
    (issue #2952) -- upper-cased because ``NetlistSpiceReader`` reads circuit
    names back that way, so a caller can compare against
    ``kdb.Circuit.name`` directly. ``.include``-d files are not followed."""
    return {
        match.group(1).upper()
        for line in fold_spice_continuations(text.splitlines())
        if (match := _SUBCKT_RE.match(line))
    }


def _include_path(base_dir: str, target: str) -> str:
    return os.path.normpath(os.path.join(base_dir, target))


def _unquote(target: str) -> str:
    if len(target) >= 2 and target[0] == target[-1] and target[0] in "\"'":
        # A relocated SPICE include escapes literal backslashes and quotes.
        return re.sub(r"""\\([\\'"])""", r"\1", target[1:-1])
    return target


def _quote(target: str, quote: str) -> str:
    # The inverse of ``_unquote``: a backslash and either quote are escaped.
    body = re.sub(r"""([\\'"])""", r"\\\1", target)
    return f"{quote}{body}{quote}"


def _lib_arguments(line: str) -> list[str] | None:
    """The arguments of a ``.lib`` line, or ``None`` for any other line.

    One argument is the section-opening form (``.lib tt``); two are the
    corner-selected library reference (``.lib 'device corners.lib' tt``),
    with quotes stripped so a path may contain spaces. Anything else is not
    a form the scan follows.
    """
    match = _LIB_LINE_RE.match(line)
    if match is None:
        return None
    return [_unquote(arg) for arg in match.groups() if arg is not None]


# (path, selected library section, read cards outside named sections).
_HeaderSource = tuple[str, str | None, bool]


def _scan_subckt_headers(
    text: str,
    source_path: str,
    section: str | None = None,
    read_unsectioned: bool = True,
) -> tuple[list[tuple[str, str]], list[_HeaderSource]]:
    """Active subcircuit headers in ``text`` and the directives to follow.

    A library reference reads only its selected section. A plain include
    inherits the current library selection and also reads unsectioned cards.
    """
    base_dir = os.path.dirname(source_path)
    headers: list[tuple[str, str]] = []
    children: list[_HeaderSource] = []
    enclosing: list[bool] = []
    active = read_unsectioned
    for line in fold_spice_continuations(text.splitlines()):
        arguments = _lib_arguments(line)
        if arguments is not None and len(arguments) == 1:
            enclosing.append(active)
            active = spice_name_key(arguments[0]) == section
        elif _ENDL_RE.match(line):
            active = enclosing.pop() if enclosing else read_unsectioned
        elif not active:
            continue
        elif match := _SUBCKT_RE.match(line):
            headers.append((match[1], match[2]))
        elif match := _INCLUDE_LINE_RE.match(line):
            target = _unquote(match.group(2))
            children.append((_include_path(base_dir, target), section, True))
        elif arguments is not None and len(arguments) == 2:
            # The two-argument form selects a section of another file.
            children.append(
                (
                    _include_path(base_dir, arguments[0]),
                    spice_name_key(arguments[1]),
                    False,
                )
            )
    return headers, children


def _read_spice_text(path: str) -> str | None:
    # Like KLayout, recognize a gzip stream by its magic bytes.
    try:
        with open(path, "rb") as stream:
            if stream.peek(2).startswith(b"\x1f\x8b"):
                with gzip.GzipFile(fileobj=stream) as compressed:
                    return compressed.read().decode("utf-8", errors="replace")
            return stream.read().decode("utf-8", errors="replace")
    except (OSError, EOFError, zlib.error):
        return None


def read_subckt_headers(path: str) -> Iterator[tuple[str, str]]:
    """Scan the same root file and relative includes as the SPICE reader."""
    text = _read_spice_text(path)
    if text is not None:
        yield from iter_subckt_headers(text, path)


def iter_subckt_headers(text: str, source_path: str) -> Iterator[tuple[str, str]]:
    """Yield each active header's source name and arguments, including those
    reached through relative includes and selected library sections.
    """
    # KLayout anchors nested paths at the real file, including through symlinks.
    source_path = os.path.realpath(source_path)
    headers, pending = _scan_subckt_headers(text, source_path)
    yield from headers
    seen: set[_HeaderSource] = {(source_path, None, True)}
    while pending:
        path, section, read_unsectioned = pending.pop()
        if not os.path.isfile(path):
            continue
        # One file selected for two different sections is read twice -- the
        # sections define different circuits -- so the visited key carries
        # the selection.
        real_path = os.path.realpath(path)
        source = (real_path, section, read_unsectioned)
        if source in seen:
            continue
        seen.add(source)
        included = _read_spice_text(real_path)
        if included is None:
            continue
        headers, children = _scan_subckt_headers(included, *source)
        yield from headers
        pending.extend(children)


def recovery_subckt_names(
    text: str, source_path: str, candidates: set[str]
) -> set[str]:
    """Deck class names defined in this netlist or its active includes."""
    defined: set[str] = set()
    if candidates:
        for token, _ in iter_subckt_headers(text, source_path):
            name = token.upper()
            if name in candidates:
                defined.add(name)
                if defined == candidates:
                    break
    return defined


def quote_spice_includes(
    text: str, base_dir: str, *, resolve_quoted: bool = False
) -> str:
    """Single-quote the path of every unquoted ``.include``/``.inc`` line.

    KLayout's SPICE reader parses an unquoted include path as an expression, so
    a ``-`` in any component truncates it (``/tmp/a-b/c.spice`` -> ``/tmp//a``).
    Relative paths are joined to ``base_dir`` (the reference file's directory)
    so the rewritten text can be read from a temp file elsewhere. Already-
    quoted lines are left untouched; returns ``text`` itself when unchanged.

    With ``resolve_quoted`` (issue #9313), a quoted *relative* target is joined
    to ``base_dir`` as well and re-quoted with its own quote character, for a
    caller whose text is read from a scratch file elsewhere. An absolute
    target, a URI the reader opens itself (``file:``, ``data:``, ...), and one
    under ``~`` (the reader expands the home directory itself) are left as
    written.
    """
    changed = False
    out: list[str] = []
    for line in text.splitlines(keepends=True):
        stripped = line.rstrip("\r\n")
        ending = line[len(stripped) :]
        match = _INCLUDE_LINE_RE.match(stripped)
        if match:
            rewritten = _absolute_include_target(
                match.group(2), base_dir, resolve_quoted
            )
            if rewritten is not None:
                line = f"{match.group(1)}{rewritten}{ending}"
                changed = True
        out.append(line)
    return "".join(out) if changed else text


def _absolute_include_target(
    target: str, base_dir: str, resolve_quoted: bool
) -> str | None:
    """``target``, the path of an ``.include``/``.inc`` line, made absolute and
    quoted so it reads from anywhere; ``None`` leaves the line as written."""
    if target[0] in "'\"":
        match = _QUOTED_TARGET_RE.match(target)
        if match is None or not resolve_quoted:
            return None
        token, rest = match.groups()
        path = _unquote(token)
        if os.path.isabs(path) or path.startswith("~") or _URI_SCHEME_RE.match(path):
            return None
        return _quote(_include_path(base_dir, path), token[0]) + rest
    path = _include_path(base_dir, target)
    return None if "'" in path else f"'{path}'"


def detect_subckt_call_devices(text: str) -> list[str]:
    """Return the curated PDK device subcircuit names an ``X`` card in ``text``
    instantiates *without* a matching ``.subckt`` definition in the same file.

    Used by ``klt lvs`` to turn the silent subckt-call degradation into a
    specific, actionable error when the caller did *not* opt into conversion:
    a non-empty result means the reference netlist is in the simulation
    (subckt-call) form, not the plain-element form ``klt lvs`` requires. A
    device subcircuit that *is* defined in the file is not reported -- the
    reader can at least read it as a subcircuit, a different (out-of-scope)
    case.

    Covers every curated device family (issue #1130: MOS, resistor,
    capacitor, bipolar), not just MOS -- a reference netlist whose only
    subckt-call devices are e.g. resistors is now detected the same way a
    MOS-only one always was.

    A card whose instance name contains ``$`` (``X$1``, the name KLayout's
    own extractor writes) is reported only when it is a MOS call: bare
    ``klt extract`` round-trips resistors/capacitors/bipolars as such cards
    under the same curated names (issues #1157/#1942), so those are not
    evidence of the simulation form. Only ``klt extract --pdk`` emits MOS
    ``X`` cards (issue #2972).
    """
    from .netlist_normalize import known_device_subckt_names, split_params, tokenize

    known = known_device_subckt_names()
    defined: set[str] = set()
    used: list[str] = []
    seen: set[str] = set()

    for line in fold_spice_continuations(text.splitlines()):
        stripped = line.strip()
        if not stripped or stripped.startswith("*"):
            continue
        lowered = stripped.lower()
        if lowered.startswith(".subckt"):
            parts = stripped.split()
            if len(parts) >= 2:
                defined.add(parts[1])
            continue
        first = stripped.split(None, 1)[0]
        if not first or first[0] not in "Xx":
            continue
        tokens = tokenize(line)
        positional, _params = split_params(tokens[1:])
        if not positional:
            continue
        subckt_name = positional[-1]
        if subckt_name not in known or subckt_name in seen:
            continue
        if "$" in tokens[0] and known[subckt_name][1].kind != "mos":
            continue
        used.append(subckt_name)
        seen.add(subckt_name)

    return [name for name in used if name not in defined]
