"""`--pdk` binding for sky130's eight junction-diode classes (issue #9882).

Under `--pdk sky130A` each class is written as an `X` call on its
`sky130_fd_pr__<class>` wrapper with bare um^2 / um `area` and `perim`,
matching `libs.tech/ngspice/sky130_fd_pr__model__r+c.model.spice`. Reuses the
layout fixtures from `test_lvs_device_provenance.py` in its own module so no
size-ratcheted test file grows (mirroring `test_extract_sg13g2_antenna_diodes.py`).
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.tool_probes import HAVE_NGSPICE
from klayout_tools import pdk
from klayout_tools.decks.sky130 import EXTRACTION_DECK
from klayout_tools.extract import run_extract
from klayout_tools.lvs import run_lvs
from klayout_tools.netlist_normalize import convert_reference_netlist
from klayout_tools.pdk_diode_models import DIODE_MODEL_TABLE
from klayout_tools.pdk_models import resolve_device_bindings
from klayout_tools.pex_asap7 import diode_adapted_netlist
from test_lvs_device_provenance import (
    _DBU_UM,
    _SKY130_DIODE_FLAVOURS,
    _box_um,
    _make_sky130_diode_layout,
    _write_gds,
)

_SKY130_CLASSES = sorted(_SKY130_DIODE_FLAVOURS)
_PWD_05V5 = "diode_pw2nd_05v5"
_NWD_05V5 = "diode_pd2nw_05v5"


def _cards(report: dict) -> list[str]:
    """Every device card the extraction wrote (`D` or `X`)."""
    text = Path(report["netlist_path"]).read_text()
    return [line for line in text.splitlines() if line[:1] in ("D", "X")]


def _extract(tmp_path: Path, layout: kdb.Layout, name: str, *, with_pdk: bool) -> dict:
    path = _write_gds(layout, tmp_path / f"{name}.gds")
    kwargs = (
        {"pdk_variant": "sky130A", "pdk_root": _pdk_root(tmp_path)} if with_pdk else {}
    )
    return run_extract(path, "sky130", output=str(tmp_path / f"{name}.spice"), **kwargs)


def _pdk_root(tmp_path: Path) -> str:
    root = tmp_path / "pdk_install"
    (root / "sky130A" / "libs.tech").mkdir(parents=True, exist_ok=True)
    return str(root)


def _make_sky130_diode_layout_sized(
    name: str, width_um: float, height_um: float
) -> kdb.Layout:
    """One rectangular `width_um` x `height_um` sky130 junction diode."""
    n_plus, implants = _SKY130_DIODE_FLAVOURS[name]
    layout = kdb.Layout()
    top = layout.create_cell("TOP")

    def draw(layer: int, datatype: int, box: kdb.Box) -> None:
        top.shapes(layout.layer(layer, datatype)).insert(box)

    if not n_plus:
        draw(64, 20, _box_um(-1.0, -1.0, width_um + 1.0, height_um + 1.0))  # nwell
    draw(81, 23, _box_um(-0.2, -0.2, width_um + 0.2, height_um + 0.2))  # areaid.diode
    draw(65, 20, _box_um(0.0, 0.0, width_um, height_um))  # diff
    draw(
        *(93, 44) if n_plus else (94, 20),
        _box_um(-0.1, -0.1, width_um + 0.1, height_um + 0.1),
    )
    for layer, datatype in implants:
        draw(layer, datatype, _box_um(-0.3, -0.3, width_um + 0.3, height_um + 0.3))
    draw(66, 44, _box_um(0.4, 0.4, 0.6, 0.6))  # licon1
    draw(67, 20, _box_um(0.3, 0.3, 0.7, 0.7))  # li1
    top.shapes(layout.layer(67, 5)).insert(
        kdb.Text("TERM", kdb.Trans(round(0.5 / _DBU_UM), round(0.5 / _DBU_UM)))
    )
    return layout


# --------------------------------------------------------------------------- #
# The writing direction: `klt extract --deck sky130 --pdk sky130A`
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("name", _SKY130_CLASSES)
def test_pdk_resolved_binds_every_sky130_diode_to_its_pdk_subcircuit(
    tmp_path: Path, name: str
):
    """Each of the eight curated classes is an `X` call on its matching
    `sky130_fd_pr__<class>` subcircuit, anode first then cathode, stating the
    drawn 1um x 1um junction as bare `area=1 perim=4`."""
    report = _extract(tmp_path, _make_sky130_diode_layout(name), "diode", with_pdk=True)

    assert report["device_counts"] == {name: 1}
    (card,) = _cards(report)
    tokens = card.split()
    assert tokens[0].startswith("X"), card
    assert tokens[3] == f"sky130_fd_pr__{name}", card
    assert tokens[4:] == ["area=1", "perim=4"], card

    # Anode then cathode (`DeviceClassDiode` A/C order, matching the wrapper).
    nets = report["devices"][0]["nets"]
    if name.startswith("diode_pw2nd"):
        assert tokens[1:3] == [EXTRACTION_DECK.substrate_net, "TERM"], card
        assert nets == {"a": EXTRACTION_DECK.substrate_net, "c": "TERM"}
    else:
        assert tokens[1] == "TERM" and nets["a"] == "TERM", card
        cathode = nets["c"]
        assert cathode and cathode not in ("TERM", EXTRACTION_DECK.substrate_net)
        assert tokens[2] not in ("TERM", EXTRACTION_DECK.substrate_net), card


@pytest.mark.parametrize(
    ("name", "width_um", "height_um", "area_um2", "perimeter_um"),
    [
        (_PWD_05V5, 3.0, 1.0, 3.0, 8.0),
        (_NWD_05V5, 5.0, 0.5, 2.5, 11.0),
    ],
)
def test_pdk_resolved_diode_card_states_the_measured_area_and_perimeter(
    tmp_path: Path,
    name: str,
    width_um: float,
    height_um: float,
    area_um2: float,
    perimeter_um: float,
):
    """A non-square junction from each family: the card's `area`/`perim` are
    the extractor's own measured values, in bare um^2 / um -- not the `l`/`w`
    rectangle the sg13g2 binding derives, and not SI-scaled."""
    layout = _make_sky130_diode_layout_sized(name, width_um, height_um)
    report = _extract(tmp_path, layout, "rect", with_pdk=True)

    (device,) = report["devices"]
    assert device["params"] == {
        "area_um2": pytest.approx(area_um2),
        "perimeter_um": pytest.approx(perimeter_um),
    }
    (card,) = _cards(report)
    assert card.split()[3] == f"sky130_fd_pr__{name}", card
    assert card.split()[4:] == [
        f"area={device['params']['area_um2']:g}",
        f"perim={device['params']['perimeter_um']:g}",
    ], card


@pytest.mark.parametrize("name", _SKY130_CLASSES)
def test_without_pdk_sky130_diodes_keep_their_bare_d_card(tmp_path: Path, name: str):
    """The carve-out half: `--pdk` is what binds the diodes. Without it the
    deck still writes KLayout's bare `D` card naming the device class, with
    the `A=`/`P=` spelling `klt lvs` reads back."""
    report = _extract(
        tmp_path, _make_sky130_diode_layout(name), "diode", with_pdk=False
    )

    (card,) = _cards(report)
    assert card.split()[0].startswith("D"), card
    assert card.split()[3] == name, card
    assert card.endswith(" A=1P P=4U"), card


def test_sky130_diode_bindings_are_in_the_resolved_writer_table():
    """`resolve_device_bindings` -- the table the writer delegate reads --
    carries all eight classes as `diode` bindings in sky130's bare-um style,
    and no other deck gained one."""
    from klayout_tools.decks import get_extraction_deck
    from klayout_tools.pdk_models import GEOMETRY_STYLE_BARE_UM

    bindings = resolve_device_bindings("sky130", "sky130A", EXTRACTION_DECK)
    diodes = {name: b for name, b in bindings.items() if b.kind == "diode"}
    assert set(diodes) == set(DIODE_MODEL_TABLE[("sky130", "sky130")])
    assert set(diodes) == {d.name for d in EXTRACTION_DECK.diodes}
    for name, binding in diodes.items():
        assert binding.subckt == f"sky130_fd_pr__{name}", name
        assert binding.terminals == ("A", "C"), name
        assert binding.geometry_style == GEOMETRY_STYLE_BARE_UM, name
        assert binding.states_area_perim is True, name

    gf = resolve_device_bindings(
        "gf180mcu", "gf180mcuA", get_extraction_deck("gf180mcu")
    )
    assert not [b for b in gf.values() if b.kind == "diode"]


# --------------------------------------------------------------------------- #
# The ingestion direction: `klt lvs` reading the bound extraction back
# --------------------------------------------------------------------------- #


def _lvs_report(tmp_path: Path, name: str, *, bound_reference: bool) -> dict:
    """Compare a plain (no-`--pdk`) extraction against the `--pdk`-bound
    extraction of the same layout (`bound_reference`), or against a hand-
    written subcircuit call."""
    extracted = Path(
        _extract(tmp_path, _make_sky130_diode_layout(name), "layout", with_pdk=False)[
            "netlist_path"
        ]
    )
    if bound_reference:
        reference = _extract(
            tmp_path, _make_sky130_diode_layout(name), "ref", with_pdk=True
        )["netlist_path"]
    else:
        reference = str(tmp_path / "ref.spice")
        n_plus = name.startswith("diode_pw2nd")
        ports, nodes = ("TERM VSUBS", "VSUBS TERM") if n_plus else ("TERM", "TERM WELL")
        Path(reference).write_text(
            f".subckt TOP {ports}\n"
            f"X1 {nodes} sky130_fd_pr__{name} area=1 perim=4\n.ends\n"
        )
    request = {
        "layout": {"netlist": str(extracted), "top": "TOP"},
        "reference": {
            "netlist": reference,
            "top": "TOP",
            "form": "subckt-call",
            "deck": "sky130",
        },
    }
    return run_lvs(json.dumps(request))


@pytest.mark.parametrize("name", _SKY130_CLASSES)
@pytest.mark.parametrize("bound_reference", [True, False])
def test_run_lvs_matches_the_pdk_bound_extraction_against_the_plain_one(
    tmp_path: Path, name: str, bound_reference: bool
):
    """The PDK-bound `X … area=1 perim=4` extraction is accepted as an LVS
    reference and matches the unbound `D … A=1P P=4U` form on diode class and
    terminal connectivity (issue #4319's ingestion path reading back the card
    this issue's writer now emits)."""
    report = _lvs_report(tmp_path, name, bound_reference=bound_reference)
    assert report["status"] == "match", report
    assert "reference.unresolved_subckt_call" not in json.dumps(report)


@pytest.mark.parametrize("name", _SKY130_CLASSES)
def test_pdk_bound_diode_card_reads_back_as_its_measured_area_and_perimeter(
    name: str,
):
    """What the bound card contributes to that compare: ingestion converts it
    to the plain `D … <class> A=1P P=4U` card -- the same um^2 / um values the
    unbound extraction writes -- so no measured geometry is lost or rescaled
    on the way in (the `l`/`w` rectangle a sg13g2-style binding would state
    is *not* what these cells take)."""
    converted = convert_reference_netlist(
        f".subckt TOP A C\nX1 A C sky130_fd_pr__{name} area=1 perim=4\n.ends TOP\n",
        deck="sky130",
    ).text
    assert f"D1 A C {name} A=1P P=4U" in converted, converted


def test_pdk_bound_diode_card_reads_back_a_non_square_junction():
    """A non-square junction round-trips with its own measured area and
    perimeter, not those of the square an `l`/`w` binding would have chosen."""
    converted = convert_reference_netlist(
        ".subckt TOP A C\n"
        "X1 A C sky130_fd_pr__diode_pd2nw_05v5 area=3 perim=8\n"
        ".ends TOP\n",
        deck="sky130",
    ).text
    assert "D1 A C diode_pd2nw_05v5 A=3P P=8U" in converted, converted


def test_run_lvs_pdk_bound_diode_polarity_matters(tmp_path: Path):
    """Anode and cathode swapped on the bound card is a mismatch (a lone diode
    is graph-symmetric, so the check uses a shared-net pair)."""
    reference = tmp_path / "ref.spice"
    reference.write_text(
        ".subckt TOP A X Y\n"
        "X1 X A sky130_fd_pr__diode_pd2nw_05v5 area=1 perim=4\n"
        "X2 Y A sky130_fd_pr__diode_pd2nw_05v5 area=1 perim=4\n.ends\n"
    )
    layout = tmp_path / "layout.spice"
    layout.write_text(
        ".subckt TOP A X Y\n"
        "D1 A X diode_pd2nw_05v5 A=1P P=4U\n"
        "D2 A Y diode_pd2nw_05v5 A=1P P=4U\n.ends\n"
    )
    report = run_lvs(
        json.dumps(
            {
                "layout": {"netlist": str(layout), "top": "TOP"},
                "reference": {
                    "netlist": str(reference),
                    "top": "TOP",
                    "form": "subckt-call",
                    "deck": "sky130",
                },
            }
        )
    )
    assert report["status"] != "match", report


# --------------------------------------------------------------------------- #
# End to end against the real vendor deck, gated on simulator + PDK
# --------------------------------------------------------------------------- #


def _find_real_sky130_ngspice() -> tuple[str, str, str] | None:
    """``(pdk_root, variant, sky130.lib.spice)`` for a real installed sky130
    variant (`libs.tech/ngspice/`, preferring ``sky130A``), or None."""
    try:
        result = pdk.list_pdks()
    except Exception:
        return None
    found: list[tuple[str, str, str]] = []
    for install in result["installs"]:
        for variant in install["variants"]:
            if not variant["name"].startswith("sky130"):
                continue
            candidate = (
                Path(install["root"])
                / variant["name"]
                / "libs.tech"
                / "ngspice"
                / "sky130.lib.spice"
            )
            if candidate.is_file():
                found.append((install["root"], variant["name"], str(candidate)))
    found.sort(key=lambda item: (item[1] != "sky130A", item[1]))
    return found[0] if found else None


_REAL_SKY130 = _find_real_sky130_ngspice()
_NEEDS_VENDOR_DECK = pytest.mark.skipif(
    not HAVE_NGSPICE or _REAL_SKY130 is None,
    reason="needs ngspice and a real sky130 install resolvable via list_pdks()",
)


def _run_ngspice(deck: Path) -> str:
    result = subprocess.run(
        ["ngspice", "-b", str(deck)],
        capture_output=True,
        text=True,
        cwd=deck.parent,
        timeout=180,
    )
    return result.stdout + result.stderr


@_NEEDS_VENDOR_DECK
def test_pdk_bound_sky130_diode_cards_load_and_evaluate_in_ngspice(tmp_path: Path):
    """All eight emitted `X` cards solve an `.op` against the real `sky130A`
    `tt` library with anode-first polarity and bare um^2/um scaling; the
    legacy PEX-rewritten `D … area=1p pj=4u` card fails at netlist load."""
    assert _REAL_SKY130 is not None
    _root, _variant, lib_spice = _REAL_SKY130
    lines = [f'.lib "{lib_spice}" tt']
    probes: list[str] = []
    for index, name in enumerate(_SKY130_CLASSES):
        report = _extract(
            tmp_path, _make_sky130_diode_layout(name), f"d{index}", with_pdk=True
        )
        assert (
            diode_adapted_netlist(
                report["netlist_path"], work_dir=str(tmp_path), label="dut", side="ext"
            )
            == report["netlist_path"]
        )
        (card,) = _cards(report)
        tokens = card.split()
        assert tokens[0].startswith("X") and tokens[3] == f"sky130_fd_pr__{name}"
        lines.append(" ".join([f"Xf{index}", f"A{index}", "0", *tokens[3:]]))
        lines.append(f"Vf{index} A{index} 0 dc 0.6")
        probes.append(f"i(Vf{index})")
        if name in (_PWD_05V5, _NWD_05V5):
            lines.append(" ".join([f"Xr{index}", "0", f"C{index}", *tokens[3:]]))
            lines.append(f"Vr{index} C{index} 0 dc 0.6")
            probes.append(f"i(Vr{index})")
    lines += [".control", "op", "print " + " ".join(probes), ".endc", ".end", ""]

    as_written = _run_ngspice(_write(tmp_path / "bound.spice", "\n".join(lines)))
    assert "could not find a valid modelname" not in as_written, as_written[-2000:]
    for index, name in enumerate(_SKY130_CLASSES):
        fwd = re.search(rf"i\(vf{index}\)\s*=\s*(\S+)", as_written)
        assert fwd is not None, (name, as_written[-2000:])
        assert abs(float(fwd.group(1))) > 1e-10, (name, fwd.group(1))
        if name in (_PWD_05V5, _NWD_05V5):
            rev = re.search(rf"i\(vr{index}\)\s*=\s*(\S+)", as_written)
            assert rev is not None, (name, as_written[-2000:])
            assert abs(float(fwd.group(1))) > 1e3 * abs(float(rev.group(1)))

    legacy = _run_ngspice(
        _write(
            tmp_path / "legacy.spice",
            f'.lib "{lib_spice}" tt\n'
            f"D1 A 0 {_PWD_05V5} area=1p pj=4u\n"
            "Vf A 0 dc 0.6\n.control\nop\nprint i(Vf)\n.endc\n.end\n",
        )
    )
    assert "could not find a valid modelname" in legacy, legacy[-2000:]


@_NEEDS_VENDOR_DECK
def test_pex_extracted_leg_evaluates_sky130_diode_against_tt(tmp_path: Path):
    """End-to-end `run_pex` against `sky130A` `tt`: the extracted leg loads
    the bound `sky130_fd_pr__diode_pw2nd_05v5` call and evaluates the same
    uA-scale forward current as the schematic leg."""
    from klayout_tools.gen import generate
    from klayout_tools.pex import run_pex

    assert _REAL_SKY130 is not None
    pdk_root, variant, lib_spice = _REAL_SKY130
    gds = str(tmp_path / "diode.gds")
    gen = generate(
        {
            "generator": "diode",
            "pdk": {"variant": variant, "root": pdk_root},
            "params": {
                "kind": "n_psub",
                "voltage_class": "05v5",
                "width_um": 5.0,
                "length_um": 2.0,
            },
            "options": {"output": gds},
        }
    )
    layout = kdb.Layout()
    layout.read(gds)
    top = layout.top_cell()
    for port in gen["ports"]:
        top.shapes(layout.layer(67, 5)).insert(
            kdb.Text(
                port["name"],
                kdb.Trans(
                    round(port["x_um"] / layout.dbu), round(port["y_um"] / layout.dbu)
                ),
            )
        )
    layout.write(gds)

    dut = _write(
        tmp_path / "schematic_dut.spice",
        f".SUBCKT {top.name} ANODE CATHODE\n"
        "X1 ANODE CATHODE sky130_fd_pr__diode_pw2nd_05v5 area=10 perim=14\n"
        f".ENDS {top.name}\n",
    )
    tb = _write(
        tmp_path / "tb.spice",
        f'.lib "{lib_spice}" tt\n.include "{dut}"\n'
        f"Xdut ANODE CATHODE {top.name}\nVf ANODE 0 DC 0.6\nVc CATHODE 0 DC 0\n",
    )
    req = _write(
        tmp_path / "req.json",
        json.dumps(
            {
                "netlist": str(tb),
                "analysis": {"kind": "op"},
                "measurements": [{"name": "ifwd", "expr": "i(Vf)"}],
            }
        ),
    )
    report = run_pex(
        gds,
        [str(req)],
        "sky130",
        pdk_variant=variant,
        pdk_root=pdk_root,
        backend="local",
    )
    assert report["status"] == "pass", report
    assert report["errored"] == 0 and report["passed"] == 1
    (row,) = report["delta"]
    assert row["extracted_status"] == "pass"
    assert abs(row["extracted_value"]) > 1e-7
    assert row["extracted_value"] == pytest.approx(row["schematic_value"], rel=0.05)


def _write(path: Path, text: str) -> Path:
    path.write_text(text)
    return path
