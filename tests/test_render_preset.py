"""``klt render --preset showcase --pdk <deck>`` (issue #9383).

The packaged palettes under ``klayout_tools/render_presets/`` are data:
their layer numbers were cross-checked against each open PDK's own
``.lyp``/layer map when written, and each file's header cites the source
files and release. Without a PDK checkout these tests pin what a palette
must hold to -- the hidden marker set per deck, the marker rule, the role
colors -- and, per deck, one probe render through the real ``--lyp`` path
with a square on a padring, a substrate, a metal and a marker layer.

Pixel assertions compare only against KLayout's solid ``I0`` fill, so a
probe patch is exactly the palette color and the hidden marker patch has
no ink at all.
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.render_fixtures import FRAME, SIZE, by_pair, ink, png_rows
from klayout_tools import render_preset
from klayout_tools.cli import main
from klayout_tools.render import RenderError, render_report
from klayout_tools.render_preset import (
    PRESET_DECKS,
    PRESETS,
    PresetPalette,
    preset_path,
    resolve_preset,
)

PAD = (255, 224, 138)  # #ffe08a
SUBSTRATE = (239, 232, 218)  # #efe8da
METAL1 = (91, 143, 216)  # #5b8fd8

#: One probe layer per role per deck, as ``(layer, datatype)``: the pad
#: opening, the core substrate, the first metal and one hidden marker.
PROBES = {
    "sky130": {
        "padring": (76, 20),
        "substrate": (81, 2),
        "metal": (68, 20),
        "marker": (68, 5),
    },
    "gf180mcu": {
        "padring": (37, 0),
        "substrate": (22, 0),
        "metal": (34, 0),
        "marker": (34, 5),
    },
    "ihp-sg13g2": {
        "padring": (41, 0),
        "substrate": (40, 0),
        "metal": (8, 0),
        "marker": (99, 31),
    },
}

#: The overview color of each probed visible role.
COLOR = {"padring": PAD, "substrate": SUBSTRATE, "metal": METAL1}

#: The hidden ``layer/datatype`` set of each deck: every marker layer its
#: PDK declares -- the ``*/5``, ``*/10``, ``*/222`` and ``*_MK`` spellings
#: where the deck has them, plus its area and device markers. Pinned so an
#: edit to a packaged palette cannot drop one unnoticed.
HIDDEN = {
    "sky130": (
        "81/1 81/4 44/5 64/5 65/5 66/5 67/5 68/5 69/5 70/5 71/5 72/5 74/5 76/5"
        " 82/5 81/6 81/7 81/8 67/10 68/10 69/10 70/10 71/10 72/10 81/10 81/11"
        " 81/12 81/13 81/14 81/15 81/17 81/19 81/20 81/23 81/27 81/50 81/51"
        " 81/52 81/53 81/54 81/57 81/60 81/63 81/79 81/81 81/101 81/125"
    ),
    "gf180mcu": (
        "23/5 24/5 34/5 36/5 42/5 46/5 53/5 80/5 81/5 100/5 108/5 110/5 111/5"
        " 115/5 116/5 117/5 118/5 119/5 122/5 123/5 124/5 125/5 127/5 137/5"
        " 151/5 152/5 166/5 167/5 173/5 22/10 30/10 34/10 36/10 42/10 46/10"
        " 53/10 81/10 117/10 11/17 13/17 86/17 88/17 128/17 153/51 1/222 2/222"
        " 3/222 4/222 5/222 6/222 11/222 12/222 13/222 14/222 15/222"
    ),
    "ihp-sg13g2": (
        "16/0 60/0 99/0 99/2 16/10 99/30 99/31 99/32 99/33 99/34 99/35 99/36"
        " 99/37 99/38 99/39 99/100"
    ),
}

RANK = {"substrate": 0, "feol": 1, "via": 2, "metal": 2, "padring": 3, "outline": 4}


def _palette(pdk: str) -> list[dict]:
    """The deck's showcase palette as parsed, in file (draw) order."""
    entries = []
    for props in ET.parse(preset_path("showcase", pdk)).getroot().findall("properties"):
        role, name = props.findtext("name").split(": ", 1)
        layer, datatype = (
            int(p) for p in props.findtext("source").split("@")[0].split("/")
        )
        entries.append(
            {
                "role": role,
                "pdk_name": name.split(" - ")[0],
                "pair": (layer, datatype),
                "fill": props.findtext("fill-color"),
                "visible": props.findtext("visible") == "true",
            }
        )
    return entries


