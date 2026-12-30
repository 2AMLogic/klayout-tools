"""`klt pex`'s fixed-width resistor model selection (issue #12224).

A schematic names a sky130 precision poly resistor by its width-specific
wrapper; extraction writes the generic parent with ``w=``. Every layout here is
drawn and extracted for real. The simulated cases carry their own synthetic
models in the testbench (no vendored PDK data), shaped like sky130A's
``libs.tech/combined`` library: each wrapper calls the generic parent with its
width filled in.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.pex import run_pex
from klayout_tools.pex_model_selection import _requested_wrappers, _rewrite_cards

needs_ngspice = pytest.mark.skipif(
    shutil.which("ngspice") is None, reason="needs ngspice"
)

WIDTHS = {0.35: "0p35", 0.69: "0p69", 1.41: "1p41", 2.85: "2p85", 5.73: "5p73"}
#: family -> implant marker over the body (rpm / urpm)
FAMILIES = {"high": (86, 20), "xhigh": (79, 20)}


def _generic(family: str) -> str:
    return f"sky130_fd_pr__res_{family}_po"


def _wrapper(family: str, width_um: float) -> str:
    return f"{_generic(family)}_{WIDTHS[width_um]}"


def _draw(layout: kdb.Layout, top_name: str, family: str, width_um: float) -> None:
    """A 6 um precision poly resistor body with a contacted head at each end."""
    top = layout.create_cell(top_name)
    width = round(width_um * 1000)
    mid = width // 2

    def draw(layer: tuple[int, int], box: kdb.Box) -> None:
        top.shapes(layout.layer(*layer)).insert(box)

    draw((66, 20), kdb.Box(0, 0, 12000, width))  # poly.drawing
    body = kdb.Box(3000, 0, 9000, width)
    draw((66, 13), body)  # poly.res
    draw((94, 20), body.enlarged(200, 200))  # psdm
    draw(FAMILIES[family], body.enlarged(200, 200))
    for x, name in ((1500, "RA"), (10500, "RB")):
        draw((66, 44), kdb.Box(x - 100, mid - 100, x + 100, mid + 100))  # licon1
        draw((67, 20), kdb.Box(x - 400, mid - 300, x + 400, mid + 300))  # li1
        top.shapes(layout.layer(67, 5)).insert(kdb.Text(name, kdb.Trans(x, mid)))


def _layout(tmp_path: Path, *tops: tuple[str, str, float]) -> str:
    layout = kdb.Layout()
    for name, family, width_um in tops or (("RES", "xhigh", 1.41),):
        _draw(layout, name, family, width_um)
    path = tmp_path / "res.gds"
    layout.write(str(path))
    return str(path)


def _pdk_root(tmp_path: Path) -> str:
    combined = tmp_path / "pdk" / "sky130A" / "libs.tech" / "combined"
    combined.mkdir(parents=True, exist_ok=True)
    (combined.parent / "klayout").mkdir(exist_ok=True)
    (combined / "sky130.lib.spice").write_text(".lib tt\n.endl tt\n")
    return str(tmp_path / "pdk")


def _dut(tmp_path: Path, *cards: str, tops: tuple[str, ...] = ("RES",)) -> str:
    path = tmp_path / "dut.spice"
    path.write_text(
        "".join(
            # the extraction makes the substrate under the body a third pin
            f".SUBCKT {top} RA RB vsubs\n"
            + "".join(f"{c}\n" for c in cards)
            + ".ENDS\n"
            for top in tops
        )
    )
    return str(path)


def _card(model: str, params: str = "l=6 mult=1", name: str = "XR1") -> str:
    return f"{name} RA RB vsubs {model} {params}"


def _request(tmp_path: Path, dut: str, tops: tuple[str, ...] = ("RES",)) -> str:
    """One testbench around ``dut``, defining generic models and wrappers."""
    models = []
    for family, sheet in (("high", 320), ("xhigh", 2000)):
        models.append(
            f".subckt {_generic(family)} r0 r1 sub w=1 l=1\n"
            f"R1 r0 r1 {{{sheet}*l/w}}\n.ends\n"
        )
        models.extend(
            f".subckt {_wrapper(family, width_um)} r0 r1 sub mult=1 l=1\n"
            f"x0 r0 r1 sub {_generic(family)} l=l w={width_um}\n.ends\n"
            for width_um in WIDTHS
        )
    testbench = tmp_path / "testbench.spice"
    testbench.write_text(
        f'* fixed-width resistor bench\n.include "{dut}"\n'
        + "".join(models)
        + "Vdd RA 0 DC 1.8\n"
        + "".join(
            f"Xres{i} RA RB{i} 0 {top}\nRload{i} RB{i} 0 10k\n"
            for i, top in enumerate(tops)
        )
    )
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "netlist": str(testbench),
                "analysis": {"kind": "tran", "args": "1n 1u"},
                "measurements": [
                    {"name": "vout", "spice": ".meas tran vout FIND v(RB0) AT=1u"}
                ],
            }
        )
    )
    return str(request)


def _pex(tmp_path: Path, layout: str, testbenches: list[str], **kwargs) -> dict:
    return run_pex(
        layout,
        testbenches,
        "sky130",
        pdk_variant="sky130A",
        pdk_root=_pdk_root(tmp_path),
        **kwargs,
    )


def _extract_only(tmp_path: Path, layout: str, dut: str, **kwargs) -> dict:
    kwargs.setdefault("output", str(tmp_path / "out.spice"))
    return _pex(
        tmp_path, layout, [], extract_only=True, reference_netlist=dut, **kwargs
    )


def _x_cards(path: Path) -> list[list[str]]:
    return [
        line.split() for line in path.read_text().splitlines() if line.startswith("X")
    ]


def content_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@needs_ngspice
def test_wrapper_reference_passes_end_to_end(tmp_path, capsys):
    """The issue's case through the CLI: both legs simulate, exit 0."""
    layout = _layout(tmp_path)
    request = _request(tmp_path, _dut(tmp_path, _card(_wrapper("xhigh", 1.41))))

    exit_code = main(
        ["pex", layout, request, "--deck", "sky130", "--pdk", "sky130A"]
        + ["--pdk-root", _pdk_root(tmp_path), "--device-only-leg", "--format", "json"]
    )

    report = json.loads(capsys.readouterr().out)
    assert (exit_code, report["status"]) == (0, "pass"), report
    assert report["model_mismatch"] is None
    assert not any("model comparability" in w for w in report.get("warnings", []))
    (row,) = report["delta"]
    assert row["schematic_value"] == pytest.approx(1.8 * 10 / (10 + 12 / 1.41), 1e-3)
    assert row["extracted_value"] == pytest.approx(row["schematic_value"], 0.05)
    assert row["device_only_value"] == pytest.approx(row["schematic_value"], 1e-3)
    assert report["model_selections"] == [
        {
            "extracted_model": _generic("xhigh"),
            "selected_model": _wrapper("xhigh", 1.41),
            "width_um": 1.41,
            "cards": 1,
        }
    ]


