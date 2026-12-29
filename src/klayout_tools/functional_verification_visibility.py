"""Build args for ``klt functional-verification``, and the Verilator signal
visibility among them (``options.public``, issue #11911).

cocotb's Verilator runner hard-codes ``--public-flat-rw``, which makes every
signal of every instance public and so slows the build of a netlist with one
module per gate. ``options.public: "top"`` appends :data:`TOP_ONLY_BUILD_ARGS`
after it, leaving only the top module's own signals public: the depth limit
needs no generated control file and no module name.
"""

from __future__ import annotations

import re
from typing import Any

from .functional_verification_base import FunctionalVerificationError

PUBLIC_VALUES = ("all", "top")

#: Cancel cocotb's ``--public-flat-rw``, then make the signals of hierarchy
#: depth 1 (``--top-module``) public and writable again.
TOP_ONLY_BUILD_ARGS = ("--no-public-flat-rw", "--public-depth", "1")

#: Flags that would make more than the top module public again.
_WIDENING_FLAG = re.compile(r"--?public(-flat-rw|-depth|-params)?")

#: The flag by which a caller's own ``build_args`` narrow visibility.
_NARROWING_FLAG = re.compile(r"--?no-public-flat-rw")


def resolve_build_args(options: dict[str, Any], engine: str) -> list[str]:
    """Validate ``options.build_args`` and ``options.public`` and return the
    args to build with.

    The args ``public`` adds go ahead of the caller's own, so every build made
    from the result, a ``--mutations`` variant included, has the same
    visibility. The caller's args are appended *after* the coverage args by
    :func:`.functional_verification.run_functional_verification`, so a flag
    there can still override a coverage default.

    Raises :class:`FunctionalVerificationError` for a malformed value, for
    ``"top"`` on an engine other than Verilator, and for ``"top"`` alongside a
    build arg that would widen visibility again, which the report would
    otherwise misstate.
    """
    build_args = options.get("build_args")
    if build_args is None:
        build_args = []
    if not isinstance(build_args, list) or not all(
        isinstance(entry, str) and entry for entry in build_args
    ):
        raise FunctionalVerificationError(
            "request.options.build_args must be an array of non-empty strings"
        )

    public = options.get("public", "all")
    if public not in PUBLIC_VALUES:
        raise FunctionalVerificationError(
            "request.options.public must be 'all' or 'top'"
        )
    if public == "all":
        return list(build_args)
    if engine != "verilator":
        raise FunctionalVerificationError(
            f"options.public 'top' requires engine 'verilator' -- engine "
            f"'{engine}' cannot narrow signal visibility"
        )
    for entry in build_args:
        if _WIDENING_FLAG.fullmatch(entry):
            raise FunctionalVerificationError(
                f"options.build_args entry {entry!r} would widen the "
                "visibility options.public 'top' narrows -- remove one of them"
            )
    return [*TOP_ONLY_BUILD_ARGS, *build_args]


def public_in_effect(options: dict[str, Any] | None, build_args: list[str]) -> str:
    """``environment.public``: ``"top"`` or ``"all"`` as ``options.public``
    selected, or ``"custom"`` when the request's own ``build_args`` narrowed
    visibility, which klt does not interpret."""
    if (options or {}).get("public") == "top":
        return "top"
    if any(_NARROWING_FLAG.fullmatch(entry) for entry in build_args):
        return "custom"
    return "all"
