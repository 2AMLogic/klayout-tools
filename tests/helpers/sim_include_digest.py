"""Shared pieces for the runner-resolved include digest tests (issue #10544)."""

from __future__ import annotations

import hashlib

import pytest

_SHA_A = "a" * 64
_SHA_B = "b" * 64
_TARGET = "$PDK_ROOT/variant/models/design.spice"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _target(target=_TARGET, reason="env_var", **extra):
    """One closure entry for a directive left to the executing host."""
    return {"target": target, "sha256": None, "unhashed_reason": reason, **extra}


@pytest.fixture
def pdk(tmp_path, monkeypatch):
    """A PDK root on this host holding the include `_TARGET` names, exported
    as `$PDK_ROOT`. Returns `(root, the included file)`."""
    root = tmp_path / "pdk"
    design = root / "variant" / "models" / "design.spice"
    design.parent.mkdir(parents=True)
    design.write_bytes(b"* this host's copy\n.model d d\n")
    monkeypatch.setenv("PDK_ROOT", str(root))
    return root, design


def _include_body(tmp_path, target=_TARGET):
    body = f".include {target}\n.param vdd=1.0\nVdd vdd 0 DC {{vdd}}\nR1 vdd out 1k\n"
    (tmp_path / "body.spice").write_text(body)
    return _sha(body.encode())
