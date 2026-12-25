"""Tests for the request digest in ``klt sta --check`` (issue #11143).

No file digest covers the request's own fields, so an I/O delay, output load or
clock period edited after a report was written used to read ``match``. Every
report now records ``provenance.request_sha256`` and cheap mode compares it.
Split out of ``test_sta_check_rerun.py`` to keep that file under the per-file
size ratchet; the shared ``--check`` helpers are imported from it.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from test_post_route_sta import (
    _setup_multi_corner_env,
    _setup_success_env,
    _stub_openroad_multi_corner,
    _stub_openroad_success,
)
from test_sta_check_rerun import _commit_report, _edit_report, _verify

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_FIELD = "provenance.request_sha256"

_CONSTRAINTS = {
    "clock_port": "clk",
    "clock_period_ns": 10.0,
    "input_delay_ns": 1.0,
    "input_delays": {"a": {"max_ns": 1.0}},
    "output_delays": {"y": {"max_ns": 2.0}},
    "output_load_pf": 0.01,
}


@pytest.fixture(params=[False, True], ids=["flat", "multi_corner"])
def request_path(request, tmp_path, monkeypatch) -> str:
    """A request without ``multicycle_paths``, in each response shape."""
    if request.param:
        path = _setup_multi_corner_env(tmp_path, monkeypatch, constraints=_CONSTRAINTS)
        _stub_openroad_multi_corner(monkeypatch)
    else:
        path = _setup_success_env(tmp_path, monkeypatch, constraints=_CONSTRAINTS)
        _stub_openroad_success(monkeypatch)
    return path


def _digest_of(request_path: str) -> str:
    """The canonical form ``docs/cli/sta.md`` documents, spelled out."""
    document = json.loads(Path(request_path).read_text(encoding="utf-8"))
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _moved(out: dict) -> list[str]:
    return [c["field"] for c in out["checks"] if not c["match"]]


def test_fresh_report_records_the_request_digest(tmp_path, capsys, request_path):
    report = _commit_report(tmp_path, capsys, request_path)
    digest = _digest_of(request_path)
    committed = json.loads(Path(report).read_text(encoding="utf-8"))
    assert committed["provenance"]["request_sha256"] == digest

    code, out = _verify(capsys, request_path, report)

    assert code == 0 and out["status"] == "match"
    assert out["checks"][-1] == {
        "field": _FIELD,
        "expected": digest,
        "actual": digest,
        "match": True,
    }


@pytest.mark.parametrize(
    "edit",
    [
        {"input_delays": {"a": {"max_ns": 9.0}}},
        {"output_delays": {"y": {"max_ns": 9.0}}},
        {"output_load_pf": 5.0},
        {"input_delay_ns": 9.0},
        {"clock_period_ns": 1.0},
    ],
    ids=lambda edit: next(iter(edit)),
)
def test_check_edited_constraint_is_drift(tmp_path, capsys, request_path, edit):
    report = _commit_report(tmp_path, capsys, request_path)
    _edit_report(request_path, lambda d: d["constraints"].update(edit))

    code, out = _verify(capsys, request_path, report)

    assert code == 3 and out["status"] == "drifted"
    assert _moved(out) == [_FIELD]


def test_check_ignores_request_whitespace_and_key_order(tmp_path, capsys, request_path):
    report = _commit_report(tmp_path, capsys, request_path)

    def reversed_keys(value):
        if not isinstance(value, dict):
            return value
        return {key: reversed_keys(value[key]) for key in reversed(value)}

    path = Path(request_path)
    before = path.read_text(encoding="utf-8")
    document = reversed_keys(json.loads(before))
    path.write_text(json.dumps(document, indent=4) + "\n\n", encoding="utf-8")
    assert path.read_text(encoding="utf-8") != before

    code, out = _verify(capsys, request_path, report)

    assert code == 0 and out["status"] == "match"


@pytest.mark.parametrize("damage", ["null", "absent"])
def test_check_report_without_request_digest_never_matches(
    tmp_path, capsys, request_path, damage
):
    """A report written before the field existed (or with it deleted) reads
    ``drifted``, never ``match``."""
    report = _commit_report(tmp_path, capsys, request_path)

    def mutate(data):
        if damage == "null":
            data["provenance"]["request_sha256"] = None
        else:
            del data["provenance"]["request_sha256"]

    _edit_report(report, mutate)

    code, out = _verify(capsys, request_path, report)

    assert code == 3 and out["status"] == "drifted"
    assert _moved(out) == [_FIELD]
    assert out["checks"][-1]["expected"] is None


def test_rerun_lists_a_missing_request_digest_as_drift(tmp_path, capsys, request_path):
    report = _commit_report(tmp_path, capsys, request_path)
    _edit_report(report, lambda d: d["provenance"].pop("request_sha256"))

    code, out = _verify(capsys, request_path, report, "--rerun")

    assert code == 3 and out["status"] == "drifted"
    assert [d["field"] for d in out["drift"]] == [_FIELD]
