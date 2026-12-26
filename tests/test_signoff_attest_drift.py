"""``klt signoff --attest --check`` names the drifted check, not only its
list index (issue #5460), and separates a failed declared command from input
drift (issue #11262).

The tests reuse the item-9 fixtures (its inventory is the richest check
surface to drift against); the helpers live in
``tests/helpers/signoff_item9``."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from helpers.signoff_item9 import (
    BAD_ARGV as _BAD,
)
from helpers.signoff_item9 import (
    OK_ARGV as _OK,
)
from helpers.signoff_item9 import (
    PINS as _PINS,
)
from helpers.signoff_item9 import (
    make_inventory as _inv,
)
from helpers.signoff_item9 import (
    make_repo as _repo,
)
from klayout_tools.cli import main
from klayout_tools.signoff_attest import (
    build_attestation,
    check_attestation,
    render_envelope,
)
from klayout_tools.signoff_attest_drift import check_identity
from klayout_tools.signoff_attest_stream import (
    build_stream_attestation,
    check_stream_attestation,
)
from test_signoff_attest_item2 import _inv as _stream_inv
from test_signoff_attest_item2 import _stream

# --------------------------------------------------------------------------- #
# `--attest --check` drift names the check, not only its list index
# (issue #5460)
# --------------------------------------------------------------------------- #


def _attested(repo: Path, inventory: str) -> str:
    committed = repo / "evidence" / "item9.json"
    committed.parent.mkdir(exist_ok=True)
    committed.write_text(render_envelope(build_attestation(9, inventory)))
    return str(committed)


def test_check_drift_names_the_drifted_testbench_path(tmp_path):
    repo = _repo(tmp_path)
    inventory = _inv(
        repo, testbenches=["tb/a.spice", "tb/b.spice"], cold_start={"argv": _OK}
    )
    committed = _attested(repo, inventory)
    (repo / "tb" / "a.spice").write_text("* a, edited\n")

    result = check_attestation(9, inventory, committed)

    (hashed,) = [
        e
        for e in result["drift"]
        if e["field"].startswith("attestation.checks.")
        and e["field"].endswith(".content_hash")
    ]
    assert hashed["field"] == "attestation.checks.0.content_hash"
    assert hashed["check"] == {
        "role": "testbench",
        "check": "present",
        "path": "tb/a.spice",
    }


def test_check_drift_names_a_drifted_command_by_its_testbench(tmp_path):
    """A command check whose *outcome* moved while its argv did not: the
    identity has to come from the check, there is no path in the pointer."""
    repo = _repo(tmp_path)
    flag = tmp_path / "flag"
    flag.write_text("present\n")
    probe = [
        sys.executable,
        "-c",
        f"import os, sys; sys.exit(0 if os.path.exists({str(flag)!r}) else 1)",
    ]
    inventory = _inv(
        repo, testbenches=[{"path": "tb/a.spice", "cold_start": {"argv": probe}}]
    )
    committed = _attested(repo, inventory)
    flag.unlink()

    result = check_attestation(9, inventory, committed)

    moved = [
        e
        for e in result["drift"]
        if e["field"].endswith((".exit_status", ".passed"))
        and e["field"].startswith("attestation.checks.")
    ]
    assert moved, result["drift"]
    for entry in moved:
        assert entry["check"] == {
            "role": "cold_start",
            "check": "command",
            "testbench": "tb/a.spice",
        }


def test_pins_are_identified_by_role_and_pin_kind(tmp_path):
    """The `pdk`/`tools` pins carry no identity key beyond `role`, so their
    `check` object is the shared `pin` kind plus the role that tells the two
    apart -- `{"role": ..., "check": "pin"}` -- not an absent key."""
    repo = _repo(tmp_path)
    good = _inv(repo, testbenches=["tb/a.spice"], cold_start={"argv": _OK})
    committed = _attested(repo, good)
    moved = _inv(
        repo,
        pins={**_PINS, "tools": {"ngspice": "43"}},
        testbenches=["tb/a.spice"],
        cold_start={"argv": _OK},
    )

    result = check_attestation(9, moved, committed)

    pin_drift = [
        e
        for e in result["drift"]
        if e.get("check") == {"role": "tools", "check": "pin"}
    ]
    assert pin_drift, result["drift"]
    assert all(e["field"].startswith("attestation.checks.") for e in pin_drift)


def test_an_added_testbench_still_reports_one_unannotated_whole_list_entry(tmp_path):
    """The length-mismatch branch of the diff names no single check, so it
    gets no `check` key (identity-based matching is out of scope, #5460)."""
    repo = _repo(tmp_path)
    committed = _attested(
        repo, _inv(repo, testbenches=["tb/a.spice"], cold_start={"argv": _OK})
    )
    grown = _inv(
        repo, testbenches=["tb/a.spice", "tb/b.spice"], cold_start={"argv": _OK}
    )

    result = check_attestation(9, grown, committed)

    whole_list = [e for e in result["drift"] if e["field"] == "attestation.checks"]
    assert len(whole_list) == 1
    assert "check" not in whole_list[0]
    assert not any(
        e["field"].startswith("attestation.checks.") for e in result["drift"]
    )


def test_a_top_level_cold_start_is_identified_by_role_and_kind(tmp_path):
    """A top-level `cold_start` is one check covering every bench, so it has
    no `testbench` to name: `{"role": "cold_start", "check": "command"}` is
    its whole identity."""
    repo = _repo(tmp_path)
    flag = tmp_path / "flag"
    flag.write_text("present\n")
    probe = [
        sys.executable,
        "-c",
        f"import os, sys; sys.exit(0 if os.path.exists({str(flag)!r}) else 1)",
    ]
    inventory = _inv(repo, testbenches=["tb/a.spice"], cold_start={"argv": probe})
    committed = _attested(repo, inventory)
    flag.unlink()

    result = check_attestation(9, inventory, committed)

    moved = [e for e in result["drift"] if e["field"].endswith(".exit_status")]
    assert [e["check"] for e in moved] == [{"role": "cold_start", "check": "command"}]


def test_stream_check_identities_are_pairwise_distinct(tmp_path):
    """The three item-2 `layout` checks share one role and carry no
    :data:`CHECK_IDENTITY_KEYS` member, so the `check` kind is what keeps
    their `drift[].check` identities pairwise distinct (#5985). Uses the
    real producer: an unreadable stream still yields all three checks."""
    from klayout_tools.signoff_attest_stream import _stream_checks

    identities = [
        check_identity(check)
        for check in _stream_checks(str(tmp_path / "absent.gds"), "sha256:0")
    ]
    assert identities == [
        {"role": "layout", "check": "stream_readable"},
        {"role": "layout", "check": "top_cell_non_empty"},
        {"role": "layout", "check": "dbu_on_grid"},
    ]


def test_a_check_with_no_kind_keeps_a_role_only_identity():
    """The kind is read defensively: a check that carries no `check` key
    still gets a stable `{"role": ...}` identity, not a KeyError."""
    assert check_identity({"role": "layout"}) == {"role": "layout"}


# --------------------------------------------------------------------------- #
# `--attest --check` separates a failed declared command from input drift
# (issue #11262)
# --------------------------------------------------------------------------- #


def _probe(flag: Path, exit_code: int = 7) -> list[str]:
    """A command that exits ``0`` while ``flag`` exists and ``exit_code``
    once it is gone: its outcome moves while no inventoried input does
    (``flag`` sits outside the repository)."""
    return [
        sys.executable,
        "-c",
        f"import os, sys\n"
        f"sys.exit(0 if os.path.exists({str(flag)!r}) else {exit_code})",
    ]


def _inv10(repo: Path, argv: list[str]) -> str:
    """An item-10 inventory over one file, gated by one `takes_candidate`
    audit (issue #8413)."""
    inventory = {
        "schema_version": 1,
        "kind": "t1-attestation-inventory",
        "t1_item": 10,
        "hygiene": ["hygiene.md"],
        "checks": [{"name": "audit", "argv": argv, "takes_candidate": True}],
    }
    path = repo / "attest" / "item10.json"
    path.write_text(json.dumps(inventory))
    return str(path)


def test_a_failed_command_with_unchanged_inputs_is_listed(tmp_path):
    """The issue's case: mint passes, the declared command then exits non-zero
    and nothing inventoried changed. The status and exit code are those of
    drift; `failed_commands` is what says a command failed."""
    repo = _repo(tmp_path)
    flag = tmp_path / "flag"
    flag.write_text("present\n")
    probe = _probe(flag, 7)
    inventory = _inv(repo, testbenches=["tb/a.spice"], cold_start={"argv": probe})
    committed = _attested(repo, inventory)
    flag.unlink()

    result = check_attestation(9, inventory, committed)

    assert (result["status"], result["fresh_status"]) == ("drifted", "fail")
    assert result["failed_commands"] == [
        {"role": "cold_start", "argv": probe, "cwd": ".", "exit_status": 7}
    ]


def test_a_changed_input_with_passing_commands_lists_none(tmp_path):
    repo = _repo(tmp_path)
    inventory = _inv(repo, testbenches=["tb/a.spice"], cold_start={"argv": _OK})
    committed = _attested(repo, inventory)
    (repo / "tb" / "a.spice").write_text("* a, edited\n")

    result = check_attestation(9, inventory, committed)

    assert (result["status"], result["fresh_status"]) == ("drifted", "pass")
    assert result["failed_commands"] == []


def test_a_failed_command_is_listed_alongside_a_changed_input(tmp_path):
    repo = _repo(tmp_path)
    flag = tmp_path / "flag"
    flag.write_text("present\n")
    probe = _probe(flag, 7)
    inventory = _inv(repo, testbenches=["tb/a.spice"], cold_start={"argv": probe})
    committed = _attested(repo, inventory)
    flag.unlink()
    (repo / "tb" / "a.spice").write_text("* a, edited\n")

    result = check_attestation(9, inventory, committed)

    moved = [
        e
        for e in result["drift"]
        if e["field"].endswith(".content_hash")
        and e.get("check", {}).get("path") == "tb/a.spice"
    ]
    assert moved, result["drift"]
    assert result["failed_commands"] == [
        {"role": "cold_start", "argv": probe, "cwd": ".", "exit_status": 7}
    ]


def test_a_timed_out_command_is_listed_with_its_error(tmp_path):
    repo = _repo(tmp_path)
    flag = tmp_path / "flag"
    flag.write_text("present\n")
    slow = [
        sys.executable,
        "-c",
        f"import os, time; time.sleep(0 if os.path.exists({str(flag)!r}) else 5)",
    ]
    inventory = _inv(
        repo, testbenches=["tb/a.spice"], cold_start={"argv": slow, "timeout_s": 0.5}
    )
    committed = _attested(repo, inventory)
    flag.unlink()

    result = check_attestation(9, inventory, committed)

    assert result["failed_commands"] == [
        {
            "role": "cold_start",
            "argv": slow,
            "cwd": ".",
            "exit_status": None,
            "error": "timeout",
        }
    ]


def test_an_unlaunchable_command_is_listed_with_its_error(tmp_path):
    repo = _repo(tmp_path)
    tool = tmp_path / "tool.sh"
    tool.write_text("#!/bin/sh\nexit 0\n")
    tool.chmod(0o755)
    inventory = _inv(repo, testbenches=["tb/a.spice"], cold_start={"argv": [str(tool)]})
    committed = _attested(repo, inventory)
    tool.unlink()

    result = check_attestation(9, inventory, committed)

    assert result["failed_commands"] == [
        {
            "role": "cold_start",
            "argv": [str(tool)],
            "cwd": ".",
            "exit_status": None,
            "error": "launch_failed",
        }
    ]


def test_a_candidate_mismatch_is_listed_with_its_error(tmp_path):
    """A `takes_candidate` audit that moved an inventoried file re-emits as
    ``exit_status: 0, passed: false, error: "candidate_mismatch"`` (#8413):
    listed like any other failed command, token and all."""
    repo = _repo(tmp_path)
    (repo / "hygiene.md").write_text("# hygiene\n")
    mutate = [sys.executable, "-c", "open('hygiene.md', 'a').write('moved\\n')"]
    inventory = _inv10(repo, mutate)
    committed = repo / "evidence" / "item10.json"
    committed.parent.mkdir(exist_ok=True)
    committed.write_text(render_envelope(build_attestation(10, inventory)))

    result = check_attestation(10, inventory, str(committed))

    assert (result["status"], result["fresh_status"]) == ("drifted", "fail")
    assert result["failed_commands"] == [
        {
            "role": "audit",
            "name": "audit",
            "argv": mutate,
            "cwd": ".",
            "exit_status": 0,
            "error": "candidate_mismatch",
        }
    ]


def test_a_carried_local_only_command_is_not_listed(tmp_path):
    """Under ``--check`` a ``local_only`` command never runs: its committed
    outcome is carried and reported under ``skipped_checks``, so it is not a
    command this run failed -- even one that would fail if it ran."""
    repo = _repo(tmp_path)
    flag = tmp_path / "flag"
    flag.write_text("present\n")
    probe = _probe(flag, 7)
    inventory = _inv(
        repo,
        testbenches=[
            {"path": "tb/a.spice", "cold_start": {"argv": probe, "local_only": True}}
        ],
    )
    committed = _attested(repo, inventory)
    flag.unlink()

    result = check_attestation(9, inventory, committed)

    assert (result["status"], result["fresh_status"]) == ("match", "pass")
    assert result["failed_commands"] == []
    (skipped,) = result["skipped_checks"]
    assert (skipped["role"], skipped["argv"], skipped["passed"]) == (
        "cold_start",
        probe,
        True,
    )


def test_a_carried_local_only_failure_is_not_listed(tmp_path):
    """A committed failing ``local_only`` outcome still fails the gate, but
    it was not a failure of this run: ``skipped_checks`` names it, never
    ``failed_commands``."""
    repo = _repo(tmp_path)
    inventory = _inv(
        repo,
        testbenches=[
            {"path": "tb/a.spice", "cold_start": {"argv": _BAD, "local_only": True}}
        ],
    )
    committed = _attested(repo, inventory)  # the mint runs it, and it fails

    result = check_attestation(9, inventory, committed)

    assert (result["status"], result["fresh_status"]) == ("match", "fail")
    assert result["failed_commands"] == []
    (skipped,) = result["skipped_checks"]
    assert (skipped["role"], skipped["argv"], skipped["passed"]) == (
        "cold_start",
        _BAD,
        False,
    )


def test_a_non_command_failure_is_not_listed(tmp_path):
    """A missing inventoried file fails its ``present`` check: reported by
    ``fresh_status`` and ``drift[]`` as before, never under
    ``failed_commands``."""
    repo = _repo(tmp_path)
    inventory = _inv(
        repo, testbenches=["tb/a.spice", "tb/b.spice"], cold_start={"argv": _OK}
    )
    committed = _attested(repo, inventory)
    (repo / "tb" / "b.spice").unlink()

    result = check_attestation(9, inventory, committed)

    assert (result["status"], result["fresh_status"]) == ("drifted", "fail")
    assert result["failed_commands"] == []


def test_the_stream_check_lists_a_failed_audit_by_its_name(tmp_path):
    """Item 2's ``--check`` is the other ``--attest --check`` response, and
    goes through the same diff: a failing declared audit is listed by
    ``name``."""
    repo, stream = _stream(tmp_path)
    flag = tmp_path / "flag"
    flag.write_text("present\n")
    probe = _probe(flag, 4)
    inventory = _stream_inv(repo, [{"name": "audit", "argv": probe}])
    committed = repo / "evidence" / "item2.json"
    committed.write_text(
        render_envelope(build_stream_attestation(stream, inventory_path=inventory))
    )
    flag.unlink()

    result = check_stream_attestation(stream, str(committed), inventory_path=inventory)

    assert (result["status"], result["fresh_status"]) == ("drifted", "fail")
    assert result["failed_commands"] == [
        {"role": "audit", "name": "audit", "argv": probe, "cwd": ".", "exit_status": 4}
    ]


def test_the_check_json_response_carries_failed_commands(tmp_path, capsys):
    """The field is on the CLI's ``--format json`` response, ``[]`` on a
    clean match (issue #11262: every ``--attest --check`` response has it)."""
    repo = _repo(tmp_path)
    inventory = _inv(repo, testbenches=["tb/a.spice"], cold_start={"argv": _OK})
    committed = _attested(repo, inventory)

    code = main(
        [
            "signoff",
            "--attest",
            "9",
            "--inventory",
            inventory,
            "--check",
            committed,
            "--format",
            "json",
        ]
    )

    assert code == 0
    live = json.loads(capsys.readouterr().out)
    assert (live["status"], live["fresh_status"]) == ("match", "pass")
    assert live["failed_commands"] == []
