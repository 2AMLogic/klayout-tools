"""Point a standard stream whose reader has gone at the null device.

Whatever reads a ``klt`` process's stderr may close its end of the pipe
early -- ``klt pex ... 2>&1 | head -1``, a supervisor that stops reading.
Python ignores ``SIGPIPE``, so a later write raises ``BrokenPipeError``
instead of ending the process, and the bytes stay buffered: every later
flush fails too, including the interpreter's own at shutdown, which CPython
reports as exit ``120``. As the Python docs advise for ``SIGPIPE``, pointing
the descriptor at the null device lets that remainder flush harmlessly.

Two writers apply the remedy: the CLI's error envelope
(:mod:`klayout_tools.cli._error_envelope`, issue #10317) and the PEX measure
forwarder's progress (:mod:`klayout_tools.pex_measure_stderr`, issue #10124).
"""

from __future__ import annotations

import os
from typing import TextIO


def silence(stream: TextIO) -> None:
    """Point a stream whose reader has gone at the null device, as the Python
    docs advise for ``SIGPIPE``, so its buffered remainder flushes harmlessly.

    A stream without a descriptor (a test's capture, an in-memory sink) is
    left alone: it has no reader to lose."""
    try:
        fd = stream.fileno()
        devnull = os.open(os.devnull, os.O_WRONLY)
    except (OSError, ValueError):
        return
    try:
        os.dup2(devnull, fd)
        stream.flush()
    except (OSError, ValueError):
        pass
    finally:
        os.close(devnull)
