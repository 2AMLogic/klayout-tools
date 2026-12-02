"""``klt drc --engine klayout --repeat N`` (issue #8141): run the native deck
``N`` times and record whether the marker set was stable.

Two KLayout 0.30.12 builds printing the same ``-v`` returned 0 and 3 markers on
byte-identical input, and one of them alternated between runs. The real-build
variance cannot be forced from CI; a fake ``klayout`` script whose ``.lyrdb``
alternates by a launch counter is the regression cover. The fake is a real
executable reached through ``--klayout-binary``, so every run goes through the
real launch path (``-v`` probe, ``-b -r`` deck launch, RDB parsing).

The CLI surface (refusals, request document, library wrapper) lives in
``test_drc_klayout_repeat_refusals.py``, which imports these helpers.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import jsonschema
import pytest

from klayout_tools.cli import main
from klayout_tools.drc import run_drc
from klayout_tools.drc_klayout_repeat import marker_set_digest
from test_drc import _drc_response_validator, _make_clean_layout
from test_drc_klayout_engine import (
    _EDGE_PAIR_RDB,
    _EMPTY_RDB,
    _TWO_VIOLATIONS_SAME_RULE_RDB,
    _write_deck_file,
    _write_gds,
)
from test_drc_rerun_klayout_provenance import _committed_report, _rerun, _rewrite

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

# `-v` answers a version; a deck launch copies the RDB its launch number's
# parity names into `report=` (after the `-v` probes, which are not counted),
# then aborts on launch FAIL_ON with an ERROR line and a partial report.
_FAKE_KLAYOUT = """#!/bin/sh
if [ "$1" = "-v" ]; then echo "KLayout 0.30.12"; exit 0; fi
here="$(dirname "$0")"
n=$(( $(cat "$here/launches" 2>/dev/null || echo 0) + 1 ))
echo "$n" > "$here/launches"
echo "stdout from run $n"
echo "stderr from run $n" >&2
for arg in "$@"; do
  case "$arg" in report=*) report="${arg#report=}";; esac