@pytest.mark.parametrize("width_um", WIDTHS)
@pytest.mark.parametrize("family", FAMILIES)
def test_every_curated_wrapper_is_selected(tmp_path, family, width_um):
    layout = _layout(tmp_path, ("RES", family, width_um))
    dut = _dut(tmp_path, _card(_wrapper(family, width_um)))

    report = _extract_only(tmp_path, layout, dut)

    netlist = tmp_path / "out.spice"
    ((_, *nodes, model, length),) = _x_cards(netlist)
    assert (model, length) == (_wrapper(family, width_um), "l=6")
    # Terminal order and the bulk node are the extraction's own.
    assert [node.split("__")[0] for node in nodes] == ["RA", "RB", "vsubs"]
    assert report["model_mismatch"] is None
    assert [s["width_um"] for s in report["model_selections"]] == [width_um]
    assert report["extraction"]["netlist_sha256"] == content_hash(netlist)


@needs_ngspice
@pytest.mark.parametrize(
    ("family", "width_um", "model"),
    [
        ("xhigh", 0.69, _wrapper("xhigh", 1.41)),
        ("high", 1.41, _wrapper("xhigh", 1.41)),
        ("xhigh", 1.0, _wrapper("xhigh", 1.41)),
    ],
    ids=["wrong-width", "wrong-family", "uncurated-width"],
)
def test_nonmatching_resistor_stays_not_checked(tmp_path, family, width_um, model):
    layout = _layout(tmp_path, ("RES", family, width_um))
    request = _request(tmp_path, _dut(tmp_path, _card(model)))

    report = _pex(tmp_path, layout, [request])

    assert (report["passed"], report["failed"], report["errored"]) == (1, 0, 0)
    assert report["status"] == "not_checked"
    assert report["model_mismatch"]["kind"] == "model_set"
    assert report["model_mismatch"]["reference_only"] == [model]
    assert report["model_mismatch"]["extracted_only"] == [_generic(family)]
    assert "model_selections" not in report


