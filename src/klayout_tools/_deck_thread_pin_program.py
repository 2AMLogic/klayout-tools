"""Pin a batch deck list's ngspice units to one thread on a runner that does
not do it itself (issue #11748).

Standard library only: :mod:`klayout_tools.sim_decks_thread_pin` embeds this
file's source in the job command, where the instance's ``python3`` runs it
ahead of the simulation when the runner predates the implicit pin, and imports
the same rules for its check before launch.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Callable, Sequence
from contextlib import suppress
from typing import Any

PIN_LINE = "set num_threads=1"
#: Every unit already pins itself in a ``.spiceinit`` it stages: nothing to do.
SELF_PINNED = "self_pinned"
#: Why the pin cannot be forwarded.
STAGED_INIT = "staged_spiceinit"
NO_INIT_SUPPORT = "runner_lacks_ngspice_init"
#: An init line's words as ngspice splits them: a quoted string is one word.
_WORD = re.compile(r""""[^"]*"?|'[^']*'?|[;()=]|[^\s;()="']+""")


def sets_num_threads(lines: Sequence[str]) -> bool:
    """Whether an init line assigns ``num_threads``. ``;`` ends a command; a
    mention on the right of ``=``, in a list or in a quoted value, such as
    ``set old=$num_threads``, only reads or names it."""
    for line in lines:
        if line.lstrip().startswith("*"):
            continue
        command, depth, previous = "", 0, ";"
        for word in _WORD.findall(line):
            if previous == ";":
                command, depth = word.lower(), 0
            elif word in ("(", ")"):
                depth += 1 if word == "(" else -1
            elif command == "set" and depth == 0 and previous != "=":
                if word.strip("\"'").lower() == "num_threads":
                    return True
            previous = word
    return False


def forward_gap(
    units: Sequence[dict[str, Any]],
    read: Callable[[dict[str, Any]], str],
    applies_init: bool,
) -> str | None:
    """``None`` when the pin can be forwarded to ``units`` as an
    ``options.ngspice_init`` line, else why not. ``read`` returns the text of
    a unit's file reference; ``applies_init`` is false for a runner that drops
    the option on a deck list.

    A unit that stages its own ``.spiceinit`` cannot be given the option (the
    runner refuses the pair), and its file is submitted evidence, never
    edited."""
    own = [
        next(
            (
                ref
                for ref in (unit["deck"], *unit["inputs"], *unit["includes"])
                if ref["name"] == ".spiceinit"
            ),
            None,
        )
        for unit in units
    ]
    if any(own):
        pinned = all(ref and sets_num_threads(read(ref).splitlines()) for ref in own)
        return SELF_PINNED if pinned else STAGED_INIT
    return None if applies_init else NO_INIT_SUPPORT


def _stderr_line(line: str) -> None:
    """Preserve the job outcome if the diagnostic cannot reach stderr."""
    try:
        print(line, file=sys.stderr, flush=True)
    except (OSError, ValueError):
        # Drain any buffered remainder to the null device at interpreter exit.
        with suppress(AttributeError, OSError, ValueError):
            with open(os.devnull, "wb") as devnull:
                os.dup2(devnull.fileno(), sys.stderr.fileno())


def _write(path: str, document: Any) -> None:
    """Replace ``path`` whole: a failed step leaves the request as it was."""
    with open(path + ".tmp", "w", encoding="utf-8") as handle:
        json.dump(document, handle)
    os.replace(path + ".tmp", path)


def main(argv: Sequence[str]) -> int:
    """Forward the pin into the job's request document, or record why not.
    Under ``enforce`` a job that would run unpinned writes a klt error
    envelope and returns ``reject_exit``; the outcome goes to ``marker`` for
    the submitting client either way."""
    mode, release, supports_init, request_path, marker, report, code, reject_exit = argv
    with open(request_path, encoding="utf-8") as handle:
        request = json.load(handle)

    def read(ref: dict[str, Any]) -> str:
        path = os.path.join(os.path.dirname(request_path), ref["staged"])
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read()

    gap = forward_gap(request["decks"], read, supports_init == "1")
    if gap == SELF_PINNED:
        return 0
    status = "forwarded"
    if gap is None:
        options = request.setdefault("options", {})
        options["ngspice_init"] = [PIN_LINE, *(options.get("ngspice_init") or [])]
        _write(request_path, request)
    else:
        status = "refused" if mode == "enforce" else "unpinned"
        message = (
            f"the fleet runner (klt {release or '<unknown>'}) does not pin ngspice "
            f"threads on a deck list and the pin cannot be forwarded ({gap})"
        )
        if status == "refused":
            message += " -- the request was not run"
            _write(
                report,
                {
                    "schema_version": 1,
                    "error": {"command": "sim", "code": code, "message": message},
                },
            )
        _stderr_line(message)
    _write(marker, {"status": status, "reason": gap})
    return int(reject_exit) if status == "refused" else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
