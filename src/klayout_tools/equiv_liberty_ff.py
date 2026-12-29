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


def _faithful_heredoc(path: str) -> str | None:
    """The here-document argument defining the cells of Liberty ``path`` which
    Yosys would mis-import, or ``None`` when it has none."""
    try:
        library = faithful_cells(path)
    except LibertyModelError as exc:
        raise EquivError(str(exc)) from exc
    if library is None:
        return None
    if _HEREDOC_END in library:
        raise EquivError(
            f"liberty '{path}' contains '{_HEREDOC_END}', which is reserved "
            "for the generated yosys script"
        )
    return f"<<{_HEREDOC_END}\n{library}\n{_HEREDOC_END}"


def liberty_logic_reads(
    path: str, target: str, *, ignore_redef: bool = False
) -> list[str]:
    """The ``read_liberty`` commands that load the logic of Liberty ``path``,
    which the script spells ``target``. ``ignore_redef`` keeps modules already
    defined."""
    flags = "-ignore_miss_func" + (" -ignore_redef" if ignore_redef else "")
    heredoc = _faithful_heredoc(path)
    if heredoc is None:
        return [f"read_liberty {flags} {target}"]
    return [
        f"read_liberty {flags} {heredoc}",
        f"read_liberty -ignore_miss_func -ignore_redef {target}",
    ]
