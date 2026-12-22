"""Launch a deck engine with the runner's lifetime on Linux."""

from __future__ import annotations

import os
import subprocess
import sys
from typing import BinaryIO

# Run in a fresh interpreter before exec, since preexec_fn is unsafe in the
# runner's thread pool. The parent's launch-error pipe closes at exec, just as
# Popen's own does, so even a missing shebang interpreter remains a spawn error.
_EXEC_WITH_PARENT_DEATH = """
import ctypes
import os
import signal
import sys

parent, error_fd = map(int, sys.argv[1:3])
argv = sys.argv[3:]
os.set_inheritable(error_fd, False)
try:
    libc = ctypes.CDLL(None, use_errno=True)
    PR_SET_PDEATHSIG = 1
    if libc.prctl(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0) != 0:
        errno = ctypes.get_errno()
        raise OSError(errno, os.strerror(errno))
    # The runner may have died between Popen and prctl.
    if os.getppid() != parent:
        os._exit(1)
    # Restore the signals Popen would reset before exec (Python ignores them).
    for name in ('SIGPIPE', 'SIGXFZ', 'SIGXFSZ'):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), signal.SIG_DFL)
    os.execvpe(argv[0], argv, os.environ)
except OSError as exc:
    os.write(error_fd, str(exc.errno).encode('ascii'))
    os._exit(127)
"""


def spawn_engine_process(
    argv: list[str], *, cwd: str, stdout: BinaryIO, stderr: BinaryIO
) -> subprocess.Popen:
    """Start the engine with file-backed streams and normal Popen semantics.

    The Linux kernel kills the engine even if its runner dies without
    unwinding (including a runner-only SIGKILL). Exec keeps the same PID;
    no watcher or extra ongoing process is needed. Elsewhere the caller's
    wait/kill/reap path handles normal exits, timeouts and exceptions.
    """
    if sys.platform != "linux":
        return subprocess.Popen(argv, cwd=cwd, stdout=stdout, stderr=stderr)
    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd, "rb") as launch_error:
        try:
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-I",
                    "-S",
                    "-c",
                    _EXEC_WITH_PARENT_DEATH,
                    str(os.getpid()),
                    str(write_fd),
                    *argv,
                ],
                cwd=cwd,
                stdout=stdout,
                stderr=stderr,
                pass_fds=(write_fd,),
            )
        finally:
            os.close(write_fd)
        try:
            error = launch_error.read()
        except BaseException:
            process.kill()
            process.wait()
            raise
        if error:
            process.wait()
            errno = int(error)
            raise OSError(errno, os.strerror(errno), argv[0])
        return process
