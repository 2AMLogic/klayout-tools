"""``takes_candidate``: a ``klt signoff --attest`` command that audits the
committed baseline is handed the envelope about to be minted (issue #8413).

The audit script below is the self-referential check from the issue: it reads
``$KLT_ATTEST_CANDIDATE``, copies the bytes it saw, and compares the
candidate's recorded hygiene hash -- and its passing count -- against the
actual tree and against a record the project staged for the tree the new
envelope will live in. Against the committed (stale) envelope that audit
fails; against the candidate it passes, and ``-o`` is byte-identical to the
file the audit saw.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sys
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.signoff_attest import (
    AttestationError,
    build_attestation,
    render_envelope,
)
from klayout_tools.signoff_attest_stream import build_stream_attestation
from test_signoff_attest_item2 import _inv as _stream_inv
from test_signoff_attest_item2 import _stream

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


# --------------------------------------------------------------------------- #
# Acceptance: --check, --skip-local-only and the carried flag
# --------------------------------------------------------------------------- #


def test_check_on_an_unchanged_tree_matches(tmp_path, capsys, scratch):
    repo, inventory, committed = _converged(tmp_path)

    assert _attest(10, inventory, "--check", str(committed)) == 0

    live = json.loads(capsys.readouterr().out)
    assert (live["status"], live["fresh_status"]) == ("match", "pass")
    assert _trace(repo) == [_trace(repo)[0]]  # one audit, this run's
    _assert_removed(scratch)


def _carry_repo(tmp_path, capsys, flagged: bool) -> tuple[Path, str, Path]:
    repo = _repo(tmp_path)
    cold = {"argv": _tracer("cold"), "local_only": True}
    if flagged:
        cold["takes_candidate"] = True
    inventory = _inventory_9(repo, cold)
    out = repo / "evidence" / "item9.json"
    assert _attest(9, inventory, "-o", str(out)) == 0  # generate mode runs it
    _clear(repo)
    capsys.readouterr()  # the mint's own output
    return repo, inventory, out


def test_check_carries_a_flagged_local_only_command_without_a_candidate(
    tmp_path, capsys, scratch
):
    repo, inventory, out = _carry_repo(tmp_path, capsys, flagged=True)
    staged = len(scratch)  # the generate-mode mint staged one

    assert _attest(9, inventory, "--check", str(out)) == 0

    live = json.loads(capsys.readouterr().out)
    assert (live["status"], live["fresh_status"]) == ("match", "pass")
    assert [
        c["name"] if "name" in c else c["role"] for c in live["skipped_checks"]
    ] == ["cold_start"]
    carried = _commands(live["fresh"])[0]
    assert (carried["local_only"], carried["takes_candidate"]) == (True, True)
    assert _trace(repo) == []  # carried, not run, not placeholder-run
    assert len(scratch) == staged  # nothing flagged really runs: nothing staged


def test_skip_local_only_carries_the_flag_from_the_current_inventory(tmp_path, capsys):
    repo, inventory, out = _carry_repo(tmp_path, capsys, flagged=True)
    before = out.read_text()
    (repo / "tb" / "shared.py").write_text("# edited\n")
    capsys.readouterr()

    assert _attest(9, inventory, "-o", str(out), "--skip-local-only") == 0

    live = json.loads(capsys.readouterr().out)
    assert [c["role"] for c in live["skipped_checks"]] == ["cold_start"]
    written = out.read_text()
    assert written != before  # the hash was refreshed
    assert "skipped" not in written
    cold = _commands(json.loads(written))[0]
    assert (cold["local_only"], cold["takes_candidate"]) == (True, True)
    assert _trace(repo) == []  # never run under --skip-local-only
    assert _attest(9, inventory, "--check", str(out)) == 0


@pytest.mark.parametrize("minted_flagged", [True, False], ids=["drop", "add"])
def test_toggling_takes_candidate_on_a_carried_command_is_drift(
    tmp_path, capsys, minted_flagged
):
    repo, inventory, out = _carry_repo(tmp_path, capsys, flagged=minted_flagged)
    cold = {
        "argv": _tracer("cold"),
        "local_only": True,
        "takes_candidate": not minted_flagged,
    }
    inventory = _inventory_9(repo, cold)  # the same argv; only the flag moved

    assert _attest(9, inventory, "--check", str(out)) == 3

    live = json.loads(capsys.readouterr().out)
    assert live["status"] == "drifted"
    toggle = [d for d in live["drift"] if d["field"].endswith(".takes_candidate")]
    assert [(d["committed"], d["fresh"]) for d in toggle] == [
        (minted_flagged or None, (not minted_flagged) or None)
    ]
    carried = _commands(live["fresh"])[0]
    assert carried.get("takes_candidate") is (True if not minted_flagged else None)


# --------------------------------------------------------------------------- #
# Acceptance: the flag's shape
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "item, build, field",
    [
        (
            10,
            lambda repo, bad: _inventory_10(
                repo, [_check("audit", _audit(), takes_candidate=bad)]
            ),
            r"checks\[0\]\.takes_candidate",
        ),
        (
            9,
            lambda repo, bad: _inventory_9(
                repo, {"argv": _tracer("cold"), "takes_candidate": bad}
            ),
            r"cold_start\.takes_candidate",
        ),
        (
            9,
            lambda repo, bad: _inventory_9(
                repo, [{"name": "a", "argv": _tracer("cold"), "takes_candidate": bad}]
            ),
            r"cold_start\[0\]\.takes_candidate",
        ),
    ],
)
@pytest.mark.parametrize("bad", ["yes", 1, None])
def test_a_non_boolean_takes_candidate_is_refused_naming_the_field(
    tmp_path, capsys, item, build, field, bad
):
    repo = _repo(tmp_path)
    (repo / "hygiene.md").write_text("# hygiene\n")
    inventory = build(repo, bad)

    with pytest.raises(AttestationError, match=field):
        build_attestation(item, inventory)
    assert _attest(item, inventory) == 1
    assert "takes_candidate" in capsys.readouterr().err  # the error envelope


def test_takes_candidate_is_refused_on_item_2(tmp_path, capsys):
    repo, stream = _stream(tmp_path)
    inventory = _stream_inv(
        repo, [_check("audit", _tracer("audit"), takes_candidate=True)]
    )

    with pytest.raises(AttestationError, match="not supported on item 2"):
        build_stream_attestation(stream, inventory_path=inventory)
    assert (
        main(
            [
                "signoff",
                "--attest",
                "2",
                "--input",
                stream,
                "--inventory",
                inventory,
                "--format",
                "json",
            ]
        )
        == 1
    )
    assert "takes_candidate" in capsys.readouterr().err  # the error envelope
