"""gf180mcu drawn Metal4 resistor `rm4` (issue #8354).

A Metal4 (46/0) strip covered by `metal4_res` (110/14) is
`gf180mcu_fd_pr__rm4` on the 5LM and 6LM stacks: `res_extraction.lvs` at
`f6eeac7` extracts `resistor('rm4', 0.09, NResistor)` `unless METAL_LEVEL`
is `2LM`/`3LM`/`4LM`. The curated deck models the 5LM stack (Metal5 is its
top metal, see `decks/gf180mcu.py`), so `rm4` is unconditional there, like
`rm1`-`rm3`.

Every fixture is the measured shape from the issue: a 12x1 um bar whose
middle 6 um is marked (L = 6 um, W = 1 um, 6 squares), labelled at both
ends. The four rows of the issue's table are the contract:

- marked Metal4 -> one `rm4`, 0.54 ohm, two nets (native 5LM/6LM);
- marked Metal3 -> one `rm3`, 0.54 ohm, two nets (independent control);
- unmarked Metal4 -> no device, one net;
- marked Metal4 with an open in the body -> no device, two nets.

The native 4LM row (`tm11k`, 0.24 ohm for the same strip, because Metal4
is the top metal there) is a documented limitation of the 5LM deck, not a
target; see `docs/cli/extract.md`.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.cli import lvs_cmd, main
from klayout_tools.decks.gf180mcu import EXTRACTION_DECK
from klayout_tools.extract import run_extract
from klayout_tools.pdk_models import build_device_binding_map

_SQUARES = 6.0  # 6 um marked segment / 1 um width
_RHO = 0.09  # res_extraction.lvs: resistor('rm4', 0.09, ...), same as rm3
_R_OHM = _SQUARES * _RHO  # 0.54 ohm, the measured native 5LM/6LM value

_METAL3 = (42, 13)  # Metal3 / metal3_res
_METAL4 = (46, 14)  # Metal4 / metal4_res


def _draw_strip(
    layout: kdb.Layout,
    top: kdb.Cell,
    metal: int,
    marker_datatype: int,
    *,
    y: int = 0,
    prefix: str = "",
    marked: bool = True,
    open_body: bool = False,
) -> None:
    """One 12x1 um bar on `(metal, 0)` at height `y` (dbu, 1 nm), marked
    over x = 3..9 um, labelled `<prefix>LEFT` / `<prefix>RIGHT` on the
    `(metal, 10)` label purpose. `open_body` cuts a 0.5 um gap through the
    middle of the marked body, leaving two separate metal pieces."""

    def draw(layer: int, datatype: int, box: kdb.Box) -> None:
        top.shapes(layout.layer(layer, datatype)).insert(box)

    if open_body:
        draw(metal, 0, kdb.Box(0, y, 5750, y + 1000))
        draw(metal, 0, kdb.Box(6250, y, 12000, y + 1000))
    else:
        draw(metal, 0, kdb.Box(0, y, 12000, y + 1000))
    if marked:
        draw(110, marker_datatype, kdb.Box(3000, y, 9000, y + 1000))
    for x, name in ((1500, "LEFT"), (10500, "RIGHT")):
        top.shapes(layout.layer(metal, 10)).insert(
            kdb.Text(prefix + name, kdb.Trans(x, y + 500))
        )


def _gds(tmp_path: Path, name: str, *strips: dict) -> str:
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("RES")
    for strip in strips:
        _draw_strip(layout, top, **strip)
    path = tmp_path / f"{name}.gds"
    layout.write(str(path))
    return str(path)


def _extract(tmp_path: Path, gds: str, **kwargs) -> dict:
    return run_extract(
        gds, "gf180mcu", output=str(tmp_path / (Path(gds).stem + ".spice")), **kwargs
    )


def _net_names(report: dict) -> set[str]:
    return {net["name"] for net in report["nets"]}


def test_rm4_entry_mirrors_rm3_with_metal4_layers():
    """The deck entry is the plain two-terminal `rm1`-`rm3` shape on Metal4
    / `metal4_res`, cited to `res_extraction.lvs`'s own `rm4` class."""
    by_name = {r.name: r for r in EXTRACTION_DECK.resistors}
    rm4 = by_name["rm4"]
    assert (rm4.body, rm4.marker) == ((46, 0), (110, 14))
    assert rm4.sheet_rho_ohm_sq == _RHO == by_name["rm3"].sheet_rho_ohm_sq
    assert rm4.bulk_to_substrate is False
    assert rm4.flavour_option is None
    assert rm4.provenance.rule_id == "gf180mcu_fd_pr__rm4"
    assert rm4.provenance.source_path.endswith("rule_decks/res_extraction.lvs")
    lookup = build_device_binding_map("gf180mcu")["rm4"]
    assert (lookup.kind, lookup.device_class) == ("resistor", "rm4")


