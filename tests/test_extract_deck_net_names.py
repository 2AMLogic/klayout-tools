"""`parasitics.nets[]` names the nodes the written deck has (issue #9314).

One label drawn on several disconnected nets is written as the distinct
nodes ``NAME``, ``NAME$1``, ... (``NAME_1``, ... under ``--safe-spice-names``),
but the parasitics report used to name every one of them by the bare label:
``hub_net`` said the hub of N nets was one node while the deck said N, so a
reader attaching the report's per-net R/C to the deck collapsed those nets.
Each entry now carries ``spice_name`` (the deck's spelling of its net), and a
net whose label repeats gets a ``hub_net`` the deck spells the same way. A net
with a unique label keeps the ``hub_net`` it always had -- consumers join that
value to the logical net name -- and its deck spelling is only ``spice_name``.

The regression tests compare the JSON against the *actual* SPICE cards of the
written deck, in both naming modes. They live here rather than beside the
other issue #765 parasitics tests in ``tests/test_extract.py`` because that
file is size-capped by the per-file ratchet (``scripts/README.md``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import klayout.db as kdb
import pytest

from klayout_tools.extract import run_extract
from klayout_tools.extract_deck_net_names import DeckNetSpellings, _with_deck_net_names
from klayout_tools.spice_safe_names import is_safe_spice_name
from test_extract import (
    _make_repeated_stage_ring_layout,
    _make_two_disjoint_nmos_shared_label_layout,
    _write_gds,
)


def _deck_rc_cards(netlist_text: str) -> list[tuple[str, str, str]]:
    """``(instance, node_a, node_b)`` for every bare ``R``/``C`` card of a
    written deck -- the nodes the deck actually carries."""
    cards = []
    for tokens in (line.split() for line in netlist_text.splitlines()):
        if tokens and tokens[0][:1] in ("R", "C"):
            cards.append((tokens[0], tokens[1], tokens[2]))
    return cards


def _deck_text(report: dict[str, Any]) -> str:
    return Path(report["netlist_path"]).read_text()


def _ground_caps_by_node(report: dict[str, Any]) -> dict[str, float]:
    """``{node: femtofarads}`` for every ``C <node> vsubs <value>`` card of the
    written deck -- the capacitor a ``parasitics.nets[]`` entry hangs off its
    hub node, read from the cards rather than the report."""
    caps = {}
    for line in _deck_text(report).splitlines():
        tokens = line.split()
        if len(tokens) >= 4 and tokens[0][:1] == "C" and tokens[2] == "vsubs":
            caps[tokens[1]] = float(tokens[3]) * 1e15
    return caps


def _relabelled(layout: kdb.Layout, old: str, new: str) -> kdb.Layout:
    """``layout`` with every ``old`` label text rewritten to ``new``."""
    top = layout.cell("TOP")
    for shape in top.shapes(layout.layer(67, 5)).each():
        if shape.is_text() and shape.text_string == old:
            shape.text_string = new
    return layout


def _subckt_header(report: dict[str, Any]) -> list[str]:
    """The ports of the written deck's ``.SUBCKT`` header line."""
    line = next(
        ln for ln in _deck_text(report).splitlines() if ln.startswith(".SUBCKT")
    )
    return line.split()[2:]


