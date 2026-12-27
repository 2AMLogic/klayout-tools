"""Convert a ``subckt-call`` reference netlist's ``.include`` closure (issue #9542).

``reference.form: "subckt-call"`` converts the simulation form to the
plain-element form ``klt lvs`` compares
(:mod:`~klayout_tools.netlist_normalize`). That conversion used to see the
text of the one file ``reference.netlist`` names, while KLayout's reader
reads that file *and* every file its ``.include``/``.inc`` lines reach,
recursively. A device ``X`` card in an included file was never converted:
the reader satisfied each with an empty placeholder circuit, so a
hierarchical netlist -- a top file plus the block netlists beside it, the
shape a hierarchical xschem flow produces -- compared with no reference
devices and one ``reference.unresolved_subckt_call`` error per included
card.

:func:`convert_subckt_call_closure` runs the same conversion over the
closure:

* Every readable file the top-level text's include lines reach is converted
  like the top-level text itself. A file whose converted text differs from
  what is on disk is written to a scratch directory and the ``.include``
  that named it is pointed at that copy; a file the conversion leaves
  unchanged is read in place, exactly as before the issue. Nothing on disk
  is modified, so ``environment.reference_sha256`` still hashes the file the
  schematic flow produced.
* A copy lives elsewhere, so the paths it names are made absolute for it:
  its own ``.include``/``.inc`` lines (the issue #9313 rewrite) and a
  relative ``.lib '<file>' <section>`` line. A target the reader opens
  itself (``~``-relative, a URI) is left as written.
* ``.option scale`` is one scale for the whole closure -- the reader applies
  the directive to every file -- and is consumed from each converted copy.
* Only ``.include``/``.inc`` files are converted. A ``.lib`` section is not
  followed for its content, as before the issue.

A compare that worked does not start failing on a card of an included
file. A card of the top-level file that cannot be converted still raises
:class:`~klayout_tools.netlist_normalize.NormalizeError` (the caller's
``LvsError``). An included file the converter refuses -- or whose include
path cannot be made absolute -- is left as written and named in a
``klt: warning:`` line on stderr, its device cards keeping the
``reference.unresolved_subckt_call`` errors they always produced, and an
include that resolves to no readable file is left for the reader to report.
A ``.option scale`` is the one thing refused for the whole closure: stated
unusably, or inconsistently from one file to the next, it fails as it always
did for the top-level file, since the one scale decides every file.
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from collections.abc import Callable, Collection, Mapping
from typing import NamedTuple

from . import _option_scale, _warn
from ._instance_parameters import recording
from .netlist_normalize import (
    NormalizeError,
    ReferenceConversion,
    convert_reference_netlist,
)
from .netlist_normalize_scan import (
    _INCLUDE_LINE_RE,
    _QUOTED,
    _QUOTED_TARGET_RE,
    _URI_SCHEME_RE,
    _include_path,
    _lib_arguments,
    _quote,
    _read_spice_text,
    _unquote,
)

#: Characters allowed in a converted copy's filename; everything else in the
#: original's basename becomes ``_``. The name is generated here, never
#: taken from the netlist, so no path can leave the scratch directory.
_UNSAFE_NAME_CHARS = re.compile(r"[^A-Za-z0-9._-]")

#: A ``.lib`` line's keyword and first argument -- the file, quoted or not.
#: The section and any comment after it stay as written.
_LIB_FILE_RE = re.compile(rf"^(\s*\.lib\s+)({_QUOTED}|[^\s;*]+)", re.IGNORECASE)

#: Why an included file stays as written: its conversion refused the file
#: (``{0}`` is the converter's own message), or it names an include path
#: that cannot be quoted, which a copy of it elsewhere could not resolve.
_UNCONVERTIBLE = "its conversion to plain-element form failed: {0}"
_UNQUOTABLE = "its .include of {!r} cannot be made absolute"

#: The stderr line naming each file left as written.
_WARNING = (
    "klt: warning: reference include '{0}' is read as written -- {1}; "
    "its device cards are not converted"
)


class ClosureConversion(NamedTuple):
    """What one :func:`convert_subckt_call_closure` run produced.

    ``text`` is the converted top-level netlist, each ``.include``/``.inc``
    of a converted file pointed at that file's scratch copy.

    ``scratch_dir`` holds the converted copies, ``None`` when no included
    file needed one. The caller hands it to :func:`discard_scratch`.
    """

    text: str
    scratch_dir: str | None


class _Included(NamedTuple):
    """One file of the closure: where it really is, and its text."""

    path: str
    text: str


def _include_target(target: str, base_dir: str) -> tuple[str | None, str, str] | None:
    """An ``.include``/``.inc`` ``target`` as the reader takes it, read
    against ``base_dir``: ``(file, quote, rest)``.

    ``file`` is the absolute path the reader opens once the line is made
    absolute, or ``None`` for a target it opens itself wherever the line
    sits (``~``-relative, a URI). ``quote`` is the character the path is
    wrapped in (``'`` for an unquoted target) and ``rest`` what follows the
    target on the line. ``None`` altogether for a path that cannot be
    quoted: a broken quoting, or an unquoted path holding a single quote.
    """
    if target[0] in "'\"":
        match = _QUOTED_TARGET_RE.match(target)
        if match is None:
            return None
        token, rest = match.groups()
        path = _unquote(token)
        if os.path.isabs(path):
            return path, token[0], rest
        if path.startswith("~") or _URI_SCHEME_RE.match(path):
            return None, token[0], rest
        return _include_path(base_dir, path), token[0], rest
    path = _include_path(base_dir, target)
    return None if "'" in path else (path, "'", "")


def _read(path: str) -> str | None:
    """``path`` as text with LF line endings, the reference reader's own
    convention; ``None`` when it cannot be read (the reader reports it)."""
    text = _read_spice_text(path)
    if text is None:
        return None
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _included_files(top_text: str, top_path: str) -> list[_Included]:
    """Every readable file the ``.include``/``.inc`` lines of ``top_text``
    reach, recursively and de-duplicated by real path -- each listed after
    the file that first reached it, so the reverse order is children first.

    A path resolves against the real directory of the file carrying the
    line, which is where KLayout anchors it. A cycle ends at a file already
    listed, and the top-level file itself is never an included one.
    """
    files: list[_Included] = []
    seen = {top_path}
    pending = [(top_text, top_path)]
    while pending:
        text, path = pending.pop()
        for line in text.splitlines():
            match = _INCLUDE_LINE_RE.match(line)
            if match is None:
                continue
            target = _include_target(match.group(2), os.path.dirname(path))
            if target is None or target[0] is None:
                continue
            real = os.path.realpath(target[0])
            if real in seen:
                continue
            seen.add(real)
            included = _read(real)
            if included is None:
                continue
            files.append(_Included(real, included))
            pending.append((included, real))
    return files


def _absolute_lib(body: str, base_dir: str) -> str:
    """``.lib <file> <section>`` with a relative ``<file>`` made absolute and
    single-quoted; any other line, and a file the reader locates itself
    (absolute, ``~``-relative, a ``$VAR``, a URI), as written."""
    arguments = _lib_arguments(body)
    match = _LIB_FILE_RE.match(body)
    if arguments is None or len(arguments) != 2 or match is None:
        return body
    target = arguments[0]
    if (
        os.path.isabs(target)
        or target.startswith("~")
        or "$" in target
        or _URI_SCHEME_RE.match(target)
    ):
        return body
    absolute = _quote(_include_path(base_dir, target), "'")
    return f"{match.group(1)}{absolute}{body[match.end() :]}"


def _relocated_line(
    body: str, base_dir: str, copies: Mapping[str, str]
) -> tuple[str, str, str | None]:
    """One line of a converted file, twice over, and the include target that
    stops the file being relocated (``None`` when none does).

    The first form re-points, at its scratch copy, each include of a
    converted file and leaves everything else alone -- all the top-level
    file needs, whose own paths are already absolute. The second also makes
    absolute the paths the file names (its other includes and a relative
    ``.lib`` file), for a copy that lives in the scratch directory.
    """
    match = _INCLUDE_LINE_RE.match(body)
    if match is None:
        return body, _absolute_lib(body, base_dir), None
    target = _include_target(match.group(2), base_dir)
    if target is None:
        return body, body, match.group(2)
    file, quote, rest = target
    if file is None:
        return body, body, None
    copy = copies.get(os.path.realpath(file))
    if copy is not None:
        line = f"{match.group(1)}{_quote(copy, quote)}{rest}"
        return line, line, None
    return body, f"{match.group(1)}{_quote(file, quote)}{rest}", None


def _relocated(
    text: str, source: str, copies: Mapping[str, str]
) -> tuple[str, str, str | None]:
    """``text``, the converted form of the file ``source``, in the two shapes
    :func:`_relocated_line` describes, plus the first include target of the
    file that cannot be made absolute."""
    base_dir = os.path.dirname(source)
    repointed: list[str] = []
    absolute: list[str] = []
    unquotable: str | None = None
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        ending = line[len(body) :]
        again, made_absolute, blocked = _relocated_line(body, base_dir, copies)
        unquotable = unquotable or blocked
        repointed.append(again + ending)
        absolute.append(made_absolute + ending)
    return "".join(repointed), "".join(absolute), unquotable


class _Scratch:
    """The directory holding the converted copies, created on first use: a
    reference with no included file to convert makes none."""

    def __init__(self) -> None:
        self.dir: str | None = None
        self._names: set[str] = set()

    def copy(self, source: str, text: str) -> str:
        """Write ``text`` as a copy of ``source``: the path it was written to.

        The copy keeps the original's basename, so a reader diagnostic still
        names the file the user knows; a second file of the same name gets a
        numbered prefix."""
        if self.dir is None:
            self.dir = tempfile.mkdtemp(prefix="klt-lvs-reference-")
        name = _UNSAFE_NAME_CHARS.sub("_", os.path.basename(source))
        if not name or name.strip(".") == "":
            name = "include.spice"
        elif name.startswith("."):
            name = f"inc{name}"
        candidate, counter = name, 1
        while candidate in self._names:
            candidate = f"inc{counter}_{name}"
            counter += 1
        self._names.add(candidate)
        path = os.path.join(self.dir, candidate)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        return path


def _closure_scale(top_text: str, included: list[_Included]) -> float | None:
    """The one ``.option scale`` the top-level text and every file of its
    closure declare (:func:`~klayout_tools._option_scale.declared` raises
    for an unusable value or two that disagree)."""
    return _option_scale.declared(
        line
        for text in (top_text, *(file.text for file in included))
        for line in text.splitlines()
    )


class _Closure:
    """One closure conversion's state: the conversion shared by every file,
    the copies made so far and the files left as written."""

    def __init__(self, convert: Callable[[str], ReferenceConversion]) -> None:
        self._convert = convert
        self.classes: dict[str, str] = {}
        self.copies: dict[str, str] = {}
        self.reasons: dict[str, str] = {}
        self.scratch = _Scratch()

    def convert(self, text: str) -> ReferenceConversion:
        result = self._convert(text)
        self.classes.update(result.placeholder_value_classes)
        return result

    def take(self, file: _Included) -> None:
        """Convert ``file``, its own includes already dealt with: record the
        scratch copy it is read from, or why it stays as written.

        A file that stays as written is read unconverted, so the instance
        parameters its conversion recorded (issue #10538,
        :mod:`~klayout_tools._instance_parameters`) are discarded with it.
        """
        try:
            with recording() as cards:
                result = self.convert(file.text)
                repointed, absolute, unquotable = _relocated(
                    result.text, file.path, self.copies
                )
                if unquotable is not None:
                    cards.clear()
        except NormalizeError as exc:
            self.reasons[file.path] = _UNCONVERTIBLE.format(exc)
            return
        if repointed == file.text:
            return
        if unquotable is not None:
            self.reasons[file.path] = _UNQUOTABLE.format(unquotable)
            return
        self.copies[file.path] = self.scratch.copy(file.path, absolute)


def convert_subckt_call_closure(
    top_text: str,
    top_path: str,
    *,
    deck: str | None = None,
    device_map: dict[str, object] | None = None,
    resistor_value_classes: Collection[str] | None = None,
    deck_options: Mapping[str, str] | None = None,
    mos_flavour_classes: bool = False,
    placeholder_value_classes: dict[str, str] | None = None,
    card_sources: dict[tuple[str, str], str | None] | None = None,
) -> ClosureConversion:
    """Convert ``top_text`` and the ``.include``/``.inc`` closure of the
    reference at ``top_path`` from the simulation form to the plain-element
    form, with :func:`~klayout_tools.netlist_normalize.convert_reference_netlist`'s
    own options (``deck``/``device_map``/``resistor_value_classes``/
    ``deck_options``/``mos_flavour_classes``, each documented there).

    ``top_text`` is the top-level text after the reference pre-pass
    (``quote_includes_for_read`` has already made its resolvable include
    paths absolute); ``top_path`` locates the closure. Returns the converted
    top-level text with each include of a converted file re-pointed at that
    file's scratch copy, and the scratch directory, which the caller hands
    to :func:`discard_scratch`. ``placeholder_value_classes``, when given,
    collects the placeholder classes of every converted file; ``card_sources``
    collects each emitted card's source card, likewise. Each file
    left as written is named in a ``klt: warning:`` line on stderr.

    Raises :class:`~klayout_tools.netlist_normalize.NormalizeError` for a
    card of the top-level file that cannot be converted and for a
    ``.option scale`` the closure states unusably or inconsistently -- both
    decide the top-level conversion.
    """

    def convert(text: str) -> ReferenceConversion:
        return convert_reference_netlist(
            text,
            deck=deck,
            device_map=device_map,
            resistor_value_classes=resistor_value_classes,
            deck_options=deck_options,
            mos_flavour_classes=mos_flavour_classes,
            card_sources=card_sources,
        )

    top_path = os.path.realpath(top_path)
    included = _included_files(top_text, top_path)
    closure = _Closure(convert)
    with _option_scale.netlist_scale(_closure_scale(top_text, included)):
        conversion = closure.convert(top_text)
        for file in reversed(included):
            closure.take(file)
    if placeholder_value_classes is not None:
        placeholder_value_classes.update(closure.classes)
    for file in included:
        if file.path in closure.reasons:
            _warn.warn(_WARNING.format(file.path, closure.reasons[file.path]))
    return ClosureConversion(
        _relocated(conversion.text, top_path, closure.copies)[0], closure.scratch.dir
    )


def discard_scratch(scratch_dir: str | None) -> None:
    """Remove the scratch directory a :class:`ClosureConversion` reported;
    nothing to do for ``None`` (no included file needed a copy)."""
    if scratch_dir is not None:
        shutil.rmtree(scratch_dir, ignore_errors=True)
