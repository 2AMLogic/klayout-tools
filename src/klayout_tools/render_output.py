"""Output-directory housekeeping for ``klt render``: clearing stale PNGs.

:func:`clear_owned_files` removes the images an earlier ``klt render`` wrote
into an output directory, so a re-render never leaves a stale one behind.
Split out of ``render.py`` to keep that module under the per-file size limit.
"""

from __future__ import annotations

import os
import re

#: Filename pattern ``klt render`` owns inside an output directory -- used to
#: clear stale renders (e.g. from a layer set that shrank on re-render)
#: without touching files this command didn't write.
_OWNED_FILENAME_RE = re.compile(r"^(-?\d+_-?\d+|overview)\.png$")


def clear_owned_files(output_dir: str) -> None:
    """Remove PNGs this command previously wrote to *output_dir*.

    Only removes files matching this module's own ``<layer>_<datatype>.png``
    naming pattern, so a re-render (e.g. after a layer was removed from the
    design) doesn't leave a stale image behind, without touching any other
    file a caller may have placed in the same directory.
    """
    try:
        entries = os.listdir(output_dir)
    except OSError:
        return
    for name in entries:
        if _OWNED_FILENAME_RE.match(name):
            try:
                os.remove(os.path.join(output_dir, name))
            except OSError:
                pass
