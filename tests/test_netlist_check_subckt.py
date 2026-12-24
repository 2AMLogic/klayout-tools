"""`klt netlist --block --check --subckt NAME`: check one cell of a committed
multi-cell deck (issue #10851).

A deck that concatenates several independently exported `--block` cells
cannot be checked whole: against any one schematic it reports `drifted`,
because the file holds the other cells too. The selector narrows the verdict
to the named top-level definition on both sides and leaves the rest of the
deck -- other blocks, deck-level cards, comments -- to the caller. These
cases run the real local export/check path against the stub `xschem`, with
one skip-gated case against a real `xschem` as the oracle. The scan that
locates the definition is `tests/test_netlist_subckt.py`; the CLI surface is
`tests/test_netlist_check_subckt_cli.py`.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools._provenance import content_hash_bytes
from klayout_tools.netlist import NetlistError, run_netlist
from test_netlist import _STUB_NONZERO_EXIT, _write_stub
from test_netlist_block_port_order import _sheet, _symbol, _write_real_fixtures

_PINS = (("iopin.sym", "vdda"), ("iopin.sym", "vssa"))
_SELECT = ("--block", "--check", "--subckt", "cell")

#: What the stub xschem exports for ``cell.sch``: testbench-shaped, as the
#: ``--block`` transform expects.
_FRESH = (
    "**.subckt cell vdda vssa\nM1 vdda vssa vssa vssa nfet w=1 l=0.15\n**.ends\n.end"
)
_CELL = ".subckt cell vdda vssa\nM1 vdda vssa vssa vssa nfet w=1 l=0.15\n.ends\n"
_OTHER = ".subckt amp vin vout vdda vssa\nR1 vin vout 1k\n.ends\n"


def _deck(*, cell: str = _CELL, other: str = _OTHER, after: str = "") -> str:
    """A committed library deck. ``cell`` sits on lines 6-8; the header
    comment, the other block and the deck-level ``.param`` after it are
    everything the selector must leave out of the verdict."""
    return (
        "** library of exported cells\n"
        + other
        + "\n"
        + cell
        + "\n.param TEMP=27\n"
        + after
    )


@pytest.fixture
def argv_log(tmp_path, monkeypatch):
    """Same contract as test_netlist.py's fixture: stubs log their argv here."""
    log = tmp_path / "argv.log"
    monkeypatch.setenv("ARGV_LOG", str(log))
    return log


