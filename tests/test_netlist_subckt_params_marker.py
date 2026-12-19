"""`.subckt` ``PARAMS:`` separator in `klt netlist --check` (issue #8284).

Issue #8205 fixed the ``PARAMS:`` misread in ``pex_netlist_text.py`` and left
the other "last token without ``=``" readers to separate issues. This module
pins the one in ``netlist.py``: ``_subckt_card`` must not count the marker as
a port, and ``_subckt_port_order_drift`` must not turn a marker-only header
difference into a port-order finding -- while a genuine reorder is still
named, whether the marker is on one side, both or neither.

Split out of ``tests/test_netlist.py`` (at its 1779-line ratchet ceiling).
"""

from __future__ import annotations

import pytest

from klayout_tools import netlist as netlist_module
from klayout_tools.netlist import run_netlist
from test_netlist import _STUB_NONZERO_EXIT, _write_schematic, _write_stub


@pytest.fixture
def argv_log(tmp_path, monkeypatch):
    """Same contract as test_netlist.py's fixture: stubs log their argv here."""
    log = tmp_path / "argv.log"
    monkeypatch.setenv("ARGV_LOG", str(log))
    return log


def _deck(ports: str, marker: str = "", value: str = "1") -> str:
    """A one-card netlist body: ``.subckt cell <ports> [<marker>] w=<value>``.
    No trailing newline -- the stub's ``printf '%s\\n'`` supplies it."""
    tail = " ".join(t for t in (ports, marker, f"w={value}") if t)
    return f".subckt cell {tail}\n.end"


def _check(tmp_path, monkeypatch, *, committed: str, fresh: str):
    monkeypatch.setenv("NETLIST_BODY", fresh)
    schematic = _write_schematic(tmp_path)
    binary = _write_stub(tmp_path, _STUB_NONZERO_EXIT)
    output = tmp_path / "block.spice"
    output.write_text(committed + "\n", encoding="utf-8")
    return run_netlist(schematic, str(output), check=True, xschem_binary=binary)


def _drift(committed: str, fresh: str) -> list[dict]:
    return netlist_module._subckt_port_order_drift(committed.encode(), fresh.encode())


@pytest.mark.parametrize("marker", ["PARAMS:", "params:", "Params:"])
def test_subckt_card_does_not_count_params_marker_as_port(marker):
    unmarked = netlist_module._subckt_card(b".subckt inv a y vdd vss w=1")
    marked = netlist_module._subckt_card(
        f".subckt inv a y vdd vss {marker} w=1".encode()
    )
    assert unmarked == (b"inv", [b"a", b"y", b"vdd", b"vss"], [b"w=1"])
    assert marked == unmarked


def test_subckt_card_marker_without_assignments_is_not_a_port():
    card = netlist_module._subckt_card(b".subckt inv a y params:")
    assert card == (b"inv", [b"a", b"y"], [])


def test_marker_only_spelling_difference_is_not_port_order_drift():
    assert _drift(_deck("a y", "PARAMS:"), _deck("a y")) == []


@pytest.mark.parametrize(
    "committed_marker, fresh_marker",
    [("PARAMS:", "PARAMS:"), ("PARAMS:", ""), ("", "params:")],
    ids=["both-marked", "committed-marked", "fresh-marked"],
)
def test_reordered_ports_are_reported_with_or_without_marker(
    committed_marker, fresh_marker
):
    assert _drift(_deck("a y", committed_marker), _deck("y a", fresh_marker)) == [
        {"subckt": "cell", "committed": ["a", "y"], "regenerated": ["y", "a"]}
    ]


def test_changed_default_is_not_port_order_drift():
    assert _drift(_deck("a y", "PARAMS:"), _deck("a y", "PARAMS:", "2")) == []


def test_identical_marked_decks_have_no_drift():
    assert _drift(_deck("a y", "PARAMS:"), _deck("a y", "PARAMS:")) == []


def test_check_marker_only_header_difference_is_not_named_port_order(
    tmp_path, argv_log, monkeypatch
):
    report = _check(
        tmp_path, monkeypatch, committed=_deck("a y", "PARAMS:"), fresh=_deck("a y")
    )

    assert report["status"] == "drifted"
    assert report["drift"]["subckt_port_order"] == []
    assert "port order" not in report["drift"]["reason"]


@pytest.mark.parametrize(
    "committed_marker, fresh_marker",
    [("PARAMS:", "PARAMS:"), ("PARAMS:", "")],
    ids=["both-marked", "committed-marked"],
)
def test_check_names_reordered_ports_around_the_marker(
    tmp_path, argv_log, monkeypatch, committed_marker, fresh_marker
):
    report = _check(
        tmp_path,
        monkeypatch,
        committed=_deck("a y", committed_marker),
        fresh=_deck("y a", fresh_marker),
    )

    assert report["status"] == "drifted"
    assert report["drift"]["subckt_port_order"] == [
        {"subckt": "cell", "committed": ["a", "y"], "regenerated": ["y", "a"]}
    ]
    assert "port order" in report["drift"]["reason"]


def test_check_identical_marked_netlist_matches(tmp_path, argv_log, monkeypatch):
    report = _check(
        tmp_path,
        monkeypatch,
        committed=_deck("a y", "PARAMS:"),
        fresh=_deck("a y", "PARAMS:"),
    )

    assert report["status"] == "match"
    assert report["drift"]["subckt_port_order"] == []
