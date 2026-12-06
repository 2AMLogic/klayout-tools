"""The remedy for an item-9 klt pin that cannot be installed (issue #9158).

``klt signoff --attest`` compares an item-9 inventory's ``pins.tools.klt``
with the build producing the envelope (:mod:`.signoff_attest_pins`), and a
mismatch fails the ``tool_version`` check: exit ``3``, nothing written. That
failure alone leaves the reader to choose between two very different moves,
because a pin that merely differs from the running build may still be
*installable* -- install that build and attest under it -- while one no
index serves can only be bumped, with every envelope sharing it re-minted.
This module answers that question on the failing run and prints the second
path:

- :func:`pypi_has_release` -- is ``klayout-tools==<pinned>`` installable?
- :func:`inventories_sharing_pin` -- which git-tracked inventories of the
  repository pin the same version, and so share the re-mint.
- :func:`attach_pin_remedy` -- both, on the result, as the additive
  top-level ``pin_remedy`` object; :func:`pin_remedy_lines` renders it.

A courtesy, never a new way for an attestation to fail: the lookup has one
short timeout, and an index that does not answer reads as *unknown* --
today's output plus a line saying so; the scan skips whatever it cannot
read; and nothing here touches ``attestation.checks[]`` (hashed and
drift-compared), the exit code, or ``--output``. An installable pin leaves
the output exactly as it was.
"""

from __future__ import annotations

import http.client
import json
import os
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .env_provenance import find_repo_root
from .signoff_attest import _normalize_repo_path
from .signoff_attest_pins import _pin_leaf
from .signoff_base import SignoffError

#: How long the one PyPI lookup may take before it reads as "unknown".
LOOKUP_TIMEOUT_S = 5.0

#: How long ``git ls-files`` may take before the inventory scan reads as empty.
LS_FILES_TIMEOUT_S = 30.0

#: The one index consulted: no ``--index-url`` and no mirror (issue #9158).
PYPI_RELEASE_URL = "https://pypi.org/pypi/klayout-tools/{version}/json"

#: Literal in every printed re-mint command: klt does not know where an
#: inventory's committed envelope lives.
ENVELOPE_PLACEHOLDER = "<ENVELOPE>"


