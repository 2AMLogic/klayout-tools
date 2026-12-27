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
import shlex
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from .env_provenance import repo_root_for
from .signoff_attest import _normalize_repo_path, _read_inventory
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


def _inventory_pin(root: str, path: Path) -> tuple[Any, dict[str, Any] | None]:
    """Read a candidate with the attestation reader and resolve its klt pin."""
    try:
        document, _ = _read_inventory(str(path))
        pins = document.get("pins")
        tools = pins.get("tools") if isinstance(pins, dict) else None
        if isinstance(tools, dict):
            return _pin_leaf(
                tools.get("klt"), "pins.tools.klt", root, _normalize_repo_path
            )
    except (SignoffError, RecursionError):
        pass  # Unreadable inventory or unusable reference.
    return None, None


def inventories_sharing_pin(
    root: str | None, scan_root: str | None, pinned: str, envelope: Mapping[str, Any]
) -> dict[str, dict[str, Any] | None]:
    """Map checkout-relative inventory paths to their owners (None for literals)."""
    failing = envelope["source"]
    tools = next(
        check
        for check in envelope["attestation"]["checks"]
        if check.get("role") == "tools"
    )
    sharing = {failing: tools.get("resolved_from", {}).get("klt")}
    if root is not None:
        scope = Path(scan_root or root).resolve()
        for name in _tracked_json(root):
            path = Path(root, name)
            if name != failing and path.is_relative_to(scope):
                value, owner = _inventory_pin(root, path)
                if value == pinned:
                    sharing[name] = owner
    return dict(sorted(sharing.items()))


def remedy_command(inventory: str, *, update_pin: bool) -> str:
    """A shell command to re-mint from the checkout root after any owner edit."""
    path = f"./{inventory}" if inventory.startswith("-") else inventory
    bump = " --update-tool-pin" if update_pin else ""
    return (
        f"klt signoff --attest 9 --inventory {shlex.quote(path)}{bump} "
        f"-o {ENVELOPE_PLACEHOLDER}"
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
    inventories = {}
    if offline or installable is False:
        inventories = inventories_sharing_pin(
            repo_root_for(inventory), args.repo_root, pinned, envelope
        )
    owners = {path: owner for path, owner in inventories.items() if owner is not None}
    result["pin_remedy"] = {
        "tool": "klt",
        "pinned": pinned,
        "running": check["running"],
        "installable": installable,
        "checked": not offline,
        "inventories": list(inventories),
        **({"pin_owners": owners} if owners else {}),
        "commands": [
            remedy_command(path, update_pin=path not in owners) for path in inventories
        ],
    }


def pin_remedy_lines(
    remedy: Mapping[str, Any] | None, show: Callable[[str], str] = str
) -> list[str]:
    """``--format text`` for one ``pin_remedy``; nothing when there is none.

    ``show`` fits each inventory path for the terminal. Both text renders --
    ``--check`` (issue #10263) and the generate-mode report (issue #10365) --
    pass one that escapes control characters, because the inventories are
    git-tracked names a contributor's PR can choose. A path that ``show``
    changes holds a control character: display it with ``repr`` to
    distinguish it from a literal escape sequence, and direct readers to JSON
    for the exact commands. The other commands use POSIX quoting."""
    if not remedy:
        return []

    def shown(path: str) -> str:
        return repr(path) if show(path) != path else path

    owners = remedy.get("pin_owners", {})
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
    inventory_lines = []
    commands = []
    for path in remedy["inventories"]:
        if show(path) != path:
            inventory_lines.append(
                f"  {path!r} contains a control character. "
                "See pin_remedy.commands in --format json."
            )
        else:
            inventory_lines.append(f"  {path}")
            commands.append(f"  {remedy_command(path, update_pin=path not in owners)}")

    lines = [
        opening,
        f"inventories sharing the pin ({len(remedy['inventories'])}):",
        *inventory_lines,
        f"{lead} (the bump pins the running version, {remedy['running']}):",
        *(
            f"  Before re-minting {shown(path)}, set {owner['key']} in "
            f"{shown(owner['from'])} to {remedy['running']}."
            for path, owner in owners.items()
        ),
    ]
    if commands:
        lines.extend(["Run from the inventory's checkout root:", *commands])
    return lines
