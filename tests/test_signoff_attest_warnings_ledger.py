"""The ``warnings`` a ledger-served attestation command reports (issue
#10799; the launch side is ``test_signoff_attest_warnings.py``).

A warning a command printed is live-only, like ``output_tail`` and
``duration_s``, but unlike a wall time it describes the launch rather than
the host: so it is written to the ledger entry with the outcome, and a hit
-- through ``--record-run``, an earlier ``--attest`` or a pass
``--retry-failed`` carries -- reports the same warning the launch did. An
entry written before the change names none and reports none; a malformed
``warnings`` field makes the entry fail closed like any other corrupt one.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from klayout_tools import netlist_unopened_include
from klayout_tools.cli import main
from klayout_tools.signoff_attest_ledger import LEDGER_ENV
from test_netlist_unopened_include import INCLUDE
from test_signoff_attest_ledger import (
    _attest,
    _checked,
    _clear_trace,
    _commands,
    _committed,
    _entries,
    _inside,
    _inv,
    _ledger,
    _record_run,
    _repo,
    _trace,
)
from test_signoff_attest_retry_failed import (
    _BUILD,
    _build,
    _by_name,
    _cmd,
    _fail,
    _launches,
    _retry,
)
from test_signoff_attest_warnings import _ROW, _warn_launch, _warned
from test_signoff_record_run import _entry, _result

#: What the launch printed, as the entry and every live result carry it.
_ENTRY = [{"code": netlist_unopened_include.INCLUDE_NOT_OPENED_CODE, "file": INCLUDE}]


@pytest.fixture(autouse=True)
def _no_ledger_by_default(monkeypatch):
    """Keep the suite hermetic on a host that sets the variable."""
    monkeypatch.delenv(LEDGER_ENV, raising=False)


def _declarations(monkeypatch) -> Callable[[Path], list[dict]]:
    def declarations(repo: Path) -> list[dict]:
        return [{"name": "netlist", "argv": _warn_launch(monkeypatch, repo, "x")}]

    return declarations


def test_record_run_json_and_text_name_the_warning_and_record_it(
    tmp_path, capsys, monkeypatch
):
    repo = _repo(tmp_path)
    ledger = _ledger(tmp_path, monkeypatch)
    argv = _warn_launch(monkeypatch, repo, "x")

    assert _record_run(repo, argv) == 0

    result, _ = _result(capsys)
    assert (result["status"], result["exit_status"], result["recorded"]) == (
        "pass",
        0,
        True,
    )
    assert _warned(result)
    assert _entry(ledger, result)["warnings"] == _ENTRY

    with _inside(repo):
        code = main(["signoff", "--record-run", "--format", "text", "--", *argv])

    text = capsys.readouterr().out
    assert (code, text.count(_ROW)) == (0, 1)
    assert text.splitlines().index(_ROW) == 1  # under the command's own line


@pytest.mark.parametrize("producer", ["record-run", "attest"])
def test_a_ledger_hit_reports_the_warning_its_launch_did(
    tmp_path, capsys, monkeypatch, producer
):
    repo, inventory, out = _committed(tmp_path, capsys, _declarations(monkeypatch))
    ledger = _ledger(tmp_path, monkeypatch)
    argv = _warn_launch(monkeypatch, repo, "x")
    _clear_trace(repo)
    if producer == "record-run":
        assert _record_run(repo, argv) == 0
        recorded = _result(capsys)[0]["ledger_entry"]
    else:
        assert _attest(inventory, "-o", str(out)) == 0  # same bytes: nothing rewritten
    capsys.readouterr()

    code, live = _checked(inventory, out, capsys)

    assert (code, _trace(repo)) == (0, ["x"])  # the check launched nothing
    [check] = _commands(live["fresh"])
    assert check["ledger_sourced"] is True
    assert check["reused"]["recorded_at"] and "duration_s" not in check
    if producer == "record-run":
        assert check["reused"] == recorded
    assert _warned(check)
    assert "warnings" not in out.read_text()  # live-result only, as ever

    with _inside(repo):
        code = main(
            [
                "signoff",
                "--attest",
                "9",
                "--inventory",
                inventory,
                "--check",
                str(out),
                "--format",
                "text",
            ]
        )
    lines = capsys.readouterr().out.splitlines()
    assert code == 0
    assert lines[lines.index(_ROW) - 1].endswith("[reused earlier in this job]")
    assert len(_entries(ledger)) == 1  # a hit writes nothing


def test_an_entry_written_before_the_change_is_served_and_reports_no_warning(
    tmp_path, capsys, monkeypatch
):
    repo, inventory, out = _committed(tmp_path, capsys, _declarations(monkeypatch))
    ledger = _ledger(tmp_path, monkeypatch)
    assert _record_run(repo, _warn_launch(monkeypatch, repo, "x")) == 0
    capsys.readouterr()
    [path] = ledger.iterdir()
    entry = json.loads(path.read_text())
    del entry["warnings"]  # as a build before issue #10799 wrote it
    path.write_text(json.dumps(entry))
    before = _trace(repo)  # read, not cleared: the tree must stay as recorded

    code, live = _checked(inventory, out, capsys)

    assert (code, _trace(repo)) == (0, before)  # still served: nothing launched
    [check] = _commands(live["fresh"])
    assert check["ledger_sourced"] is True and "warnings" not in check


@pytest.mark.parametrize(
    "malformed",
    ["include_not_opened", [{"code": 1, "file": INCLUDE}], ["x"]],
    ids=["not-a-list", "bad-code", "not-an-object"],
)
def test_a_malformed_warnings_field_fails_closed_and_launches_again(
    tmp_path, capsys, monkeypatch, malformed
):
    repo, inventory, out = _committed(tmp_path, capsys, _declarations(monkeypatch))
    ledger = _ledger(tmp_path, monkeypatch)
    assert _record_run(repo, _warn_launch(monkeypatch, repo, "x")) == 0
    capsys.readouterr()
    [path] = ledger.iterdir()
    entry = json.loads(path.read_text())
    path.write_text(json.dumps({**entry, "warnings": malformed}))
    before = _trace(repo)  # the tree stays as recorded: only the entry is wrong

    code, live = _checked(inventory, out, capsys)

    assert (code, _trace(repo)) == (0, [*before, "x"])  # not served: launched again
    [check] = _commands(live["fresh"])
    assert "ledger_sourced" not in check and _warned(check)


def test_a_pass_carried_by_retry_failed_reports_its_warning(
    tmp_path, capsys, monkeypatch
):
    _build(monkeypatch, _BUILD)  # one identifiable klt build, so a pass is carried
    repo = _repo(tmp_path)
    _ledger(tmp_path, monkeypatch)
    inventory = _inv(
        repo,
        [
            {"name": "a", "argv": _warn_launch(monkeypatch, repo, "a")},
            {"name": "b", "argv": _cmd(tmp_path, "b")},
        ],
    )
    _fail(tmp_path, "b")

    code, first, _ = _retry(inventory, capsys)

    assert (code, _launches(tmp_path)) == (3, ["b"])  # b failed; a passed and printed
    assert _warned(_by_name(first)["a"]) and "carried" not in _by_name(first)["a"]

    code, second, _ = _retry(inventory, capsys)

    assert (code, _launches(tmp_path)) == (3, ["b"])  # a was served, not launched
    carried = _by_name(second)["a"]
    assert carried["carried"] == {"recorded_at": carried["reused"]["recorded_at"]}
    assert _warned(carried) and "duration_s" not in carried
