"""How ``klt equiv``'s file names reach Yosys scripts (issue #10258).

Every path a proof writes into a script is absolute. The writers quote the
ones that need it (:func:`klayout_tools._yosys_script.yosys_path_token`),
and :func:`validate_engine_paths` refuses, before any engine runs, a request
whose directory or input files Yosys could not open literally at all. The
two ``equiv_make`` option files are the exception: that pass opens its
argument as written, so under a directory that must be quoted they are named
by bare file name and the run starts in that directory.
"""

from __future__ import annotations

import os
from typing import Any

from ._yosys_script import require_literal_path, yosys_path_needs_quoting
from .equiv_errors import EquivError

#: The resolved-side fields whose files a ``read_*`` line names, in the
#: order ``_resolve_side`` resolves them, each with the word telling a list
#: entry from the field itself.
_ENGINE_FILE_FIELDS = (
    ("sources", "entry"),
    ("liberty", ""),
    ("liberty_fallback", ""),
    ("blackbox_verilog", "entry"),
    ("blackbox_liberty", "entry"),
)


def validate_engine_paths(
    request_dir: str, gold: dict[str, Any], gate: dict[str, Any]
) -> None:
    """Refuse a request Yosys could not read literally: the request
    directory, under which the run directory and every artifact a script
    names live, then every input file a ``read_*`` line names (see
    :func:`klayout_tools._yosys_script.require_literal_path`), gold before
    gate and each side in the order its fields resolve."""
    require_literal_path(request_dir, "request directory", EquivError)
    for label, side in (("gold", gold), ("gate", gate)):
        for field, entry in _ENGINE_FILE_FIELDS:
            paths = side.get(field)
            for path in paths if isinstance(paths, list) else [paths]:
                if path:
                    named = f"request.{label}.{field} {entry}".rstrip()
                    require_literal_path(path, named, EquivError)


def option_file_name(path: str) -> str:
    """``equiv_make``'s ``-blacklist`` / ``-encfile`` argument for a file
    ``klt equiv`` wrote: the absolute path, as before, unless the file's
    directory must be quoted in a script -- then the bare file name, for a
    run that :func:`engine_run_kwargs` starts in that directory."""
    directory = os.path.dirname(path)
    return os.path.basename(path) if yosys_path_needs_quoting(directory) else path


def engine_run_kwargs(output_dir: str) -> dict[str, str]:
    """Keyword arguments for the Yosys run of a script whose option files
    live in ``output_dir``: empty, so the run keeps the caller's working
    directory, unless ``output_dir`` must be quoted in a script -- then
    ``cwd`` is that directory, where the option files are named as
    :func:`option_file_name` spells them.

    Yosys looks a relative `` `include `` or ``$readmem`` file up in its
    working directory before the source's own, so such a request finds one
    only beside its source, never in the invocation directory.
    """
    return {"cwd": output_dir} if yosys_path_needs_quoting(output_dir) else {}
