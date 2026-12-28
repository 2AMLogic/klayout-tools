"""The PDK-ambiguity warning :mod:`klayout_tools.pdk` hands to its callers,
and the install identity that decides whether there is anything to warn about.

Split out of :mod:`klayout_tools.pdk` (file-size ratchet, issue #5449) and
re-exported from it, so ``pdk.ambiguity_warning`` / ``pdk.AMBIGUITY_REMEDY``
keep working for every existing caller; ``pdk`` also builds its
``ambiguous_roots`` on :func:`install_identity` (issue #10161).

:func:`ambiguity_warning` is a pure formatter, like the rest of ``pdk``:
nothing here prints. A caller emits the returned string itself -- to stderr
for a CLI verb, or into its own diagnostics channel.
"""

from __future__ import annotations

import os
from typing import Any

from ._home_path import home_relative

#: The remedy sentence :func:`ambiguity_warning` appends by default (issue
#: #2564): pin the root with ``--pdk-root`` or a request's
#: ``models.pdk_root``, which disables the search entirely.
#:
#: A caller whose backend *refuses* both spellings passes its own ``remedy``
#: instead (issue #5449) rather than advising a fix that cannot be applied --
#: ``klt sim --backend batch`` is the one such caller today.
AMBIGUITY_REMEDY = (
    "Resolution is first-match-wins, so a pinned open_pdks build may not be "
    "the one this run read -- pin the root explicitly (--pdk-root, or a "
    "request's models.pdk_root) to disable the search and choose "
    "deliberately."
)


def install_identity(variant_dir: str) -> tuple[int, int] | str:
    """The key every spelling of one PDK install shares: its variant directory.

    ``(st_dev, st_ino)`` from ``os.stat``, symlinks followed, so every path to
    one directory is one install -- a store's ``<root>/<variant>`` link and its
    target (issue #10153), a bind mount, or a spelling that differs from
    another only in case on a case-insensitive filesystem, which
    ``os.path.realpath`` does not fold (issue #10161). Two directories with
    identical contents keep inodes of their own and stay two installs -- a
    copied tree, even one whose files are hard links to the other's. When
    ``os.stat`` raises ``OSError`` the realpath stands in: a ``str`` never
    equals a ``(st_dev, st_ino)``, so a directory that could not be identified
    is reported, never merged.
    """
    try:
        status = os.stat(variant_dir)
    except OSError:
        return os.path.realpath(variant_dir)
    return (status.st_dev, status.st_ino)


def ambiguity_warning(
    report: dict[str, Any], *, remedy: str | None = None
) -> str | None:
    """Render a one-line warning for a :func:`klayout_tools.pdk.find_pdk`
    report whose ``ambiguous_roots`` is non-empty, or ``None`` when the
    resolution was unambiguous (issue #2564).

    The message names the root actually read and every root skipped, because
    that is the only form of the information a caller can act on; the JSON
    reports carry the path-free ``resolved_via`` labels instead (see
    ``docs/json-contract.md``'s path-privacy rule for committed evidence).
    A root under the user's home directory is shown as ``~`` (issue #8975):
    stderr is committed beside a report too, ``~/.ciel`` is as actionable as
    the expanded path (and the form the ``resolved_via`` labels already use),
    and only the expanded one names the user. Roots elsewhere stay absolute.

    ``remedy`` replaces the trailing :data:`AMBIGUITY_REMEDY` sentence; the
    chosen/skipped-root half of the line is identical either way, so a
    backend-specific remedy cannot drift from the hazard it answers.
    """
    skipped = report.get("ambiguous_roots") or []
    if not skipped:
        return None
    others = ", ".join(
        f"{home_relative(entry['root'])} ({entry['resolved_via']})" for entry in skipped
    )
    return (
        f"klt: warning: {len(skipped) + 1} installs provide PDK variant "
        f"{report['variant']!r}; read {home_relative(report['root'])} "
        f"({report['resolved_via']}), skipped {others}. "
        + (AMBIGUITY_REMEDY if remedy is None else remedy)
    )