done
if [ $((n % 2)) -eq 1 ]; then cp "$here/odd.lyrdb" "$report"
else cp "$here/even.lyrdb" "$report"; fi
if [ "$n" -eq "FAIL_ON" ]; then echo "ERROR: simulated deck abort"; exit 1; fi
exit 0
"""


def _fake_klayout(tmp_path: Path, *, odd: str, even: str, fail_on: int = 0) -> str:
    """Install the fake ``klayout`` and its two RDB reports; return its path."""
    exe = tmp_path / "fake-klayout"
    exe.write_text(_FAKE_KLAYOUT.replace("FAIL_ON", str(fail_on)), encoding="utf-8")
    exe.chmod(0o755)
    (tmp_path / "odd.lyrdb").write_text(odd, encoding="utf-8")
    (tmp_path / "even.lyrdb").write_text(even, encoding="utf-8")
    return str(exe)


def _constant_klayout(tmp_path: Path) -> str:
    """The fake with one finding on every launch."""
    return _fake_klayout(tmp_path, odd=_EDGE_PAIR_RDB, even=_EDGE_PAIR_RDB)


def _launches(tmp_path: Path) -> int:
    counter = tmp_path / "launches"
    return int(counter.read_text()) if counter.exists() else 0


def _inputs(tmp_path: Path) -> tuple[str, str]:
    return _write_gds(tmp_path / "test.gds"), _write_deck_file(tmp_path / "deck.lydrc")


def _drc(capsys, argv: list[str]) -> tuple[int, dict | None, str]:
    """Run ``klt drc --format json``; return ``(exit code, stdout JSON, stderr)``."""
    code = main([*argv, "--format", "json"])
    captured = capsys.readouterr()
    return code, json.loads(captured.out) if captured.out else None, captured.err


def _klayout_argv(tmp_path: Path, exe: str, *extra: str) -> list[str]:
    gds, deck = _inputs(tmp_path)
    return [
        "drc",
        gds,
        "--engine",
        "klayout",
        "--deck-file",
        deck,
        "--klayout-binary",
        exe,
        *extra,
    ]


# --------------------------------------------------------------------------- #
# Stable and unstable marker sets
# --------------------------------------------------------------------------- #


def test_constant_deck_is_stable(tmp_path, capsys):
    exe = _constant_klayout(tmp_path)

    code, report, stderr = _drc(capsys, _klayout_argv(tmp_path, exe, "--repeat", "3"))

    assert report["repeat"] == {
        "requested": 3,
        "stable": True,
        "distinct_marker_sets": 1,
        "runs": [{"violation_count": 1, "marker_set_sha256": marker_set_digest(report)}]
        * 3,
    }
    assert report["status"] == "violations"
    assert code == 3
    assert "klt: warning" not in stderr
    assert _launches(tmp_path) == 3


def test_varying_deck_is_unstable_and_warns(tmp_path, capsys):
    """The issue's shape: the same deck, the same input, a marker set that
    changes between runs. Runs alternate 1, 2, 1, 2."""
    exe = _fake_klayout(
        tmp_path, odd=_EDGE_PAIR_RDB, even=_TWO_VIOLATIONS_SAME_RULE_RDB
    )

    code, report, stderr = _drc(capsys, _klayout_argv(tmp_path, exe, "--repeat", "4"))

    repeat = report["repeat"]
    assert repeat["requested"] == 4
    assert repeat["stable"] is False
    assert repeat["distinct_marker_sets"] == 2
    assert [run["violation_count"] for run in repeat["runs"]] == [1, 2, 1, 2]
    assert len({run["marker_set_sha256"] for run in repeat["runs"]}) == 2
    assert repeat["runs"][0]["marker_set_sha256"] == marker_set_digest(report)
    assert "klt: warning: --repeat 4" in stderr
    assert "2 distinct marker sets" in stderr
    assert "1 in 2 runs, 2 in 2 runs" in stderr
    assert code == 3
    assert _launches(tmp_path) == 4


def test_unstable_report_is_run_1s_verdict_exit_code_and_evidence(tmp_path, capsys):
    """Exit code, ``status`` and the serialized evidence are run 1's exactly
    as a single run would produce them -- even when a later run is the one
    that found markers."""
    exe = _fake_klayout(tmp_path, odd=_EMPTY_RDB, even=_EDGE_PAIR_RDB)

    code, report, _ = _drc(capsys, _klayout_argv(tmp_path, exe, "--repeat", "2"))

    assert report["status"] == "coverage_unknown"  # run 1: empty deck
    assert code == 4
    assert report["violation_count"] == 0
    assert report["violations"] == []
    assert report["rule_counts"] == {}
    assert report["repeat"]["stable"] is False
    first, second = report["repeat"]["runs"]
    assert first == {
        "violation_count": 0,
        "marker_set_sha256": marker_set_digest(report),
    }
    assert second["violation_count"] == 1
    assert second["marker_set_sha256"] != first["marker_set_sha256"]


def test_repeat_one_records_a_single_run(tmp_path, capsys):
    exe = _constant_klayout(tmp_path)

    _, report, stderr = _drc(capsys, _klayout_argv(tmp_path, exe, "--repeat", "1"))

    assert report["repeat"] == {
        "requested": 1,
        "stable": True,
        "distinct_marker_sets": 1,
        "runs": [
            {"violation_count": 1, "marker_set_sha256": marker_set_digest(report)}
        ],
    }
    assert "klt: warning" not in stderr
    assert _launches(tmp_path) == 1


def test_without_the_flag_no_repeat_key_and_a_single_launch(tmp_path, capsys):
    exe = _fake_klayout(
        tmp_path, odd=_EDGE_PAIR_RDB, even=_TWO_VIOLATIONS_SAME_RULE_RDB
    )

    _, report, stderr = _drc(capsys, _klayout_argv(tmp_path, exe))

    assert "repeat" not in report
    assert "klt: warning" not in stderr
    assert _launches(tmp_path) == 1


def test_warning_defers_under_json_so_stdout_stays_one_document(tmp_path, capsys):
    exe = _fake_klayout(
        tmp_path, odd=_EDGE_PAIR_RDB, even=_TWO_VIOLATIONS_SAME_RULE_RDB
    )
    argv = _klayout_argv(tmp_path, exe, "--repeat", "2")

    code = main([*argv, "--format", "text"])
    captured = capsys.readouterr()
    assert code == 3
    assert "klt: warning: --repeat 2" in captured.err

    code, report, stderr = _drc(capsys, argv)
    assert code == 3
    assert report["repeat"]["stable"] is False
    assert "klt: warning: --repeat 2" in stderr


def test_marker_set_digest_is_canonical_json_of_the_serialized_fields():
    """Sorted keys and compact separators: two envelopes differing only in
    insertion order fingerprint alike; one differing in a marker does not."""
    a = {"rule_counts": {"W.1": 1}, "violations": [{"rule": "W.1", "bbox": {}}]}
    b = {"violations": [{"bbox": {}, "rule": "W.1"}], "rule_counts": {"W.1": 1}}
    c = {"rule_counts": {"W.1": 1}, "violations": [{"rule": "W.1", "bbox": {"x": 1}}]}

    assert marker_set_digest(a) == marker_set_digest(b)
    assert marker_set_digest(a) != marker_set_digest(c)
    assert marker_set_digest(a) != marker_set_digest({**a, "rule_counts": {"W.1": 2}})


# --------------------------------------------------------------------------- #
# Edge cases from the issue's test plan
# --------------------------------------------------------------------------- #


def test_difference_past_max_violations_is_visible_through_the_counts(tmp_path, capsys):
    """Run 1 has two findings under one rule, run 2 one; capped at
    ``--max-violations 1`` both serialize the same first polygon, so only
    ``rule_counts`` (in the digest) and ``violation_count`` tell them apart."""
    exe = _fake_klayout(
        tmp_path, odd=_TWO_VIOLATIONS_SAME_RULE_RDB, even=_EDGE_PAIR_RDB
    )

    _, report, _ = _drc(
        capsys, _klayout_argv(tmp_path, exe, "--repeat", "2", "--max-violations", "1")
    )

    assert report["violations_truncated"] is True
    assert len(report["violations"]) == 1
    assert report["violation_count"] == 2
    repeat = report["repeat"]
    assert repeat["stable"] is False
    assert [run["violation_count"] for run in repeat["runs"]] == [2, 1]


def test_tolerated_deck_failure_inside_a_repeated_run_is_recorded(tmp_path, capsys):
    """``--allow-deck-errors``: run 2 aborts with an ``ERROR`` line and a
    partial report; it is tolerated exactly as in a single run, so the
    repeat still records every launch and run 1's envelope is returned."""
    exe = _fake_klayout(tmp_path, odd=_EDGE_PAIR_RDB, even=_EDGE_PAIR_RDB, fail_on=2)

    code, report, _ = _drc(
        capsys, _klayout_argv(tmp_path, exe, "--repeat", "3", "--allow-deck-errors")
    )

    assert code == 3
    assert "engine_deck_errors" not in report  # run 1 did not fail
    assert report["repeat"]["requested"] == 3
    assert report["repeat"]["stable"] is True
    assert _launches(tmp_path) == 3


