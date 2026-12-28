"""A launch of ``openroad`` that never happens on the host (issues #4440, #11679).

``_launch_failure_hint`` names the cause when ``Popen`` itself fails -- the
binary absent from ``PATH``, or not executable -- and ``check_script_argument``
refuses, before ``Popen`` is reached, a script path OpenROAD would misread.
Both share the remedy for a host that runs OpenROAD on the batch fleet
instead of locally (``$KLT_SIM_BACKEND``), with ``_openroad_engine``'s
container-runtime hints.

Split out of ``_openroad_engine.py`` for its file-size ceiling (issue #2766)
-- the ``_openroad_mount_hint.py`` precedent (issue #5753) -- importing
nothing from that module, which re-imports what it needs by name, so
``_openroad_engine._launch_failure_hint`` keeps resolving.
"""

from __future__ import annotations

import os

from ._tcl import tcl_metacharacters

#: ``klayout_tools.sim.BACKEND_ENV``, duplicated to avoid importing ``sim``.
_BATCH_BACKEND_ENV = "KLT_SIM_BACKEND"

_BATCH_REMEDY = (
    "submit with '--backend batch' (one pdk.rebuild_corners unit per job, "
    "see place_and_route_batch) instead of fixing local Docker"
)


def _install_or_batch_remedy(batch_host: bool, *, pull: bool = False) -> str:
    if batch_host:
        return (
            "this host runs OpenROAD on the batch fleet, not locally; " + _BATCH_REMEDY
        )
    if pull:
        return (
            "pull the image or rebuild it with "
            "scripts/install-openroad-docker.sh, then retry"
        )
    return (
        "install the container runtime (scripts/install-openroad-docker.sh), then retry"
    )


def _launch_failure_hint(exc: OSError) -> str:
    """A named cause for ``openroad`` failing to launch at all (issue #4440):
    binary absent from ``PATH`` versus another launch error. A
    :class:`ScriptArgumentError` adds none: its own message already names
    the remedy."""
    batch_host = os.environ.get(_BATCH_BACKEND_ENV) == "batch"
    if isinstance(exc, FileNotFoundError):
        cause = "the 'openroad' binary is not on PATH"
    elif isinstance(exc, PermissionError):
        cause = "the 'openroad' binary is not executable by this user"
    else:
        return ""
    return f" -- {cause}; {_install_or_batch_remedy(batch_host)}"


class ScriptArgumentError(OSError):
    """A script path OpenROAD would misread; ``str()`` is the diagnosis."""


def check_script_argument(script_path: str) -> None:
    """Raise :class:`ScriptArgumentError` when ``script_path`` holds a Tcl
    metacharacter (issue #11679).

    OpenROAD does not open its script argument as a file: it splices the
    string into Tcl source (``sta::include_file <script> ...``), so the
    parser acts on each metacharacter the path holds -- a space splits the
    argument (``wrong # args: should be "sta::include_file filename echo
    verbose"``), ``;`` ends the command, ``$`` and ``[`` open a
    substitution -- and the engine fails before any script command runs.
    Paths *inside* the script are safe: their generators quote them with
    ``tcl_literal``. An ``OSError`` lets ``run_openroad`` report this through
    its launch-failure path: a retained ``launch_failed`` record and the
    caller's own error class."""
    metacharacters = tcl_metacharacters(script_path)
    if metacharacters:
        listed = ", ".join(repr(char) for char in metacharacters)
        raise ScriptArgumentError(
            f"the script path '{script_path}' contains {listed}, which "
            "OpenROAD re-evaluates as Tcl in its script argument; keep the "
            "run's files in a directory whose path has no whitespace or Tcl "
            "metacharacters (klt sta: --work-dir DIR; synthesize and "
            "place-and-route: request outputs.dir, as an absolute path when "
            "the request's own directory holds them)"
        )