def _assert_hubs_address_the_written_deck(report: dict[str, Any]) -> None:
    """Every ``parasitics.nets[]`` entry's ``hub_net`` is a node the written
    deck really has (issue #9314). A lumped net's ground capacitor hangs
    between that hub and the substrate net, and its series resistor joins
    each leg -- or, for a net with no device terminal, the net's own
    ``spice_name`` -- to that hub. A distributed ladder carries one segment
    card per ``segments[]`` and one ground capacitor per leg. Read off the
    deck's own cards, never off the report.

    A leg is reported in the label's own spelling, so under
    ``--safe-spice-names`` it goes through the report's ``nets`` rename map
    first: a repeated label's leaf carries the deck's ``$<n>``, which that
    pass renames (issue #9557)."""
    cards = _deck_rc_cards(_deck_text(report))
    resistors = [(a, b) for inst, a, b in cards if inst[:1] == "R"]
    capacitors = [(a, b) for inst, a, b in cards if inst[:1] == "C"]
    renamed = (report.get("safe_spice_names") or {}).get("nets", {})

    def deck_node(name: str) -> str:
        return renamed.get(name, name)

    for entry in report["parasitics"]["nets"]:
        hub = entry["hub_net"]
        if entry["rc_model"] == "distributed":
            segments = [
                (deck_node(s["net_a"]), deck_node(s["net_b"]))
                for s in entry["segments"]
            ]
            assert segments and all(seg in resistors for seg in segments), segments
            assert all(
                (deck_node(t["leg_net"]), "vsubs") in capacitors
                for t in entry["terminals"]
            )
            assert hub in {node for seg in segments for node in seg}
            continue
        ends = [deck_node(t["leg_net"]) for t in entry["terminals"]] or [
            entry["spice_name"]
        ]
        for end in ends:
            assert (end, hub) in resistors or (hub, end) in resistors, (end, hub)
        assert (hub, "vsubs") in capacitors, hub


@pytest.mark.parametrize("declared_pins", [None, frozenset({"AD"})])
def test_repeated_label_hub_net_names_the_written_deck_nodes(tmp_path, declared_pins):
    """Plain naming mode (issue #9314): two disconnected nets labelled
    ``VGND`` are written as ``VGND`` and ``VGND$1``, and the report names
    them the same way -- whether both are top-level pins (no ``--pins``) or
    ``--pins`` demotes them to internal nodes, since the writer disambiguates
    a device node exactly as it does a port."""
    path = _write_gds(
        _make_two_disjoint_nmos_shared_label_layout(), tmp_path / "two_vgnd.gds"
    )
    report = run_extract(
        path,
        "sky130",
        output=str(tmp_path / "two_vgnd.spice"),
        parasitics=True,
        declared_pins=declared_pins,
    )

    para_by_id = {n["net_id"]: n for n in report["parasitics"]["nets"]}
    vgnd_nets = sorted(
        (n for n in report["nets"] if n["name"] == "VGND"), key=lambda n: n["net_id"]
    )
    assert len(vgnd_nets) == 2
    islands = [para_by_id[n["net_id"]] for n in vgnd_nets]

    # `net` keeps the bare label (the issue #765 contract); the hub -- here
    # the net itself -- is the deck's node for *this* island, and the deck's
    # spelling of each island is the new `spice_name`. The two entries are
    # now distinct by name.
    assert [entry["net"] for entry in islands] == ["VGND", "VGND"]
    assert [entry["hub_net"] for entry in islands] == ["VGND", "VGND$1"]
    assert [entry["spice_name"] for entry in islands] == ["VGND", "VGND$1"]

    # Both islands are the deck's own ``VGND``/``VGND$1`` nodes: ports of its
    # header while promoted, device nodes otherwise.
    ports = _subckt_header(report)
    assert (("VGND" in ports), ("VGND$1" in ports)) == (
        declared_pins is None,
        declared_pins is None,
    )

    # The JSON names the nodes the actual SPICE cards carry.
    _assert_hubs_address_the_written_deck(report)

    # A single-label net is unchanged apart from the additive field: its
    # deck spelling is its own name.
    for entry in report["parasitics"]["nets"]:
        if entry["net"] != "VGND":
            assert entry["spice_name"] == entry["net"]
            assert entry["hub_net"] == entry["net"]


