"""One fixed header ``DATE`` in every SDF ``klt`` delivers (issue #12499).

OpenSTA's ``write_sdf`` puts the wall clock in the header
(``(DATE "Fri Jan  1 13:58:51 2027")``), so two exports of one design, corner
and set of constraints differed in that line and never shared a digest: a
committed SDF changed on every run, and ``klt place-and-route --check
--rerun`` read the new ``spef_sta.sdf_content_hash`` as drift. ``klt sta``'s
``sdf`` and ``klt place-and-route``'s ``post_route_sdf`` therefore replace the
value with :data:`SDF_DATE_PLACEHOLDER` once the engine has written the file:
before any time-unit rewrite (:mod:`.sdf_time_unit`, which keeps the clause's
bytes) and before anything is hashed, so every reported digest is of the file
as delivered. ``klt extract --spef`` fixes ``*DATE`` the same way (issue
#1627).

Only the quoted value of a header ``(DATE "...")`` clause changes. The file is
handled as bytes (Latin-1 maps each byte to one character and back), so every
other byte is kept whatever the file's encoding or line endings, a file with
no such clause is not rewritten at all, and a ``DATE`` inside a comment, a
quoted string or a ``CELL`` is not a header clause.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import tempfile

from .sdf_syntax import file_clauses, header_syntax

#: The ``DATE`` value of a delivered SDF: the value ``klt extract --spef``
#: gives ``*DATE`` (``extract_spef._SPEF_DATE_PLACEHOLDER``), so the SPEF and
#: the SDF written from it carry one date. No reader in reach parses it back;
#: Icarus annotates a file dated this way as it does the engine's own.
SDF_DATE_PLACEHOLDER = "Thu Jan 01 00:00:00 1970"

#: ``(DATE "<value>")`` as :func:`.sdf_syntax.mask_syntax` leaves it: a quoted
#: string keeps its quotes around ``x``s, and a comment is blanks.
_DATE_CLAUSE = re.compile(r'\(\s*DATE\s*"(x*)"\s*\)', re.IGNORECASE)


def _date_value_spans(text: str) -> list[tuple[int, int]]:
    """Where, in ``text``, the quoted value of each header ``DATE`` clause
    lies, quotes excluded. A ``DATE`` clause of any other shape is not a
    timestamp this module knows, and is left out."""
    syntax = header_syntax(text)
    return [
        match.span(1)
        for start, end in file_clauses(syntax)
        if (match := _DATE_CLAUSE.fullmatch(syntax, start, end))
    ]


def _fix_date(path: str) -> None:
    try:
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError:
        # Nothing was read, so nothing is known to need fixing. Every caller
        # goes on to read the file itself, and reports it as it always has.
        return
    text = data.decode("latin-1")
    spans = [
        (start, end)
        for start, end in _date_value_spans(text)
        if text[start:end] != SDF_DATE_PLACEHOLDER
    ]
    if not spans:
        return
    fd, scratch = tempfile.mkstemp(dir=os.path.dirname(path) or ".", suffix=".sdf.tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            view, cursor = memoryview(data), 0
            for start, end in spans:
                handle.write(view[cursor:start])
                handle.write(SDF_DATE_PLACEHOLDER.encode("ascii"))
                cursor = end
            handle.write(view[cursor:])
        # ``mkstemp`` files are private; the export keeps the engine's mode.
        shutil.copymode(path, scratch)
        os.replace(scratch, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(scratch)
        raise


def deliver(path: str, export: str, error_cls: type[Exception]) -> None:
    """Give the written SDF at ``path`` the fixed header ``DATE`` in place
    (atomically). A file whose date could not be replaced raises ``error_cls``
    naming ``export``, rather than being reported with the engine's date; one
    that cannot be read at all is left to the caller's own read."""
    try:
        _fix_date(path)
    except OSError as exc:
        raise error_cls(
            f"{export}: cannot replace the header DATE of the written SDF "
            f"'{os.path.basename(path)}': {exc.strerror or type(exc).__name__}"
        ) from exc
