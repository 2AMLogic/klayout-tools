"""``items[].unverified_inputs``: a ``met`` item names every recorded input
of its ``pex`` and ``sim`` citations that did not verify (issue #12416).

The per-citation results were already there (``input_verified``,
``pex_layout_verified``, ``pex_inputs[]``, ``sim_closure``), but nothing at
the item said a ``met`` rested on an input that changed or could not be
checked, and ``--format text`` printed only the primary citation's lines: an
unverifiable second ``pex`` report, or a simulation whose include had been
moved away, rendered nothing but "matches".

Disclosure only. Every case grades through ``klt signoff --manifest`` in a
real git checkout with the cited files tracked, and asserts the item is still
``met`` with ``reason: None``. The ``--check`` cases are in
``test_signoff_unverified_inputs_check.py`` and the citation shapes no
fixture here reaches in ``test_signoff_unverified_inputs_rows.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools.cli import main
from test_output import _stdout_of
from test_signoff import _full_t1_evidence, _hash_of, _manifest, _write
from test_signoff_input_index_basis import _git, _git_checkout
from test_signoff_pex_layout_verified import _pex, _sha
from test_signoff_sim_closure import DECK, SUB, _circuit, _entry, _sim_report

HEADER = "        unverified inputs: "
CHANGED = "CHANGED"
NOT_COMPARED = "NOT COMPARED"


def _track(repo: Path) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "evidence")


def _signoff(repo: Path, evidence: dict, fmt: str, capsys) -> tuple[str, int]:
    manifest = repo / "manifest.json"
    manifest.write_text(
        json.dumps({"block": "b", "kind": "analog", "evidence": evidence})
    )
    args = ["signoff", "--manifest", str(manifest), "--repo-root", str(repo)]
    try:
        code = main([*args, "--format", fmt])
    except SystemExit as exc:
        code = exc.code
    return capsys.readouterr().out, code


def _report(repo: Path, evidence: dict, capsys) -> tuple[dict, int]:
    out, code = _signoff(repo, evidence, "json", capsys)
    return json.loads(out), code


def _met(repo: Path, evidence: dict, item_id: int, capsys) -> dict:
    """The graded T1 ``item_id``, asserted ``met`` with no reason."""
    report, _ = _report(repo, evidence, capsys)
    item = next(i for i in report["items"] if i["id"] == item_id and i["tier"] == "T1")
    assert item["status"] == "met" and item["reason"] is None, item
    return item


def _block(repo: Path, evidence: dict, item_id: int, capsys) -> list[str]:
    """Item ``item_id``'s lines of the text report, header to next item."""
    lines = _signoff(repo, evidence, "text", capsys)[0].splitlines()
    start = next(n for n, line in enumerate(lines) if f"] T1 #{item_id} " in line)
    end = next(
        (n for n in range(start + 1, len(lines)) if lines[n].startswith("[")),
        len(lines),
    )
    return lines[start:end]


def _summary_lines(block: list[str]) -> list[str]:
    """The header and the rows beneath it, as printed."""
    start = next((n for n, line in enumerate(block) if line.startswith(HEADER)), None)
    if start is None:
        return []
    end = start + 1
    while end < len(block) and block[end].startswith("          "):
        end += 1
    return block[start:end]


def _rows(item: dict) -> list[tuple]:
    return [
        (row["member"], row["role"], row["status"], row["reason"])
        for row in item["unverified_inputs"]["inputs"]
    ]


# --------------------------------------------------------------------------- #
# Item 7: one `pex` citation.
# --------------------------------------------------------------------------- #


def _pex_pin(pex: str, files: dict) -> dict:
    return {"file": pex, "content_hash": _sha(files["layout.oas"])}


@pytest.fixture
def repo(tmp_path):
    return _git_checkout(tmp_path)


def test_fully_verified_pex_item_has_no_summary(repo, capsys):
    pex, files = _pex(repo / "a")
    _track(repo)
    evidence = {"7": _pex_pin(pex, files)}

    item = _met(repo, evidence, 7, capsys)

    assert item["citation"]["input_verified"] is True
    assert "unverified_inputs" not in item
    assert _summary_lines(_block(repo, evidence, 7, capsys)) == []


def test_non_string_pex_path_is_null_only_in_the_summary(repo, capsys):
    pex, files = _pex(repo / "a")
    envelope = json.loads(Path(pex).read_text())
    envelope["testbenches"][0]["request"] = 7
    Path(pex).write_text(json.dumps(envelope))
    _track(repo)

    item = _met(repo, {"7": _pex_pin(pex, files)}, 7, capsys)

    role = "testbenches[0].request"
    assert item["citation"]["pex_inputs"][0] == {
        "role": role,
        "path": 7,
        "sha256": _sha(files["req.json"]),
        "status": "unverifiable",
    }
    summary = item["unverified_inputs"]
    assert (summary["stale"], summary["unverifiable"]) == (0, 1)
    assert _rows(item) == [(1, role, "unverifiable", None)]
    assert summary["inputs"][0]["path"] is None