def pypi_has_release(pinned: str, timeout: float = LOOKUP_TIMEOUT_S) -> bool | None:
    """Whether PyPI serves ``klayout-tools==pinned``: ``True`` (it does),
    ``False`` (``404`` -- nothing by that version is installable from the
    index, the usual case for a ``+local`` or ``.devN+...`` build, which PyPI
    never hosts), or ``None`` when the index did not answer (timeout, no
    route, any other status). Never raises for an unreachable index: a pin
    check must not hang or fail CI over it."""
    url = PYPI_RELEASE_URL.format(version=urllib.parse.quote(pinned, safe=""))
    # The URL is the constant above with the pin percent-encoded into its
    # path, so nothing a pin contains can redirect the request elsewhere.
    request = urllib.request.Request(  # noqa: S310
        url,
        headers={"Accept": "application/json", "User-Agent": "klt signoff --attest"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            return True if response.status == 200 else None
    except urllib.error.HTTPError as exc:
        return False if exc.code == 404 else None
    except (OSError, http.client.HTTPException, ValueError):
        return None


def failed_pin(envelope: Any) -> dict[str, Any] | None:
    """The item-9 ``tool_version`` check of ``envelope`` that failed on a
    pinned version string -- so not the ``unverifiable`` pass of an unknown
    build, and not a pin that is not a string at all (an unresolved
    reference names no version to look up) -- else ``None``."""
    attestation = envelope.get("attestation") if isinstance(envelope, Mapping) else None
    checks = attestation.get("checks") if isinstance(attestation, Mapping) else None
    for check in checks if isinstance(checks, list) else []:
        if (
            isinstance(check, Mapping)
            and check.get("role") == "tool_version"
            and check.get("passed") is False
            and isinstance(check.get("value"), str)
            and check["value"]
        ):
            return dict(check)
    return None


def _tracked_json(root: str) -> list[str]:
    """The ``*.json`` paths the git index behind ``root`` tracks,
    ``root``-relative and POSIX; nothing when the index is unusable (git
    missing, not a checkout) -- the scan is a courtesy, never an error."""
    try:
        completed = subprocess.run(
            ["git", "-C", root, "ls-files", "-z", "--", "*.json"],
            capture_output=True,
            timeout=LS_FILES_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if completed.returncode != 0:
        return []
    return [
        path.decode("utf-8", "surrogateescape")
        for path in completed.stdout.split(b"\0")
        if path
    ]


def _pins_klt(root: str, path: str, pinned: str) -> bool:
    """Whether the JSON file at ``path`` has a top-level ``pins.tools.klt``
    equal to ``pinned``, literally or through a reference-form leaf that
    resolves to it (the resolution an attestation applies). Anything else --
    unreadable, not JSON, no ``pins`` mapping, an unusable reference -- is
    ``False``."""
    try:
        raw = Path(root, path).read_bytes()
    except OSError:
        return False
    # Nearly every tracked JSON file (an envelope, a lockfile) mentions
    # neither key, and is skipped without the parse.
    if b'"pins"' not in raw or b'"klt"' not in raw:
        return False
    try:
        document = json.loads(raw)
    except (OSError, ValueError, RecursionError):
        return False
    pins = document.get("pins") if isinstance(document, dict) else None
    tools = pins.get("tools") if isinstance(pins, dict) else None
    if not isinstance(tools, dict) or "klt" not in tools:
        return False
    try:
        value, _ = _pin_leaf(tools["klt"], "pins.tools.klt", root, _normalize_repo_path)
    except SignoffError:
        return False  # a ``from`` no inventory may name resolves to nothing
    return value == pinned


def inventories_sharing_pin(root: str | None, pinned: str, failing: str) -> list[str]:
    """The git-tracked ``*.json`` inventories under ``root`` that pin klt at
    ``pinned``, sorted, and always naming ``failing`` -- the inventory whose
    own check failed, whether or not git tracks it."""
    sharing = {failing}
    if root is not None:
        sharing.update(
            path for path in _tracked_json(root) if _pins_klt(root, path, pinned)
        )
    return sorted(sharing)


def remedy_command(inventory: str) -> str:
    """The one-line bump-and-re-mint for ``inventory`` (repo-relative), with
    the envelope left a literal placeholder."""
    return (
        f"klt signoff --attest 9 --inventory {inventory} "
        f"--update-tool-pin -o {ENVELOPE_PLACEHOLDER}"
    )


def attach_pin_remedy(result: dict[str, Any], args: Any, inventory: str | None) -> None:
    """Put ``pin_remedy`` on a failing ``--attest`` result whose item-9 klt
    pin check failed, and leave every other result alone.

    ``result`` is the generate-mode envelope, or the ``--check`` response
    whose re-attested envelope sits under ``fresh``; the object goes on
    ``result`` itself either way -- never inside ``attestation.checks[]``,
    which is hashed and drift-compared, and never into ``--output``, which a
    failing attestation does not write. ``--offline`` (``args.offline``)
    skips the lookup: the inventories and commands are still gathered, and
    the result says installability was not checked. An installable pin gets
    no object: its output is what it was before issue #9158."""
    envelope = result["fresh"] if isinstance(result.get("fresh"), Mapping) else result
    check = failed_pin(envelope)
    if check is None or inventory is None:
        return
    pinned = check["value"]
    offline = bool(getattr(args, "offline", False))
    installable = None
    if not offline:
        try:
            installable = pypi_has_release(pinned)
        except Exception:
            # ``pypi_has_release`` answers "unknown" for every transport
            # failure it recognises; one it does not recognise must not turn
            # a diagnostic into a failed or crashed attestation either.
            installable = None
        if installable:
            return
    inventories = []
    if offline or installable is False:
        root = find_repo_root(
            os.path.dirname(os.path.realpath(os.path.abspath(inventory)))
        )
        inventories = inventories_sharing_pin(root, pinned, envelope["source"])
    result["pin_remedy"] = {
        "tool": "klt",
        "pinned": pinned,
        "running": check["running"],
        "installable": installable,
        "checked": not offline,
        "inventories": inventories,
        "commands": [remedy_command(path) for path in inventories],
    }


def pin_remedy_lines(remedy: Mapping[str, Any] | None) -> list[str]:
    """``--format text`` for one ``pin_remedy``; nothing when there is none."""
    if not remedy:
        return []
    pin = f"pin {remedy['tool']} {remedy['pinned']}"
    if remedy["checked"] and remedy["installable"] is None:
        return [
            f"{pin}: installability unknown (the PyPI lookup failed or timed "
            "out); re-run with --offline to print the pin-bump re-mint path "
            "without the check"
        ]
    if remedy["installable"] is False:
        opening = (
            f"{pin} cannot be installed: PyPI serves no klayout-tools "
            f"{remedy['pinned']} release"
        )
        lead = "bump and re-mint each with the current fleet klt"
    else:
        opening = f"{pin}: installability was not checked (--offline)"
        lead = (
            "if it cannot be installed, bump and re-mint each with the "
            "current fleet klt"
        )
    return [
        opening,
        f"inventories sharing the pin ({len(remedy['inventories'])}):",
        *(f"  {path}" for path in remedy["inventories"]),
        f"{lead} (the bump pins the running version, {remedy['running']}):",
        *(f"  {command}" for command in remedy["commands"]),
    ]
