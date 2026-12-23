"""Environment variables in ``.include``/``.lib`` targets of a netlist closure
(issues #2926 and #10288).

ngspice expands a variable only at the start of a target. ``klt sim`` expands
the ones in the netlist body itself, anywhere in the path, before the engine
runs; in every other file of the closure the engine's own rule applies.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping


def engine_env(pdk_root: str | None) -> Mapping[str, str]:
    """The variables a local corner's ngspice process sees: this process's,
    with ``PDK_ROOT`` set to the request's root when it has one."""
    return os.environ if pdk_root is None else {**os.environ, "PDK_ROOT": pdk_root}


def expand_leading_variable(target: str, env: Mapping[str, str]) -> str:
    """``target`` as ngspice reads it: a leading ``$NAME`` is replaced from
    ``env``, the name running to the first ``/``. Measured on ngspice-47:
    ``${NAME}`` and an unset name are errors, and a ``$`` further in is not
    expanded. Such a target is returned as written."""
    if not target.startswith("$"):
        return target
    name, slash, rest = target[1:].partition("/")
    value = env.get(name)
    return target if value is None else f"{value}{slash}{rest}"


def unset_include_diagnostic(
    netlist_path: str, number: int, target: str, expanded: str
) -> dict[str, str]:
    """The diagnostic for a body include whose variables are not all set."""
    unset = sorted(set(re.findall(r"\$\{?(\w+)\}?", expanded)))
    return {
        "severity": "error",
        "code": "missing_include",
        "message": (
            f"{netlist_path} line {number}: .include target "
            f"{target!r} names environment variable(s) "
            f"{', '.join(unset) or '?'} that are not set on this "
            "host, so ngspice cannot load it"
        ),
    }
