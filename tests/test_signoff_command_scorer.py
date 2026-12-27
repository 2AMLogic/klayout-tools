"""A functional report scored by the caller's own command says so in signoff
(issue #10814).

``klt functional-verification`` with ``testbench.command`` (issue #10802) runs
a caller-supplied runner and records the summary it wrote; the report's
``engine`` is ``"command"``. ``klt signoff`` cannot tell which sources that
runner simulated, so wherever it repeats the verdict -- envelope
aggregation's check, a tier item's citation, a list member, a refusal's
``cited_evidence`` -- it says the caller's command gave it and names the
command. The grade never moves: each case pins the disclosure beside the
status, reason and exit code it leaves alone, and pins that a cocotb report
renders exactly as before.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools.cli import main
from klayout_tools.signoff import build_signoff, build_tier_report
from klayout_tools.signoff_details import (
    COMMAND_SCORER_STATEMENT,
    command_scorer_disclosure,
    graded_command_scorer,
)
from test_signoff import (
    FUNCTIONAL_VERIFICATION_PASS_ENVELOPE,
    STA_MULTI_CORNER_CLEAN_ENVELOPE,
    _digital_item_5,
    _manifest,
    _write,
)

ARGV = ["python3", "runner.py", "--suite", "replay"]
_DISCLOSURE = {"argv": ARGV, "statement": COMMAND_SCORER_STATEMENT}
_SAID = f"python3 runner.py --suite replay -- {COMMAND_SCORER_STATEMENT}"
_ITEM_5 = "T1 #5 Full corner verification vs a ratified spec"


def _command_report(argv: list[str] | None = None, *, status: str = "pass") -> dict:
    """A report as ``run_command`` writes it: the passing cocotb envelope with
    the scorer's own ``engine``, ``testbench`` and ``environment.command``."""
    argv = ARGV if argv is None else argv
    failing = status == "fail"
    return {
        **FUNCTIONAL_VERIFICATION_PASS_ENVELOPE,
        "engine": "command",
        "testbench": argv[0],
        "status": status,
        "passed_count": 2 if failing else 3,
        "failed_count": 1 if failing else 0,
        "tests": [
            {**test, "status": "failed" if failing and index == 0 else "passed"}
            for index, test in enumerate(FUNCTIONAL_VERIFICATION_PASS_ENVELOPE["tests"])
        ],
        "environment": {
            "engine": "command",
            "engine_version": None,
            "sdf": None,
            "command": {"argv": argv, "exit_code": 0, "inputs": []},
        },
    }


def _failing_sta() -> dict:
    first = STA_MULTI_CORNER_CLEAN_ENVELOPE["corners"][0]
    return {
        **STA_MULTI_CORNER_CLEAN_ENVELOPE,
        "corners": [{**first, "worst_slack_ns": -0.5}],
    }


def _sta(tmp_path) -> str:
    return _write(tmp_path, "sta.json", STA_MULTI_CORNER_CLEAN_ENVELOPE)


def _manifest_file(tmp_path, item: int, *members: str) -> str:
    return _write(
        tmp_path,
        "manifest.json",
        _manifest(kind="digital", evidence={f"{item}.digital": list(members)}),
    )


def _item(tmp_path, item: int, *members: str) -> dict:
    report = build_tier_report(
        _manifest(kind="digital", evidence={f"{item}.digital": list(members)})
    )
    return next(row for row in report["items"] if row["id"] == item)


def _item_5_text(tmp_path, capsys, *members: str) -> list[str]:
    """The text report's lines, from item 5's header up to the next row."""
    manifest = _manifest_file(tmp_path, 5, *members)
    assert main(["signoff", "--manifest", manifest, "--format", "text"]) == 3
    lines = capsys.readouterr().out.split("\n")
    start = next(i for i, line in enumerate(lines) if line.endswith(_ITEM_5))
    end = next(i for i in range(start + 1, len(lines)) if lines[i].startswith("["))
    return lines[start:end]


def _scoring_lines(lines: list[str]) -> list[str]:
    return [line for line in lines if "scoring command" in line]