def test_changed_dut_is_stale_and_does_not_imply_layout_drift(repo, capsys):
    pex, files = _pex(repo / "a")
    _track(repo)
    evidence = {"7": _pex_pin(pex, files)}
    original = files["dut.spice"].read_text()
    files["dut.spice"].write_text("edited\n")

    item = _met(repo, evidence, 7, capsys)

    # The existing per-citation details are untouched.
    assert item["citation"]["input_verified"] is False
    assert item["citation"]["pex_layout_verified"] is True
    summary = item["unverified_inputs"]
    assert (summary["stale"], summary["unverifiable"]) == (2, 0)
    assert _rows(item) == [
        (1, "testbenches[0].schematic_netlist", "stale", None),
        (1, "reference_netlist", "stale", None),
    ]
    assert {row["path"] for row in summary["inputs"]} == {str(files["dut.spice"])}
    assert {row["citation"] for row in summary["inputs"]} == {pex}
    assert {row["kind"] for row in summary["inputs"]} == {"pex"}

    lines = _summary_lines(_block(repo, evidence, 7, capsys))
    assert lines[0] == HEADER + "2 changed, 0 not compared"
    assert len(lines) == 3
    assert all(CHANGED in line and "dut.spice" in line for line in lines[1:])
    # No row, in either format, is about the layout (its path may say "layout").
    assert not any(f"{CHANGED} layout" in line for line in lines[1:])
    assert not any(NOT_COMPARED in line for line in lines[1:])

    # Restoring the bytes verifies again and the warning goes.
    files["dut.spice"].write_text(original)
    assert "unverified_inputs" not in _met(repo, evidence, 7, capsys)
    assert _summary_lines(_block(repo, evidence, 7, capsys)) == []


def test_changed_layout_beside_an_unverifiable_schematic_input_shows_both(repo, capsys):
    pex, files = _pex(repo / "a")
    _track(repo)
    files["layout.oas"].write_text("edited\n")
    files["dut.spice"].rename(repo / "moved.spice")
    # Unpinned: a pin would (rightly) still match the report's recorded hash.
    evidence = {"7": pex}

    item = _met(repo, evidence, 7, capsys)

    assert item["citation"]["input_verified"] is False
    assert _rows(item) == [
        (1, "layout", "stale", None),
        (1, "testbenches[0].schematic_netlist", "unverifiable", None),
        (1, "reference_netlist", "unverifiable", None),
    ]
    summary = item["unverified_inputs"]
    assert (summary["stale"], summary["unverifiable"]) == (1, 2)

    lines = _summary_lines(_block(repo, evidence, 7, capsys))
    assert lines[0] == HEADER + "1 changed, 2 not compared"
    assert lines[1] == f"          {CHANGED} layout -- recorded hash no longer matches"
    assert all(NOT_COMPARED in line and CHANGED not in line for line in lines[2:])
    assert len(lines) == 4


# --------------------------------------------------------------------------- #
# Item 7: a list of `pex` reports, one verified and one not, in either order.
# --------------------------------------------------------------------------- #


def _two_pex(repo: Path) -> tuple[dict, dict]:
    """``{name: pinned entry}`` and ``{name: files}`` for reports A and B."""
    entries, files = {}, {}
    for name in ("a", "b"):
        pex, files[name] = _pex(repo / name)
        entries[name] = _pex_pin(pex, files[name])
    _track(repo)
    return entries, files


@pytest.mark.parametrize("order", ["ab", "ba"])
def test_unverifiable_member_is_identified_in_either_order(repo, capsys, order):
    entries, files = _two_pex(repo)
    files["b"]["dut.spice"].rename(repo / "moved.spice")
    evidence = {"7": [entries[name] for name in order]}
    position = order.index("b") + 1

    item = _met(repo, evidence, 7, capsys)

    # The primary is the first member, under `citation` and `citations[0]`.
    assert item["citation"] == item["citations"][0]
    assert item["citation"]["file"] == entries[order[0]]["file"]
    summary = item["unverified_inputs"]
    assert (summary["stale"], summary["unverifiable"]) == (0, 2)
    assert _rows(item) == [
        (position, "testbenches[0].schematic_netlist", "unverifiable", None),
        (position, "reference_netlist", "unverifiable", None),
    ]
    assert {row["citation"] for row in summary["inputs"]} == {entries["b"]["file"]}

    lines = _summary_lines(_block(repo, evidence, 7, capsys))
    assert lines[0] == HEADER + "0 changed, 2 not compared"
    assert len(lines) == 3
    for line in lines[1:]:
        assert f"member {position} of 2" in line
        assert entries["b"]["file"] in line
        assert NOT_COMPARED in line and CHANGED not in line


