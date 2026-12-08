"""``klt extract --net-names-from-lvs``: the report reader and the rename
pass (issue #9334), on hand-built ``kdb.Netlist`` objects and report files.

End-to-end coverage over real layouts lives in
``tests/test_extract_lvs_net_names.py``.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools import extract_net_renames
from klayout_tools._digest import sha256_file
from klayout_tools.extract import ExtractError

# --------------------------------------------------------------------------- #
# Reading the report
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("document", "code", "message"),
    [
        ('{"status": "match"}', "lvs_report_unreadable", "no 'net_correspondence'"),
        ('{"net_correspondence": []}', "lvs_report_unreadable", "no 'status'"),
        (
            '{"status": "mismatch", "net_correspondence": []}',
            "lvs_report_not_matched",
            "status 'mismatch'",
        ),
        (
            '{"status": "match", "net_correspondence": [{"layout": "A"}]}',
            "lvs_report_unreadable",
            "'layout' and 'reference' keys",
        ),
        (
            '{"status": "match", "net_correspondence": ["A"]}',
            "lvs_report_unreadable",
            "(got str)",
        ),
        ("[]", "lvs_report_unreadable", "must be a JSON object"),
        ("not json", "lvs_report_unreadable", "could not be read as JSON"),
        (
            '{"status": "match", "net_correspondence": [}',
            "lvs_report_unreadable",
            "could not be read as JSON",
        ),
    ],
    ids=[
        "no-correspondence",
        "no-status",
        "not-matched",
        "row-missing-reference",
        "row-not-an-object",
        "not-an-object",
        "invalid-json",
        "truncated-json",
    ],
)
def test_an_unusable_report_is_refused_by_code(tmp_path, document, code, message):
    path = tmp_path / "lvs.json"
    path.write_text(document)
    with pytest.raises(ExtractError) as exc:
        extract_net_renames.load_lvs_net_names(str(path))
    assert exc.value.code == code
    assert message in str(exc.value)
    assert "--net-names-from-lvs" in str(exc.value)


def test_a_netgen_report_records_no_correspondence(tmp_path):
    """``engine: "netgen"`` always writes ``net_correspondence: []``, so a
    rename would silently do nothing; the report is refused instead."""
    path = tmp_path / "lvs.json"
    path.write_text(
        json.dumps({"engine": "netgen", "status": "match", "net_correspondence": []})
    )
    with pytest.raises(ExtractError) as exc:
        extract_net_renames.load_lvs_net_names(str(path))
    assert exc.value.code == "lvs_report_unreadable"
    assert "netgen" in str(exc.value)


def test_a_missing_report_and_a_directory_are_unreadable(tmp_path):
    with pytest.raises(ExtractError) as exc:
        extract_net_renames.load_lvs_net_names(str(tmp_path / "absent.json"))
    assert exc.value.code == "lvs_report_unreadable"
    assert "was not found" in str(exc.value)
    with pytest.raises(ExtractError) as exc:
        extract_net_renames.load_lvs_net_names(str(tmp_path))
    assert exc.value.code == "lvs_report_unreadable"
    assert "is not a file" in str(exc.value)


def test_no_report_path_loads_nothing():
    assert extract_net_renames.load_lvs_net_names(None) is None


def test_a_matched_report_is_read_with_its_digest(tmp_path):
    path = tmp_path / "lvs.json"
    path.write_text(
        json.dumps(
            {
                "status": "match",
                "net_correspondence": [{"layout": "\\$4", "reference": "N1"}],
            }
        )
    )
    loaded = extract_net_renames.load_lvs_net_names(str(path))
    assert loaded is not None
    assert [row["reference"] for row in loaded.rows] == ["N1"]
    assert loaded.report_sha256 == sha256_file(str(path))


# --------------------------------------------------------------------------- #
# Applying the correspondence
# --------------------------------------------------------------------------- #


def _rows(*pairs: tuple[str | None, str | None]) -> list[dict]:
    """``net_correspondence`` rows, with an anonymous layout name spelled the
    way ``klt lvs`` writes it: a leading ``$``, backslash-escaped (#1162)."""

    def spelled(name: str | None) -> str | None:
        return "\\" + name if name and name.startswith("$") else name

    return [
        {"layout": spelled(layout), "reference": reference}
        for layout, reference in pairs
    ]


def _netlist(top: list[str], stub: list[str] = (), pins: tuple[str, ...] = ()):
    """``TOP`` with nets named ``top`` (``pins`` of them promoted), plus an
    optional pin-only ``STUB`` circuit as ``--abstract-cells`` leaves behind."""
    netlist = kdb.Netlist()
    circuit = kdb.Circuit()
    circuit.name = "TOP"
    netlist.add(circuit)
    for name in top:
        circuit.create_net(name)
    for name in pins:
        pin = circuit.create_pin(name)
        circuit.connect_pin(pin.id(), circuit.net_by_name(name))
    if stub:
        other = kdb.Circuit()
        other.name = "STUB"
        netlist.add(other)
        for name in stub:
            other.create_net(name)
    return netlist


def _apply(netlist, rows) -> dict:
    out: dict = {}
    source = extract_net_renames.LvsNetNames(rows=tuple(rows), report_sha256=None)
    extract_net_renames.apply_lvs_net_names(netlist, "TOP", source, out)
    return out


def _names(netlist, circuit="TOP") -> list[str]:
    return sorted(
        net.expanded_name() for net in netlist.circuit_by_name(circuit).each_net()
    )


def test_covered_nets_take_their_reference_name_and_others_keep_theirs():
    netlist = _netlist(["$1", "$2", "A"], pins=("A",))
    out = _apply(netlist, _rows(("$1", "N1"), ("A", "A"), ("$2", None)))
    assert _names(netlist) == ["$2", "A", "N1"]
    assert out == {
        "renamed_count": 1,
        "renamed_sample": [{"from": "\\$1", "to": "N1"}],
        "unapplied": {"no_reference": 1, "heuristic": 0, "other_circuit": 0},
        "report_sha256": None,
    }
    # A pin net renamed under it takes its pin's cosmetic name along.
    netlist = _netlist(["$1"], pins=("$1",))
    _apply(netlist, _rows(("$1", "IN")))
    assert [pin.name() for pin in netlist.circuit_by_name("TOP").each_pin()] == ["IN"]


def test_a_swap_shaped_correspondence_applies_cleanly():
    """``OUT`` moves to ``Y`` and ``$2`` takes the vacated ``OUT``: names
    are resolved before any is written, so neither collides with the other."""
    netlist = _netlist(["OUT", "$2"])
    out = _apply(netlist, _rows(("OUT", "Y"), ("$2", "OUT")))
    assert _names(netlist) == ["OUT", "Y"]
    assert out["renamed_count"] == 2


def test_the_sample_is_capped_and_the_count_is_not():
    top = [f"${index}" for index in range(1, 8)]
    netlist = _netlist(top)
    out = _apply(netlist, _rows(*[(name, f"R{name}") for name in top]))
    assert out["renamed_count"] == 7
    assert [entry["from"] for entry in out["renamed_sample"]] == [
        f"\\${index}" for index in range(1, 6)
    ]


def test_stub_circuit_rows_and_heuristic_rows_are_counted_not_applied():
    """A row naming only an abstract-cell stub's net, one with no reference
    name, and one the comparer flagged as a guess each name no verified
    top-circuit rename; they are tallied, not applied."""
    netlist = _netlist(["$1", "A"], stub=["A", "Y"])
    out = _apply(
        netlist,
        [
            {"layout": "\\$1", "reference": "N1"},
            {"layout": "Y", "reference": "OUT"},
            {"layout": "A", "reference": "A"},
            {"layout": "\\$2", "reference": "X", "heuristic": True},
        ],
    )
    assert _names(netlist) == ["A", "N1"]
    assert _names(netlist, "STUB") == ["A", "Y"]
    assert out["unapplied"] == {"no_reference": 0, "heuristic": 1, "other_circuit": 1}


def test_an_unknown_layout_net_is_refused_untouched():
    netlist = _netlist(["$1", "A"])
    with pytest.raises(ExtractError) as exc:
        _apply(netlist, _rows(("$1", "N1"), ("$9", "N9")))
    assert exc.value.code == "lvs_report_net_unknown"
    assert "'\\\\$9'" in str(exc.value)
    assert "no net was renamed" in str(exc.value)
    assert _names(netlist) == ["$1", "A"]


@pytest.mark.parametrize(
    ("top", "rows", "message"),
    [
        (["$1", "A"], [("$1", "N1"), ("$1", "N2")], "with both 'N1' and 'N2'"),
        (["$1", "A", "A"], [("A", "IN")], "2 nets of 'TOP' are named 'A'"),
    ],
    ids=["two-references", "same-named-siblings"],
)
def test_an_ambiguous_layout_net_is_refused_untouched(top, rows, message):
    """``net_correspondence[]`` identifies a layout net by display name only.
    Two rows naming one net differently, or one row whose name two nets share,
    cannot be attributed -- the case of sibling sub-circuit copies whose
    outputs all read ``q|y`` -- and are refused rather than guessed."""
    netlist = _netlist(top)
    with pytest.raises(ExtractError) as exc:
        _apply(netlist, _rows(*rows))
    assert exc.value.code == "lvs_report_net_ambiguous"
    assert message in str(exc.value)
    assert "no net was renamed" in str(exc.value)
    assert _names(netlist) == sorted(top)


@pytest.mark.parametrize(
    ("top", "rows", "message"),
    [
        (["$1", "$2"], [("$1", "N"), ("$2", "N")], "paired with two layout nets"),
        (["$1", "N"], [("$1", "N")], "already the name of another net"),
        (["$1"], [("$1", "a.b")], "ngspice's hierarchy separator"),
    ],
    ids=["two-nets-one-name", "name-still-occupied", "dotted-reference"],
)
def test_a_rename_that_would_duplicate_a_name_is_refused_untouched(top, rows, message):
    netlist = _netlist(top)
    with pytest.raises(ExtractError) as exc:
        _apply(netlist, _rows(*rows))
    assert exc.value.code == "lvs_report_net_conflict"
    assert message in str(exc.value)
    assert "no net was renamed" in str(exc.value)
    assert _names(netlist) == sorted(top)


def test_a_row_whose_names_already_agree_renames_nothing():
    netlist = _netlist(["A", "$1"], pins=("A",))
    out = _apply(netlist, _rows(("A", "A")))
    assert _names(netlist) == ["$1", "A"]
    assert out["renamed_count"] == 0 and out["renamed_sample"] == []


# --------------------------------------------------------------------------- #
# Same-named sibling nets, resolved by the row's layout_structural_id (#9342)
# --------------------------------------------------------------------------- #

#: The device class every sibling fixture wires with: a four-terminal FET.
_FET = "FET"


def _sibling_netlist(
    outputs: list[list[str]], names: list[str] | None = None
) -> kdb.Netlist:
    """``TOP`` with one net per ``outputs`` entry (every one named ``y``, the
    sibling-collision shape of #1540), each attached to the drain of its own
    device ``D<i>`` (or ``names[i]``), and one net per non-``y`` entry of that
    attachment list wired to the device's gate."""
    netlist = kdb.Netlist()
    fet = kdb.DeviceClassMOS4Transistor()
    fet.name = _FET
    netlist.add(fet)
    circuit = kdb.Circuit()
    circuit.name = "TOP"
    netlist.add(circuit)
    circuit = netlist.circuit_by_name("TOP")
    for index, gates in enumerate(outputs):
        device = circuit.create_device(fet)
        device.name = (names or [f"D{i}" for i in range(len(outputs))])[index]
        device.connect_terminal(2, circuit.create_net("y"))
        for gate in gates:
            device.connect_terminal(1, circuit.create_net(gate))
    return netlist


def _drain_names_by_gate(netlist) -> dict[str, str]:
    """``{gate net name: drain net name}`` over every device of ``TOP``."""
    return {
        d.net_for_terminal("G").name: d.net_for_terminal("D").name
        for d in netlist.circuit_by_name("TOP").each_device()
    }


def test_same_named_siblings_are_resolved_by_their_structural_id():
    """The #9342 case: three nets all named ``y``, each the drain of its own
    device. Their rows share one display name, so the pass reads each row's
    ``layout_structural_id`` and renames the one sibling wired that way."""
    netlist = _sibling_netlist([["A"], ["B"], ["C"]])
    rows = [
        {"layout": "y", "reference": f"OUT{i}", "layout_structural_id": f"D{i}.d"}
        for i in reversed(range(3))  # row order must not matter
    ]
    out = _apply(netlist, rows)
    assert _names(netlist) == ["A", "B", "C", "OUT0", "OUT1", "OUT2"]
    # Each OUT<i> is the drain of the device gated by the i-th input, not
    # merely "some net renamed OUT<i>": the pairing is the exact one.
    assert _drain_names_by_gate(netlist) == {"A": "OUT0", "B": "OUT1", "C": "OUT2"}
    assert out["renamed_count"] == 3
    assert [(r["from"], r["to"]) for r in out["renamed_sample"]] == [
        ("y", "OUT0"),
        ("y", "OUT1"),
        ("y", "OUT2"),
    ]


def test_a_unique_name_still_resolves_by_name_and_an_absent_sibling_row_is_fine():
    """A unique name resolves by name whether or not the row's identity
    matches (an LVS run with ``options.combine_devices`` renames devices, so
    a mismatch there is not evidence of a different layout), and a shared
    name resolves by identity even when a sibling's own row is absent."""
    netlist = _sibling_netlist([["A"], ["B"]])
    rows = [
        {"layout": "y", "reference": "OUT1", "layout_structural_id": "D1.d"},
        {"layout": "A", "reference": "IN", "layout_structural_id": "STALE.g"},
    ]
    _apply(netlist, rows)
    assert _names(netlist) == ["B", "IN", "OUT1", "y"]


#: ``...`` in the identity column: the row carries no ``layout_structural_id``
#: key at all, the shape of a report written before issue #9342.
_OLDER_REPORT = ...


@pytest.mark.parametrize(
    ("wired", "identity", "message"),
    [
        (True, _OLDER_REPORT, "no structural identity"),
        (True, None, "no structural identity"),
        (True, "D9.d", "none of them has"),
        (False, "D0.d", "none of them has"),
        (False, _OLDER_REPORT, "no structural identity"),
    ],
    ids=[
        "older-report",
        "explicit-null-identity",
        "identity-matches-none",
        "terminal-less-nets",
        "terminal-less-older-report",
    ],
)
def test_an_unresolvable_shared_name_is_still_refused_untouched(
    wired, identity, message
):
    """The fail-closed contract survives the new identity: a report carrying
    no identity for a shared name, and one whose identity matches no sibling
    (including nets with no device terminal at all) are all
    ``lvs_report_net_ambiguous`` -- never a guess."""
    netlist = _sibling_netlist([["A"], ["B"]]) if wired else _netlist(["y", "y"])
    row = {"layout": "y", "reference": "OUT0"}
    if identity is not _OLDER_REPORT:
        row["layout_structural_id"] = identity
    with pytest.raises(ExtractError) as exc:
        _apply(netlist, [row])
    assert exc.value.code == "lvs_report_net_ambiguous"
    assert "2 nets of 'TOP' are named 'y'" in str(exc.value)
    assert message in str(exc.value)
    assert "no net was renamed" in str(exc.value)
    assert _names(netlist).count("y") == 2


def test_siblings_with_one_identity_are_refused():
    """Two same-named nets whose attachment lists are identical too (devices
    may share a name) leave nothing to resolve by: still refused."""
    netlist = _sibling_netlist([["A"], ["B"]], names=["D0", "D0"])
    with pytest.raises(ExtractError) as exc:
        _apply(
            netlist,
            [{"layout": "y", "reference": "OUT0", "layout_structural_id": "D0.d"}],
        )
    assert exc.value.code == "lvs_report_net_ambiguous"
    assert "2 nets of 'TOP' are named 'y'" in str(exc.value)
    assert (
        "2 of them share structural identity 'D0.d' -- the nets are wired alike"
        in str(exc.value)
    )
    assert _names(netlist) == ["A", "B", "y", "y"]


def test_sibling_renames_still_pass_the_conflict_checks():
    """Resolving siblings by identity changes who a rename targets, not
    which renames are legal: one reference name for two siblings, and a
    reference name another net that keeps its name already has, are refused
    exactly as before -- and the message tells the two ``y`` nets apart."""
    netlist = _sibling_netlist([["A"], ["B"]])
    with pytest.raises(ExtractError) as exc:
        _apply(
            netlist,
            [
                {"layout": "y", "reference": "OUT", "layout_structural_id": "D0.d"},
                {"layout": "y", "reference": "OUT", "layout_structural_id": "D1.d"},
            ],
        )
    assert exc.value.code == "lvs_report_net_conflict"
    assert "paired with two layout nets of 'TOP', 'y' and 'y'" in str(exc.value)
    assert "'D0.d' and 'D1.d'" in str(exc.value)
    assert _names(netlist) == ["A", "B", "y", "y"]

    netlist = _sibling_netlist([["A"], ["B"]])
    with pytest.raises(ExtractError) as exc:
        _apply(
            netlist, [{"layout": "y", "reference": "A", "layout_structural_id": "D0.d"}]
        )
    assert exc.value.code == "lvs_report_net_conflict"
    assert "already the name of another net" in str(exc.value)
    assert _names(netlist) == ["A", "B", "y", "y"]


def test_one_sibling_paired_with_two_reference_names_is_refused():
    """Two rows naming the *same* sibling differently are still ambiguous --
    two rows naming two *siblings* differently (above) are not."""
    netlist = _sibling_netlist([["A"], ["B"]])
    with pytest.raises(ExtractError) as exc:
        _apply(
            netlist,
            [
                {"layout": "y", "reference": "OUT0", "layout_structural_id": "D0.d"},
                {"layout": "y", "reference": "X", "layout_structural_id": "D0.d"},
            ],
        )
    assert exc.value.code == "lvs_report_net_ambiguous"
    assert "with both 'OUT0' and 'X'" in str(exc.value)
    assert _names(netlist).count("y") == 2


def test_no_source_leaves_the_netlist_and_the_block_alone():
    netlist = _netlist(["$1"])
    out: dict = {}
    extract_net_renames.apply_lvs_net_names(netlist, "TOP", None, out)
    assert out == {}
    assert _names(netlist) == ["$1"]


# --------------------------------------------------------------------------- #
# The zero-rename warning (issue #9371)
# --------------------------------------------------------------------------- #


def test_a_block_that_renamed_nothing_yields_one_warning_with_the_tallies():
    """The pass itself raises nothing; the call site reads its block and
    warns once when ``renamed_count`` is ``0``, passing the three ``unapplied``
    tallies through -- zeros included -- so the caller can tell an empty
    correspondence from rows that were all guessed or had no reference name."""
    out = _apply(_netlist(["$1"]), _rows(("$1", None)))
    assert out["renamed_count"] == 0
    [warning] = extract_net_renames.lvs_net_names_warnings(out)
    assert warning == (
        "--net-names-from-lvs: no net was renamed -- the matched LVS report's "
        "net_correspondence renames nothing in this extraction (unapplied rows: "
        "no_reference 1, heuristic 0, other_circuit 0; every other row's "
        "reference name already equals its layout name) -- net names are unchanged"
    )


def test_a_block_that_renamed_something_or_was_never_filled_yields_no_warning():
    """A positive count warns nothing even with unapplied rows; an empty
    block (the flag was not given) and ``None`` (no block was requested) are
    silent too, so the unflagged output stays byte-identical."""
    unapplied = {"no_reference": 1, "heuristic": 1, "other_circuit": 0}
    for silent in (
        {"renamed_count": 2, "renamed_sample": [], "unapplied": unapplied},
        {},
        None,
    ):
        assert extract_net_renames.lvs_net_names_warnings(silent) == []
