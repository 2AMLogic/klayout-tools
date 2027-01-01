"""``klt artifact test-store``: serve the loopback test store of
:mod:`klayout_tools.artifact_test_store` (issue #12467), the stand-in for the
fleet artifact store that a repo tests its ``klt artifact put|get|verify``
scripts against. Kept out of :mod:`.artifact_cmd`, which is near its per-file
size ceiling. See ``docs/cli/artifact.md`` (§ Testing against a test store).

The command reports the broker URL, then serves until it is interrupted. Its
one report is ``{schema_version: 1, status: "serving", test_store: true,
broker, dir, port, pid}``; under ``--format json`` it is printed on **one
line**, unlike every other ``klt`` report, because the process goes on
running: its reader takes a line and cannot wait for the end of the file.
``--format text`` prints the broker URL alone on the first line.

Exit codes:
    0 - interrupted (SIGINT or SIGTERM), at any time from the report on.
    1 - the directory cannot be made, or the port is out of range or cannot
        be bound (``test_store_failed``) -- ``output.ERROR_EXIT_CODE``.
(2 is reserved for argparse usage errors.)
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import signal
from collections.abc import Iterator
from typing import Any

from .. import artifact_objects as store
from .output import emit_error, emit_success


def run_test_store(args: argparse.Namespace) -> int:
    """``klt artifact test-store``: serve the loopback test store over
    ``--dir`` until interrupted (SIGINT or SIGTERM), having first reported
    the broker URL to give the commands under test."""
    # Imported here: no other `klt` run needs an HTTP server loaded.
    from ..artifact_test_store import StoreServer

    try:
        server = StoreServer(args.dir, args.port)
    except OSError as exc:
        return emit_error(
            "artifact test-store",
            f"cannot start the test store: {exc.strerror or exc}",
            args.format,
            code="test_store_failed",
        )
    payload = {
        "schema_version": 1,
        "status": "serving",
        "test_store": True,
        "broker": server.broker_url,
        "dir": server.directory,
        "port": server.port,
        "pid": os.getpid(),
    }

    def announce(report: dict[str, Any]) -> None:
        if args.format == "json":
            # One line, unlike every other report: the process goes on running,
            # so its reader takes a line and cannot wait for the end of the file.
            print(json.dumps(report))
        else:
            print(report["broker"])
            print(f"{store.TEST_STORE_NOTICE}; serving {report['dir']}")

    try:
        # The report is what tells a harness it may stop the store, so SIGTERM
        # is handled before it is printed.
        with _sigterm_interrupts():
            emit_success(payload, "text", announce)
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.close()
    return 0


@contextlib.contextmanager
def _sigterm_interrupts() -> Iterator[None]:
    """Within the block SIGTERM raises ``KeyboardInterrupt``, as Ctrl-C does, so
    a test harness that terminates the test store gets a clean exit ``0``. The
    handler that was there is put back. Off the main thread, where no handler
    can be set, the block runs as it is."""

    def stop(signum: int, frame: Any) -> None:
        raise KeyboardInterrupt

    try:
        previous = signal.signal(signal.SIGTERM, stop)
    except ValueError:
        yield
        return
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous or signal.SIG_DFL)
