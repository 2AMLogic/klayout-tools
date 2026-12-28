"""A fake ``aws`` on ``PATH`` for the tests that run a real ``klt sim`` process."""

from __future__ import annotations

from pathlib import Path

#: Keeps each uploaded ``job.json``, and serves and probes it as S3 does.
SCRIPT = """#!/usr/bin/env bash
case "$*" in
    *status.json*) echo "NoSuchKey" >&2; exit 1 ;;
    *head-object*/job.json)
        key="${*##* }"
        key="${key%/job.json}"
        [ -f "$FAKE_DIR/job.${key##*/}" ] && exit 0
        echo "An error occurred (404) when calling the HeadObject operation" >&2
        exit 254 ;;
esac
while [ $# -gt 0 ]; do
    if [ "$1" = cp ]; then
        case "$2 $3" in
            s3://*"/job.json -")
                uri="${2%/job.json}"
                cat "$FAKE_DIR/job.${uri##*/}" ;;
            *" s3://"*/job.json)
                uri="${3%/job.json}"
                cp "$2" "$FAKE_DIR/job.${uri##*/}"
                echo "${uri##*/}" >> "$FAKE_DIR/uploads" ;;
        esac
        exit
    fi
    shift
done
exit 0
"""


def uploaded_jobs(root: Path) -> list[str]:
    """The job of every ``job.json`` upload, in order."""
    log = root / "uploads"
    return log.read_text().split() if log.exists() else []
