"""``klt extract --safe-spice-names`` on a label ``NetlistSpiceWriter``
backslash-escapes at its head (issue #9333).

``!EN`` reaches the deck as ``\\!EN`` and a leading ``-EN`` as ``\\\\x2dEN``.
The safe-name pass used to read only the writer's ``\\xHH`` escape, so it
minted a second spelling (``__EN``) for a name the map already held and the
deck carried a node ``nets[].spice_name`` never announced. These tests pin
that each net's ``spice_name`` is the node its own card carries. They live
beside ``test_extract_safe_spice_names.py`` only because that file sits at
its per-file line ratchet ceiling (``scripts/check_file_size_baseline.py``).
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

from test_extract import _make_inverter_layout, _write_gds
from test_extract_safe_spice_names import SAFE_RE, _extract, _name_tokens

#: The label, the spelling the rule gives it, and its duplicate alias's.
ESCAPED_HEADS = [
    ("!EN", "_EN", "_EN_1"),
    ("-EN", "_EN", "_EN_1"),
    ("[EN]", "_EN_", "_EN__1"),
    ("/EN", "_EN", "_EN_1"),
]


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    """``tests/test_extract.py``'s own ``tmp_path`` override (issue #2659):
    seed a ``.git`` marker so the layout records a locatable ``file``
    envelope."""
    (tmp_path / ".git").mkdir()
    return tmp_path


def _relabel(layout, old: str, new: str):
    labels = layout.top_cell().shapes(layout.layer(67, 5))
    for shape in labels.each():
        text = shape.text
        if text.string == old:
            text.string = new
            shape.text = text
    return layout


def _drains(lines: list[str]) -> dict[str, str]:
    """``{model: the node on the card's drain}`` for each ``M`` card."""
    return {
        card[5]: card[1]
        for card in map(str.split, lines)
        if card and card[0].startswith("M")
    }


def _extract_escaped(
    tmp_path: Path, old: str, label: str, **kwargs
) -> tuple[dict, str]:
    path = _write_gds(
        _relabel(_make_inverter_layout(), old, label), tmp_path / "esc.gds"
    )
    out = tmp_path / "esc.spice"
    report = _extract(path, out, safe_spice_names=True, **kwargs)
    return report, out.read_text()


@pytest.mark.parametrize(("label", "spice_name", "alias_spice_name"), ESCAPED_HEADS)
def test_a_repeated_escaped_label_names_the_deck_node_in_the_report(
    tmp_path, label, spice_name, alias_spice_name
):
    """The inverter's two ``Y`` labels sit on the two drains. Every
    ``nets[].spice_name`` of the label is the node its own device's card
    carries, and the block lists report spellings only."""
    report, text = _extract_escaped(tmp_path, "Y", label)
    lines = text.splitlines()
    header = next(line for line in lines if line.startswith(".SUBCKT")).split()[2:]
    drains = _drains(lines)
    named = {net["spice_name"] for net in report["nets"] if net["name"] == label}

    assert all(SAFE_RE.fullmatch(token) for token in _name_tokens(text))
    assert named == set(drains.values()) == {spice_name, alias_spice_name}
    assert spice_name in header and alias_spice_name in header
    assert {
        net["label_positions_um"][0]["y_um"]: net["spice_name"]
        for net in report["nets"]
        if net["name"] == label
    } == {0.5: drains["nfet"], 2.5: drains["pfet"]}
    assert report["safe_spice_names"]["nets"] == {
        label: spice_name,
        f"{label}$1": alias_spice_name,
    }


@pytest.mark.parametrize("parasitics", [False, True])
def test_a_single_escaped_label_names_the_deck_node_in_the_report(tmp_path, parasitics):
    """One net labelled ``!EN`` (the gate) mismatched the same way: the deck
    carried ``__EN`` while the report said ``_EN``, with or without the
    ``__t<i>`` legs a ``--parasitics`` deck moves the terminals onto."""
    report, text = _extract_escaped(tmp_path, "A", "!EN", parasitics=parasitics)
    lines = text.splitlines()
    nets = {net["name"]: net["spice_name"] for net in report["nets"]}

    assert nets["!EN"] == "_EN"
    assert ".SUBCKT TOP _EN VGND VPB VPWR Y Y_1 vsubs" in lines
    assert [card.split()[2] for card in lines if card.startswith("M")] == (
        ["_EN__t0", "_EN__t1"] if parasitics else ["_EN", "_EN"]
    )
    assert all(SAFE_RE.fullmatch(token) for token in _name_tokens(text))
    # With legs, the second ``Y`` island's leg is named after the deck's
    # ``Y$1`` (issue #9557) and follows that net's rename too.
    assert report["safe_spice_names"]["nets"] == {"Y$1": "Y_1", "!EN": "_EN"} | (
        {"!EN__t0": "_EN__t0", "!EN__t1": "_EN__t1", "Y$1__t0": "Y_1__t0"}
        if parasitics
        else {}
    )


def test_every_escape_a_live_writer_picks_resolves_to_its_own_label():
    """The pass re-derives nothing about ``NetlistSpiceWriter``: whatever
    escape a live writer picks for a label, the token it wrote renames to
    the spelling the rule gave that label's report name."""
    import klayout.db as kdb

    from klayout_tools.extract_base import spice_safe_net_name
    from klayout_tools.spice_safe_names import build_name_map, renamed_node_spelling

    labels = [
        "!EN",
        "[EN]",
        "]EN",
        "/EN",
        "#EN",
        "+5V",
        "-EN",
        "|EN",
        "=EN",
        " X",
        "A!",
        "$6",
        "a-b",
        "A|B",
        "L=1U",
        "naïve",
        "a b",
        "\\EN",
        "\\x41",
        "\\x41-b",
        "A\\x41",
    ]
    netlist = kdb.Netlist()
    circuit = kdb.Circuit()
    circuit.name = "T"
    netlist.add(circuit)
    for label in labels:
        circuit.create_net(label)
    device_class = kdb.DeviceClassResistor()
    device_class.name = "R"
    netlist.add(device_class)
    for index, label in enumerate(labels):
        device = circuit.create_device(device_class, f"R{index}$X")
        device.connect_terminal(0, circuit.net_by_name(label))
        device.connect_terminal(1, circuit.net_by_name(label))
    writer = kdb.NetlistSpiceWriter()
    writer.use_net_names = True
    with tempfile.TemporaryDirectory() as scratch:
        path = os.path.join(scratch, "probe.spice")
        netlist.write(path, writer, "escape probe")
        tokens = [
            line.split()[1]
            for line in Path(path).read_text().splitlines()
            if line.startswith("R")
        ]

    names = [spice_safe_net_name(label) for label in labels]
    net_map = build_name_map(names)
    for token, name in zip(tokens, names, strict=True):
        assert renamed_node_spelling(token, net_map) == net_map.get(name, name), token
