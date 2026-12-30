"""The files one OpenRCX extraction reads and publishes (issue #12076): the
DEF header, the SPEF's net records, and the all-or-none rename of each
corner's SPEF into place. Used by :mod:`klayout_tools.extract_openrcx`.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
from collections.abc import Iterable, Iterator

from .extract_base import ExtractError
from .extract_spef_def import def_statements

#: A replaced SPEF, set aside in the staging directory until publication holds.
_SAVED_SUFFIX = ".previous"


def def_header(path: str) -> tuple[str, int | None]:
    """The DEF's ``DESIGN`` name and declared ``NETS`` count (``None`` when it
    has no ``NETS`` section), read as statements with any keyword case."""
    design: str | None = None
    nets: int | None = None
    with open(path, encoding="utf-8-sig", errors="replace") as handle:
        text = handle.read()
    for statement in def_statements(text):
        words = statement.split()
        if len(words) != 3 or words[2] != ";":
            continue
        keyword, value = words[0].upper(), words[1]
        if keyword == "DESIGN" and design is None:
            design = value
        elif keyword == "NETS" and value.isdigit():
            nets = int(value)
            break
    if design is None:
        raise ExtractError(
            "`klt extract` request field 'file' is not a DEF: it has no "
            "'DESIGN <name> ;' statement"
        )
    return design, nets


def _is_net_header(words: list[str]) -> bool:
    """Whether ``words`` are a whole ``*D_NET <name> <total_cap>`` line."""
    if len(words) < 3:
        return False
    try:
        float(words[2])
    except ValueError:
        return False
    return True


def _complete_records(lines: Iterable[str]) -> int | None:
    """The ``*D_NET`` ... ``*END`` records in SPEF ``lines``; ``None`` when one
    lacks its whole header line or its ``*END``, or a next record's keyword is
    cut off."""
    nets = 0
    in_record = False
    for line in lines:
        words = line.split()
        if not words:
            continue
        if words[0] == "*D_NET":
            if in_record or not _is_net_header(words):
                return None
            in_record = True
        elif in_record:
            if words[0] == "*END":
                in_record = False
                nets += 1
        elif "*D_NET".startswith(words[0]):
            return None
    return None if in_record else nets


def spef_net_count(path: str, corner: str) -> int:
    """The complete net records in ``path``; ``0`` when OpenRCX wrote no file,
    which is what it does (with exit status 0) for a DEF holding no routed
    wire. A truncated write raises.
    """
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            nets = _complete_records(handle)
    except FileNotFoundError:
        return 0
    except OSError as exc:
        raise ExtractError(f"could not read the SPEF '{path}': {exc}") from exc
    if nets is None:
        raise ExtractError(
            f"OpenRCX wrote an incomplete SPEF for the {corner} corner: it has "
            "a partial *D_NET record"
        )
    return nets


@contextlib.contextmanager
def staging_dir(output_dir: str) -> Iterator[str]:
    """A new directory under ``output_dir``, so this run's partial SPEFs and
    set-aside files cannot collide with a file it did not create.

    Removed afterwards, unless a replaced SPEF could not be put back: that one
    stays in it.
    """
    path = tempfile.mkdtemp(prefix=".openrcx-", dir=output_dir)
    try:
        yield path
    finally:
        with contextlib.suppress(OSError):
            for name in os.listdir(path):
                if not name.endswith(_SAVED_SUFFIX):
                    os.remove(os.path.join(path, name))
            os.rmdir(path)


@contextlib.contextmanager
def published(partials: dict[str, str], finals: dict[str, str]) -> Iterator[None]:
    """Rename every partial SPEF to its final name, all or none.

    The files being replaced are set aside beside the partials (in the
    :func:`staging_dir`) until the ``with`` body succeeds; on any failure they
    are put back and the newly published files removed.
    """
    previous: dict[str, str] = {}
    created: list[str] = []
    try:
        for corner, final in finals.items():
            if os.path.islink(final) or os.path.isfile(final):
                saved = partials[corner] + _SAVED_SUFFIX
                os.replace(final, saved)
                previous[final] = saved
            os.replace(partials[corner], final)
            if final not in previous:
                created.append(final)
        yield
    except BaseException:
        for final in created:
            with contextlib.suppress(OSError):
                os.remove(final)
        for final, saved in previous.items():
            # A failed restore leaves the old SPEF in the staging directory.
            with contextlib.suppress(OSError):
                os.replace(saved, final)
        raise
    for saved in previous.values():
        with contextlib.suppress(OSError):
            os.remove(saved)