def test_untolerated_deck_failure_in_a_later_run_fails_the_invocation(tmp_path, capsys):
    """Without ``--allow-deck-errors`` a failing run is the ordinary deck
    error (exit 1), never folded into ``stable``."""
    exe = _fake_klayout(tmp_path, odd=_EDGE_PAIR_RDB, even=_EDGE_PAIR_RDB, fail_on=2)

    code, stdout, stderr = _drc(capsys, _klayout_argv(tmp_path, exe, "--repeat", "3"))

    assert code == 1
    assert stdout is None
    assert "simulated deck abort" in stderr
    assert _launches(tmp_path) == 2


# --------------------------------------------------------------------------- #
# Response schema, and --check --rerun (both new fields excluded from the diff)
# --------------------------------------------------------------------------- #


def test_repeat_report_conforms_to_the_response_schema(tmp_path, capsys):
    exe = _fake_klayout(
        tmp_path, odd=_EDGE_PAIR_RDB, even=_TWO_VIOLATIONS_SAME_RULE_RDB
    )

    _, report, _ = _drc(capsys, _klayout_argv(tmp_path, exe, "--repeat", "2"))

    validator = _drc_response_validator()
    validator.validate(report)

    # A curated report never takes --repeat: the schema forbids it there.
    clean = tmp_path / "clean.gds"
    _make_clean_layout().write(str(clean))
    curated = run_drc(str(clean), "sky130")
    validator.validate(curated)
    with pytest.raises(jsonschema.ValidationError) as rejected:
        validator.validate({**curated, "repeat": report["repeat"]})
    assert "repeat" in str(rejected.value)


