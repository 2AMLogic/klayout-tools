"""Linux access control fixtures for file publication tests."""

import errno
import os
import struct
import sys

import pytest


def set_named_group_acl(path, gid, attribute="system.posix_acl_access"):
    """Install a Linux POSIX ACL with a read grant for a single named group."""
    if sys.platform != "linux":
        pytest.skip("requires Linux POSIX ACL xattrs")
    # Linux's POSIX ACL xattr format, version 2. The owning group has no grant
    # even though the ACL mask makes the group mode bits read as r--.
    undefined = 0xFFFFFFFF
    # A default ACL must also allow the owner to traverse new directories.
    owner = 7 if attribute == "system.posix_acl_default" else 6
    entries = [
        (0x01, owner, undefined),
        (0x04, 0, undefined),  # group::---
        (0x08, 4, gid),  # group:<gid>:r--
        (0x10, 4, undefined),  # mask::r--
        (0x20, 0, undefined),  # other::---
    ]
    acl = struct.pack("<I", 2) + b"".join(struct.pack("<HHI", *e) for e in entries)
    try:
        os.setxattr(path, attribute, acl)
    except OSError as exc:
        if exc.errno == errno.ENOTSUP:
            pytest.skip("the test filesystem does not support POSIX ACLs")
        raise