def test_aggregation_detail_names_the_scoring_command(tmp_path):
    report = _write(tmp_path, "fv.json", _command_report())

    result = build_signoff([report])

    assert result["status"] == "pass"
    assert result["checks"][0]["passed"] is True
    assert result["checks"][0]["detail"]["scoring_command"] == _DISCLOSURE


def test_aggregation_of_a_failing_command_scored_report_discloses_and_still_fails(
    tmp_path, capsys
):
    report = _write(tmp_path, "fv.json", _command_report(status="fail"))

    assert main(["signoff", report, "--format", "json"]) == 3

    check = json.loads(capsys.readouterr().out)["checks"][0]
    assert (check["status"], check["passed"]) == ("fail", False)
    assert check["detail"]["scoring_command"] == _DISCLOSURE


def test_aggregation_text_names_the_scoring_command_on_the_check_line(tmp_path, capsys):
    report = _write(tmp_path, "fv.json", _command_report())

    assert main(["signoff", report, "--format", "text"]) == 0

    assert capsys.readouterr().out.split("\n") == [
        "status: pass",
        "checks: 1/1 passed",
        "",
        f"[PASS] functional-verification {report}  status=pass "
        f"(scoring command: {_SAID})",
        "",
    ]


def test_aggregation_of_a_cocotb_report_is_unchanged(tmp_path, capsys):
    report = _write(tmp_path, "fv.json", FUNCTIONAL_VERIFICATION_PASS_ENVELOPE)

    assert build_signoff([report])["checks"][0]["detail"] == {
        "hdl_toplevel": "gcd",
        "testbench": "test_gcd",
        "test_count": 3,
        "passed_count": 3,
        "failed_count": 0,
        "skipped_count": 0,
        "sdf_annotated": False,
        "sdf_corner": None,
    }
    for format in ("text", "json"):
        assert main(["signoff", report, "--format", format]) == 0
        out = capsys.readouterr().out
        assert "scoring_command" not in out
        assert "scoring command" not in out


def _sta_and_command_fv(tmp_path) -> tuple[str, str]:
    """A passing STA report and a passing command-scored functional one."""
    return (
        _sta(tmp_path),
        _write(tmp_path, "fv.json", _command_report()),
    )


@pytest.mark.parametrize("fv_first", [False, True], ids=["sta-first", "fv-first"])
def test_met_item_discloses_on_every_citation_and_graded_member(tmp_path, fv_first):
    sta, fv = _sta_and_command_fv(tmp_path)
    paths = [fv, sta] if fv_first else [sta, fv]

    item = _digital_item_5(tmp_path, paths)

    assert (item["status"], item["reason"]) == ("met", None)
    citations = {citation["file"]: citation for citation in item["citations"]}
    assert citations[fv]["scoring_command"] == _DISCLOSURE
    assert "scoring_command" not in citations[sta]
    graded = {entry["citation"]: entry for entry in item["citations_graded"]}
    assert graded[fv]["scoring_command"] == _DISCLOSURE
    assert "scoring_command" not in graded[sta]
    assert (item["citation"]["file"] == fv) is fv_first
    assert ("scoring_command" in item["citation"]) is fv_first


@pytest.mark.parametrize("fv_first", [False, True], ids=["sta-first", "fv-first"])
def test_met_text_names_a_command_scored_member_wherever_it_is_listed(
    tmp_path, capsys, fv_first
):
    sta, fv = _sta_and_command_fv(tmp_path)

    lines = _item_5_text(tmp_path, capsys, *([fv, sta] if fv_first else [sta, fv]))

    position = 1 if fv_first else 2
    assert lines[0] == f"[MET  ] {_ITEM_5}"
    assert _scoring_lines(lines) == [
        f"        scoring command (member {position} of 2: {fv}): {_SAID}"
    ]


