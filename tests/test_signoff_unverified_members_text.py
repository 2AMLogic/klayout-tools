"""``--format text`` lists every list member whose input changed (issue #8341).

The ``cite:``/``input:`` lines describe only an item's primary citation, so
an ``input_verified: false`` on a later ``citations_graded[]`` entry was
visible only in the JSON: the reproduced control (two ``kind=sim`` reports
under T1 item 5, the second one's include edited) rendered one ``cite:``
line reading "matches" and no ``CHANGED`` anywhere.

Grading is untouched (docs/cli/signoff.md, "No verdict changes"): every
case asserts item 5 still grades ``met`` with ``reason: None``. Every case
also renders through ``klt signoff --format text``, the public formatter,
and the unchanged shapes are compared byte-for-byte against the renderer
with the new helper disabled -- i.e. the output before this change.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from klayout_tools.cli import main, signoff_cmd
from klayout_tools.cli.signoff_tier_text import print_unverified_graded_citations
from test_signoff import SIM_PASS_ENVELOPE, _hash_of

SUB = ".subckt divider in out\nR1 in out 1k\nR2 out 0 1k\n.ends\n"
MEMBER_LINE = "input CHANGED (member"


def _flag(position: int, total: int, label) -> str:
    return (
        f"        input CHANGED (member {position} of {total}): {label}"
        " -- recorded hash no longer matches"
    )


def _hex(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sim_member(root: Path, name: str) -> Path:
    """A passing sim report ``<name>.json`` over ``<name>.spice``, which
    includes ``<name>_sub.spice``; both closure entries recorded as now."""
    deck = root / f"{name}.spice"
    sub = root / f"{name}_sub.spice"
    sub.write_text(SUB)
    deck.write_text(f".include {sub.name}\nV1 in 0 1.8\nXD in out divider\n")
    envelope = {
        **SIM_PASS_ENVELOPE,
        "netlist": {"path": deck.name, "scope": "repo"},
        "environment": {
            "netlist_closure": [
                {"path": p.name, "scope": "repo", "sha256": _hex(p)}
                for p in (deck, sub)
            ]
        },
        "provenance": {
            **SIM_PASS_ENVELOPE["provenance"],
            "input": {"content_hash": _hash_of(deck), "role": "netlist"},
        },
    }
    report = root / f"{name}.json"
    report.write_text(json.dumps(envelope))
    return report


def _edit_include(root: Path, name: str) -> None:
    """The 1 kOhm -> 2 kOhm edit from the issue's control, after the report."""
    sub = root / f"{name}_sub.spice"
    sub.write_text(SUB.replace("R2 out 0 1k", "R2 out 0 2k"))


def _signoff(root: Path, evidence, fmt: str, capsys) -> tuple[str, int]:
    manifest = root / "manifest.json"
    manifest.write_text(
        json.dumps({"block": "b", "kind": "analog", "evidence": {"5": evidence}})
    )
    try:
        code = main(
            [
                "signoff",
                "--manifest",
                str(manifest),
                "--repo-root",
                str(root),
                "--format",
                fmt,
            ]
        )
    except SystemExit as exc:
        code = exc.code
    return capsys.readouterr().out, code


def _item5(root: Path, evidence, capsys) -> dict:
    out, _ = _signoff(root, evidence, "json", capsys)
    item = next(
        i for i in json.loads(out)["items"] if i["id"] == 5 and i["tier"] == "T1"
    )
    assert item["status"] == "met" and item["reason"] is None, item
    return item


def _item5_text(out: str) -> list[str]:
    """Item 5's block of the text report: its header through the next item."""
    lines = out.splitlines()
    start = next(n for n, line in enumerate(lines) if "] T1 #5 " in line)
    end = next(
        (n for n in range(start + 1, len(lines)) if lines[n].startswith("[")),
        len(lines),
    )
    return lines[start:end]


def _without_helper(monkeypatch, root, evidence, capsys) -> tuple[str, int]:
    with monkeypatch.context() as patch:
        patch.setattr(
            signoff_cmd, "print_unverified_graded_citations", lambda item: None
        )
        return _signoff(root, evidence, "text", capsys)


def test_clean_first_stale_second_is_disclosed(tmp_path, capsys):
    """The reported shape: a verified primary hid a stale second member."""
    a, b = _sim_member(tmp_path, "sim_a"), _sim_member(tmp_path, "sim_b")
    _edit_include(tmp_path, "sim_b")
    evidence = [str(a), str(b)]

    graded = _item5(tmp_path, evidence, capsys)["citations_graded"]
    assert [g["input_verified"] for g in graded] == [True, False]

    out, _ = _signoff(tmp_path, evidence, "text", capsys)
    block = _item5_text(out)
    flagged = [line for line in block if MEMBER_LINE in line]
    assert flagged == [_flag(2, 2, b)]
    assert (
        "        input: re-hashed the artifact this envelope names -- matches" in block
    )


