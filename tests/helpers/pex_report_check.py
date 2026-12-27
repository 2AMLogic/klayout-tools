"""Fixtures for checking a ``klt pex`` report against a tiny repo.

A hand-built ``klt pex`` envelope over four files: no engine, PDK or
simulator is needed, because the check only re-hashes what a report names.
"""

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

from klayout_tools.pex_report_check import LAYOUT_FIELD

REQUEST = "testbenches[0].request"
BODY = "testbenches[0].netlist"
DUT = "testbenches[0].schematic_netlist"
REFERENCE = "reference_netlist"

#: The roles of a testbench-mode report, in ``checks[]`` order.
ROLES = (LAYOUT_FIELD, REQUEST, BODY, DUT, REFERENCE)

#: Each role -> the fixture file it hashes. In testbench mode the reference
#: netlist *is* the DUT every testbench includes, exactly as a real run
#: records it.
FILES = {
    LAYOUT_FIELD: "layout",
    REQUEST: "request",
    BODY: "body",
    DUT: "dut",
    REFERENCE: "dut",
}

#: Which rows an edit to one file makes non-matching (the DUT has two).
DRIFTED = {
    LAYOUT_FIELD: [LAYOUT_FIELD],
    REQUEST: [REQUEST],
    BODY: [BODY],
    DUT: [DUT, REFERENCE],
    REFERENCE: [DUT, REFERENCE],
}

EDIT = b"* edited after the report was written\n"


def _sha(path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _echo(path, scope: str = "repo") -> dict:
    return {"path": path.name if scope == "repo" else None, "scope": scope}


@pytest.fixture
def tree(tmp_path):
    (tmp_path / ".git").mkdir()
    files = {
        "layout": (tmp_path / "top.gds", b"\x00\x06\x00\x02top"),
        "request": (tmp_path / "gain-tb.json", b'{"netlist": "gain-tb.spice"}\n'),
        "body": (tmp_path / "gain-tb.spice", b".include dut.spice\nV1 in 0 1.8\n"),
        "dut": (tmp_path / "dut.spice", b".subckt dut in out\nR1 in out 1k\n.ends\n"),
    }
    paths = {}
    for key, (path, data) in files.items():
        path.write_bytes(data)
        paths[key] = path
    return SimpleNamespace(root=tmp_path, **paths)


def _envelope(tree, mode: str = "testbench") -> dict:
    """A finished ``klt pex`` report over the fixture, in ``mode``."""
    return {
        "schema_version": 2,
        "status": "pass",
        "layout": _echo(tree.layout),
        "reference_netlist": _echo(tree.dut),
        "reference_netlist_sha256": _sha(tree.dut),
        "measurement": {
            "mode": mode,
            "command": None,
            "timeout_s": None,
            "sides": None,
        },
        "testbenches": [
            {
                "request": _echo(tree.request),
                "request_sha256": _sha(tree.request),
                "netlist": _echo(tree.body),
                "netlist_sha256": _sha(tree.body),
                "schematic_netlist": _echo(tree.dut),
                "schematic_netlist_sha256": _sha(tree.dut),
                "corner_count": 1,
                "measurement_names": ["gain_db"],
            }
        ],
        "delta": [],
        "provenance": {
            "klt_version": "0.10.11",
            "deck": {"name": "sky130", "content_hash": "sha256:" + "a" * 64},
            "input": {"content_hash": _sha(tree.layout), "role": "layout"},
        },
    }


def _command_envelope(tree) -> dict:
    """A ``--measure-command`` report: no testbenches, a reference, a command."""
    data = _envelope(tree, "command")
    data["testbenches"] = []
    data["measurement"]["command"] = ["python", "measure.py"]
    return data


def _extract_only_envelope(tree, *, reference: bool = False) -> dict:
    """An ``--extract-only`` report, with or without ``--reference-netlist``."""
    data = _envelope(tree, "extract-only")
    data["testbenches"] = []
    if not reference:
        data["reference_netlist"] = {"path": None, "scope": "absent"}
        data["reference_netlist_sha256"] = None
    return data


def _write(tree, data: dict, name: str = "pex.json") -> str:
    report = tree.root / name
    report.write_text(json.dumps(data))
    return str(report)


def _row(result: dict, field: str) -> dict:
    (row,) = [check for check in result["checks"] if check["field"] == field]
    return row


def _drifted(result: dict) -> list[str]:
    return [check["field"] for check in result["checks"] if not check["match"]]


def _tree_snapshot(root) -> dict:
    return {
        str(path.relative_to(root)): (path.stat().st_size, path.stat().st_mtime_ns)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }
