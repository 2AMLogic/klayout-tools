"""Read-only SPICE reference-netlist scans for ``klt lvs``.

Split out of ``netlist_normalize.py`` (issue #4746) to keep that module under
its per-file size ceiling. This module imports ``netlist_normalize`` only
inside the function that needs it, so the import graph stays acyclic.
"""

from __future__ import annotations

import base64
import gzip
import io
import os
import re
import zlib
from collections.abc import Iterator
from typing import NamedTuple
from urllib.parse import unquote_to_bytes

from ._spice_text import fold_spice_continuations, numbered_spice_cards
from .netlist_reader_parameters import reader_parameter_error

# KLayout reads a quoted word or a bare name before parsing header arguments.
# In particular, gate(rail) declares GATE with a port (RAIL), while
# "gate(rail)" declares GATE(RAIL).
_QUOTED = r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')"""
_SUBCKT_RE = re.compile(
    rf"^\s*\.subckt\s+({_QUOTED}|[a-zA-Z0-9_.:,!+$/&\\#\[\]|<>]+)\s*(.*)$",
    re.IGNORECASE | re.ASCII,
)
# Preserve the card name as written, including quoted whitespace.
_X_CARD_RE = re.compile(rf"""^\s*([xX](?:{_QUOTED}|[^\s'"])*)\s+(.*)$""")
_INCLUDE_LINE_RE = re.compile(r"^(\s*\.(?:include|inc)\s+)(\S.*?)\s*$", re.IGNORECASE)
_QUOTED_TARGET_RE = re.compile(rf"^({_QUOTED})(.*)$")
# KLayout's reader takes ``scheme:`` -- two or more of ``[A-Za-z0-9_.]`` -- as
# a URI (``file:``, ``data:``, ``http:``, ``pipe:``), never a filename. A lone
# letter is a drive and ``-``/``+`` do not start a scheme: those read as paths.
_URI_SCHEME_RE = re.compile(r"[\w.]{2,}:", re.ASCII)
# The ``file:`` spellings the reader opens as a local path (KLayout 0.30.14):
# ``file:///p``, ``file:/p`` and ``file://localhost/p``, percent-decoded. The
# scheme is lower case only; ``FILE:///p``, a relative ``file:p`` and a raw
# space in the URI are read errors, so they are not resolved here.
_LOCAL_FILE_URI_RE = re.compile(r"file:(?://(?:localhost)?)?(/.*)", re.DOTALL)
# ``data:<base64>`` is an inline source (KLayout 0.30.14): lower-case scheme
# only, nothing but base64 after it (no ``;base64,`` marker -- that is a read
# error) and no gzip detection. Its relative includes resolve against the
# working directory, not against the file that holds the ``.include`` line.
_DATA_URI_PREFIX = "data:"
_LIB_ARG = rf"({_QUOTED}|[^\s;*]+)"
_LIB_LINE_RE = re.compile(
    rf"^\s*\.lib\s+{_LIB_ARG}(?:\s+{_LIB_ARG})?\s*(?:[;*].*)?$", re.IGNORECASE
)
_SUBCKT_CARD = re.compile(r"^\.subckt(?:\s|$)", re.IGNORECASE | re.ASCII)
_ENDS_RE = re.compile(r"^\s*\.ends(?:\s|$)", re.IGNORECASE)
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


def _reader_path(base_dir: str, target: str) -> str:
    """The file the SPICE reader opens for an include or library ``target``.

    The reader resolves a local ``file:`` URI and a leading ``~`` itself, and
    joins any other relative path to the including file's directory. Unlike
    :func:`_include_path`, which the include-quoting rewrite shares and which
    leaves those two spellings to the reader, this follows them -- and leaves
    ``..`` unfolded, since after a symlinked directory the reader resolves it
    physically (:func:`_source_key` takes the real path).
    """
    if match := _LOCAL_FILE_URI_RE.fullmatch(target):
        target = os.fsdecode(unquote_to_bytes(match[1]))
    elif target == "~" or target.startswith("~/"):
        target = os.path.expanduser(target)
    return os.path.join(base_dir, target)


