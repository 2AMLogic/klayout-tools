"""FST input for ``klt sta``'s activity file (issue #12585).

Icarus under cocotb records its trace only as FST, so ``klt sta`` accepts that
file where it accepts a VCD. An FST is binary and its reader is the native
``klt-wave`` binary (:mod:`.wave`), which the base install does not carry:
``klt-wave vcd`` writes the trace as VCD text, with scopes, names, aliases and
``$dumpoff`` windows as the simulator's own VCD of that run has them, and
:func:`._sta_activity_vcd.read_vcd` reads the stream. Both formats therefore
share one implementation of the statistics, and the text is not written to disk.
"""

from __future__ import annotations

import dataclasses
import io
import signal
import tempfile
from typing import IO

from ._sta_activity_common import ActivityFileError, FileActivity
from ._sta_activity_vcd import read_vcd
from .wave import WaveError, fst_to_vcd_failure, start_fst_to_vcd

#: A finished FST starts with its header block: type 0, then that block's
#: fixed length as a big-endian 64-bit integer.
_HEADER_BLOCK = b"\x00" + (329).to_bytes(8, "big")
#: One gzip-wrapped as a whole (``vvp -fst-space``) starts with block type
#: 254 and two 64-bit lengths, then the gzip stream.
_WRAPPER_BLOCK, _GZIP_AT, _GZIP_MAGIC = b"\xfe", 17, b"\x1f\x8b"

#: The return code of a process that died writing to a closed pipe.
_BROKEN_PIPE = -getattr(signal, "SIGPIPE", 0)

#: How many leading bytes :func:`is_fst` looks at.
SNIFF_BYTES = _GZIP_AT + len(_GZIP_MAGIC)


def is_fst(head: bytes) -> bool:
    """Whether a file that starts with ``head`` is an FST trace."""
    if head.startswith(_HEADER_BLOCK):
        return True
    return head.startswith(_WRAPPER_BLOCK) and head[_GZIP_AT:SNIFF_BYTES] == _GZIP_MAGIC


def read_fst(trace: IO[bytes], scope: tuple[str, ...], clock: str) -> FileActivity:
    """Read the signals under ``scope`` of the FST file open as ``trace`` and
    positioned at its start; ``clock`` names the clock signal.

    Raises :class:`ActivityFileError` when there is no ``klt-wave`` binary
    able to read it, when the file is unfinished or corrupt, and for whatever
    :func:`read_vcd` rejects in a VCD.
    """
    rejected: ActivityFileError | None = None
    activity: FileActivity | None = None
    with tempfile.TemporaryFile() as errors:
        try:
            process = start_fst_to_vcd(trace, errors, "klt sta")
        except WaveError as exc:
            raise ActivityFileError(
                f"an FST file is read through the klt-wave binary: {exc}"
            ) from exc
        assert process.stdout is not None
        text = io.TextIOWrapper(process.stdout, encoding="utf-8", errors="replace")
        # Leaving the block closes the pipe, which stops a converter that
        # still has text to write, and then waits for it.
        with process, text as lines:
            try:
                activity = read_vcd(lines, scope, clock)
            except ActivityFileError as exc:
                rejected = exc
        # A converter the closed pipe stopped did not fail. Any other failure
        # cut the text short, so what the reader made of it is moot.
        stopped = rejected is not None and process.returncode == _BROKEN_PIPE
        if process.returncode != 0 and not stopped:
            errors.seek(0)
            detail = errors.read().decode("utf-8", errors="replace")
            raise ActivityFileError(fst_to_vcd_failure(process.returncode, detail))
    if rejected is not None:
        raise rejected
    assert activity is not None
    return dataclasses.replace(activity, format="fst")
