"""A fake fleet's ``status.json`` reads, as S3 answers them."""

from __future__ import annotations

from helpers.subprocess_fakes import fake_completed

_NO_STATUS = "An error occurred (NoSuchKey) when calling the GetObject operation"


def missing_until_launched(
    launched: set[str], argv: list[str], result: object
) -> object:
    """A job the fake fleet has never been asked to launch has no status."""
    if not " ".join(argv).endswith("/status.json -"):
        return result
    job_id = argv[-2].split("/")[-2]
    if job_id in launched:
        return result
    return fake_completed(returncode=1, stderr=_NO_STATUS)