@pytest.mark.parametrize(
    ("filename", "display_name"),
    [
        ("primary.json", "primary.json"),
        pytest.param(
            "café\nrun.json",
            r"café\nrun.json",
            marks=pytest.mark.skipif(
                os.name == "nt", reason="Windows forbids LF in filenames"
            ),
        ),
    ],
)
def test_stale_first_is_disclosed_by_both_lines(
    tmp_path, capsys, filename, display_name
):
    """Order no longer matters: the stale primary keeps its own CHANGED
    ``input:`` line and is also counted as a member -- repeated on purpose,
    so the member lines alone give the full count in any order."""
    a = _sim_member(tmp_path, "sim_a").rename(tmp_path / filename)
    b = _sim_member(tmp_path, "sim_b")
    _edit_include(tmp_path, "sim_a")
    evidence = [str(a), str(b)]

    item = _item5(tmp_path, evidence, capsys)
    assert item["citation"]["file"] == str(a)
    assert [g["input_verified"] for g in item["citations_graded"]] == [False, True]

    out, _ = _signoff(tmp_path, evidence, "text", capsys)
    block = _item5_text(out)
    label = tmp_path / display_name
    assert [line for line in block if MEMBER_LINE in line] == [_flag(1, 2, label)]
    assert any(line.startswith(f"        cite: {label} (kind=sim,") for line in block)
    assert any(
        line.startswith("        input: CHANGED") and "sim_a_sub.spice" in line
        for line in block
    )


def test_two_stale_members_name_both_labels(tmp_path, capsys):
    a, b, c = (_sim_member(tmp_path, f"sim_{x}") for x in "abc")
    _edit_include(tmp_path, "sim_a")
    _edit_include(tmp_path, "sim_c")
    evidence = [str(a), str(b), str(c)]

    graded = _item5(tmp_path, evidence, capsys)["citations_graded"]
    assert [g["input_verified"] for g in graded] == [False, True, False]

    out, _ = _signoff(tmp_path, evidence, "text", capsys)
    assert [line for line in _item5_text(out) if MEMBER_LINE in line] == [
        _flag(1, 3, a),
        _flag(3, 3, c),
    ]


def test_changed_member_label_escapes_controls_on_one_line(capsys):
    label = "café\nrun\x1b.json"
    member = {"citation": label, "input_verified": False}
    print_unverified_graded_citations(
        {"citations_graded": [{"input_verified": True}, member]}
    )

    assert capsys.readouterr().out == _flag(2, 2, r"café\nrun\x1b.json") + "\n"
    assert member["citation"] == label


def test_all_verified_list_renders_as_before(tmp_path, capsys, monkeypatch):
    evidence = [
        str(_sim_member(tmp_path, "sim_a")),
        str(_sim_member(tmp_path, "sim_b")),
    ]
    _item5(tmp_path, evidence, capsys)

    before = _without_helper(monkeypatch, tmp_path, evidence, capsys)
    after = _signoff(tmp_path, evidence, "text", capsys)
    assert after == before
    assert MEMBER_LINE not in after[0]


@pytest.mark.parametrize("stale", [False, True])
def test_single_citation_item_renders_as_before(tmp_path, capsys, monkeypatch, stale):
    """No ``citations_graded`` on a single-citation item: nothing added,
    including when its one input changed (the existing ``input:`` line
    already says so)."""
    report = _sim_member(tmp_path, "sim_a")
    if stale:
        _edit_include(tmp_path, "sim_a")
    assert "citations_graded" not in _item5(tmp_path, str(report), capsys)

    before = _without_helper(monkeypatch, tmp_path, str(report), capsys)
    after = _signoff(tmp_path, str(report), "text", capsys)
    assert after == before
    assert MEMBER_LINE not in after[0]
    assert ("input: CHANGED" in after[0]) is stale


def test_exit_code_and_json_do_not_depend_on_the_text_line(
    tmp_path, capsys, monkeypatch
):
    a, b = _sim_member(tmp_path, "sim_a"), _sim_member(tmp_path, "sim_b")
    _edit_include(tmp_path, "sim_b")
    evidence = [str(a), str(b)]

    json_after = _signoff(tmp_path, evidence, "json", capsys)
    with monkeypatch.context() as patch:
        patch.setattr(
            signoff_cmd, "print_unverified_graded_citations", lambda item: None
        )
        json_before = _signoff(tmp_path, evidence, "json", capsys)
    assert json_after == json_before
    assert _signoff(tmp_path, evidence, "text", capsys)[1] == json_after[1]


def test_none_and_true_members_are_not_flagged_and_unmet_items_still_list(capsys):
    """Direct on the helper: ``None`` is not ``False``, and an unmet list
    item (no primary ``citation`` at all) still discloses its member."""
    print_unverified_graded_citations(
        {
            "status": "unmet",
            "citation": None,
            "citations_graded": [
                {"citation": "x.json", "status": "met", "input_verified": None},
                {"citation": "y.json", "status": "met", "input_verified": True},
                {"citation": "z.json", "status": "unmet", "input_verified": False},
            ],
        }
    )
    assert capsys.readouterr().out == (_flag(3, 3, "z.json") + "\n")
    print_unverified_graded_citations({"citation": None})
    assert capsys.readouterr().out == ""