def _source_key(base_dir: str, target: str) -> str:
    """Identify an include or library ``target`` the reader opens: the inline
    ``data:`` URI itself, otherwise the real path of the file."""
    if target.startswith(_DATA_URI_PREFIX):
        return target
    return os.path.realpath(_reader_path(base_dir, target))


def _decode_data_uri(uri: str) -> str | None:
    """The text of an inline ``data:<base64>`` source, or ``None`` when the
    payload is not base64 (a read error for the reader as well). Whitespace
    and missing ``=`` padding are tolerated, as the reader does."""
    payload = "".join(uri[len(_DATA_URI_PREFIX) :].split())
    try:
        raw = base64.b64decode(payload + "=" * (-len(payload) % 4), validate=True)
    except ValueError:  # binascii.Error
        return None
    return raw.decode("utf-8", errors="replace")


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
_SpiceSource = tuple[str, str | None, bool]


class _SourceCard(NamedTuple):
    path: str
    number: int
    text: str


def _active_spice_items(
    text: str,
    source_path: str,
    section: str | None = None,
    read_unsectioned: bool = True,
) -> Iterator[_SourceCard | _SpiceSource]:
    """Active lines and include targets in source order.

    A library reference reads only its selected section. A plain include
    inherits the current library selection and also reads unsectioned cards.
    """
    base_dir = (
        "" if source_path.startswith(_DATA_URI_PREFIX) else os.path.dirname(source_path)
    )
    enclosing: list[bool] = []
    active = read_unsectioned
    lines = (line.rstrip("\n") for line in io.StringIO(text, newline=None))
    for number, line in numbered_spice_cards(lines):
        arguments = _lib_arguments(line)
        if arguments is not None and len(arguments) == 1:
            enclosing.append(active)
            active = spice_name_key(arguments[0]) == section
        elif _ENDL_RE.match(line):
            active = enclosing.pop() if enclosing else read_unsectioned
        elif not active:
            continue
        elif match := _INCLUDE_LINE_RE.match(line):
            target = match.group(2)
            quoted = _QUOTED_TARGET_RE.match(target)
            path = _unquote(quoted[1]) if quoted else target
            yield _source_key(base_dir, path), section, True
        elif arguments is not None and len(arguments) == 2:
            # The two-argument form selects a section of another file.
            yield (
                _source_key(base_dir, arguments[0]),
                spice_name_key(arguments[1]),
                False,
            )
        else:
            yield _SourceCard(source_path, number, line)


def read_spice_text(path: str, *, newline: str | None = None) -> str:
    """Read plain or gzip-compressed SPICE, detecting gzip like KLayout.
    Line breaks become LF unless ``newline=""`` keeps them as written."""
    try:
        with open(path, "rb") as raw:
            stream = (
                gzip.GzipFile(fileobj=raw)
                if raw.peek(2).startswith(b"\x1f\x8b")
                else raw
            )
            with io.TextIOWrapper(
                stream, encoding="utf-8", errors="replace", newline=newline
            ) as text:
                return text.read()
    except (EOFError, zlib.error) as exc:
        raise OSError(f"invalid gzip stream: {exc}") from exc


def _read_spice_text(path: str) -> str | None:
    try:
        return read_spice_text(path)
    except OSError:
        return None


def _read_include(source: str) -> str | None:
    """The text of an include target from :func:`_source_key`: an inline
    ``data:`` payload, or a regular file (never a FIFO, which would block)."""
    if source.startswith(_DATA_URI_PREFIX):
        return _decode_data_uri(source)
    return _read_spice_text(source) if os.path.isfile(source) else None


def read_subckt_headers(path: str) -> Iterator[tuple[str, str]]:
    """Scan the same root file and relative includes as the SPICE reader."""
    text = _read_spice_text(path)
    if text is not None:
        yield from iter_subckt_headers(text, path, for_reader=True)