def _write_probes(tmp_path: Path, probes: dict[str, tuple[int, int]]) -> Path:
    """A 1 x 1 um square per probe on a 2 um pitch, in ``probes`` order."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    for index, pair in enumerate(probes.values()):
        top.shapes(layout.layer(*pair)).insert(
            kdb.Box(index * 2000, 0, index * 2000 + 1000, 1000)
        )
    path = tmp_path / "probes.gds"
    layout.write(str(path))
    return path


def _x(index: int) -> int:
    """Pixel x of the ``index``-th probe square's center in the frame."""
    return round((2 * index + 0.5 - FRAME[0]) * 50)


def _cli(path: Path, out: Path, pdk: str, *extra: str) -> list[str]:
    return [
        "render",
        str(path),
        "-o",
        str(out),
        "--format",
        "json",
        "--width",
        str(SIZE["width"]),
        "--height",
        str(SIZE["height"]),
        # the "=" form: the frame starts at -0.5, which argparse would
        # otherwise take for an option
        "--bbox=" + ",".join(str(value) for value in FRAME),
        "--preset",
        "showcase",
        "--pdk",
        pdk,
        *extra,
    ]


def test_vocabulary_and_packaged_files():
    assert PRESETS == ("showcase",)
    assert PRESET_DECKS == ("sky130", "gf180mcu", "ihp-sg13g2")
    for preset in PRESETS:
        for pdk in PRESET_DECKS:
            path = preset_path(preset, pdk)
            assert Path(path).is_file(), path
            assert Path(path).parent.name == "render_presets"
            assert resolve_preset(preset, pdk, None, RenderError) == PresetPalette(
                preset, pdk, path
            )
    assert PRESET_DECKS == tuple(PROBES)


@pytest.mark.parametrize("pdk", PRESET_DECKS)
def test_palette_header_cites_verifiable_sources(pdk):
    """Each packaged palette names the open-PDK files and release its layer
    numbers were cross-checked against, and every commit it cites is a
    full 40-hex SHA: a truncated or garbled one resolves to nothing."""
    with open(preset_path("showcase", pdk), encoding="utf-8") as handle:
        header = handle.read().split("-->", 1)[0]

    assert "Cross-checked against" in header
    assert re.search(r"v?\d+\.\d+\.\d+\b", header), "no PDK release cited"
    assert ".lyp" in header and ".map" in header
    assert pdk in header
    assert re.findall(r"\b[0-9a-f]{40}\b", header), "no source commit cited"
    assert not re.search(r"\b[0-9a-f]{41,}\b", header), "malformed commit"


@pytest.mark.parametrize("pdk", PRESET_DECKS)
def test_palette_hides_exactly_the_deck_markers(pdk):
    entries = _palette(pdk)
    hidden = {f"{e['pair'][0]}/{e['pair'][1]}" for e in entries if not e["visible"]}
    assert hidden == set(HIDDEN[pdk].split())
    assert len({e["pair"] for e in entries}) == len(entries)
    assert all(e["role"] == "marker" for e in entries if not e["visible"])
    assert all(not e["visible"] for e in entries if e["role"] == "marker")
    # whatever the deck spells as a marker is a hidden marker here
    for e in entries:
        _, datatype = e["pair"]
        if datatype in (5, 10, 222) or e["pdk_name"].upper().endswith("_MK"):
            assert e["role"] == "marker" and not e["visible"], e


