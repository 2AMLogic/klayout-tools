"""What one OpenRCX extraction reads back and publishes (issue #12076): the
design as OpenROAD read it, the SPEF's net records, and the all-or-none
rename of each corner's SPEF into place. Used by
:mod:`klayout_tools.extract_openrcx`.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
from collections.abc import Iterable, Iterator

from .extract_base import ExtractError

#: A replaced SPEF, set aside in the staging directory until publication holds.
_SAVED_SUFFIX = ".previous"


_DESIGN_MARK = "klt-openrcx-design "

#: Tcl, run after ``read_def``, that prints the design's regular (non-special)
#: net count and its name. Asked of OpenROAD's own database, so that klt never
#: reads a DEF identifier differently from the engine.
DESIGN_QUERY = (
    "set block [ord::get_db_block]; set nets 0; "
    "foreach net [$block getNets] {if {![$net isSpecial]} {incr nets}}; "
    f'puts "{_DESIGN_MARK}$nets [$block getName]"'
)


def reported_design(stdout: str, corner: str) -> tuple[str, int]:
    """The design name and net count :data:`DESIGN_QUERY` printed."""
    for line in stdout.splitlines():
        if line.startswith(_DESIGN_MARK):
            nets, _, design = line[len(_DESIGN_MARK) :].partition(" ")
            if nets.isdigit() and design:
                return design, int(nets)
    raise ExtractError(
        f"the OpenRCX run for the {corner} corner did not report the design it read"
    )


def refuse_input_overwrite(outputs: Iterable[str], inputs: Iterable[str]) -> None:
    """Raise if a file the run would write is one of the files it reads, under
    that name or any other link to it."""
    read = tuple(inputs)
    for output in outputs:
        for source in read:
            # An output that does not exist yet cannot be an input.
            with contextlib.suppress(OSError):
                if os.path.samefile(output, source):
                    raise ExtractError(
                        f"the OpenRCX run would overwrite its own input '{source}' "
                        f"when writing '{output}'; move that file, or write to "
                        "another directory"
                    )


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


def _keep(final: str, saved: str) -> None:
    """Give the file at ``final`` a second name, leaving it where it is; a
    copy where the filesystem has no hard links."""
    try:
        os.link(final, saved, follow_symlinks=False)
    except (NotImplementedError, OSError):
        shutil.copy2(final, saved, follow_symlinks=False)


@contextlib.contextmanager
def published(partials: dict[str, str], finals: dict[str, str]) -> Iterator[None]:
    """Rename every partial SPEF to its final name, all or none.

    Each rename is atomic, so a reader always finds a whole file under a name
    that already had one; the corners change one at a time. The files being
    replaced are also kept beside the partials (in the :func:`staging_dir`)
    until the ``with`` body succeeds; on any failure they are put back and the
    newly published files removed.
    """
    previous: dict[str, str] = {}
    created: list[str] = []
    try:
        for corner, final in finals.items():
            if os.path.islink(final) or os.path.isfile(final):
                saved = partials[corner] + _SAVED_SUFFIX
                _keep(final, saved)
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
                # Renaming one link of a file onto another does nothing, so
                # the kept name outlives a `final` that was never replaced.
                with contextlib.suppress(FileNotFoundError):
                    os.remove(saved)
        raise
    for saved in previous.values():
        with contextlib.suppress(OSError):
            os.remove(saved)
