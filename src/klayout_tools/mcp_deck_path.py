"""The deck path the MCP bridge checks is the one ``klt`` opens (issue #11060).

Split out of ``mcp_tools.py`` (file-size ratchet).
"""

from __future__ import annotations

import os
from typing import Any


def consumed_value(dest: str, value: Any, refused: type[Exception]) -> Any:
    """``value`` as ``klt`` will open it. A deck file is executable Python and
    its loader expands ``~``/``$VAR``, so expand here, once: what the workspace
    check reads is what klt receives. ``..`` is left for the OS (and the check's
    ``Path.resolve``) to apply after symlinks, as the loader does."""
    if dest != "deck_file" or not isinstance(value, str):
        return value
    expanded = os.path.expanduser(os.path.expandvars(value))
    if os.path.expanduser(os.path.expandvars(expanded)) != expanded:
        raise refused(
            f"argument {dest!r}: path {value!r} still holds a variable or '~' "
            "reference after one expansion; pass a literal path"
        )
    return expanded
