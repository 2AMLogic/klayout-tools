"""Shared setters and report builders for the ``klt env-provenance
check-engine`` tests (issue #8511).

A binary-backed report (``klt drc --engine klayout``, issue #5660) records
the standalone application in ``provenance.klayout_version`` and the pip
wheel in ``provenance.klayout_module_version``; any other report records the
wheel in ``provenance.klayout_version``. The setters here pin each axis
independently so the tests can state the issue's four-case table directly.

Plain helpers, not pytest fixtures -- the convention of
``helpers/netlist_batch_fakes.py``: each test module keeps its own thin
fixture wrappers (``test_env_provenance_check_engine.py`` and
``test_env_provenance_check_engine_binary.py``) so a fixture name is never
also an import.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from klayout_tools import build_identity
from klayout_tools import env_provenance_check_engine as ce
from klayout_tools.cli import main

RECORDED_APP = "0.30.14"
RECORDED_WHEEL = "0.30.13"
SPEC = "klayout-tools==0.9.1"
PIN = f'uvx --from "{SPEC}" --with "klayout=={{}}" klt ...'

#: The issue's four cases on one binary-backed report: current application,
#: current wheel, engine status, wheel status, exit code. Comparing
#: ``klayout_version`` with the running wheel gets cases 1 and 3 wrong.
TABLE = [
    ("0.30.14", "0.30.13", "match", "match", 0),
    ("0.30.14", "0.30.14", "match", "mismatch", 0),
    ("0.30.12", "0.30.14", "mismatch", "mismatch", 3),
    ("0.30.12", "0.30.13", "mismatch", "match", 3),
]


def set_wheel(monkeypatch, version) -> None:
    """Make the running pip wheel report ``version``."""
    monkeypatch.setattr(build_identity, "klayout_version", lambda: version)


def set_app(monkeypatch, version, *, at="/usr/bin/klayout") -> list[str]:
    """Make the selected application's ``-v`` probe report ``version``.

    Returns the list every probed executable is appended to. ``at`` is the
    PATH-resolved path the report names (``None``: nothing on PATH).
    """
    calls: list[str] = []
    real_which = shutil.which
    monkeypatch.setattr(
        ce,
        "_klayout_app_version",
        lambda binary: calls.append(binary) or version,
    )
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name, *args, **kwargs: (
            at if name == "klayout" else real_which(name, *args, **kwargs)
        ),
    )
    return calls


def set_reinstallable(monkeypatch) -> None:
    monkeypatch.setattr(ce, "_reinstall_spec", lambda: SPEC)


def write_json(path: Path, payload) -> str:
    path.write_text(json.dumps(payload), encoding="utf-8")
    return str(path)


def wheel_report(path: Path, version) -> str:
    """A wheel-backed report recording ``version`` (``...``: no field)."""
    provenance = {} if version is ... else {"klayout_version": version}
    return write_json(path, {"schema_version": 1, "provenance": provenance})


def binary_report(
    path: Path, app_version=RECORDED_APP, wheel_version=RECORDED_WHEEL
) -> str:
    """A binary-backed report as ``klt drc --engine klayout`` records it."""
    return write_json(
        path,
        {
            "engine": "klayout",
            "provenance": {
                "klt_version": "0.9.1",
                "klayout_version": app_version,
                "klayout_module_version": wheel_version,
            },
        },
    )


def fake_klayout(path: Path, banner: str) -> str:
    """A runnable ``klayout`` whose ``-v`` prints ``banner``."""
    path.write_text(f"#!/bin/sh\necho '{banner}'\n", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def run_json(capsys, *argv) -> tuple[int, dict]:
    """``klt env-provenance check-engine *argv --format json``: exit code
    and parsed stdout."""
    code = main(["env-provenance", "check-engine", *argv, "--format", "json"])
    return code, json.loads(capsys.readouterr().out)
