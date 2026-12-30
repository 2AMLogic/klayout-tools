"""The Liberty logic reads in ``klt equiv``'s Yosys scripts (issues #12114,
#12155).

Yosys ``read_liberty`` mis-imports some flip-flops and latches that declare
``clear``, ``preset`` and ``clear_preset_var*``, on both sides of a proof and in
its counterexample replay; :mod:`._liberty_faithful` rewrites those cells. The
script reads them from a here-document first, and the Liberty file's own
definitions of them are then ignored.
"""

from __future__ import annotations

from ._liberty_faithful import LibertyModelError, faithful_cells
from .equiv_errors import EquivError

#: Closes the here-document. Yosys script lines after it are commands, ``!``
#: shell escapes included, so it must never occur inside the Liberty text.
_HEREDOC_END = "KLT_LIBERTY_EOT"


def _heredoc(text: str, path: str) -> str:
    """``text``, from Liberty ``path``, as a here-document argument."""
    if _HEREDOC_END in text:
        raise EquivError(
            f"liberty '{path}' contains '{_HEREDOC_END}', which is reserved "
            "for the generated yosys script"
        )
    return f"<<{_HEREDOC_END}\n{text}\n{_HEREDOC_END}"


def _faithful_reads(path: str, flags: str, ignore_redef: bool) -> list[str]:
    """The reads defining the cells of Liberty ``path`` which Yosys would
    mis-import, ahead of the file itself."""
    try:
        cells = faithful_cells(path)
    except LibertyModelError as exc:
        raise EquivError(str(exc)) from exc
    reads = []
    if cells.library is not None:
        reads.append(f"read_liberty {flags} {_heredoc(cells.library, path)}")
    if cells.stubs is not None:
        keep = "-nooverwrite " if ignore_redef else ""
        reads.append(f"read_rtlil {keep}{_heredoc(cells.stubs, path)}")
    return reads


def liberty_logic_reads(
    path: str, target: str, *, ignore_redef: bool = False
) -> list[str]:
    """The commands that load the logic of Liberty ``path``, which the script
    spells ``target``. ``ignore_redef`` keeps modules already defined."""
    flags = "-ignore_miss_func" + (" -ignore_redef" if ignore_redef else "")
    reads = _faithful_reads(path, flags, ignore_redef)
    if not reads:
        return [f"read_liberty {flags} {target}"]
    return [*reads, f"read_liberty -ignore_miss_func -ignore_redef {target}"]
