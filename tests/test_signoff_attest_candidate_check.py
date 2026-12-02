"""Candidate attestation checks, carried results and inventory validation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.signoff_attest import (
    AttestationError,
    build_attestation,
)
from klayout_tools.signoff_attest_stream import build_stream_attestation
from signoff_attest_candidate_helpers import (
    _assert_removed,
    _attest,
    _audit,
    _check,
    _clear,
    _commands,
    _converged,
    _inventory_9,
    _inventory_10,
    _repo,
    _trace,
    _tracer,
)
from signoff_attest_candidate_helpers import (
    scratch as scratch,
)
from test_signoff_attest_item2 import _inv as _stream_inv
from test_signoff_attest_item2 import _stream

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