@pytest.mark.parametrize("pdk", PRESET_DECKS)
def test_roles_read_apart_in_color_and_stack_in_order(pdk):
    entries = [e for e in _palette(pdk) if e["visible"]]
    order = [RANK[e["role"]] for e in entries]
    assert order == sorted(order), "roles must stack substrate to outline"
    assert {RANK[r] for r in (e["role"] for e in entries)} == set(RANK.values())
    vias = [e["fill"] for e in entries if e["role"] == "via"]
    fills = [e["fill"] for e in entries if e["role"] != "feol"]
    assert len(set(vias)) == 1
    # every substrate layer, metal level and the padring has a color of its
    # own; only the vias share one, and it is none of theirs
    assert len(set(fills)) == len(fills) - len(vias) + 1
    roles = {e["role"] for e in entries if e["fill"] not in vias}
    assert {"padring", "substrate", "metal"} <= roles
    metals = [e["fill"] for e in entries if e["role"] == "metal"]
    assert len(set(metals)) == len(metals) >= 5


@pytest.mark.parametrize("pdk", PRESET_DECKS)
def test_preset_renders_the_roles_and_hides_the_markers(tmp_path, capsys, pdk):
    """The padring, substrate and metal squares draw in their own palette
    colors; the marker square draws nothing, is reported ``rendered:
    false`` with no PNG, and leaves no ink in another layer's PNG."""
    path = _write_probes(tmp_path, PROBES[pdk])

    assert main(_cli(path, tmp_path / "out", pdk)) == 0
    data = json.loads(capsys.readouterr().out)
    by = by_pair(data["layers"])

    assert data["preset"] == "showcase" and data["pdk"] == pdk
    assert data["rendered_count"] == 3
    marker = by[PROBES[pdk]["marker"]]
    assert marker["shapes"] == 1
    assert marker["rendered"] is False and marker["path"] is None
    layer, datatype = PROBES[pdk]["marker"]
    assert not (tmp_path / "out" / f"{layer}_{datatype}.png").exists()
    rows = png_rows(Path(data["overview"]))
    for index, color in enumerate(COLOR.values()):
        assert ink(rows, _x(index)) == Counter({color: 400})
    assert ink(rows, _x(3)) == {}
    metal = png_rows(Path(by[PROBES[pdk]["metal"]]["path"]))
    assert ink(metal, _x(2)) == Counter({METAL1: 400})
    for index in (0, 1, 3):
        assert ink(metal, _x(index)) == {}


def _names(entries: list[dict]) -> list[str | None]:
    return [Path(e["path"]).name if e["path"] is not None else None for e in entries]


def test_preset_loads_through_the_lyp_path(tmp_path):
    """A preset is the ``--lyp`` path with a packaged file: the same report
    (but for the two echo fields), the same layer verdicts and PNGs, and a
    byte-identical overview; it composes with ``overview_only``."""
    path = _write_probes(tmp_path, PROBES["gf180mcu"])
    lyp = preset_path("showcase", "gf180mcu")

    preset = render_report(
        str(path),
        output_dir=str(tmp_path / "a"),
        preset="showcase",
        pdk="gf180mcu",
        **SIZE,
    )
    plain = render_report(str(path), output_dir=str(tmp_path / "b"), lyp=lyp, **SIZE)

    strip = {"output_dir", "overview", "layers", "preset", "pdk"}
    assert {k: v for k, v in preset.items() if k not in strip} == {
        k: v for k, v in plain.items() if k not in strip
    }
    assert plain["preset"] is None and plain["pdk"] is None
    assert _names(preset["layers"]) == _names(plain["layers"])
    assert [{k: v for k, v in e.items() if k != "path"} for e in preset["layers"]] == [
        {k: v for k, v in e.items() if k != "path"} for e in plain["layers"]
    ]
    for mine, theirs in zip(preset["layers"], plain["layers"], strict=True):
        if mine["path"] is not None:
            assert Path(mine["path"]).read_bytes() == Path(theirs["path"]).read_bytes()
    assert Path(preset["overview"]).read_bytes() == Path(plain["overview"]).read_bytes()
    only = render_report(
        str(path),
        output_dir=str(tmp_path / "c"),
        preset="showcase",
        pdk="gf180mcu",
        overview_only=True,
        **SIZE,
    )
    assert only["rendered_count"] == 0
    assert all(e["rendered"] is False and e["path"] is None for e in only["layers"])
    assert Path(only["overview"]).read_bytes() == Path(preset["overview"]).read_bytes()


