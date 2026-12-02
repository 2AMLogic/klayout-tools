"""``takes_candidate``: a ``klt signoff --attest`` command that audits the
committed baseline is handed the envelope about to be minted (issue #8413).

The shared audit script is the self-referential check from the issue: it reads
``$KLT_ATTEST_CANDIDATE``, copies the bytes it saw, and compares the
candidate's recorded hygiene hash -- and its passing count -- against the
actual tree and against a record the project staged for the tree the new
envelope will live in. Against the committed (stale) envelope that audit
fails; against the candidate it passes, and ``-o`` is byte-identical to the
file the audit saw.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from klayout_tools.cli import main
from klayout_tools.signoff_attest import (
    build_attestation,
)
from signoff_attest_candidate_helpers import (
    _assert_removed,
    _attest,
    _audit,
    _by_name,
    _check,
    _commands,
    _converged,
    _inventory_9,
    _inventory_10,
    _repo,
    _sha,
    _stage,
    _stale,
    _trace,
    _tracer,
)
from signoff_attest_candidate_helpers import (
    scratch as scratch,
)

# --------------------------------------------------------------------------- #
# Acceptance: the fixed point
# --------------------------------------------------------------------------- #


def test_audit_of_the_candidate_passes_on_a_stale_tree_and_o_is_what_it_saw(
    tmp_path, capsys, scratch
):
    repo, inventory, committed = _converged(tmp_path)
    before = committed.read_text()
    _stale(repo)
    assert json.loads(before)["attestation"]["checks"][0]["content_hash"] != _sha(
        repo / "hygiene.md"
    )  # the committed envelope is stale; an audit of it would fail
    assert not (repo / "trace.txt").exists()

    assert _attest(10, inventory, "-o", str(committed)) == 0

    live = json.loads(capsys.readouterr().out)
    assert live["status"] == "pass"
    written = committed.read_bytes()
    assert written != before.encode()
    # The audit saw exactly the envelope that was written.
    assert written == (repo / "saw" / "candidate.json").read_bytes()
    assert json.loads(written)["attestation"]["checks"][0]["content_hash"] == _sha(
        repo / "hygiene.md"
    )
    audit = _by_name(live, "audit")
    assert (audit["exit_status"], audit["passed"], audit["takes_candidate"]) == (
        0,
        True,
        True,
    )
    assert "klt-attest-candidate" not in written.decode()  # the path never enters
    handed = _trace(repo)[0].split(" ")[1]
    assert Path(handed).is_absolute() and not Path(handed).exists()  # removed
    _assert_removed(scratch)


def test_a_real_fault_in_the_audit_fails_writes_nothing_and_removes_the_scratch(
    tmp_path, capsys, scratch
):
    repo, inventory, committed = _converged(tmp_path)
    _stale(repo)
    _stage(repo, hygiene="sha256:" + "0" * 64)  # the project's record is wrong
    before = committed.read_bytes()

    assert _attest(10, inventory, "-o", str(committed)) == 3

    live = json.loads(capsys.readouterr().out)
    assert live["status"] == "fail"
    audit = _by_name(live, "audit")
    assert (audit["exit_status"], audit["passed"], audit.get("error")) == (
        1,
        False,
        None,
    )
    assert audit["output_tail"] == "AUDIT-FAIL"
    assert committed.read_bytes() == before
    _assert_removed(scratch)


def test_a_flagged_command_that_passes_but_moves_an_inventoried_file_is_a_mismatch(
    tmp_path, capsys, scratch
):
    repo = _repo(tmp_path)
    (repo / "hygiene.md").write_text("# hygiene\n")
    mutate = "with open('hygiene.md', 'a') as handle:\n    handle.write('moved\\n')"
    inventory = _inventory_10(
        repo, [_check("mover", _tracer("mover", mutate), takes_candidate=True)]
    )
    refused = repo / "evidence" / "refused.json"

    assert _attest(10, inventory, "-o", str(refused)) == 3

    live = json.loads(capsys.readouterr().out)
    assert live["status"] == "fail"
    mover = _by_name(live, "mover")
    assert (mover["exit_status"], mover["passed"], mover["error"]) == (
        0,
        False,
        "candidate_mismatch",
    )
    assert live["attestation"]["checks"][0]["content_hash"] == _sha(repo / "hygiene.md")
    assert (
        live["attestation"]["passed_count"],
        live["attestation"]["check_count"],
    ) == (1, 2)
    assert "1/2" in live["summary"]  # the envelope is consistent, not patched
    assert not refused.exists()
    _assert_removed(scratch)


def test_a_moved_item1_source_is_rebound_through_input_binding(
    tmp_path, capsys, scratch
):
    repo = _repo(tmp_path)
    (repo / "src.txt").write_text("source v1\n")
    (repo / "derived.txt").write_text("derived\n")
    mutate = "with open('src.txt', 'w') as handle:\n    handle.write('source v2\\n')"
    inventory = repo / "inventory1.json"
    inventory.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "kind": "t1-attestation-inventory",
                "t1_item": 1,
                "sources": ["src.txt"],
                "derived": [
                    {
                        "path": "derived.txt",
                        "generator": "gen",
                        "check": {
                            "argv": _tracer("fresh", mutate),
                            "takes_candidate": True,
                        },
                    }
                ],
            }
        )
    )
    before = _sha(repo / "src.txt")

    assert _attest(1, str(inventory), "-o", str(repo / "evidence" / "item1.json")) == 3

    live = json.loads(capsys.readouterr().out)
    fresh = next(c for c in live["attestation"]["checks"] if c["role"] == "freshness")
    assert (fresh["error"], fresh["passed"]) == ("candidate_mismatch", False)
    # The binding was re-measured after the flagged command ran: it names the
    # moved source's new hash, not the one the candidate carried.
    paths = {
        m["path"]["path"]: m["content_hash"]
        for m in live["provenance"]["input"]["paths"]
    }
    assert paths["src.txt"] == _sha(repo / "src.txt") != before
    _assert_removed(scratch)


# --------------------------------------------------------------------------- #
# Acceptance: who is handed the candidate, and what is left behind
# --------------------------------------------------------------------------- #


def test_only_flagged_commands_are_handed_the_candidate_and_others_run_once(
    tmp_path, capsys, scratch
):
    repo = _repo(tmp_path)
    (repo / "hygiene.md").write_text("# hygiene\n")
    _stage(repo, passed_count=4)  # 1 hygiene file + 3 commands
    inventory = _inventory_10(
        repo,
        [
            _check("lint", _tracer("lint")),
            _check("audit", _audit(), takes_candidate=True),
            _check("lint-again", _tracer("lint-again")),
        ],
    )

    assert _attest(10, inventory) == 0

    lint, again, audit = _trace(repo)
    assert lint == "lint <unset>"  # each unflagged command ran exactly once
    assert again == "lint-again <unset>"  # ... and never saw the candidate
    assert audit.startswith("audit /") and audit.endswith("exists=True")
    _assert_removed(scratch)


def test_an_inherited_candidate_variable_never_reaches_an_unflagged_command(
    tmp_path, monkeypatch
):
    repo = _repo(tmp_path)
    (repo / "hygiene.md").write_text("# hygiene\n")
    inventory = _inventory_10(repo, [_check("lint", _tracer("lint"))])
    monkeypatch.setenv("KLT_ATTEST_CANDIDATE", "/inherited/from/a/nested/attest")

    assert _attest(10, inventory) == 0

    assert _trace(repo) == ["lint <unset>"]


def test_a_timed_out_flagged_command_fails_and_removes_the_scratch(
    tmp_path, capsys, scratch
):
    repo = _repo(tmp_path)
    (repo / "hygiene.md").write_text("# hygiene\n")
    sleep = _tracer("sleep", "import time; time.sleep(5)")
    inventory = _inventory_10(
        repo, [_check("sleep", sleep, takes_candidate=True, timeout_s=0.5)]
    )
    refused = repo / "evidence" / "refused.json"

    assert _attest(10, inventory, "-o", str(refused)) == 3

    live = json.loads(capsys.readouterr().out)
    sleep = _by_name(live, "sleep")
    assert (sleep["exit_status"], sleep["passed"], sleep["error"]) == (
        None,
        False,
        "timeout",
    )
    assert sleep["duration_s"] >= 0.5
    assert not refused.exists()
    _assert_removed(scratch)


def test_an_unflagged_mint_stages_nothing_and_emits_the_check_it_always_did(
    tmp_path, scratch
):
    repo = _repo(tmp_path)
    (repo / "hygiene.md").write_text("# hygiene\n")
    lint = _tracer("lint")
    inventory = _inventory_10(repo, [_check("lint", lint)])

    envelope = build_attestation(10, inventory)

    assert _commands(envelope) == [
        {
            "check": "command",
            "role": "audit",
            "name": "lint",
            "argv": lint,
            "cwd": ".",
            "exit_status": 0,
            "passed": True,
        }
    ]
    assert scratch == []


def test_two_flagged_commands_run_after_every_unflagged_one_in_declaration_order(
    tmp_path, scratch
):
    repo = _repo(tmp_path)
    (repo / "hygiene.md").write_text("# hygiene\n")
    inventory = _inventory_10(
        repo,
        [
            _check("a", _tracer("a"), takes_candidate=True),
            _check("plain", _tracer("plain")),
            _check("b", _tracer("b"), takes_candidate=True),
        ],
    )

    envelope = build_attestation(10, inventory)

    assert [c["name"] for c in _commands(envelope)] == ["a", "plain", "b"]  # declared
    assert [line.split(" ")[0] for line in _trace(repo)] == ["plain", "a", "b"]  # run
    _assert_removed(scratch)


def test_item9_cold_start_list_form_takes_the_candidate(tmp_path, capsys, scratch):
    repo = _repo(tmp_path)
    cold_start = [
        {"name": "a", "argv": _tracer("a"), "takes_candidate": True},
        {"name": "b", "argv": _tracer("b")},
    ]
    inventory = _inventory_9(repo, cold_start)
    out = repo / "evidence" / "item9.json"

    assert _attest(9, inventory, "-o", str(out)) == 0

    live = json.loads(capsys.readouterr().out)
    assert [c["name"] for c in _commands(live)] == ["a", "b"]
    assert _by_name(live, "a")["takes_candidate"] is True
    assert "takes_candidate" not in _by_name(live, "b")
    assert [line.split(" ")[0] for line in _trace(repo)] == ["b", "a"]
    _assert_removed(scratch)


def test_item9_progress_names_each_real_launch_once(tmp_path, capsys, scratch):
    """Item 9's stderr progress prints once per launch: a placeholder or a
    replay is not a run, however many passes produce it."""
    repo = _repo(tmp_path)
    cold_start = [
        {"name": "a", "argv": _tracer("a"), "takes_candidate": True},
        {"name": "b", "argv": _tracer("b")},
    ]
    inventory = _inventory_9(repo, cold_start)

    assert main(["signoff", "--attest", "9", "--inventory", inventory]) == 0

    lines = [
        line
        for line in capsys.readouterr().err.splitlines()
        if line.startswith("attest item 9: ")
    ]
    assert [line.split(" running ")[1].removesuffix(" ...") for line in lines[::2]] == [
        "cold_start b tb/shared.py",  # pass 1: the unflagged one runs ...
        "cold_start a tb/shared.py",  # ... then the flagged one, once
    ]
    assert all(re.search(r" ok in \d+\.\ds$", line) for line in lines[1::2])
    assert len(lines) == 4
    _assert_removed(scratch)


def test_a_flagged_and_an_unflagged_declaration_with_equal_argv_launch_twice(
    tmp_path, scratch
):
    repo = _repo(tmp_path)
    (repo / "hygiene.md").write_text("# hygiene\n")
    same = _tracer("same")
    inventory = _inventory_10(
        repo,
        [
            _check("plain", same),
            _check("audit", same, takes_candidate=True),
        ],
    )

    envelope = build_attestation(10, inventory)

    assert [c["passed"] for c in _commands(envelope)] == [True, True]
    plain, audit = _trace(repo)
    assert plain == "same <unset>"  # the unflagged launch never saw the candidate
    assert audit.startswith("same /")
    _assert_removed(scratch)


def test_live_result_keeps_durations_and_tails_of_unflagged_commands(
    tmp_path, capsys, scratch
):
    repo = _repo(tmp_path)
    (repo / "hygiene.md").write_text("# hygiene\n")
    _stage(repo, passed_count=2)
    boom = _tracer("boom", "print('BOOM-7')", exit_code=7)
    inventory = _inventory_10(
        repo, [_check("boom", boom), _check("audit", _audit(), takes_candidate=True)]
    )

    assert _attest(10, inventory) == 3

    live = json.loads(capsys.readouterr().out)
    failed = _by_name(live, "boom")
    assert (failed["output_tail"], failed["exit_status"]) == ("BOOM-7", 7)
    assert isinstance(
        failed["duration_s"], float
    )  # the pass-1 run, not erased by pass 2
    assert isinstance(_by_name(live, "audit")["duration_s"], float)
    _assert_removed(scratch)