def _check_card_parameters(card: _SourceCard) -> None:
    if error := reader_parameter_error(card.text):
        source = (
            "<inline data>" if card.path.startswith(_DATA_URI_PREFIX) else card.path
        )
        text = card.text.lstrip()
        excerpt = ascii(text[:160])
        if len(text) > 160:
            excerpt += "..."
        raise ValueError(
            f"{ascii(source)[1:-1]}:{card.number}: {error} on card {excerpt}"
        )


def check_spice_reader_parameters(path: str) -> None:
    """Check device cards and subcircuit headers before the native read."""
    for card in _iter_active_spice_lines(
        read_spice_text(path), path, unique_sources=True
    ):
        line = card.text.lstrip()
        if "=" in line and (line[:1].isalpha() or _SUBCKT_CARD.match(line)):
            _check_card_parameters(card)


def iter_subckt_headers(
    text: str, source_path: str, *, for_reader: bool = False
) -> Iterator[tuple[str, str]]:
    """Yield active subcircuit names and arguments, optionally for native parsing."""
    for card in _iter_active_spice_lines(text, source_path, unique_sources=True):
        if match := _SUBCKT_RE.match(card.text):
            if for_reader:
                _check_card_parameters(card)
            yield match[1], match[2]


def active_spice_files(path: str) -> list[str]:
    """``path`` and every file the SPICE reader opens through it: active
    ``.include``/``.inc`` targets and ``.lib`` section references, nested and
    gzip-compressed ones too. An inline ``data:`` source is walked but is no
    file; a target that cannot be read is listed and not descended into."""
    opened: list[str] = []
    text = _read_include(os.path.realpath(path))
    if text is not None:
        cards = _iter_active_spice_lines(text, path, unique_sources=True, opened=opened)
        for _ in cards:
            pass
    return [path, *(f for f in opened if not f.startswith(_DATA_URI_PREFIX))]


def _iter_active_spice_lines(
    text: str,
    source_path: str,
    *,
    unique_sources: bool,
    opened: list[str] | None = None,
) -> Iterator[_SourceCard]:
    """Expand includes in place, guarding cycles by real path and library selection.

    A declaration scan needs each source only once. Instance scans also need
    repeated includes because their cards inherit the caller's circuit.
    ``opened`` collects every include and library target the walk reaches.
    """
    root = (os.path.realpath(source_path), None, True)
    seen: set[_SpiceSource] = {root}
    stack: list[tuple[_SpiceSource, Iterator[_SourceCard | _SpiceSource]]] = [
        (root, _active_spice_items(text, *root))
    ]
    while stack:
        source, items = stack[-1]
        item = next(items, None)
        if item is None:
            stack.pop()
            if not unique_sources:
                seen.remove(source)
        elif isinstance(item, _SourceCard):
            yield item
        elif item not in seen:
            if opened is not None:
                opened.append(item[0])
            included = _read_include(item[0])
            if included is not None:
                seen.add(item)
                stack.append((item, _active_spice_items(included, *item)))


def iter_scoped_x_cards(
    text: str, source_path: str
) -> Iterator[tuple[str | None, str, str]]:
    """Yield the enclosing circuit, source name and arguments of each active X card."""
    circuits: list[str] = []
    for card in _iter_active_spice_lines(text, source_path, unique_sources=False):
        line = card.text
        if match := _SUBCKT_RE.match(line):
            circuits.append(_unquote(match[1]))
        elif match := _X_CARD_RE.match(line):
            yield circuits[-1] if circuits else None, match[1], match[2]
        elif circuits and _ENDS_RE.match(line):
            circuits.pop()


def recovery_subckt_names(
    text: str, source_path: str, candidates: set[str]
) -> set[str]:
    """Deck class names defined in this netlist or its active includes."""
    defined: set[str] = set()
    if candidates:
        for token, _ in iter_subckt_headers(text, source_path):
            name = _unquote(token).upper()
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