def test_primary_member_counts_once(repo, capsys):
    """A stale primary sits under both `citation` and `citations[0]`; the
    summary reads each member once."""
    entries, files = _two_pex(repo)
    files["a"]["req.json"].write_text("edited\n")
    evidence = {"7": [entries["a"], entries["b"]]}

    item = _met(repo, evidence, 7, capsys)

    assert item["citation"]["input_verified"] is False
    assert item["citations"][0]["input_verified"] is False
    assert _rows(item) == [(1, "testbenches[0].request", "stale", None)]
    assert item["unverified_inputs"]["stale"] == 1
    lines = _summary_lines(_block(repo, evidence, 7, capsys))
    assert len(lines) == 2 and "member 1 of 2" in lines[1]


def test_changed_layout_and_unverifiable_inputs_of_a_later_member(repo, capsys):
    """The third reported case: text named a changed member and left its
    unverifiable inputs out."""
    entries, files = _two_pex(repo)
    files["b"]["dut.spice"].rename(repo / "moved.spice")
    files["b"]["layout.oas"].write_text("edited\n")
    evidence = {"7": [entries["a"]["file"], entries["b"]["file"]]}

    item = _met(repo, evidence, 7, capsys)

    assert [g["input_verified"] for g in item["citations_graded"]] == [True, False]
    assert _rows(item) == [
        (2, "layout", "stale", None),
        (2, "testbenches[0].schematic_netlist", "unverifiable", None),
        (2, "reference_netlist", "unverifiable", None),
    ]
    lines = _summary_lines(_block(repo, evidence, 7, capsys))
    assert lines[0] == HEADER + "1 changed, 2 not compared"
    assert sum(NOT_COMPARED in line for line in lines[1:]) == 2


# --------------------------------------------------------------------------- #
# Item 5: a `sim` citation's recorded includes.
# --------------------------------------------------------------------------- #


def _sim(repo: Path) -> dict:
    _circuit(repo)
    report = _sim_report(repo)
    _track(repo)
    return {"5": {"file": report, "content_hash": _hash_of(repo / "deck.spice")}}


def test_fully_verified_sim_item_has_no_summary(repo, capsys):
    evidence = _sim(repo)

    item = _met(repo, evidence, 5, capsys)

    assert item["citation"]["sim_closure"]["status"] == "verified"
    assert "unverified_inputs" not in item
    assert _summary_lines(_block(repo, evidence, 5, capsys)) == []


def test_non_string_include_path_and_reason_are_null_only_in_the_summary(repo, capsys):
    _circuit(repo)
    target, reason = ["sub.spice"], {"why": "not available"}
    include = {"target": target, "sha256": None, "unhashed_reason": reason}
    report = _sim_report(repo, closure=[_entry(repo, "deck.spice"), include])
    _track(repo)

    item = _met(repo, {"5": report}, 5, capsys)

    assert item["citation"]["sim_closure"]["unverifiable"] == [
        {"path": target, "reason": reason}
    ]
    summary = item["unverified_inputs"]
    assert (summary["stale"], summary["unverifiable"]) == (0, 1)
    assert _rows(item) == [(1, "include", "unverifiable", None)]
    assert summary["inputs"][0]["path"] is None


def test_missing_unicode_include_preserves_passing_exit_and_full_text(
    repo, monkeypatch
):
    evidence = _full_t1_evidence(repo)
    name = "sub-Ω.spice"
    (repo / name).write_text(SUB)
    deck = repo / "deck.spice"
    deck.write_text(DECK.replace("sub.spice", name), encoding="utf-8")
    report = _sim_report(repo, closure=[_entry(repo, deck.name), _entry(repo, name)])
    evidence["5"] = {"file": report, "content_hash": _hash_of(deck)}
    manifest = _write(repo, "manifest.json", _manifest(evidence=evidence))
    _track(repo)
    (repo / name).rename(repo / "moved.spice")
    argv = [
        "signoff",
        "--manifest",
        manifest,
        "--repo-root",
        str(repo),
        "--format",
        "text",
    ]

    utf8 = _stdout_of(monkeypatch, "utf-8", "surrogateescape")
    assert main(argv) == 0
    reference = utf8.getvalue().decode("utf-8")
    assert f"NOT COMPARED include {name} -- not_found" in reference
    assert reference.splitlines()[-1].startswith("build: klt ")

    legacy = _stdout_of(monkeypatch, "cp1252", "surrogateescape")
    assert main(argv) == 0
    assert legacy.getvalue() == reference.encode("cp1252", "backslashreplace")