def test_pdk_resolved_rm4_writes_a_two_terminal_subckt_call(tmp_path):
    """`--pdk gf180mcuA` writes `rm4` as a real `X` call to `.subckt rm4`
    (declared in `sm141064.ngspice` at `f6eeac7`), never a bare `R` card."""
    gds = _gds(tmp_path, "rm4_pdk", {"metal": 46, "marker_datatype": 14})
    root = tmp_path / "pdk_install"
    (root / "gf180mcuA" / "libs.tech").mkdir(parents=True)
    report = _extract(tmp_path, gds, pdk_variant="gf180mcuA", pdk_root=str(root))

    assert report["device_counts"] == {"rm4": 1}
    lines = Path(report["netlist_path"]).read_text().splitlines()
    (card,) = (line for line in lines if line[:1] in ("R", "X"))
    assert card.startswith("X"), card
    assert sorted(card.split()[1:3]) == ["LEFT", "RIGHT"]
    assert " rm4 " in card
    assert "r_length=6U" in card and "r_width=1U" in card


@pytest.mark.parametrize("metal_top", [None, "6K", "9K", "11K", "30K"])
def test_marked_metal4_extracts_one_rm4_at_the_native_5lm_value(tmp_path, metal_top):
    """Positive row: marked Metal4 is one `rm4`, 0.54 ohm, two nets. The
    top-metal thickness option only selects the Metal5 `tm*` flavour on
    this deck, so it never changes the Metal4 result."""
    gds = _gds(tmp_path, "rm4", {"metal": 46, "marker_datatype": 14})
    options = {} if metal_top is None else {"deck_options": {"metal_top": metal_top}}
    report = _extract(tmp_path, gds, **options)

    assert report["device_counts"] == {"rm4": 1}
    (device,) = report["devices"]
    assert device["class"] == "rm4"
    assert device["params"]["l_um"] == pytest.approx(6.0)
    assert device["params"]["w_um"] == pytest.approx(1.0)
    assert device["params"]["r_ohm"] == pytest.approx(_R_OHM)
    assert {device["nets"]["a"], device["nets"]["b"]} == {"LEFT", "RIGHT"}
    assert "w" not in device["nets"]
    assert _net_names(report) == {"LEFT", "RIGHT"}


def test_marked_metal3_control_is_still_one_rm3(tmp_path):
    """Independent control: the Metal3 strip is unchanged by `rm4`."""
    gds = _gds(tmp_path, "rm3", {"metal": 42, "marker_datatype": 13})
    report = _extract(tmp_path, gds)

    assert report["device_counts"] == {"rm3": 1}
    (device,) = report["devices"]
    assert device["params"]["r_ohm"] == pytest.approx(_R_OHM)
    assert _net_names(report) == {"LEFT", "RIGHT"}


def test_unmarked_metal4_stays_one_conductor(tmp_path):
    """Missing-marker control: no `metal4_res`, no resistor, one net."""
    gds = _gds(tmp_path, "bare", {"metal": 46, "marker_datatype": 14, "marked": False})
    report = _extract(tmp_path, gds)

    assert report["device_counts"] == {}
    assert len(report["nets"]) == 1
    assert set(report["nets"][0]["name"].split("|")) == {"LEFT", "RIGHT"}


def test_marked_metal4_with_an_open_body_is_not_a_resistor(tmp_path):
    """Broken-metal control: a cut conductor under the marker is two
    separate nets, never reported as a resistor between them."""
    gds = _gds(
        tmp_path, "open", {"metal": 46, "marker_datatype": 14, "open_body": True}
    )
    report = _extract(tmp_path, gds)

    assert report["device_counts"] == {}
    assert _net_names(report) == {"LEFT", "RIGHT"}


def test_metal3_and_metal4_resistors_side_by_side_keep_their_classes(tmp_path):
    """One marked Metal3 strip and one marked Metal4 strip in the same cell
    are one `rm3` and one `rm4`, never two of one class."""
    gds = _gds(
        tmp_path,
        "both",
        {"metal": 42, "marker_datatype": 13, "prefix": "M3"},
        {"metal": 46, "marker_datatype": 14, "prefix": "M4", "y": 5000},
    )
    report = _extract(tmp_path, gds)

    assert report["device_counts"] == {"rm3": 1, "rm4": 1}
    by_class = {d["class"]: d for d in report["devices"]}
    assert {by_class["rm3"]["nets"]["a"], by_class["rm3"]["nets"]["b"]} == {
        "M3LEFT",
        "M3RIGHT",
    }
    assert {by_class["rm4"]["nets"]["a"], by_class["rm4"]["nets"]["b"]} == {
        "M4LEFT",
        "M4RIGHT",
    }


