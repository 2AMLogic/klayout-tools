"""Identities of the output-directory locks this thread holds (#12049).

A submitter heartbeat records them, so that a later run on the same host that
now holds one of the same locks knows the earlier run has ended. Kept beside
:mod:`~klayout_tools.output_lock`, which is at the file-size limit.
"""

from __future__ import annotations

import os

from . import output_lock

BOOT_ID_PATH = "/proc/sys/kernel/random/boot_id"


def held_lock_identities() -> list[str]:
    """One ``<boot id>:<device>:<inode>`` per lock this thread holds, naming the
    kernel and the lock file that was flocked. A run holds its locks until it
    ends. Empty where that cannot be told: no boot id, or ownership handed down
    by a parent process."""
    try:
        with open(BOOT_ID_PATH, encoding="ascii") as handle:
            boot = handle.read().strip()
    except OSError:
        return []
    if not boot or os.environ.get(output_lock.INHERIT_ENV):
        return []
    identities = []
    for root, _alias in output_lock._held_roots():
        try:
            path = output_lock._lock_file_for(output_lock._registry_dir(), root)
            status = os.stat(path)
        except OSError:
            continue
        identities.append(f"{boot}:{status.st_dev}:{status.st_ino}")
    return identities
