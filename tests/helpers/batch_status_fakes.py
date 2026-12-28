"""A fake fleet's ``status.json`` reads, as S3 answers them."""

from __future__ import annotations

from helpers.subprocess_fakes import fake_completed

_NO_STATUS = "An error occurred (NoSuchKey) when calling the GetObject operation"


def missing_until_launched(runner, argv: list[str], result: object) -> object:
    """``result``, except that a job ``runner`` has not been asked to launch has
    no ``status.json`` to read."""
    if not " ".join(argv).endswith("/status.json -"):
        return result
    job_id = argv[-2].split("/")[-2]
    if any(job_id in call for call in runner.argvs_matching("launch", "--apply")):
        return result
    return fake_completed(returncode=1, stderr=_NO_STATUS)