def test_metal4_marker_does_not_mark_metal3(tmp_path):
    """Cross-marker control: `metal4_res` over Metal3 (and `metal3_res` over
    Metal4) recognises nothing -- each marker belongs to its own level."""
    gds = _gds(
        tmp_path,
        "swapped",
        {"metal": 42, "marker_datatype": 14, "prefix": "M3"},
        {"metal": 46, "marker_datatype": 13, "prefix": "M4", "y": 5000},
    )
    assert _extract(tmp_path, gds)["device_counts"] == {}


# --------------------------------------------------------------------------- #
# `klt lvs` with a `subckt-call` reference: the symptom-2 parse failure.
# --------------------------------------------------------------------------- #


def _lvs_exit(tmp_path: Path, gds: str, model: str, capsys) -> tuple[int, dict]:
    ref = tmp_path / f"ref_{model}.spice"
    ref.write_text(f".subckt RES LEFT RIGHT\nR1 LEFT RIGHT {model} l=6u w=1u\n.ends\n")
    request = tmp_path / f"request_{model}.json"
    request.write_text(
        json.dumps(
            {
                "layout": {"file": gds, "deck": "gf180mcu", "top": "RES"},
                "reference": {
                    "netlist": str(ref),
                    "top": "RES",
                    "form": "subckt-call",
                    "deck": "gf180mcu",
                },
            }
        )
    )
    code = main(["lvs", str(request), "--format", "json"])
    return code, json.loads(capsys.readouterr().out)


def test_lvs_rm4_subckt_call_reference_matches_marked_metal4(tmp_path, capsys):
    """LVS accept: an `R.. a b rm4 l=.. w=..` reference parses with no
    `device_map` and matches the marked Metal4 layout (exit 0)."""
    gds = _gds(tmp_path, "rm4", {"metal": 46, "marker_datatype": 14})
    code, report = _lvs_exit(tmp_path, gds, "rm4", capsys)

    assert report["status"] == "match", report
    assert code == lvs_cmd.EXIT_MATCH
    assert report["counts"]["devices"] == {"layout": 1, "reference": 1, "matched": 1}


@pytest.mark.parametrize(
    ("layout_metal", "reference_model"),
    [(_METAL3, "rm4"), (_METAL4, "rm3")],
    ids=["rm4-ref-vs-rm3-layout", "rm3-ref-vs-rm4-layout"],
)
def test_lvs_rm3_rm4_class_swap_is_a_mismatch(
    tmp_path, capsys, layout_metal, reference_model
):
    """LVS reject: the same strip compared against the other level's class
    is a device mismatch (exit 3), in both directions."""
    metal, marker = layout_metal
    gds = _gds(tmp_path, "layout", {"metal": metal, "marker_datatype": marker})
    code, report = _lvs_exit(tmp_path, gds, reference_model, capsys)

    assert report["status"] == "mismatch", report
    assert code == lvs_cmd.EXIT_MISMATCH == 3
    assert report["counts"]["devices"]["matched"] == 0


# --------------------------------------------------------------------------- #
# Marked Metal4 under a MiM bottom plate (the curated scope's "not traced"
# edge). The MiM `bottom_plate` is also Metal4 (46/0); this pins what the
# curated deck does when a `metal4_res`-marked strip sits beside a MiM cap.
# --------------------------------------------------------------------------- #


def test_marked_metal4_beside_a_mim_cap_is_still_one_rm4(tmp_path):
    """A MiM cap (FuseTop + CAP_MK + MIM_L_MK over a Metal4 plate) and a
    separate marked Metal4 strip in the same cell extract as one cap and
    one `rm4`: the resistor marker does not disturb the cap, and the cap's
    Metal4 plate does not absorb the resistor."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("RES")
    _draw_strip(layout, top, 46, 14)
    for (layer, datatype), box in (
        ((46, 0), kdb.Box(20000, -10000, 40000, 10000)),  # Metal4 bottom plate
        ((75, 0), kdb.Box(25000, -5000, 35000, 5000)),  # FuseTop top plate
        ((117, 5), kdb.Box(24000, -6000, 36000, 6000)),  # CAP_MK
        ((117, 10), kdb.Box(24000, -6000, 36000, 6000)),  # MIM_L_MK
    ):
        top.shapes(layout.layer(layer, datatype)).insert(box)
    gds = tmp_path / "mim.gds"
    layout.write(str(gds))

    report = _extract(tmp_path, str(gds))

    assert report["device_counts"] == {"cap_mim_2f0_m4m5_noshield": 1, "rm4": 1}
    (rm4,) = (d for d in report["devices"] if d["class"] == "rm4")
    assert rm4["params"]["r_ohm"] == pytest.approx(_R_OHM)
    assert {rm4["nets"]["a"], rm4["nets"]["b"]} == {"LEFT", "RIGHT"}
