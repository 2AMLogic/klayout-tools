"""A fake fleet's ``status.json`` reads, as S3 answers them."""

from __future__ import annotations

from collections.abc import Callable

from helpers.subprocess_fakes import fake_completed

_NO_STATUS = "An error occurred (NoSuchKey) when calling the GetObject operation"

Transport = Callable[[list[str], float], object]


def missing_until_launched(transport: Transport) -> Transport:
    """``transport``, with no status for a job it was never asked to launch.

    The wrapper keeps its own launch history, so clearing a fake runner's
    ``calls`` to inspect a later operation does not forget a launched job.
    """
    launched: set[str] = set()

    def _run(argv: list[str], timeout_s: float) -> object:
        if argv[1:3] == ["launch", "--job"] and "--apply" in argv:
            launched.add(argv[3])
        result = transport(argv, timeout_s)
        if not " ".join(argv).endswith("/status.json -"):
            return result
        if argv[-2].split("/")[-2] in launched:
            return result
        return fake_completed(returncode=1, stderr=_NO_STATUS)

    return _run
