"""Request-validation helpers for ``klt functional-verification``'s
``testbench.verilog_top`` path, split out of ``functional_verification`` to keep
that module under its size ceiling. Each takes the caller's error class so the
raised type stays ``FunctionalVerificationError``.
"""

from __future__ import annotations

import re
from typing import Any


def plusargs(
    value: Any, error: type[Exception], *, where: str = "request.testbench.plusargs"
) -> list[str]:
    """``testbench.plusargs`` (issue #5006): ``+name[=value]`` strings appended
    verbatim to the ``vvp`` argv. Absent means ``[]``. ``where`` names the
    field in an error -- a ``testbench.runs[i].plusargs`` entry reuses the
    same rules under its own name (issue #11696)."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise error(f"{where} must be an array of strings")
    for index, item in enumerate(value):
        entry = f"{where}[{index}]"
        if not isinstance(item, str) or not item:
            raise error(f"{entry} must be a non-empty string")
        if not item.startswith("+"):
            raise error(f"{entry} must start with '+' (a vvp plusarg) -- got {item!r}")
    return list(value)


def testcase(value: Any, where: str, error: type[Exception]) -> str | list[str] | None:
    """``testbench.testcase``: a non-empty testcase name, a non-empty array of
    them, or ``None`` for no filter. ``where`` names the field in an error --
    ``request.testbench.testcase``, or the ``testbench.runs[i].testcase`` of a
    run list (issue #11696), which takes the same three shapes."""
    if value is None:
        return None
    if isinstance(value, str):
        if not value:
            raise error(f"{where} must be a non-empty string when given")
    elif isinstance(value, list):
        if not value or not all(isinstance(entry, str) and entry for entry in value):
            raise error(f"{where} array entries must be non-empty strings")
    else:
        raise error(f"{where} must be a string, an array of strings, or null")
    return value


def require_module_declared(
    top: str, sources: list[str], error: type[Exception]
) -> None:
    module_re = re.compile(rf"^\s*module\s+{re.escape(top)}\b", re.MULTILINE)
    for source in sources:
        try:
            with open(source, encoding="utf-8", errors="replace") as handle:
                if module_re.search(handle.read()):
                    return
        except OSError:
            continue
    raise error(
        f"testbench.verilog_top '{top}' is not a module declared in request.sources"
    )
