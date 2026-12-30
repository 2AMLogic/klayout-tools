"""The Liberty logic read in ``klt formal``'s generated ``.sby`` (issue #12155).

Yosys ``read_liberty`` mis-imports some flip-flops and latches that declare
``clear``, ``preset`` and ``clear_preset_var*``;
:mod:`._liberty_faithful` rewrites those cells. They are staged into the sby
work area like every other input and read over the file's own definitions.
"""

from __future__ import annotations

import os

from ._liberty_faithful import LibertyModelError, faithful_cells

#: ``read_liberty`` flags: ``-overwrite`` lets a later definition of a cell win
#: over an earlier one, ``-ignore_miss_dir`` tolerates pins without a direction,
#: ``-ignore_miss_func`` tolerates cells without a ``function`` (clock gates
#: etc.). Without ``-lib`` each cell's ``function``/``ff`` group becomes real
#: logic formal can reason about.
_READ_LIBERTY = "read_liberty -overwrite -ignore_miss_dir -ignore_miss_func"

#: Staged names of the replacement cells. Every other staged name is
#: index-prefixed, so it cannot collide with one.
_FAITHFUL_NAME = "klt_faithful_cells.lib"
_STUBS_NAME = "klt_unsupported_cells.il"


def liberty_reads(
    liberty: str,
    staged_name: str,
    output_dir: str,
    *,
    error_cls: type[Exception],
) -> tuple[list[tuple[str, str]], list[str]]:
    """``(files, script)`` loading the logic of Liberty ``liberty``: the
    ``[files]`` entries and the ``[script]`` lines that read them by staged
    name. Cells Yosys would mis-import are written to ``output_dir`` and read
    after the originals, which they replace."""
    files = [(staged_name, liberty)]
    script = [f"{_READ_LIBERTY} {staged_name}"]
    try:
        cells = faithful_cells(liberty)
        for name, text, read in (
            (_FAITHFUL_NAME, cells.library, _READ_LIBERTY),
            (_STUBS_NAME, cells.stubs, "read_rtlil -overwrite"),
        ):
            if text is None:
                continue
            path = os.path.abspath(os.path.join(output_dir, name))
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text + "\n")
            files.append((name, path))
            script.append(f"{read} {name}")
    except (LibertyModelError, OSError) as exc:
        raise error_cls(str(exc)) from exc
    return files, script