def test_manifest_json_output_carries_the_disclosure(tmp_path, capsys):
    sta, fv = _sta_and_command_fv(tmp_path)
    manifest = _manifest_file(tmp_path, 5, sta, fv)

    assert main(["signoff", "--manifest", manifest, "--format", "json"]) == 3

    report = json.loads(capsys.readouterr().out)
    item = next(item for item in report["items"] if item["id"] == 5)
    assert item["status"] == "met"
    assert item["citations"][1]["scoring_command"] == _DISCLOSURE
    assert item["citations_graded"][1]["scoring_command"] == _DISCLOSURE


def test_failing_command_scored_member_is_disclosed_in_an_unmet_item(tmp_path, capsys):
    sta = _sta(tmp_path)
    fv = _write(tmp_path, "fv.json", _command_report(status="fail"))

    item = _item(tmp_path, 5, sta, fv)

    assert (item["status"], item["reason"]) == ("unmet", "check_failed")
    assert item["citation"] is None
    assert item["citations_graded"][1]["scoring_command"] == _DISCLOSURE
    assert item["detail"]["cited_evidence"]["scoring_command"] == _DISCLOSURE
    assert item["detail"]["failed_citations"] == [fv]
    assert _scoring_lines(_item_5_text(tmp_path, capsys, sta, fv)) == [
        f"        scoring command (member 2 of 2: {fv}): {_SAID}"
    ]


def test_unmet_by_another_member_still_discloses_the_passing_command_scored_one(
    tmp_path, capsys
):
    sta = _write(tmp_path, "sta.json", _failing_sta())
    fv = _write(tmp_path, "fv.json", _command_report())

    item = _item(tmp_path, 5, sta, fv)

    assert (item["status"], item["reason"]) == ("unmet", "check_failed")
    assert item["detail"]["failed_citations"] == [sta]
    assert "scoring_command" not in item["detail"]["cited_evidence"]
    assert item["citations_graded"][1] == {
        "citation": fv,
        "status": "met",
        "reason": None,
        "content_hash": None,
        "input_verified": None,
        "scoring_command": _DISCLOSURE,
    }
    lines = _item_5_text(tmp_path, capsys, sta, fv)
    assert lines[0] == f"[UNMET] {_ITEM_5}"
    assert lines[1] == "        reason: check_failed"
    assert _scoring_lines(lines) == [
        f"        scoring command (member 2 of 2: {fv}): {_SAID}"
    ]


def test_unmet_single_citation_discloses_from_its_cited_evidence(tmp_path, capsys):
    fv = _write(tmp_path, "fv.json", _command_report(status="fail"))

    item = _item(tmp_path, 7, fv)

    assert (item["status"], item["reason"]) == ("unmet", "check_failed")
    assert item["detail"]["cited_evidence"]["scoring_command"] == _DISCLOSURE
    assert (
        main(
            [
                "signoff",
                "--manifest",
                _manifest_file(tmp_path, 7, fv),
                "--format",
                "text",
            ]
        )
        == 3
    )
    lines = capsys.readouterr().out.split("\n")
    reason = lines.index("        reason: check_failed")
    assert lines[reason + 1] == f"        scoring command: {_SAID}"
    assert _scoring_lines(lines) == [f"        scoring command: {_SAID}"]


def test_a_cocotb_citation_renders_a_tier_item_exactly_as_before(tmp_path, capsys):
    sta = _sta(tmp_path)
    fv = _write(tmp_path, "fv.json", FUNCTIONAL_VERIFICATION_PASS_ENVELOPE)

    item = _digital_item_5(tmp_path, [sta, fv])

    assert item["status"] == "met"
    assert item["citations"][1] == {
        "file": fv,
        "command": None,
        "kind": "functional-verification",
        "check_status": "pass",
        "content_hash": None,
        "input_verified": None,
        "exit_status": 0,
    }
    assert item["citations_graded"][1] == {
        "citation": fv,
        "status": "met",
        "reason": None,
        "content_hash": None,
        "input_verified": None,
    }
    assert _item_5_text(tmp_path, capsys, sta, fv) == [
        f"[MET  ] {_ITEM_5}",
        f"        cite: {sta} (kind=sta, status=ok, content_hash=sha256:routeddef, "
        "exit_status=0)",
        "        input: not re-hashed (content_hash compared against this envelope's "
        "own claim only -- the artifact itself was not read)",
    ]