@pytest.mark.parametrize(
    "card",
    [
        _card(_generic("xhigh"), "l=6 w=1.41"),
        _card("sky130_fd_pr__nfet_01v8", "l=0.5 w=1"),
    ],
    ids=["generic-parent", "unrelated-model"],
)
def test_reference_without_a_wrapper_leaves_extraction_alone(tmp_path, card):
    report = _extract_only(tmp_path, _layout(tmp_path), _dut(tmp_path, card))

    ((*_, model, length, width),) = _x_cards(tmp_path / "out.spice")
    assert (model, length, width) == (_generic("xhigh"), "l=6", "w=1.41")
    assert "model_selections" not in report
    matched = report["model_mismatch"] is None
    assert matched == (_generic("xhigh") in card)


def test_wrapper_inside_a_local_subckt_is_selected(tmp_path):
    dut = tmp_path / "dut.spice"
    dut.write_text(
        f".SUBCKT CELL RA RB vsubs\n{_card(_wrapper('xhigh', 1.41))}\n.ENDS\n"
        ".SUBCKT RES RA RB vsubs\nX1 RA RB vsubs CELL\n.ENDS\n"
    )

    report = _extract_only(tmp_path, _layout(tmp_path), str(dut))

    # The local cell call is the ordinary hierarchy-representation finding
    # (issue #1085); the resistor itself no longer diverges.
    assert report["model_mismatch"]["reference_only"] == ["CELL"]
    assert report["model_mismatch"]["extracted_only"] == []
    assert report["model_selections"][0]["cards"] == 1


@needs_ngspice
def test_multi_top_rewrites_every_netlist_it_writes(tmp_path):
    tops = ("RES_A", "RES_B")
    layout = _layout(tmp_path, *((top, "xhigh", 1.41) for top in tops))
    dut = _dut(tmp_path, _card(_wrapper("xhigh", 1.41)), tops=tops)
    artifacts = tmp_path / "artifacts"

    report = _pex(
        tmp_path,
        layout,
        [_request(tmp_path, dut, tops)],
        top=list(tops),
        output=str(tmp_path / "out.spice"),
        artifacts_dir=str(artifacts),
    )

    assert report["status"] == "pass", report
    assert report["model_mismatch"] is None
    assert report["model_selections"][0]["cards"] == 2
    staged = sorted(artifacts.rglob("tops/*.spice"))
    assert [block["extraction"]["netlist_sha256"] for block in report["tops"]] == [
        content_hash(path) for path in staged
    ]
    # The per-top files, the combined netlist the leg simulated and `-o`.
    combined = next(artifacts.rglob("extracted-dut.combined.spice"))
    for path in (*staged, combined, tmp_path / "out.spice"):
        assert {card[-2] for card in _x_cards(path)} == {_wrapper("xhigh", 1.41)}


def _requested(*cards: tuple[str, str]) -> set[tuple[str, float]]:
    wrappers = {_generic("xhigh"): tuple((w, _wrapper("xhigh", w)) for w in WIDTHS)}
    parsed = [
        (model, [(p.partition("=")[0], p.partition("=")[2]) for p in params.split()])
        for model, params in cards
    ]
    return set(_requested_wrappers(parsed, wrappers))


def test_requested_wrappers_refuses_an_ambiguous_width():
    wrapper = (_wrapper("xhigh", 1.41), "l=6")
    key = {(_generic("xhigh"), 1.41)}

    assert _requested(wrapper) == key
    assert _requested(wrapper, (_generic("xhigh"), "l=6 w=2")) == key
    assert _requested(wrapper, (_generic("xhigh"), "l=6")) == key
    assert _requested(wrapper, (_generic("xhigh"), "l=6 w='1.41'")) == set()
    assert _requested(wrapper, (_generic("xhigh"), "l=6 w={wres}")) == set()


def test_rewrite_cards_folds_continuations_and_keeps_other_lines():
    selected = {(_generic("xhigh"), 1.41): (_generic("xhigh"), _wrapper("xhigh", 1.41))}
    other = f"X$2 a b vsubs {_generic('xhigh')}\n+ l=6 w=0.69\n"
    text = (
        f"* w=1.41\nX$1 a b vsubs\n+ {_generic('xhigh').upper()} L=6\n+ W=1.41\n{other}"
    )

    rewritten, counts = _rewrite_cards(text, selected)

    assert rewritten == (
        f"* w=1.41\nX$1 a b vsubs {_wrapper('xhigh', 1.41)} L=6\n{other}"
    )
    assert counts == {(_generic("xhigh"), 1.41): 1}
