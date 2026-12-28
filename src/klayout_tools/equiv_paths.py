"""How ``klt equiv``'s file names reach Yosys scripts (issue #10258).

Every path a proof writes into a script is absolute. The writers quote the
ones that need it (:func:`klayout_tools._yosys_script.yosys_path_token`),
and :func:`validate_engine_paths` refuses, before any engine runs, a request
whose directory or input files Yosys could not open literally at all. The
two ``equiv_make`` option files are the exception: that pass opens its
argument as written. For those files, passes may start in the run directory
after the Verilog inputs have been elaborated from their usual location.
"""

from __future__ import annotations

import os
from typing import Any

from ._yosys_script import (
    literal_path_problem,
    require_literal_path,
    yosys_path_needs_quoting,
    yosys_path_token,
)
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
_LIBERTY_FIELDS = {"liberty", "liberty_fallback", "blackbox_liberty"}


def _liberty_read_path(path: str, field: str) -> str:
    """Use a representable link target for WASI Yosys (issue #10195).

    WASI preopens each top-level directory separately and cannot follow
    absolute links or relative links that cross that boundary. When the
    target cannot be written literally, native Yosys can still use the link.
    Verilog keeps its supplied path so includes resolve beside the source.
    """
    resolved = os.path.realpath(path)
    selected = path if "]" in resolved or literal_path_problem(resolved) else resolved
    require_literal_path(selected, field, EquivError)
    return selected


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
                    if field in _LIBERTY_FIELDS:
                        _liberty_read_path(path, named)
                    else:
                        require_literal_path(path, named, EquivError)


def liberty_path_token(path: str, field: str) -> str:
    """Render the Liberty path after rechecking it in case a link changed."""
    return yosys_path_token(_liberty_read_path(path, field))


def option_file_name(path: str) -> str:
    """``equiv_make``'s ``-blacklist`` / ``-encfile`` argument for a file
    ``klt equiv`` wrote: the absolute path, as before, unless the file's
    directory must be quoted in a script -- then the bare file name, for a
    run that :func:`engine_run_kwargs` starts in that directory."""
    directory = os.path.dirname(path)
    return os.path.basename(path) if yosys_path_needs_quoting(directory) else path


def engine_run_kwargs(option_path: str | None) -> dict[str, str]:
    """Set Yosys's working directory when an option is spelled by basename."""
    if option_path is not None and option_file_name(option_path) != option_path:
        return {"cwd": os.path.dirname(option_path)}
    return {}