def test_rerun_of_report_committed_before_the_binary_digest_matches(
    tmp_path, monkeypatch, capsys
):
    """A post-#5660 report (``environment.klayout_binary`` but no
    ``klayout_binary_sha256``) must re-run as ``match`` -- a field the report
    never carried cannot itself have drifted."""
    report_path, _ = _committed_report(tmp_path, monkeypatch, capsys)
    _rewrite(report_path, lambda r: r["environment"].pop("klayout_binary_sha256"))

    code, result = _rerun(report_path, capsys)

    assert result["drift"] == []
    assert result["status"] == "match"
    assert code == 0
    # The embedded fresh report is verbatim: it still carries its own digest,
    # which is the recorded binary's (whatever `klayout` this host has).
    environment = result["fresh"]["environment"]
    binary = Path(environment["klayout_binary"])
    expected = (
        hashlib.sha256(binary.read_bytes()).hexdigest() if binary.is_file() else None
    )
    assert environment["klayout_binary_sha256"] == expected


def test_rerun_of_a_repeat_report_matches(tmp_path, monkeypatch, capsys):
    """A ``--repeat N`` report carries a ``repeat`` block a single-run replay
    never writes; it is excluded from the drift diff, and the run-1 evidence
    around it is still compared."""
    report_path, report = _committed_report(
        tmp_path, monkeypatch, capsys, extra_argv=["--repeat", "3"]
    )
    assert report["repeat"]["stable"] is True

    code, result = _rerun(report_path, capsys)

    assert result["drift"] == []
    assert result["status"] == "match"
    assert code == 0
    assert "repeat" not in result["fresh"]

    # Negative control: the exclusion covers `repeat` only.
    _rewrite(report_path, lambda r: r.update(violation_count=7))
    code, drifted = _rerun(report_path, capsys)
    assert code == 3
    assert "violation_count" in [d["field"] for d in drifted["drift"]]


@pytest.mark.parametrize("fail_on", [0, 2], ids=["completed", "second-run-aborted"])
@pytest.mark.parametrize("directory", ["artifacts", ""], ids=["named-dir", "empty-dir"])
def test_repeat_retains_verdict_or_failed_deck(
    tmp_path, monkeypatch, capsys, fail_on, directory
):
    monkeypatch.chdir(tmp_path)
    exe = _fake_klayout(
        tmp_path,
        odd=_EDGE_PAIR_RDB,
        even=_TWO_VIOLATIONS_SAME_RULE_RDB,
        fail_on=fail_on,
    )
    bundle = tmp_path / directory
    code, report, stderr = _drc(
        capsys,
        _klayout_argv(
            tmp_path, exe, "--repeat", "2", "--keep-deck-artifacts", directory
        ),
    )
    assert _launches(tmp_path) == 2
    if fail_on:
        assert code == 1 and report is None
        assert "simulated deck abort" in json.loads(stderr)["error"]["message"]
        expected_run, expected_rdb = 2, _TWO_VIOLATIONS_SAME_RULE_RDB
    else:
        assert code == 3
        assert [r["violation_count"] for r in report["repeat"]["runs"]] == [1, 2]
        for name, entry in report["deck_artifacts"]["files"].items():
            raw = (bundle / name).read_bytes()
            assert entry == {
                "bytes": len(raw),
                "sha256": "sha256:" + hashlib.sha256(raw).hexdigest(),
            }
        expected_run, expected_rdb = 1, _EDGE_PAIR_RDB
    assert (bundle / "report.lyrdb").read_text() == expected_rdb
    for stream in ["stdout", "stderr"]:
        assert (bundle / f"deck-{stream}.log").read_text().splitlines()[0] == (
            f"{stream} from run {expected_run}"
        )