_ROW_BREAKERS = ["\n", "\r", "\x1b", "\u2028", "\u2029"]


def _render(tmp_path, capsys, mode: str, report: str) -> tuple[int, list[str], dict]:
    """The ``--format text`` report citing ``report``: its exit code, its
    lines, and the ``scoring_command`` block its JSON carries."""
    if mode == "aggregation":
        code = main(["signoff", report, "--format", "text"])
        block = build_signoff([report])["checks"][0]["detail"]["scoring_command"]
    else:
        sta = _sta(tmp_path)
        code = main(
            [
                "signoff",
                "--manifest",
                _manifest_file(tmp_path, 5, sta, report),
                "--format",
                "text",
            ]
        )
        block = _item(tmp_path, 5, sta, report)["citations"][1]["scoring_command"]
    return code, capsys.readouterr().out.split("\n"), block


@pytest.mark.parametrize("mode", ["aggregation", "manifest"])
@pytest.mark.parametrize("row_breaker", _ROW_BREAKERS, ids=map(repr, _ROW_BREAKERS))
def test_control_character_in_argv_adds_no_text_row(
    tmp_path, capsys, mode, row_breaker
):
    argv = ["runner", f"a{row_breaker}b", "replay"]
    report = _write(tmp_path, "fv.json", _command_report(argv))
    plain = _write(tmp_path, "plain.json", _command_report(["runner", "a b", "replay"]))

    code, lines, block = _render(tmp_path, capsys, mode, report)
    plain_code, plain_lines, _ = _render(tmp_path, capsys, mode, plain)

    assert code == plain_code == {"aggregation": 0, "manifest": 3}[mode]
    assert len(lines) == len(plain_lines)
    text = "\n".join(lines)
    if row_breaker != "\n":
        assert row_breaker not in text
    assert f"runner 'a{repr(row_breaker)[1:-1]}b' replay" in text
    assert block["argv"] == argv


@pytest.mark.parametrize(
    "environment",
    [{}, {"command": None}, {"command": {"exit_code": 0}}, {"command": ["python3"]}],
    ids=["no-command", "null-command", "no-argv", "argv-not-a-list"],
)
def test_report_recording_no_argv_still_says_who_scored_it(
    tmp_path, capsys, environment
):
    report = _command_report()
    report["environment"] = {
        "engine": "command",
        "engine_version": None,
        "sdf": None,
        **environment,
    }
    path = _write(tmp_path, "fv.json", report)

    check = build_signoff([path])["checks"][0]

    assert check["passed"] is True
    assert check["detail"]["scoring_command"] == {
        "argv": None,
        "statement": COMMAND_SCORER_STATEMENT,
    }
    assert main(["signoff", path, "--format", "text"]) == 0
    assert (
        f"(scoring command: (argv not recorded) -- {COMMAND_SCORER_STATEMENT})"
        in capsys.readouterr().out
    )


def test_disclosure_applies_to_a_command_engine_functional_report_only():
    assert command_scorer_disclosure(
        "functional-verification", {"engine": "command"}
    ) == {"scoring_command": {"argv": None, "statement": COMMAND_SCORER_STATEMENT}}
    assert command_scorer_disclosure("functional-verification", _command_report()) == {
        "scoring_command": _DISCLOSURE
    }
    assert (
        command_scorer_disclosure(
            "functional-verification", FUNCTIONAL_VERIFICATION_PASS_ENVELOPE
        )
        == {}
    )
    assert command_scorer_disclosure("sim", {"engine": "command"}) == {}


def test_graded_member_copies_the_disclosure_from_its_citation():
    assert graded_command_scorer(None) == {}
    assert graded_command_scorer({"kind": "sta"}) == {}
    assert graded_command_scorer({"scoring_command": _DISCLOSURE}) == {
        "scoring_command": _DISCLOSURE
    }
