"""The files ``klt sim`` copies into a deck unit's directory, and the
opt-in removal of its staged include closure (issue #11730).

:func:`copy_unit_files` is the "before": :func:`sim_decks.run_deck_unit`
calls it to place the deck, the declared ``inputs[]`` and the staged
``.include``/``.inc``, ``.lib <file> <section>`` and ``pre_osdi`` closure
into a freshly recreated ``<outdir>/<id>/``. Without
``options.prune_staged_includes`` those copies stay there as the run left
them -- documented behaviour, unchanged.

With the option set, :func:`prune_staged_includes` is the "after": once the
engine is gone, the closure copies (exactly the names the report's
``include_sha256`` lists) are removed from the unit directory, on every
status alike, while the deck, ``inputs[]``, both streams, ``unit.json`` and
every declared output stay. ``N`` units sharing one model library then
leave no library copy behind, which a team that must remove third-party
libraries when a job ends needs.

klt copies rather than links, with or without the option:
:func:`sim_deck_expand.prepare_run_deck` rewrites a staged include in
place when its text names a ``$VAR`` file, and a deck's ``.control`` block
can write into its unit directory, so a hard link or symlink to the
caller's file could modify that source (``sim_batch_contract_spec`` forbids
hard links in staged trees for the same reason).

The option is validated by :func:`option` and, on every off-host submit,
refused by :func:`refuse` before anything is uploaded or launched:
``remote`` and ``batch`` runs bring each unit's staged closure back into
the caller's ``outdir`` unchanged, so honoring it only where the engine ran
would silently ignore it on the caller's side. It is never shipped to a
worker (:data:`sim_decks_staging.WORKER_OPTION_KEYS`).

Split out of :mod:`sim_decks` by the per-file size ratchet (issue #2766).
Functions here raise the shared ``sim_errors.SimError``.
"""

from __future__ import annotations

import os
import shutil
from typing import Any

from .sim_errors import SimError

#: ``request.options`` key that opts a deck list into the prune.
OPTION = "prune_staged_includes"


def copy_unit_files(unit: dict[str, Any], *, unit_dir: str, staging_root: str) -> None:
    """Copy the unit's deck, declared inputs, and staged include closure
    from the staging root into ``unit_dir`` at their declared destinations.
    ``shutil.copyfile`` copies content only -- the bytes the engine reads
    are the bytes that were submitted -- and never links, so nothing the
    engine or the prune does inside ``unit_dir`` reaches a source file."""
    refs = (unit["deck"], *unit["inputs"], *unit["includes"])
    for ref in refs:
        source = ref["staged"]
        if not os.path.isabs(source):
            source = os.path.join(staging_root, source)
        dest = os.path.join(unit_dir, ref["name"])
        parent = os.path.dirname(dest)
        if parent:
            os.makedirs(parent, exist_ok=True)
        shutil.copyfile(source, dest)


def option(options: dict[str, Any]) -> bool:
    """``options.prune_staged_includes``: ``False`` when unset, a boolean
    otherwise -- anything else is refused by name, so a string ``"false"``
    never prunes and an explicit ``null`` is not read as "unset" (the rule
    ``options.require_pdk_match`` and ``options.capture_only`` apply)."""
    value = options.get(OPTION, False)
    if not isinstance(value, bool):
        raise SimError(f"options.{OPTION} must be a boolean")
    return value


def refuse(options: dict[str, Any], *, allow_worker_form: bool) -> None:
    """Refuse the option on every off-host submit, which is what
    ``allow_worker_form=False`` names: a ``remote``/``batch`` run brings
    each unit's staged closure back into ``outdir`` unchanged, so there the
    option would have no effect. Validates the value first, so a malformed
    one is reported as such on every backend."""
    if option(options) and not allow_worker_form:
        raise SimError(
            f"options.{OPTION} is supported on the 'local' and 'local-parallel' "
            "backends only -- a 'remote' or 'batch' run brings each unit's "
            "staged include closure back into outdir unchanged, so the option "
            "would have no effect; remove it or run locally"
        )


def prune_staged_includes(
    unit: dict[str, Any], *, unit_dir: str, diagnostics: list[dict[str, str]]
) -> None:
    """Remove the unit's staged include closure from ``unit_dir`` once the
    engine is gone: the copies :func:`copy_unit_files` made of every
    ``includes[]`` file -- the ``.include``/``.lib`` targets and the
    ``pre_osdi`` file, exactly the names the report's ``include_sha256``
    lists. The deck, the declared ``inputs[]``, both streams, ``unit.json``
    and every declared output stay, and nothing outside ``unit_dir`` is
    touched: the copies are plain copies, never links, so the caller's
    sources are not at risk. A parent directory left empty goes too, up to
    but never ``unit_dir`` itself.

    Best effort, called after the unit's status and outputs are settled and
    before its record is written (so the completion record and the report
    carry the same diagnostics): a file the engine already removed counts
    as gone, and one that cannot be removed -- a directory now, or a
    filesystem refusal -- is named on a ``warning`` diagnostic, never a
    status change. The resume key hashed the copies before launch and the
    record verifies outputs and streams only, so a pruned unit still skips
    under ``--resume``."""
    retained: list[str] = []
    for ref in unit["includes"]:
        path = os.path.join(unit_dir, ref["name"])
        try:
            os.remove(path)
        except FileNotFoundError:
            continue
        except OSError:
            retained.append(ref["name"])
            continue
        parent = os.path.dirname(path)
        while parent.startswith(unit_dir + os.sep):
            try:
                os.rmdir(parent)
            except OSError:
                break
            parent = os.path.dirname(parent)
    if retained:
        diagnostics.append(
            {
                "severity": "warning",
                "code": "staged_include_prune_failed",
                "message": "could not remove staged include(s) from the "
                f"unit directory: {', '.join(retained)}",
            }
        )
