"""How ``klt equiv``'s file names reach Yosys scripts (issue #10258).

Writers quote paths that contain token delimiters. Frontend readers also
escape patterns in the private copies of declared inputs.
:func:`validate_engine_paths` refuses paths that would be unsafe in a
script before any engine runs. Passes using ``equiv_make`` option files
may start in the run directory to pass their bare filenames after the
Verilog inputs have been elaborated from the invocation directory.
"""

from __future__ import annotations

import os
from typing import Any

from ._verilog_params import engine_liberty_target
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
_LIBERTY_FIELDS = {"liberty", "liberty_fallback", "blackbox_liberty"}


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
                    selected = (
                        engine_liberty_target(path)
                        if field in _LIBERTY_FIELDS
                        else path
                    )
                    require_literal_path(
                        selected, named, EquivError, escape_patterns=True
                    )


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