def test_repeated_label_hub_net_names_the_written_deck_nodes_safe_names(tmp_path):
    """The same regression under ``--safe-spice-names`` (issue #9314), where
    the deck disambiguates the repeated label as ``VGND_1``: the parasitics
    entry's ``spice_name`` is the ``nets[]`` entry's own for the same
    ``net_id``, and nothing in the deck still carries a ``$``."""
    path = _write_gds(
        _make_two_disjoint_nmos_shared_label_layout(), tmp_path / "two_vgnd.gds"
    )
    report = run_extract(
        path,
        "sky130",
        output=str(tmp_path / "two_vgnd.spice"),
        parasitics=True,
        safe_spice_names=True,
    )

    para_by_id = {n["net_id"]: n for n in report["parasitics"]["nets"]}
    islands = [para_by_id[n["net_id"]] for n in report["nets"] if n["name"] == "VGND"]
    assert sorted(entry["hub_net"] for entry in islands) == ["VGND", "VGND_1"]
    assert sorted(entry["spice_name"] for entry in islands) == ["VGND", "VGND_1"]

    # Every entry's `spice_name` is the `nets[]` `spice_name` of its net.
    nets_by_id = {n["net_id"]: n for n in report["nets"]}
    for entry in report["parasitics"]["nets"]:
        assert entry["spice_name"] == nets_by_id[entry["net_id"]]["spice_name"]

    ports = _subckt_header(report)
    assert "VGND_1" in ports
    assert not any("$" in port for port in ports)
    assert "$" not in "".join(
        line for line in _deck_text(report).splitlines() if line[:1] in ("R", "C")
    )

    _assert_hubs_address_the_written_deck(report)


@pytest.mark.parametrize("safe_spice_names", [False, True])
def test_repeated_label_minted_hubs_name_the_written_deck_nodes(
    tmp_path, safe_spice_names
):
    """The Gamma-shunt branch of issue #9314: a device-free ring whose four
    nets all carry the merged label ``a|y``. Each net has no terminal to fan
    a star out to, so its hub is a node minted after extraction -- and the
    circuit has no device at all, so its deck spellings are read through the
    writer's own probe rather than off any card that happens to exist. Both
    the net (``a|y$1``, or ``a_y_1`` under ``--safe-spice-names``) and the
    minted hub (``a_y__par2`` under the flag, where the deck renames the
    ``|``) must be the nodes the deck carries."""
    layout, _ = _make_repeated_stage_ring_layout(num_stages=4)
    path = _write_gds(layout, tmp_path / "ring.gds")
    report = run_extract(
        path,
        "sky130",
        output=str(tmp_path / "ring.spice"),
        parasitics=True,
        safe_spice_names=safe_spice_names,
    )

    entries = sorted(report["parasitics"]["nets"], key=lambda n: n["net_id"])
    assert len(entries) == 4
    assert {entry["net"] for entry in entries} == {"a|y"}
    assert all(entry["terminals"] == [] for entry in entries)
    stem, sep = ("a_y", "_") if safe_spice_names else ("a|y", "$")
    assert [entry["hub_net"] for entry in entries] == [
        *(f"{stem}__par" if n == 0 else f"{stem}__par{n + 1}" for n in range(4))
    ]
    assert [entry["spice_name"] for entry in entries] == [
        stem,
        *(f"{stem}{sep}{n}" for n in (1, 2, 3)),
    ]
    assert all(entry["hub_net"] != entry["net"] for entry in entries)

    # The JSON pairs exactly as the deck's own series cards do:
    # `R<inst> <spice_name> <hub_net>`.
    deck_pairs = {
        (a, b)
        for inst, a, b in _deck_rc_cards(_deck_text(report))
        if inst[:1] == "R" and inst != "Rvsubs_dctie"
    }
    assert {(e["spice_name"], e["hub_net"]) for e in entries} == deck_pairs

    _assert_hubs_address_the_written_deck(report)