def _check(
    tmp_path,
    monkeypatch,
    *,
    committed: str | None,
    fresh: str = _FRESH,
    subckt: str | None = "cell",
    symbol: tuple[str, ...] | None = None,
    ignore_comments: bool = False,
):
    """A stubbed ``--block --check`` run; returns ``(report, output path)``."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    schematic = tmp_path / "cell.sch"
    schematic.write_text(_sheet(_PINS), encoding="utf-8")
    if symbol is not None:
        (tmp_path / "cell.sym").write_text(_symbol(symbol), encoding="utf-8")
    monkeypatch.setenv("NETLIST_BODY", fresh)
    binary = _write_stub(tmp_path, _STUB_NONZERO_EXIT)
    output = tmp_path / "library.spice"
    if committed is not None:
        output.write_text(committed, encoding="utf-8")
    report = run_netlist(
        str(schematic),
        str(output),
        check=True,
        block=True,
        xschem_binary=binary,
        subckt=subckt,
        ignore_comments=ignore_comments,
    )
    return report, output


def _side(report: dict, side: str) -> dict:
    return report["drift"]["selection"][side]


def test_one_definition_of_a_multi_cell_deck_is_matched(
    tmp_path, argv_log, monkeypatch
):
    deck = _deck()
    report, output = _check(tmp_path, monkeypatch, committed=deck)

    assert report["status"] == "match"
    assert report["drift"]["selection"] == {
        "subckt": "cell",
        "scope": "subckt",
        "committed": {"lines": [6, 8], "problem": None},
        "regenerated": {"lines": [1, 3], "problem": None},
    }
    assert (report["drift"]["reason"], report["drift"]["diff"]) == (None, [])
    # A check never writes: the committed deck is byte-identical afterwards.
    assert output.read_text(encoding="utf-8") == deck


def test_the_same_deck_still_drifts_under_the_whole_file_check(
    tmp_path, argv_log, monkeypatch
):
    """The gap the selector closes, and the behaviour it leaves alone."""
    report, _ = _check(tmp_path, monkeypatch, committed=_deck(), subckt=None)

    assert report["status"] == "drifted"
    assert "selection" not in report["drift"]


@pytest.mark.parametrize(
    "edit",
    [
        _deck(other=".subckt amp vin vout\nR1 vin vout 2k\nC1 vin vout 1f\n.ends\n"),
        _deck(other=""),
        _deck(after=".subckt extra p q\n.ends\n"),
        _deck(after=".global VDD\n"),
    ],
    ids=["edited-block", "removed-block", "appended-block", "deck-card"],
)
def test_unrelated_blocks_and_deck_cards_do_not_reach_the_verdict(
    tmp_path, argv_log, monkeypatch, edit
):
    """Whatever the rest of the deck says, the selected cell's verdict and
    its compared hash are the same."""
    reference = _check(tmp_path / "a", monkeypatch, committed=_deck())[0]["drift"]
    variant = _check(tmp_path / "b", monkeypatch, committed=edit)[0]["drift"]

    assert (variant["reason"], variant["committed_present"]) == (None, True)
    assert variant["selection"]["committed"]["problem"] is None
    assert variant["compared_content_hash"] == reference["compared_content_hash"]


def test_a_changed_card_inside_the_definition_is_drifted(
    tmp_path, argv_log, monkeypatch
):
    deck = _deck(cell=_CELL.replace("w=1", "w=2"))
    report, output = _check(tmp_path, monkeypatch, committed=deck)
    drift = report["drift"]

    assert report["status"] == "drifted"
    assert drift["selection"]["committed"] == {"lines": [6, 8], "problem": None}
    assert (drift["compared_content_hash"], drift["subckt_port_order"]) == (None, [])
    # The diff is the definition's, not the deck's.
    diff = drift["diff"]
    assert any(line.startswith("-M1 vdda vssa vssa vssa nfet w=2") for line in diff)
    assert any(line.startswith("+M1 vdda vssa vssa vssa nfet w=1") for line in diff)
    assert not any("R1 vin" in line or "TEMP" in line for line in diff)
    assert "'.subckt cell' definition differs" in drift["reason"]
    assert output.read_text(encoding="utf-8") == deck


@pytest.mark.parametrize(
    "symbol", [("vdda", "vssa"), None], ids=["symbol", "no-symbol"]
)
def test_a_port_order_change_keeps_its_cause_and_diagnosis(
    tmp_path, argv_log, monkeypatch, symbol
):
    """The block's positional contract is diagnosed as it is by the whole-file
    check, symbol attribution included (issue #5473)."""
    deck = _deck(cell=_CELL.replace("cell vdda vssa", "cell vssa vdda"))
    report, _ = _check(tmp_path, monkeypatch, committed=deck, symbol=symbol)
    drift = report["drift"]

    assert report["status"] == "drifted"
    assert drift["subckt_port_order"] == [
        {
            "subckt": "cell",
            "committed": ["vssa", "vdda"],
            "regenerated": ["vdda", "vssa"],
        }
    ]
    assert "positional subckt-call callers" in drift["reason"]
    if symbol is not None:
        assert "sibling symbol cell.sym" in drift["reason"]
    else:
        assert "a different xschem build can order ports differently" in drift["reason"]


def test_the_definition_is_compared_through_the_usual_normalization(
    tmp_path, argv_log, monkeypatch
):
    """Continuation layout and checkout paths inside the definition are
    forgiven exactly as they are by the whole-file check."""
    cell = (
        ".subckt cell vdda\n+ vssa\n** sch_path: /other/checkout/cell.sch\n"
        "M1 vdda vssa vssa vssa nfet w=1\n+ l=0.15\n.ends\n"
    )
    fresh = _FRESH.replace(
        "**.subckt cell vdda vssa\n",
        "**.subckt cell vdda vssa\n** sch_path: /here/cell.sch\n",
    )
    report, _ = _check(tmp_path, monkeypatch, committed=_deck(cell=cell), fresh=fresh)
    drift = report["drift"]

    assert report["status"] == "match"
    assert (drift["layout_differs"], drift["path_comments_differ"]) == (True, True)


def test_ignore_comments_covers_the_comments_inside_the_definition(
    tmp_path, argv_log, monkeypatch
):
    deck = _deck(cell=_CELL.replace("M1", "** hand-written note\nM1"))
    plain = _check(tmp_path, monkeypatch, committed=deck)[0]["drift"]
    lenient = _check(tmp_path, monkeypatch, committed=deck, ignore_comments=True)[0][
        "drift"
    ]

    assert plain["reason"] is not None and plain["comments_differ"] is False
    assert (lenient["reason"], lenient["comments_differ"]) == (None, True)
    assert lenient["selection"]["committed"]["lines"] == [6, 9]


@pytest.mark.parametrize(
    ("cell", "problem", "words"),
    [
        ("", "not_found", "has no top-level '.subckt cell' definition"),
        (
            ".subckt cell a\n.ends\n.subckt cell b\n.ends\n",
            "duplicate",
            "more than once at the top level (lines 6, 8)",
        ),
        (".subckt cell a\n", "unterminated", "no matching .ends"),
        (
            ".subckt cell a\n.control\nrun\n.ends\n",
            "malformed",
            "'.control' block inside the committed deck's",
        ),
    ],
)
def test_a_committed_definition_that_cannot_be_selected_is_drifted(
    tmp_path, argv_log, monkeypatch, cell, problem, words
):
    """Nothing that cannot be located can match; the file is left alone."""
    deck = _deck(cell=cell)
    report, output = _check(tmp_path, monkeypatch, committed=deck)
    drift = report["drift"]

    assert report["status"] == "drifted"
    assert drift["committed_present"] is True
    assert _side(report, "committed") == {"lines": None, "problem": problem}
    assert _side(report, "regenerated") == {"lines": [1, 3], "problem": None}
    assert (drift["diff"], drift["compared_content_hash"]) == ([], None)
    assert words in drift["reason"]
    assert output.read_text(encoding="utf-8") == deck


@pytest.mark.parametrize(
    ("fresh", "problem"),
    [
        ("**.subckt other vdda vssa\n**.ends\n.end", "not_found"),
        ("* no subckt here\n.end", "not_found"),
        (".subckt cell a\n.ends\n.subckt cell b\n.ends\n", "duplicate"),
        ("**.subckt cell a\n.end", "unterminated"),
    ],
)
def test_a_fresh_export_without_one_definition_cannot_match(
    tmp_path, argv_log, monkeypatch, fresh, problem
):
    report, _ = _check(tmp_path, monkeypatch, committed=_deck(), fresh=fresh)

    assert report["status"] == "drifted"
    assert _side(report, "committed") == {"lines": [6, 8], "problem": None}
    assert _side(report, "regenerated") == {"lines": None, "problem": problem}
    assert "the regenerated export" in report["drift"]["reason"]


def test_the_committed_side_is_reported_first_when_both_fail(
    tmp_path, argv_log, monkeypatch
):
    report, _ = _check(
        tmp_path,
        monkeypatch,
        committed=_deck(cell=""),
        fresh="**.subckt other vdda vssa\n**.ends\n.end",
    )

    assert report["status"] == "drifted"
    assert _side(report, "committed") == {"lines": None, "problem": "not_found"}
    assert _side(report, "regenerated") == {"lines": None, "problem": "not_found"}
    assert report["drift"]["reason"].startswith("the committed deck")


def test_a_missing_committed_file_keeps_the_drift_contract(
    tmp_path, argv_log, monkeypatch
):
    report, output = _check(tmp_path, monkeypatch, committed=None)
    drift = report["drift"]

    assert report["status"] == "drifted"
    assert (drift["committed_present"], drift["committed_bytes"]) == (False, None)
    assert drift["committed_content_hash"] is None
    assert drift["reason"] == "no committed netlist at the output path"
    assert _side(report, "committed") == {"lines": None, "problem": "missing_file"}
    assert not output.exists()


def test_hashes_keep_their_documented_meaning(tmp_path, argv_log, monkeypatch):
    """``committed_*`` is the whole ``-o`` file; ``compared`` is the
    normalized definition alone, so it is the same for any deck holding this
    cell, whatever else the deck holds."""
    deck = _deck()
    report, _ = _check(tmp_path, monkeypatch, committed=deck)
    drift = report["drift"]
    other_deck = _deck(after=".subckt extra p q\n.ends\n")
    other = _check(tmp_path, monkeypatch, committed=other_deck)[0]["drift"]

    assert drift["committed_content_hash"] == content_hash_bytes(deck.encode("utf-8"))
    assert drift["committed_bytes"] == len(deck.encode("utf-8"))
    assert drift["compared_content_hash"] == content_hash_bytes(
        _CELL.rstrip("\n").encode("utf-8")
    )
    assert other["compared_content_hash"] == drift["compared_content_hash"]
    assert other["committed_content_hash"] != drift["committed_content_hash"]


def test_inputs_are_read_from_the_selected_cells_own_record(
    tmp_path, argv_log, monkeypatch
):
    """A concatenated deck carries one record per cell: the one compared is
    the selected cell's, not the deck's first."""
    stale = _record("3.4.6")
    current = _record(None)
    deck = stale + _OTHER + "\n" + current + _CELL
    cell = _check(tmp_path / "a", monkeypatch, committed=deck)[0]["drift"]
    other = _check(tmp_path / "b", monkeypatch, committed=deck, subckt="amp")[0][
        "drift"
    ]

    assert (cell["reason"], cell["inputs"]["changed"]) == (None, [])
    assert cell["inputs"]["committed"] == {
        "xschem_version": None,
        "rcfile": None,
        "pdk_variant": None,
    }
    assert other["inputs"]["changed"] == ["xschem_version"]


def _record(version: str | None) -> str:
    record = {"pdk_variant": None, "rcfile": None, "xschem_version": version}
    return f"** klt-netlist-inputs: {json.dumps(record)}\n"


def test_library_refuses_subckt_outside_block_check(tmp_path, argv_log):
    schematic = tmp_path / "cell.sch"
    schematic.write_text(_sheet(_PINS), encoding="utf-8")
    binary = _write_stub(tmp_path, _STUB_NONZERO_EXIT)
    common = {"check": True, "xschem_binary": binary}
    output = str(tmp_path / "o.spice")

    with pytest.raises(NetlistError, match=r"only applies with --block --check"):
        run_netlist(str(schematic), output, subckt="cell", **common)
    with pytest.raises(NetlistError, match=r"requires a subcircuit name"):
        run_netlist(str(schematic), output, subckt="", block=True, **common)
    assert not argv_log.exists()


# --------------------------------------------------------------------------- #
# real xschem: the oracle the stub above stands in for
# --------------------------------------------------------------------------- #


@pytest.mark.skipif(shutil.which("xschem") is None, reason="xschem not on PATH")
def test_real_xschem_exports_concatenated_into_a_deck(tmp_path):
    """Two real ``--block`` exports in one committed deck, each with its own
    inputs record directly above its header. The whole-file check cannot
    verify the deck; the selector matches the cell against its own block and
    reads that cell's record, not the deck's first."""
    rcfile, cell = _write_real_fixtures(tmp_path, symbol=None)
    other = tmp_path / "other.sch"
    other.write_text(Path(cell).read_text(encoding="utf-8"), encoding="utf-8")
    exports = []
    for schematic in (cell, str(other)):
        output = tmp_path / f"{Path(schematic).stem}.spice"
        run_netlist(schematic, str(output), rcfile=rcfile, block=True)
        exports.append(output.read_text(encoding="utf-8"))
    deck = tmp_path / "library.spice"
    deck.write_text(
        "** library of exported cells\n" + exports[1] + "\n" + exports[0],
        encoding="utf-8",
    )
    before = deck.read_bytes()

    whole = run_netlist(cell, str(deck), rcfile=rcfile, check=True, block=True)
    selected = run_netlist(
        cell, str(deck), rcfile=rcfile, check=True, block=True, subckt="cell"
    )

    assert whole["status"] == "drifted"
    assert (selected["status"], selected["drift"]["reason"]) == ("match", None)
    assert selected["drift"]["selection"]["committed"]["lines"] == [14, 20]
    assert selected["drift"]["inputs"] == {
        "committed": {
            "pdk_variant": None,
            "rcfile": "xschemrc",
            "xschem_version": "3.4.7",
        },
        "fresh": {"xschem_version": "3.4.7", "rcfile": "xschemrc", "pdk_variant": None},
        "changed": [],
    }
    assert deck.read_bytes() == before


@pytest.mark.parametrize(
    "other",
    [
        ".subckt cell; old\n+ vdda vssa\nR1 vdda vssa 9k\n.ends\n",
        ".macro cell vdda vssa\nR1 vdda vssa 9k\n.eom\n",
    ],
    ids=["commented-name", "macro"],
)
@pytest.mark.parametrize("order", ["other-first", "other-last"])
def test_a_hidden_second_definition_cannot_match(
    tmp_path, argv_log, monkeypatch, other, order
):
    """The simulator may use the other one, so agreeing with the plain
    ``.subckt`` says nothing."""
    cell = other + _CELL if order == "other-first" else _CELL + other
    report, _ = _check(tmp_path, monkeypatch, committed=_deck(cell=cell))

    assert report["status"] == "drifted"
    assert _side(report, "committed")["problem"] == "duplicate"


def test_library_refuses_a_name_that_is_not_utf8(tmp_path, argv_log, monkeypatch):
    """The shape ``argv`` gives a raw ``0xff`` byte; refused before xschem."""
    with pytest.raises(NetlistError, match="--subckt name is not valid UTF-8"):
        _check(tmp_path, monkeypatch, committed=_deck(), subckt="c\udcff")
    assert not argv_log.exists()