def test_missing_include_is_not_compared_and_never_changed(repo, capsys):
    evidence = _sim(repo)
    (repo / "sub.spice").rename(repo / "moved.spice")

    item = _met(repo, evidence, 5, capsys)

    # The top deck still verifies; only the closure says `partial`.
    assert item["citation"]["input_verified"] is True
    assert item["citation"]["sim_closure"]["status"] == "partial"
    summary = item["unverified_inputs"]
    assert (summary["stale"], summary["unverifiable"]) == (0, 1)
    assert summary["inputs"] == [
        {
            "member": 1,
            "citation": evidence["5"]["file"],
            "kind": "sim",
            "role": "include",
            "path": "sub.spice",
            "status": "unverifiable",
            "reason": "not_found",
        }
    ]

    block = _block(repo, evidence, 5, capsys)
    lines = _summary_lines(block)
    assert lines[0] == HEADER + "0 changed, 1 not compared"
    assert len(lines) == 2
    assert NOT_COMPARED in lines[1] and "sub.spice" in lines[1]
    assert "not_found" in lines[1]
    assert not any(CHANGED in line for line in block)

    # Restored: verified again, no warning.
    (repo / "moved.spice").rename(repo / "sub.spice")
    assert "unverified_inputs" not in _met(repo, evidence, 5, capsys)
    assert _summary_lines(_block(repo, evidence, 5, capsys)) == []


def test_changed_include_is_stale_with_the_top_deck_unchanged(repo, capsys):
    evidence = _sim(repo)
    (repo / "sub.spice").write_text(SUB.replace("R2 out 0 1k", "R2 out 0 2k"))

    item = _met(repo, evidence, 5, capsys)

    assert item["citation"]["input_verified"] is False
    assert item["citation"]["sim_closure"]["status"] == "stale"
    assert _rows(item) == [(1, "include", "stale", None)]
    assert item["unverified_inputs"]["inputs"][0]["path"] == "sub.spice"

    lines = _summary_lines(_block(repo, evidence, 5, capsys))
    assert lines[0] == HEADER + "1 changed, 0 not compared"
    assert CHANGED in lines[1] and "sub.spice" in lines[1]
    assert NOT_COMPARED not in lines[1]


def test_changed_top_deck_beside_a_missing_include_shows_both(repo, capsys):
    _circuit(repo)
    report = _sim_report(repo)
    _track(repo)
    (repo / "deck.spice").write_text("* edited\n")
    (repo / "sub.spice").rename(repo / "moved.spice")

    item = _met(repo, {"5": report}, 5, capsys)

    assert _rows(item) == [
        (1, "netlist", "stale", None),
        (1, "include", "unverifiable", "not_found"),
    ]


# --------------------------------------------------------------------------- #
# Grading is untouched.
# --------------------------------------------------------------------------- #


def test_a_wrong_pin_still_fails_with_stale_evidence(repo, capsys):
    pex, files = _pex(repo / "a")
    _track(repo)
    files["dut.spice"].write_text("edited\n")
    evidence = {"7": {"file": pex, "content_hash": "sha256:" + "0" * 64}}

    report, code = _report(repo, evidence, capsys)

    item = next(i for i in report["items"] if i["id"] == 7)
    assert (item["status"], item["reason"]) == ("unmet", "stale_evidence")
    assert item["citation"] is None
    assert "unverified_inputs" not in item
    assert code == 3


def test_the_summary_changes_no_grade_count_or_exit_code(repo, capsys, monkeypatch):
    """The same manifest graded with the summary disabled differs only by
    the summary key itself."""
    from klayout_tools import signoff

    entries, files = _two_pex(repo)
    files["b"]["dut.spice"].rename(repo / "moved.spice")
    _circuit(repo)
    sim = _sim_report(repo)
    _git(repo, "add", "-A")
    (repo / "sub.spice").write_text(SUB + "* edited\n")
    evidence = {"7": [entries["a"], entries["b"]], "5": sim}

    after, code_after = _report(repo, evidence, capsys)
    with monkeypatch.context() as patch:
        patch.setattr(signoff, "with_unverified_inputs", lambda items: items)
        before, code_before = _report(repo, evidence, capsys)

    assert code_after == code_before == 3  # the uncited items are unmet
    flagged = [i["id"] for i in after["items"] if "unverified_inputs" in i]
    assert flagged == [5, 7]
    stripped = {
        **after,
        "items": [
            {k: v for k, v in i.items() if k != "unverified_inputs"}
            for i in after["items"]
        ],
    }
    assert stripped == before
    assert after["t1_met_count"] == before["t1_met_count"] == 2
