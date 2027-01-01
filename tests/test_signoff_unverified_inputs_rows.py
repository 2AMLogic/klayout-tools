"""``unverified_inputs`` row by row (issue #12416): the citation shapes the
fixture-based cases in ``test_signoff_unverified_inputs.py`` do not reach --
other kinds, legacy ``pex`` envelopes, an input with no recorded digest, a
stale include, and the text of a row that names no path.
"""

from __future__ import annotations

from klayout_tools.cli.signoff_input_text import print_unverified_inputs
from klayout_tools.signoff_unverified_inputs import (
    unverified_input_lines,
    unverified_inputs,
)


def _met_item(citation, **extra) -> dict:
    return {"status": "met", "citation": citation, **extra}


def _pex_citation(**overrides) -> dict:
    return {
        "file": "p.json",
        "command": None,
        "kind": "pex",
        "content_hash": "sha256:l",
        "input_verified": True,
        **overrides,
    }


def test_other_kinds_and_unmet_items_carry_no_summary():
    drc = {"file": "d.json", "command": None, "kind": "drc", "input_verified": False}
    assert unverified_inputs(_met_item(drc)) == {}
    assert unverified_inputs(_met_item(None)) == {}
    assert unverified_inputs(_met_item(None, citations=[None, "no citation"])) == {}
    # Only a `met` row carries it, whatever citation a demoted row kept.
    stale = _pex_citation(input_verified=False)
    assert unverified_inputs(_met_item(stale)) != {}
    assert unverified_inputs({**_met_item(stale), "status": "unmet"}) == {}


def test_legacy_pex_citation_reads_its_layout_from_input_verified():
    """No `pex_inputs` and no `pex_layout_verified` (a pre-#2875 envelope):
    `input_verified` is then the layout's own result."""
    assert unverified_inputs(_met_item(_pex_citation())) == {}
    changed = unverified_inputs(_met_item(_pex_citation(input_verified=False)))
    assert [
        (r["role"], r["status"]) for r in changed["unverified_inputs"]["inputs"]
    ] == [("layout", "stale")]
    unread = unverified_inputs(_met_item(_pex_citation(input_verified=None)))
    assert [
        (r["role"], r["status"]) for r in unread["unverified_inputs"]["inputs"]
    ] == [("layout", "unverifiable")]


def test_an_input_with_no_recorded_digest_is_not_listed():
    """`content_hash: null` already says nothing was recorded to compare."""
    citation = _pex_citation(content_hash=None, input_verified=None)
    assert unverified_inputs(_met_item(citation)) == {}


def test_a_stale_include_does_not_blame_the_top_deck():
    """`input_verified` is `false` by the fold alone, so the deck's own
    result is not known and the summary names only the include."""
    citation = {
        "file": None,
        "command": "klt sim deck.spice",
        "kind": "sim",
        "content_hash": "sha256:d",
        "input_verified": False,
        "sim_closure": {
            "status": "stale",
            "includes": 2,
            "stale": [{"path": "a.spice", "recorded": "1", "actual": "2"}],
            "unverifiable": [{"path": None, "reason": "unresolvable_scope"}],
        },
    }
    summary = unverified_inputs(_met_item(citation))["unverified_inputs"]
    assert [(r["role"], r["path"], r["status"]) for r in summary["inputs"]] == [
        ("include", "a.spice", "stale"),
        ("include", None, "unverifiable"),
    ]
    assert {r["citation"] for r in summary["inputs"]} == {"klt sim deck.spice"}


def test_text_lines_escape_nothing_themselves_and_name_an_unnamed_path():
    item = {
        "unverified_inputs": {
            "stale": 0,
            "unverifiable": 1,
            "inputs": [
                {
                    "member": 1,
                    "citation": "s.json",
                    "kind": "sim",
                    "role": "include",
                    "path": None,
                    "status": "unverifiable",
                    "reason": "unresolvable_scope",
                }
            ],
        },
    }
    assert unverified_input_lines(item) == [
        "unverified inputs: 0 changed, 1 not compared",
        "  NOT COMPARED include (unnamed) -- unresolvable_scope",
    ]
    assert unverified_input_lines({"status": "met"}) == []


def test_printed_lines_escape_the_report_and_manifest_text(capsys):
    """A path or label with an ESC or a line break stays on its own row."""
    stale = _pex_citation(
        file="caf\u00e9\nrun\x1b.json",
        input_verified=False,
        pex_layout_verified=True,
        pex_inputs=[
            {"role": "reference_netlist", "path": "d\nut.spice", "status": "stale"}
        ],
    )
    item = _met_item(stale, citations=[stale, _pex_citation(file="ok.json")])
    item.update(unverified_inputs(item))

    print_unverified_inputs(item)

    assert capsys.readouterr().out.splitlines() == [
        "        unverified inputs: 1 changed, 0 not compared",
        "          CHANGED reference_netlist d\\nut.spice -- recorded hash no longer "
        "matches (member 1 of 2: caf\u00e9\\nrun\\x1b.json)",
    ]
    print_unverified_inputs(_met_item(_pex_citation()))
    assert capsys.readouterr().out == ""
