"""Shared fixtures and project inputs for candidate attestation tests."""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.signoff_attest import (
    build_attestation,
    render_envelope,
)

_PINS = {
    "pdk": {"name": "sky130A", "revision": "0fe599b2afb6708d281543108caf8310912f54af"},
    "tools": {"ngspice": "42"},
}

#: The audit: record what it was handed, keep a copy, then judge the candidate
#: against the tree and the project's staged record.
_AUDIT = """\
import hashlib, json, os, sys
with open("trace.txt", "a") as handle:
    path = os.environ.get("KLT_ATTEST_CANDIDATE")
    handed = path or "<unset>"
    exists = bool(path) and os.path.exists(path)
    handle.write("audit %s exists=%s\\n" % (handed, exists))
if path is None:
    sys.exit(3)
candidate = open(path, "rb").read()
os.makedirs("saw", exist_ok=True)
with open("saw/candidate.json", "wb") as handle:
    handle.write(candidate)
envelope = json.loads(candidate)
checks = envelope["attestation"]["checks"]
recorded = {c["path"]: c["content_hash"] for c in checks if c["check"] == "present"}
actual = "sha256:" + hashlib.sha256(open("hygiene.md", "rb").read()).hexdigest()
staged = json.load(open("tools/record.json"))
ok = recorded.get("hygiene.md") == actual == staged["hygiene.md"]
ok = ok and staged["passed_count"] == envelope["attestation"]["passed_count"]
print("AUDIT-OK" if ok else "AUDIT-FAIL")
sys.exit(0 if ok else 1)
"""


@pytest.fixture
def scratch(monkeypatch):
    """Every candidate scratch file the test's runs create (the real
    ``mkstemp`` still runs); each is asserted gone by :func:`_assert_removed`."""
    from klayout_tools import signoff_attest_env

    created: list[str] = []
    real = signoff_attest_env.tempfile.mkstemp

    def recording(*args, **kwargs):
        descriptor, path = real(*args, **kwargs)
        created.append(path)
        return descriptor, path

    monkeypatch.setattr(signoff_attest_env.tempfile, "mkstemp", recording)
    return created


def _assert_removed(created: list[str]) -> None:
    assert created, "no candidate was staged"
    assert not any(Path(path).exists() for path in created)


def _repo(tmp_path) -> Path:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "tools").mkdir()
    (repo / "evidence").mkdir()
    (repo / "tb").mkdir()
    (repo / "tb" / "shared.py").write_text("# the one shared implementation\n")
    (repo / "tools" / "audit.py").write_text(_AUDIT)
    return repo


def _sha(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _stage(repo: Path, passed_count: int = 2, hygiene: str | None = None) -> None:
    """The project's record for the tree the new envelope will live in: the
    hygiene hash it expects and the passing count the envelope will carry."""
    record = {
        "hygiene.md": hygiene or _sha(repo / "hygiene.md"),
        "passed_count": passed_count,
    }
    (repo / "tools" / "record.json").write_text(json.dumps(record))


def _converged(tmp_path) -> tuple[Path, str, Path]:
    """A repo whose committed item-10 envelope and audit agree on the tree."""
    repo = _repo(tmp_path)
    (repo / "hygiene.md").write_text("# hygiene v1\n")
    _stage(repo)
    inventory = _inventory_10(repo, [_check("audit", _audit(), takes_candidate=True)])
    committed = repo / "evidence" / "item10.json"
    committed.write_text(render_envelope(build_attestation(10, inventory)))
    _clear(repo)
    return repo, inventory, committed


def _clear(repo: Path) -> None:
    """Forget the mint's own launch trace and the copy its audit kept."""
    (repo / "trace.txt").unlink(missing_ok=True)
    shutil.rmtree(repo / "saw", ignore_errors=True)


def _audit() -> list[str]:
    return [sys.executable, "tools/audit.py"]


def _tracer(tag: str, body: str = "", exit_code: int = 0) -> list[str]:
    """An argv that appends ``tag`` and the candidate variable it was handed
    to the launch trace, runs ``body``, then exits with ``exit_code``."""
    source = (
        "import os, sys\n"
        "with open('trace.txt', 'a') as handle:\n"
        "    handed = os.environ.get('KLT_ATTEST_CANDIDATE', '<unset>')\n"
        f"    handle.write({tag!r} + ' ' + handed + '\\n')\n"
        f"{body}\nsys.exit({exit_code})"
    )
    return [sys.executable, "-c", source]


def _trace(repo: Path) -> list[str]:
    path = repo / "trace.txt"
    return path.read_text().splitlines() if path.exists() else []


def _check(name: str, argv: list[str], **flags) -> dict:
    return {"name": name, "argv": argv, **flags}


def _inventory_10(repo: Path, checks: list[dict], hygiene=("hygiene.md",)) -> str:
    inventory = {
        "schema_version": 1,
        "kind": "t1-attestation-inventory",
        "t1_item": 10,
        "hygiene": list(hygiene),
        "checks": checks,
    }
    path = repo / "inventory10.json"
    path.write_text(json.dumps(inventory))
    return str(path)


def _inventory_9(repo: Path, cold_start) -> str:
    inventory = {
        "schema_version": 1,
        "kind": "t1-attestation-inventory",
        "t1_item": 9,
        "pins": _PINS,
        "testbenches": [{"path": "tb/shared.py", "cold_start": cold_start}],
    }
    path = repo / "inventory9.json"
    path.write_text(json.dumps(inventory))
    return str(path)


def _attest(item: int, inventory: str, *extra) -> int:
    return main(
        [
            "signoff",
            "--attest",
            str(item),
            "--inventory",
            inventory,
            *extra,
            "--format",
            "json",
        ]
    )


def _commands(result: dict) -> list[dict]:
    return [c for c in result["attestation"]["checks"] if c["check"] == "command"]


def _by_name(result: dict, name: str) -> dict:
    return next(c for c in _commands(result) if c["name"] == name)


def _stale(repo: Path) -> None:
    """Edit the inventoried file and stage the record for the new tree: the
    committed envelope is stale from this moment on."""
    (repo / "hygiene.md").write_text("# hygiene v2\n")
    _stage(repo)
