"""Include/``.lib`` closure references for ``klt sim``'s deck-list transport.

The reference-level half of :mod:`sim_decks`' closure handling: reading one
closure file, deciding what one ``.include``/``.lib`` target means for the
preservation contract, and finding which destinations a ``.lib`` reference
reaches. :mod:`sim_decks` owns the scan that stages, counts and refuses; this
module imports nothing from it.
"""

from __future__ import annotations

import os

from . import sim_deck_expand, sim_staging
from .sim_errors import SimError


def _library_destinations(
    deck_path: str, deck_name: str, *, roots: tuple[str, ...], where: str
) -> set[str]:
    """The unit-relative destinations that a ``.lib <file> <section>``
    reference reaches anywhere in the deck's closure.

    Every file is read as a library on this walk, so a commented section
    header cannot stop it before the reference that justifies it. Nothing
    is staged, counted or refused here, and the walk stops at the staging
    caps: the scan that calls this does all three over, and reads as a
    library every destination this returns."""
    destinations: set[str] = set()
    scheduled = {deck_name}
    queue = [(deck_path, deck_name)]
    total_bytes = 0
    while queue:
        path, dest = queue.pop(0)
        try:
            raw = _read_closure_file(path, where=where)
        except SimError:
            continue
        total_bytes += len(raw)
        if (
            total_bytes > sim_staging.MAX_STAGED_BYTES
            or len(scheduled) > sim_staging.MAX_STAGED_INCLUDES
        ):
            break
        lines = raw.decode("utf-8", errors="replace").splitlines()
        for index, line in enumerate(lines, start=1):
            try:
                found = sim_deck_expand.closure_directive_target(
                    line, where=where, library=True, lines=lines, index=index
                )
                if found is None or found[0] == "`pre_osdi`":
                    continue
                staged, _ = _classify_include_target(
                    found[1],
                    origin_path=path,
                    origin_dest=dest,
                    roots=roots,
                    where=where,
                    directive=found[0],
                )
            except SimError:
                continue
            if staged is None:
                continue
            resolved, rel_dest = staged
            if found[0] == "`.lib`":
                destinations.add(rel_dest)
            if rel_dest not in scheduled:
                scheduled.add(rel_dest)
                queue.append((resolved, rel_dest))
    return destinations


def _read_closure_file(path: str, *, where: str) -> bytes:
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except OSError as exc:
        raise SimError(f"{where}: cannot read include target: {exc}") from exc


def _classify_include_target(
    target: str,
    *,
    origin_path: str,
    origin_dest: str,
    roots: tuple[str, ...],
    where: str,
    directive: str = "`.include`",
) -> tuple[tuple[str, str] | None, str | None]:
    """Decide what one ``.include`` target means for the preservation
    contract: ``("staged", (resolved_path, unit_relative_destination)),
    None`` for a target this host stages at its declared relative path, or
    ``(None, target)`` for one the *executing host* resolves (``$VAR`` or
    PDK-rooted). Anything that would need the deck rewritten -- an absolute
    local path, a ``..``-climbing relative, a file that resolves nowhere --
    raises ``SimError`` naming the directive site."""
    if not target or "$" in target:
        return None, target
    expanded = os.path.expanduser(target)
    if os.path.isabs(expanded):
        resolved = os.path.abspath(expanded)
        if any(sim_staging._is_under(resolved, root) for root in roots):
            return None, target
        raise SimError(
            f"{where}: absolute {directive} target {target!r} cannot be "
            "staged without modifying the deck -- reference the file by a "
            "path relative to the deck, or, for a file in the runner's PDK, "
            "write it as `$PDK_ROOT/<relative path>` (the executing host "
            "expands it; the deck bytes are shipped unchanged)"
        )
    resolved = os.path.normpath(
        os.path.join(os.path.dirname(os.path.abspath(origin_path)), expanded)
    )
    if any(sim_staging._is_under(resolved, root) for root in roots):
        return None, target
    rel_dest = os.path.normpath(os.path.join(os.path.dirname(origin_dest), target))
    if rel_dest.startswith(".."):
        raise SimError(
            f"{where}: {directive} target {target!r} climbs above the deck's "
            "directory and cannot be staged without modifying the deck -- "
            "reference the file by a path relative to the deck's own "
            "directory"
        )
    if not os.path.isfile(resolved):
        raise SimError(
            f"{where}: {directive} target {target!r} does not resolve to a "
            f"readable file on this host (looked for '{resolved}'). A "
            "deck-list request ships the deck byte-for-byte, so every "
            "stageable include must exist here -- fix the path, inline the "
            "file, or, if the target is meant to be resolved by the "
            "executing host, name it under the PDK root or through an "
            "environment variable (e.g. `$PDK_ROOT/...`)"
        )
    return (resolved, rel_dest), None