def test_with_deck_net_names_resolves_hub_and_leaves_legs_alone():
    """Unit level: the entry rewrite keys an extracted net by ``net_id`` and
    a minted hub by its unique report spelling, inserts ``spice_name`` right
    after ``net_id`` with every other key in place, and leaves the leg names
    (``--resistance-path FROM/TO`` takes them as reported) and a net the
    writer did not spell untouched. Only a net whose label repeats takes the
    deck's spelling in ``hub_net``; a unique label keeps its own, whatever the
    deck makes of it."""
    spellings = DeckNetSpellings(
        extracted={7: "NAME", 9: "NAME$1", 11: "A\\x2dB"},
        minted={"NAME__par": "NAME\\x2d__par", "A-B__par": "A\\x2dB__par"},
        repeated=frozenset({7, 9}),
    )
    star = {
        "net": "NAME",
        "net_id": 9,
        "resistance_ohm": 1.0,
        "hub_net": "NAME",
        "terminals": [
            {"device": "$1", "terminal": "D", "leg_net": "NAME", "resistance_ohm": 0.0}
        ],
        "coupled": [{"net": "NAME"}],
    }
    shunt = {"net": "NAME", "net_id": 7, "hub_net": "NAME__par", "terminals": []}
    unique_star = {"net": "A-B", "net_id": 11, "hub_net": "A-B", "terminals": []}
    unique_shunt = {"net": "A-B", "net_id": 11, "hub_net": "A-B__par"}
    unknown = {"net": "OTHER", "net_id": 5, "hub_net": "OTHER"}
    inputs = [star, shunt, unique_star, unique_shunt, unknown]
    before = [dict(e) for e in inputs]

    resolved = _with_deck_net_names(inputs, spellings)

    assert [list(e)[:3] for e in resolved] == [["net", "net_id", "spice_name"]] * 5
    assert list(resolved[0]) == [
        "net",
        "net_id",
        "spice_name",
        "resistance_ohm",
        "hub_net",
        "terminals",
        "coupled",
    ]
    assert resolved[0]["spice_name"] == "NAME$1"
    assert resolved[0]["hub_net"] == "NAME$1"
    assert resolved[0]["terminals"] == star["terminals"]
    assert resolved[0]["coupled"] == star["coupled"]
    assert resolved[1]["spice_name"] == "NAME"
    assert resolved[1]["hub_net"] == "NAME\\x2d__par"
    # A unique label: the deck's spelling is `spice_name` alone, `hub_net`
    # (own net or a minted node) stays as it was reported.
    assert resolved[2] == {**unique_star, "spice_name": "A\\x2dB"}
    assert resolved[3] == {**unique_shunt, "spice_name": "A\\x2dB"}
    assert resolved[4] == {**unknown, "spice_name": "OTHER"}
    assert inputs == before  # the entries handed in are not mutated


def test_renamed_puts_every_token_through_the_final_safe_name_map():
    """``--safe-spice-names`` mints a spelling on the spot for an unsafe token
    nothing before it knew, so the writer's tokens are renamed with the map the
    pass *ended* with -- ``SafeSpiceRenames.nets`` -- and not the one it started
    from (issue #9314). Both the extracted-net and the minted-node spellings
    follow it; a token the map does not know is the deck's own spelling.

    A token the writer escapes at its head is *not* such a token: it resolves
    through the map the pass started from, to the spelling that map already
    gave its report name (issue #9333), so only ``\\!EN$1`` -- a spelling the
    started map holds nowhere -- waits on the final map here."""
    spellings = DeckNetSpellings(
        extracted={1: "\\!EN", 3: "\\!EN$1", 5: "plain"},
        minted={"!EN__par": "\\!EN__par", "q__par": "q__par"},
        repeated=frozenset({1, 3}),
    )
    started_from = {"!EN": "_EN", "!EN__par": "_EN__par"}
    ended_with = {**started_from, "\\!EN$1": "__EN_1"}

    # What the pass started from reads the escaped tokens it holds a report
    # spelling for (`\!EN` is `!EN`)...
    began = spellings.renamed(started_from)
    assert began.extracted == {1: "_EN", 3: "\\!EN$1", 5: "plain"}
    assert began.minted == {"!EN__par": "_EN__par", "q__par": "q__par"}
    # ...but not a token it holds none for: that waits on what the pass
    # ended with, for the nets and for the minted nodes.
    final = spellings.renamed(ended_with)
    assert final.extracted == {1: "_EN", 3: "__EN_1", 5: "plain"}
    assert final.minted == {"!EN__par": "_EN__par", "q__par": "q__par"}
    assert final.repeated == spellings.repeated
    assert spellings.renamed(None) is spellings


