"""Recognise an empty AWS CLI role credential cache entry (issue #12289).

The AWS CLI keeps assumed-role credentials in ``~/.aws/cli/cache/<sha1>.json``.
When that file is empty (a full disk can truncate it), every later command on
the same profile fails with nothing but the cache key -- ``aws: [ERROR]:
'<key>'``, or a transfer traceback ending ``KeyError: '<key>'`` -- and the CLI
does not replace the file by itself.
"""

from __future__ import annotations

import os
import re
import stat

#: The CLI's role cache, relative to the effective home. The diagnosis keeps the
#: ``~`` so that a user name never reaches a report.
_CACHE_DIR = "~/.aws/cli/cache"
#: A cache key is a SHA-1 hex digest, quoted as ``KeyError`` prints it.
_QUOTED_KEY = re.compile(r"'([0-9a-f]{40})'")


def empty_role_cache_diagnosis(stderr: str) -> str | None:
    """What to tell the user when ``stderr`` names a cache key whose file is
    empty, else ``None``. The file is only ``stat``-ed: never read or changed."""
    for key in _QUOTED_KEY.findall(stderr):
        path = f"{_CACHE_DIR}/{key}.json"
        try:
            entry = os.stat(os.path.expanduser(path))
        except OSError:
            continue
        if stat.S_ISREG(entry.st_mode) and entry.st_size == 0:
            return (
                f"the AWS CLI role cache file {path} is empty (a full disk can "
                "truncate it). Check free disk space, move the file aside "
                f"(`mv {path} {path}.empty`) and retry with the same AWS profile"
            )
    return None