def test_layers_never_widens_a_preset(tmp_path, capsys):
    """Selecting a hidden marker with ``--layers`` keeps it out of every
    image, as with any palette that hides it."""
    path = _write_probes(tmp_path, PROBES["ihp-sg13g2"])

    assert (
        main(_cli(path, tmp_path / "out", "ihp-sg13g2", "--layers", "[[99, 31]]")) == 0
    )
    data = json.loads(capsys.readouterr().out)

    assert data["requested_layers"] == [[99, 31]]
    assert data["rendered_count"] == 0
    assert all(e["rendered"] is False and e["path"] is None for e in data["layers"])
    rows = png_rows(Path(data["overview"]))
    assert ink(rows, _x(3)) == {} and ink(rows, _x(0)) == {}


@pytest.mark.parametrize("fmt", ["text", "json"])
@pytest.mark.parametrize(
    "options, message",
    [
        (["--preset", "showcase"], "--preset requires --pdk"),
        (["--pdk", "sky130"], "--pdk requires --preset"),
        (
            ["--preset", "showcase", "--pdk", "sky130", "--lyp", "own.lyp"],
            "--preset cannot be combined with --lyp",
        ),
    ],
    ids=["no-pdk", "no-preset", "with-lyp"],
)
def test_conflicting_palette_options_exit_one(tmp_path, capsys, fmt, options, message):
    path = _write_probes(tmp_path, PROBES["sky130"])
    out = tmp_path / "out"

    assert main(["render", str(path), "-o", str(out), "--format", fmt, *options]) == 1
    captured = capsys.readouterr()

    assert captured.out == ""
    assert message in captured.err
    assert not out.exists()
    if fmt == "json":
        error = json.loads(captured.err)
        assert error["schema_version"] == 1
        assert error["error"]["command"] == "render"
        assert message in error["error"]["message"]
    else:
        assert captured.err.startswith("klt render:")


def test_text_output_names_the_preset_only_when_one_is_used(tmp_path, capsys):
    path = _write_probes(tmp_path, PROBES["sky130"])
    argv = [
        "render",
        str(path),
        "-o",
        str(tmp_path / "out"),
        "--width",
        "50",
        "--height",
        "20",
    ]

    assert main([*argv, "--preset", "showcase", "--pdk", "sky130"]) == 0
    assert "preset: showcase\npdk: sky130\n" in capsys.readouterr().out

    assert main(argv) == 0
    out = capsys.readouterr().out
    assert "preset:" not in out and "pdk:" not in out


def test_without_a_preset_the_report_echoes_nulls(tmp_path, capsys):
    path = _write_probes(tmp_path, PROBES["sky130"])
    argv = ["render", str(path), "-o", str(tmp_path / "out"), "--format", "json"]

    assert main(argv) == 0
    data = json.loads(capsys.readouterr().out)
    assert {k: data[k] for k in ("preset", "pdk")} == {"preset": None, "pdk": None}


def test_resolve_preset_rules(tmp_path, monkeypatch):
    assert resolve_preset(None, None, "user.lyp", RenderError) is None
    cases = [
        ("nope", "sky130", None, "invalid --preset 'nope'"),
        ("showcase", "nope", None, "invalid --pdk 'nope'"),
        (None, "sky130", None, "--pdk requires --preset"),
        ("showcase", "sky130", "user.lyp", "cannot be combined with --lyp"),
        ("showcase", None, None, "--preset requires --pdk"),
    ]
    for preset, pdk, lyp, message in cases:
        with pytest.raises(RenderError, match=re.escape(message)):
            resolve_preset(preset, pdk, lyp, RenderError)

    # a preset whose packaged file is missing is an error, not a silent
    # fallback to KLayout's default styles
    monkeypatch.setattr(
        render_preset, "preset_path", lambda preset, pdk: str(tmp_path / "missing.lyp")
    )
    with pytest.raises(RenderError, match="built-in palette not installed"):
        resolve_preset("showcase", "sky130", None, RenderError)
    with pytest.raises(RenderError, match="built-in palette not installed"):
        render_report(
            str(_write_probes(tmp_path, PROBES["sky130"])),
            output_dir=str(tmp_path / "out"),
            preset="showcase",
            pdk="sky130",
            **SIZE,
        )
    assert not (tmp_path / "out").exists()