def _make_shared_label_parallel_pair_layout():
    """:func:`_make_two_disjoint_nmos_shared_label_layout` with a second NMOS
    whose source sits on the *first* ``VGND`` island -- so that island has two
    device terminals (a star to fan out, a ladder to chain) while the second
    island keeps one."""
    layout = _make_two_disjoint_nmos_shared_label_layout()
    top = layout.cell("TOP")

    def draw(layer, datatype, box):
        top.shapes(layout.layer(layer, datatype)).insert(box)

    def label(text, x, y):
        top.shapes(layout.layer(67, 5)).insert(kdb.Text(text, kdb.Trans(x, y)))

    x0, y0 = 0, 3000
    draw(65, 20, kdb.Box(x0, y0, x0 + 2000, y0 + 1000))  # active
    draw(66, 20, kdb.Box(x0 + 800, y0 - 200, x0 + 1200, y0 + 1300))  # poly
    draw(66, 44, kdb.Box(x0 + 100, y0 + 300, x0 + 300, y0 + 700))  # licon1 (S)
    draw(67, 20, kdb.Box(x0, y0 + 200, x0 + 400, y0 + 800))  # li1 (S)
    draw(67, 20, kdb.Box(x0, 200, x0 + 400, y0 + 800))  # li1 strap to island 1
    draw(66, 44, kdb.Box(x0 + 1700, y0 + 300, x0 + 1900, y0 + 700))  # licon1 (D)
    draw(67, 20, kdb.Box(x0 + 1600, y0 + 200, x0 + 2000, y0 + 800))  # li1 (D)
    draw(66, 44, kdb.Box(x0 + 900, y0 + 1000, x0 + 1100, y0 + 1200))  # licon1 (G)
    draw(67, 20, kdb.Box(x0 + 850, y0 + 950, x0 + 1150, y0 + 1250))  # li1 (G)
    label("CD", x0 + 1800, y0 + 500)
    label("CG", x0 + 1000, y0 + 1100)
    return layout


def test_repeated_label_ladder_hub_is_the_ladder_middle_node(tmp_path):
    """The ladder branch of issue #9314 (``--distributed-rc``): the ladder's
    hub is its middle leg, which is the net itself, so ``hub_net`` is the
    deck's node for that island while that leg's ``leg_net`` keeps the label's
    report spelling (``--resistance-path`` takes those as reported) -- and
    ``pin_order`` still finds the middle leg by ``leg_net == net``."""
    path = _write_gds(_make_shared_label_parallel_pair_layout(), tmp_path / "p.gds")
    report = run_extract(
        path,
        "sky130",
        output=str(tmp_path / "p.spice"),
        parasitics=True,
        distributed_rc=True,
        critical_nets=["VGND"],
    )

    ladder, star = sorted(
        (n for n in report["parasitics"]["nets"] if n["net"] == "VGND"),
        key=lambda n: n["rc_model"] != "distributed",
    )
    assert ladder["rc_model"] == "distributed" and star["rc_model"] == "lumped"
    assert (ladder["spice_name"], ladder["hub_net"]) == ("VGND", "VGND")
    assert (star["spice_name"], star["hub_net"]) == ("VGND$1", "VGND$1")
    # The hub-resident leg is the one `leg_net == net`, at `pin_order`.
    assert ladder["terminals"][ladder["pin_order"]]["leg_net"] == ladder["net"]
    assert [t["leg_net"] == ladder["net"] for t in ladder["terminals"]].count(True) == 1

    # The JSON names the nodes the actual SPICE cards carry.
    _assert_hubs_address_the_written_deck(report)


