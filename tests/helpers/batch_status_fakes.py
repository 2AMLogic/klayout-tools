"""A fake fleet's ``status.json`` reads, as S3 answers them."""

from __future__ import annotations

import json
from collections.abc import Callable

from helpers.subprocess_fakes import fake_completed

_NO_STATUS = "An error occurred (NoSuchKey) when calling the GetObject operation"

# Spelled out here: the modules that build inventories import this one.
NO_INSTANCES = json.dumps(
    {
        "observed_at": "2026-01-01T00:00:00Z",
        "instances": [],
        "instance_count": 0,
        "instance_cap": 10,
        "vcpus_in_use": 0,
        "vcpu_budget": 96,
    }
)

Transport = Callable[[list[str], float], object]


def missing_status() -> object:
    """A read of a ``status.json`` that no runner has published."""
    return fake_completed(returncode=1, stderr=_NO_STATUS)


def missing_until_launched(transport: Transport) -> Transport:
    """``transport``, with no status for a job it was never asked to launch and
    a fleet inventory that lists no instance.

    The wrapper keeps its own launch history, so clearing a fake runner's
    ``calls`` to inspect a later operation does not forget a launched job.
    """
    launched: set[str] = set()

    def _run(argv: list[str], timeout_s: float) -> object:
        if argv[1:3] == ["launch", "--job"] and "--apply" in argv:
            launched.add(argv[3])
        result = transport(argv, timeout_s)
        if argv[1:3] == ["status", "--json"]:
            return fake_completed(NO_INSTANCES)
        if not " ".join(argv).endswith("/status.json -"):
            return result
        if argv[-2].split("/")[-2] in launched:
            return result
        return missing_status()

    return _run
