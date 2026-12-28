"""``klt pex --check`` notices a ``testbenches`` list that has lost an entry
(issue #10806): the request and simulation body of a dropped entry are never
re-hashed, so the report's own ``coverage.testbenches`` count and ``delta[]``
names have to give the loss away.
"""

from __future__ import annotations

import json

import pytest

from helpers.pex_report_check import (
    _command_envelope,
    _drifted,
    _envelope,
    _extract_only_envelope,
    _row,
    _sha,
    _write,
)
from helpers.pex_report_check import tree as tree
from klayout_tools.cli import main
from klayout_tools.pex_report_check import check_pex_report

#: ``checks[].field`` of a list that cannot be read or has lost an entry.
TESTBENCHES = "testbenches"


def _two_testbench_envelope(tree) -> dict:
    """Two testbenches, each named by a ``delta[]`` row."""
    data = _envelope(tree)
    data["testbenches"] *= 2
    data["delta"] = [{"testbench": "a"}, {"testbench": "a"}, {"testbench": "b"}]
    return data


def test_delta_naming_every_listed_testbench_is_a_match(tree):
    result = check_pex_report(_write(tree, _two_testbench_envelope(tree)))
    assert result["status"] == "match"
    assert TESTBENCHES not in [check["field"] for check in result["checks"]]


@pytest.mark.parametrize("removed", [0, 1])
def test_one_removed_testbenches_entry_of_several_is_not_a_match(tree, removed):
    data = _two_testbench_envelope(tree)
    del data["testbenches"][removed]
    result = check_pex_report(_write(tree, data))
    assert result["status"] == "drifted"
    assert _drifted(result) == [TESTBENCHES]
    assert result["checks"][1]["field"] == TESTBENCHES
    assert (
        "name 2 testbench(es) but testbenches holds 1"
        in (_row(result, TESTBENCHES)["error"])
    )


@pytest.mark.parametrize("envelope", [_command_envelope, _extract_only_envelope])
def test_emptied_testbenches_with_delta_rows_is_not_a_match_in_any_mode(tree, envelope):
    data = envelope(tree)
    data["delta"] = [{"testbench": "a"}]
    result = check_pex_report(_write(tree, data))
    assert _drifted(result) == [TESTBENCHES]
    assert (
        "name 1 testbench(es) but testbenches holds 0"
        in (_row(result, TESTBENCHES)["error"])
    )


@pytest.mark.parametrize(
    "delta",
    [None, {}, ["not a row"], [{}], [{"testbench": None}], [{"testbench": ["a"]}]],
)
def test_delta_rows_naming_no_testbench_owe_none(tree, delta):
    data = _command_envelope(tree)
    data["delta"] = delta
    assert check_pex_report(_write(tree, data))["status"] == "match"


def _same_stem_envelope(tree) -> dict:
    """``low/`` and ``high/`` requests sharing a file stem: two entries and a
    recorded count of two, but one name in ``delta[]``."""
    data = _envelope(tree)
    data["testbenches"] = []
    for side in ("low", "high"):
        request = tree.root / side / "request.json"
        request.parent.mkdir()
        request.write_bytes(tree.request.read_bytes() + side.encode())
        entry = dict(_envelope(tree)["testbenches"][0])
        entry["request"] = {"path": f"{side}/request.json", "scope": "repo"}
        entry["request_sha256"] = _sha(request)
        data["testbenches"].append(entry)
    data["delta"] = [{"testbench": "request"}, {"testbench": "request"}]
    data["coverage"] = {"testbenches": 2}
    return data


def test_a_recorded_count_matching_the_list_is_a_match(tree):
    result = check_pex_report(_write(tree, _same_stem_envelope(tree)))
    assert result["status"] == "match"
    assert TESTBENCHES not in [check["field"] for check in result["checks"]]


@pytest.mark.parametrize("removed", [0, 1])
def test_a_removed_same_stem_entry_is_caught_by_the_recorded_count(tree, removed):
    data = _same_stem_envelope(tree)
    del data["testbenches"][removed]
    result = check_pex_report(_write(tree, data))
    assert result["status"] == "drifted"
    assert _drifted(result) == [TESTBENCHES]
    assert (
        "coverage.testbenches records 2 testbench(es) but testbenches holds 1"
        in (_row(result, TESTBENCHES)["error"])
    )


def test_the_recorded_count_covers_a_testbench_without_delta_rows(tree):
    data = _same_stem_envelope(tree)
    data["delta"] = []
    del data["testbenches"][1]
    assert _drifted(check_pex_report(_write(tree, data))) == [TESTBENCHES]


@pytest.mark.parametrize("envelope", [_command_envelope, _extract_only_envelope])
def test_emptied_testbenches_under_a_recorded_count_is_not_a_match(tree, envelope):
    data = envelope(tree)
    data["coverage"] = {"testbenches": 0}
    assert check_pex_report(_write(tree, data))["status"] == "match"
    data["coverage"] = {"testbenches": 1}
    assert _drifted(check_pex_report(_write(tree, data))) == [TESTBENCHES]


@pytest.mark.parametrize("count", [None, "2", 2.0, True, -1])
def test_a_recorded_count_that_is_not_a_count_is_not_a_match(tree, count):
    data = _same_stem_envelope(tree)
    del data["testbenches"][1]
    data["coverage"]["testbenches"] = count
    result = check_pex_report(_write(tree, data))
    assert _drifted(result) == [TESTBENCHES]
    assert "is not a count" in _row(result, TESTBENCHES)["error"]


def test_a_real_run_records_the_count_that_catches_a_removed_entry(
    tmp_path, monkeypatch, capsys
):
    """The writer's own same-stem report: ``delta[]`` names one testbench, and
    only ``coverage.testbenches`` says there were two."""
    pytest.importorskip("klayout.db")

    from test_pex import _install_two_call_fake_run_sim, _mim_pex_inputs

    (tmp_path / ".git").mkdir()
    layout, request = _mim_pex_inputs(tmp_path)
    requests = []
    for side in ("low", "high"):
        copy = tmp_path / side / "request.json"
        copy.parent.mkdir()
        copy.write_bytes(request.read_bytes())
        requests.append(str(copy))
    _install_two_call_fake_run_sim(monkeypatch)
    report_path = tmp_path / "pex.json"
    options = ["--deck", "gf180mcu", "-o", str(tmp_path / "pex.spice")]
    envelope = ["--envelope-out", str(report_path), "--format", "json"]
    main(["pex", str(layout), *requests, *options, *envelope])
    capsys.readouterr()
    written = json.loads(report_path.read_text())
    assert written["coverage"]["testbenches"] == 2
    assert {row["testbench"] for row in written["delta"]} == {"request"}
    assert check_pex_report(str(report_path))["status"] == "match"

    del written["testbenches"][1]
    report_path.write_text(json.dumps(written))
    assert main(["pex", "--check", str(report_path), "--format", "json"]) == 3
    assert _drifted(json.loads(capsys.readouterr().out)) == [TESTBENCHES]