@pytest.mark.parametrize("safe_spice_names", [False, True])
@pytest.mark.parametrize("label", ["!EN", "-EN", "[EN]", "/EN"])
def test_repeated_escaped_label_pairs_with_the_written_cards_by_net_id(
    tmp_path, label, safe_spice_names
):
    """Issue #9314 review: a repeated label the writer escapes (``\\!EN``,
    ``\\!EN$1``) is, under ``--safe-spice-names``, read through the rename map
    to the spelling the report already announced (``_EN``, ``_EN_1``; issue
    #9333) -- not renamed on the spot to a second one (``__EN``, ``__EN_1``)
    where it heads the deck's ``.SUBCKT``. ``spice_name`` and ``hub_net`` must
    be the nodes the deck's own cards carry, and each island's must pair with
    *its* capacitor. The second island's li1 is widened, so the two islands'
    capacitances differ and a swapped pairing cannot pass."""
    layout = _relabelled(
        _make_two_disjoint_nmos_shared_label_layout(
            second_source_li1_extension_dbu=300
        ),
        "VGND",
        label,
    )
    path = _write_gds(layout, tmp_path / "escaped.gds")
    report = run_extract(
        path,
        "sky130",
        output=str(tmp_path / "escaped.spice"),
        parasitics=True,
        safe_spice_names=safe_spice_names,
    )

    islands = sorted(
        (n for n in report["parasitics"]["nets"] if n["net"] == label),
        key=lambda n: n["net_id"],
    )
    assert len(islands) == 2
    assert islands[0]["capacitance_ff"] != pytest.approx(islands[1]["capacitance_ff"])

    caps = _ground_caps_by_node(report)
    ports = _subckt_header(report)
    for entry in islands:
        # The hub is the island itself, and both are a node the deck has: a
        # port of its header, with this island's own capacitor on it.
        assert entry["hub_net"] == entry["spice_name"]
        assert entry["hub_net"] in ports
        assert caps[entry["hub_net"]] == pytest.approx(
            entry["capacitance_ff"], rel=1e-3
        )
        if safe_spice_names:
            assert is_safe_spice_name(entry["hub_net"])
    assert islands[0]["hub_net"] != islands[1]["hub_net"]


@pytest.mark.parametrize("safe_spice_names", [False, True])
@pytest.mark.parametrize("label", ["A-B", "!A"])
def test_unique_escaped_label_keeps_its_hub_net_and_adds_spice_name(
    tmp_path, label, safe_spice_names
):
    """Issue #9314 review: a label drawn once keeps the ``hub_net`` it had
    before this issue -- the report's own spelling, the join key to the
    logical net name -- even where the writer escapes it (``A-B`` is written
    ``A\\x2dB``) or the safe-name pass renames it (``A_B``). The deck's
    spelling is only the additive ``spice_name``, and it is the node the
    entry's own capacitor hangs on."""
    layout = _relabelled(_make_two_disjoint_nmos_shared_label_layout(), "AD", label)
    path = _write_gds(layout, tmp_path / "unique.gds")
    report = run_extract(
        path,
        "sky130",
        output=str(tmp_path / "unique.spice"),
        parasitics=True,
        safe_spice_names=safe_spice_names,
    )

    (entry,) = (n for n in report["parasitics"]["nets"] if n["net"] == label)
    assert entry["hub_net"] == label
    assert entry["spice_name"] != label  # the writer/pass spells it differently
    assert _ground_caps_by_node(report)[entry["spice_name"]] == pytest.approx(
        entry["capacitance_ff"], rel=1e-3
    )
    if safe_spice_names:
        assert is_safe_spice_name(entry["spice_name"])
    # The same fixture's repeated `VGND` islands still follow the deck.
    vgnd = sorted(
        e["hub_net"] for e in report["parasitics"]["nets"] if e["net"] == "VGND"
    )
    assert vgnd == (["VGND", "VGND_1"] if safe_spice_names else ["VGND", "VGND$1"])
